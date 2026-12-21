import argparse
import asyncio
import contextlib
import fcntl
import logging
import os
import signal
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .market import Market
from .remote import RemoteMarket, market_mcp
from .state import State
from .tools import build_mcp
from .tunnel import supervise, tunnel_command


def website(engine):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.get("/api/status")
    async def status():
        return dict(
            tunnel=getattr(engine.market, "tunnel_status", "disabled"),
            market=engine.market.snapshot[1],
            market_error=engine.market.error,
            status=engine.status,
            error=engine.error,
            running=engine.running,
            interval=engine.cfg["schedule"]["interval_minutes"],
            next_run=engine.next_run,
            review=engine.reviewer.dashboard(),
            watches=list(engine.state.watches.values()),
            reports=engine.state.history(30),
        )

    @app.get("/api/reports")
    async def reports(before: int):
        return engine.state.history(30, before)

    @app.post("/api/analyse")
    async def analyse(request: Request):
        if request.headers.get("x-ggold") != "manual" or request.headers.get(
            "origin"
        ) not in (None, str(request.base_url).rstrip("/")):
            raise HTTPException(403)
        if engine.market.error or engine.running or engine.signal.is_set():
            raise HTTPException(409)
        engine.request({"source": "manual"})
        return {"requested": True}

    app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True))
    return app


class LocalServer(uvicorn.Server):
    # The outer loop coordinates shutdown of both listeners and the TqApi thread.
    @contextlib.contextmanager
    def capture_signals(self):
        yield


def load_config(mode=None):
    cfg = yaml.safe_load(Path("config/settings.yaml").read_text())
    deployment = cfg.setdefault("deployment", {})
    mode = mode or deployment.get("mode", "standalone")
    if mode not in ("standalone", "market", "agent"):
        raise ValueError("未知部署模式")
    deployment["mode"] = mode
    if mode == "market":
        server = cfg["market_server"]
        if not server["host"] or not 1 <= server["port"] <= 65535:
            raise ValueError("行情 MCP 地址或端口无效")
    if mode == "agent":
        opts = cfg["market_client"]
        opts["ssh_target"] = os.environ.get("GGOLD_SSH_TARGET") or opts.get(
            "ssh_target"
        )
        if opts["ssh_target"]:
            tunnel_command(cfg)
        remote = urlparse(opts["url"])
        if (
            not remote.hostname
            or remote.username is not None
            or not remote.path
            or not (
                remote.scheme == "https"
                or (
                    remote.scheme == "http"
                    and remote.hostname in ("localhost", "127.0.0.1", "::1")
                )
            )
        ):
            raise ValueError("远程 MCP 需使用 HTTPS 或本机 SSH 隧道地址")
        if (
            min(opts[k] for k in ("timeout_seconds", "poll_seconds", "retry_seconds"))
            <= 0
        ):
            raise ValueError("客户端等待时间必须大于 0")
    url = urlparse(cfg["tq_mcp"]["url"])
    web = cfg["output"]["web"]
    if (
        mode == "agent"
        and remote.hostname in ("localhost", "127.0.0.1", "::1")
        and remote.port in {url.port, web["port"] if web["enabled"] else url.port}
    ):
        raise ValueError("本机行情转发端口不能与分析服务的端口重复")
    if (
        url.hostname != "127.0.0.1"
        or url.scheme != "http"
        or not url.port
        or not url.path
        or web["host"] != "127.0.0.1"
    ):
        raise ValueError("仅支持 127.0.0.1 本地服务，MCP URL 需指定端口和路径")
    if web["enabled"] and web["port"] == url.port:
        raise ValueError("MCP 和 Web 端口须不同")
    fixed = {
        "market": {
            "ins_class": "FUTURE",
            "expired": False,
            "refresh_universe": "each_run",
        },
        "schedule": {"timezone": "Asia/Shanghai", "overlap": "coalesce"},
        "runtime": {"execution": "local_host"},
        "analysis": {"provider": "codex_python_sdk"},
        "tq_mcp": {"read_only": True, "overview": "all_contracts"},
        "watches": {"action": "request_analysis", "fire_on": "rising_edge"},
        "output": {"mode": "advice_only", "on_failure": "log_and_skip"},
    }
    for section, items in fixed.items():
        for name, value in items.items():
            if cfg[section][name] != value:
                raise ValueError(f"{section}.{name} 当前仅支持 {value}")
    review = cfg.get("review", {})
    if review.get("enabled") and (review["loss_streak"] < 2 or review["timeout_seconds"] <= 0):
        raise ValueError("复盘连亏笔数至少为2且时限必须为正")
    limit = cfg["analysis"]["max_ideas"]
    if limit is not None and (type(limit) != int or limit < 1):
        raise ValueError("max_ideas 应为正整数或 null")
    if cfg["output"]["feishu"]["push"] not in ("meaningful", "on_change", "each_run"):
        raise ValueError("未知的飞书推送模式")
    exchanges = cfg["market"]["exchange_id"]
    if not exchanges or not set(exchanges) <= {"SHFE", "INE", "DCE", "CZCE", "GFEX"}:
        raise ValueError("仅支持国内商品期货")
    if (
        cfg["schedule"]["interval_minutes"] <= 0
        or cfg["schedule"]["timeout_seconds"] <= 0
    ):
        raise ValueError("调度参数必须大于 0")
    if cfg["analysis"]["session"] not in ("new_each_run", "per_trading_day"):
        raise ValueError("无效会话设置")
    if not all(
        cfg["runtime"][k]
        for k in ("shell", "network", "install_software", "manage_python_envs")
    ):
        raise ValueError("本机自主执行模式不支持单独关闭系统能力")
    return cfg


