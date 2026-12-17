"""Install the two GGold services from the agent checkout over authenticated SSH."""

import io
import os
import re
import secrets
import shlex
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import httpx
import yaml

from .__main__ import load_config
from .tunnel import check_target, ssh_args

REMOTE = "~/.local/share/ggold-market"
ENV = Path("var/agent.env")
FILES = (
    "run.sh",
    "service.sh",
    "uv.lock",
    "pyproject.toml",
    "config/settings.yaml",
    "ggold/__init__.py",
    "ggold/__main__.py",
    "ggold/market.py",
    "ggold/tools.py",
    "ggold/state.py",
    "ggold/remote.py",
    "ggold/tunnel.py",
)


def remote(target, script, data=b""):
    args = [
        *ssh_args(),
        "-o",
        "ClearAllForwardings=yes",
        target,
        "/bin/bash -c "
        + shlex.quote(
            'set -eu; export PATH="$HOME/.local/bin:$PATH"; export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"; '
            + script
        ),
    ]
    subprocess.run(args, input=data, check=True)


def package(token):
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        for path in FILES:
            if not Path(path).is_file() or Path(path).is_symlink():
                raise SystemExit(f"无法打包 {path}")
            tar.add(path, recursive=False)
        text = f"GGOLD_MARKET_TOKEN={token}\n".encode()
        info = tarfile.TarInfo("var/market.env")
        info.size = len(text)
        info.mode = 0o600
        tar.addfile(info, io.BytesIO(text))
    return archive.getvalue()


def service(action):
    subprocess.run(["./service.sh", action, "agent"], check=True)


def wait_ready(port):
    with httpx.Client(trust_env=False, timeout=3) as client:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                response = client.get(f"http://127.0.0.1:{port}/api/status")
                response.raise_for_status()
                status = response.json()
                if (
                    status.get("tunnel") == "connected"
                    and not status["market_error"]
                    and status["market"].get("total")
                ):
                    print(
                        f"SSH 已连接，收到 {status['market']['total']} 个合约。看板 http://127.0.0.1:{port}/"
                    )
                    return
            except (httpx.HTTPError, ValueError, KeyError):
                pass
            time.sleep(1)
    raise SystemExit(
        "90 秒内未收到远端行情。服务仍在重试，请查看两端 ./service.sh logs。"
    )


def main():
    os.umask(0o077)
    cfg = yaml.safe_load(Path("config/settings.yaml").read_text())
    saved = {}
    if ENV.exists():
        saved = dict(
            line.split("=", 1) for line in ENV.read_text().splitlines() if "=" in line
        )
    command = sys.argv[1] if len(sys.argv) > 1 else None
    target = saved.get("GGOLD_SSH_TARGET") or cfg["market_client"].get("ssh_target")
    if command not in (None, "status", "stop"):
        if saved and target != command:
            raise SystemExit("已绑定其他行情机，切换前请停止旧部署并移走 var/agent.env")
        target = command
    if not target:
        raise SystemExit("首次使用请执行 ./deploy.sh user@market-host 或指定 SSH 别名")
    check_target(target)
    root = f"cd {REMOTE}; "
    if command in ("status", "stop"):
        if not saved:
            raise SystemExit("当前目录没有一键部署记录")
        try:
            service(command)
        finally:
            remote(target, root + "./service.sh " + command)
        return
    os.environ["GGOLD_SSH_TARGET"] = target
    cfg = load_config("agent")
    if (
        cfg["market_server"]["host"] != "127.0.0.1"
        or not cfg["output"]["web"]["enabled"]
    ):
        raise SystemExit("一键模式要求行情机监听 127.0.0.1，并开启分析机 Web 看板")
    if any(
        cfg[k]["token_env"] != "GGOLD_MARKET_TOKEN"
        for k in ("market_client", "market_server")
    ):
        raise SystemExit("一键部署请使用默认的 GGOLD_MARKET_TOKEN 变量名")
    cli = next(Path(".venv/lib").glob("python*/site-packages/codex_cli_bin/bin/codex"))
    subprocess.run([cli, "login", "status"], check=True)
    service("preflight")
    print("检查远端环境及 SSH 登录", flush=True)
    tq = cfg["tq_mcp"]
    username, password = tq["username_env"], tq["password_env"]
    if not all(
        re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", k) for k in (username, password)
    ):
        raise ValueError("天勤环境变量名称无效")
    remote(
        target,
        f"""
command -v uv >/dev/null || {{ echo '请先在行情机安装 uv'; exit 1; }}
systemctl --user show-environment >/dev/null
if [[ -d {REMOTE} && ! -f {REMOTE}/.ggold-managed ]]; then
    echo '行情机已有同名目录，未覆盖'; exit 1
fi
if [[ ! -f {REMOTE}/.env ]]; then
    /bin/bash -ic 'test -n "${username}" && test -n "${password}"' || {{ echo '行情机缺少天勤环境变量'; exit 1; }}
fi
""",
    )
    token = saved.get("GGOLD_MARKET_TOKEN", "") if saved else secrets.token_hex(32)
    if not re.fullmatch("[0-9a-f]{64}", token):
        raise SystemExit("var/agent.env 中的部署令牌损坏")
    payload = package(token)
    ENV.parent.mkdir(exist_ok=True)
    print("安装行情服务", flush=True)
    remote(
        target,
        f"""
umask 077
mkdir -p {REMOTE}/var
{root}
touch .ggold-managed
tar -xzf -
./service.sh preflight
uv sync --locked --python 3.11 --no-default-groups --group market --inexact
./service.sh apply market
""",
        payload,
    )
    if not saved:
        with ENV.open("x") as f:
            f.write(f"GGOLD_SSH_TARGET={target}\nGGOLD_MARKET_TOKEN={token}\n")
    print("启动分析服务并验证行情", flush=True)
    service("apply")
    wait_ready(cfg["output"]["web"]["port"])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"部署失败，{exc}")
