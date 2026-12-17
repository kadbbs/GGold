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

from .agent import Engine
from .market import Market
from .state import State
from .tools import build_mcp


def website(engine):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.get("/api/status")
    async def status():
        return dict(
            market=engine.market.snapshot[1],
            market_error=engine.market.error,
            status=engine.status,
            error=engine.error,
            running=engine.running,
            interval=engine.cfg["schedule"]["interval_minutes"],
            next_run=engine.next_run,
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


def load_config():
    cfg = yaml.safe_load(Path("config/settings.yaml").read_text())
    url = urlparse(cfg["tq_mcp"]["url"])
    web = cfg["output"]["web"]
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
    limit = cfg["analysis"]["max_ideas"]
    if limit is not None and (type(limit) != int or limit < 1):
        raise ValueError("max_ideas 应为正整数或 null")
    if cfg["output"]["feishu"]["push"] not in ("on_change", "each_run"):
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


async def serve():
    os.umask(0o077)
    cfg = load_config()
    Path("var").mkdir(exist_ok=True)
    with open("var/service.lock", "a+") as lock:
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

        credentials = take([tq["username_env"], tq["password_env"]])
        notify = take(
            [feishu["webhook_env"], feishu["signing_secret_env"]], feishu["enabled"]
        )
        state = State(cfg)
        if not state.python.is_file():
            raise SystemExit("找不到配置的 Python 环境")
        market = Market(cfg, credentials)
        engine = Engine(state, market, notify if feishu["enabled"] else None)

        def listener(app, port):
            return LocalServer(
                uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=port,
                    access_log=False,
                    log_level="warning",
                    proxy_headers=False,
                    timeout_graceful_shutdown=3,
                )
            )

        servers = [listener(build_mcp(engine), urlparse(tq["url"]).port)]
        web = cfg["output"]["web"]
        if web["enabled"]:
            servers.append(listener(website(engine), web["port"]))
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
            market.start()
            jobs = [
                asyncio.create_task(coro)
                for coro in (engine.run(), engine.clock(), stop.wait())
            ]
            done, _ = await asyncio.wait(
                jobs + listeners, return_when=asyncio.FIRST_COMPLETED
            )
            for t in done:
                t.result()
        finally:
            jobs.extend(state.jobs.values())
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            for server in servers:
                server.should_exit = True
            await asyncio.gather(*listeners, return_exceptions=True)
            market.close()
            state.db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("ggold").setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.ERROR)
    asyncio.run(serve())
