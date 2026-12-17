"""Exercise the interactive entrypoint without touching SSH keys, user services or hosts."""

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def script(path, body):
    path.write_text("#!/bin/bash\nset -eu\n" + body)
    path.chmod(0o700)


def test_wizard(tmp_path):
    local = tmp_path / "local"
    local.mkdir()
    (local / "config").mkdir()
    (local / "ggold").mkdir()
    (local / "ggold/static").mkdir()
    for name in ("test.py", "static/index.html", "static/style.css", "static/app.js"):
        (local / "ggold" / name).touch()
    for name in (
        "setup.sh",
        "service.sh",
        "run.sh",
        "uv.lock",
        "config/settings.yaml",
        "pyproject.toml",
    ):
        shutil.copy(ROOT / name, local / name)
    script(local / "deploy.sh", 'echo "$1" >> "$HOME/actions"')
    (local / ".env").write_text("private")
    tools = tmp_path / "bin"
    tools.mkdir()
    script(
        tools / "ssh",
        r"""
case "$*" in
    *" -O exit "*|*" -fNT "*|*' true') exit 0 ;;
    *'user@market '*) export HOME="$BASE/market" ;;
    *'user@agent '*) export HOME="$BASE/agent" ;;
    *) exit 99 ;;
esac
mkdir -p "$HOME"
exec /bin/bash -c "${!#}"
""",
    )
    script(tools / "systemctl", "exit 0")
    script(tools / "loginctl", "echo yes")
    script(
        tools / "uv",
        """
p=.venv/lib/python3.11/site-packages/codex_cli_bin/bin
mkdir -p "$p"
ln -sf /bin/true "$p/codex"
""",
    )
    env = dict(PATH=str(tools) + ":/usr/bin:/bin", HOME=str(local), BASE=str(tmp_path))

    def run(*args, stdin=""):
        return subprocess.run(
            ["./setup.sh", *args],
            cwd=local,
            env=env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=10,
        )

    bad = run(stdin="-oBad\nuser@market\n")
    assert bad.returncode != 0
    result = run(stdin='user@agent\nuser@market\naccount\npass"word$1\\end\n')
    assert result.returncode == 0, result.stderr
    assert "pass" not in result.stdout + result.stderr
    cred = tmp_path / "market/.local/share/ggold-market/.env"
    assert (
        cred.read_text()
        == 'TQ_USERNAME="account"\nTQ_PASSWORD="pass\\"word$1\\\\end"\n'
    )
    assert cred.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "agent/.local/share/ggold-agent/.env").exists()
    assert run().returncode == 0
    assert run("status").returncode == 0
    assert run("stop").returncode == 0
    assert (tmp_path / "agent/actions").read_text().splitlines() == [
        "user@market",
        "user@market",
        "status",
        "stop",
    ]