async def serve(mode=None):
    os.umask(0o077)
    cfg = load_config(mode)
    mode = cfg["deployment"]["mode"]
    Path("var").mkdir(exist_ok=True)
    lockfile = "var/market.lock" if mode == "market" else "var/service.lock"
    with open(lockfile, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for key in ("NO_PROXY", "no_proxy"):
            os.environ[key] = ",".join(
                filter(
                    None, [os.getenv(key), "localhost", "127.0.0.1", "shinnytech.com"]
                )
            )
        tq = cfg["tq_mcp"]
        feishu = cfg["output"]["feishu"]

        def take(keys, required=True):
            result = []
            for key in keys:
                value = os.environ.pop(key, None)
                if required and not value:
                    raise SystemExit(f"缺少环境变量 {key}")
                result.append(value)
            return tuple(result)

        credentials = take([tq["username_env"], tq["password_env"]], mode != "agent")
        (webhook,) = take([feishu["webhook_env"]], mode != "market" and feishu["enabled"])
        notify = (webhook, os.environ.pop(feishu["signing_secret_env"], None))
        if mode != "standalone":
            opts = cfg["market_server" if mode == "market" else "market_client"]
            (token,) = take([opts["token_env"]])
            if (
                len(token) < 32
                or not token.isascii()
                or not token.isprintable()
                or " " in token
            ):
                raise SystemExit(
                    "GGOLD 行情令牌必须为至少 32 位无空格的可打印 ASCII 字符"
                )
        os.environ.pop("GGOLD_MARKET_TOKEN", None)
        market = (
            RemoteMarket(opts, token) if mode == "agent" else Market(cfg, credentials)
        )
        state = None

        def listener(app, port, host="127.0.0.1"):
            return LocalServer(
                uvicorn.Config(
                    app,
                    host=host,
                    port=port,
                    access_log=False,
                    log_level="warning",
                    proxy_headers=False,
                    timeout_graceful_shutdown=3,
                )
            )

        if mode == "market":
            servers = [
                listener(
                    market_mcp(market, token, opts["host"]), opts["port"], opts["host"]
                )
            ]
        else:
            from .agent import Engine

            state = State(cfg)
            if not state.python.is_file():
                raise SystemExit("找不到配置的 Python 环境")
            engine = Engine(state, market, notify if feishu["enabled"] else None)
            servers = [listener(build_mcp(engine), urlparse(tq["url"]).port)]
            web = cfg["output"]["web"]
            if web["enabled"]:
                servers.append(listener(website(engine), web["port"]))
        logging.getLogger("ggold").info("启动 GGold %s", mode)
        stop = asyncio.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        listeners = [asyncio.create_task(s.serve()) for s in servers]
        jobs = []
        try:
            while not all(s.started for s in servers):
                if any(t.done() for t in listeners):
                    raise RuntimeError("监听器未启动")
                await asyncio.sleep(0.05)
            jobs.append(asyncio.create_task(stop.wait()))
            if mode == "agent":
                task = (
                    supervise(market, tunnel_command(cfg))
                    if opts.get("ssh_target")
                    else market.run()
                )
                jobs.append(asyncio.create_task(task))
            else:
                market.start()
            if state:
                if cfg.get("review", {}).get("enabled"):
                    jobs.append(asyncio.create_task(engine.reviewer.run()))
                jobs.extend(
                    [
                        asyncio.create_task(engine.run()),
                        asyncio.create_task(engine.clock()),
                    ]
                )
            done, _ = await asyncio.wait(
                jobs + listeners, return_when=asyncio.FIRST_COMPLETED
            )
            for t in done:
                t.result()
        finally:
            if state:
                jobs.extend(state.jobs.values())
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            for server in servers:
                server.should_exit = True
            await asyncio.gather(*listeners, return_exceptions=True)
            if mode != "agent":
                market.close()
            if state:
                state.db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("ggold").setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.ERROR)
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", nargs="?", choices=("standalone", "market", "agent"))
    asyncio.run(serve(parser.parse_args().mode))
