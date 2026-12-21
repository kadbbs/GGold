import asyncio
import csv
import logging
import secrets
from contextvars import ContextVar

from .ledger import trades
from typing import Literal
from urllib.parse import urlparse

from mcp.server.fastmcp import FastMCP
from starlette.responses import Response

from .state import Watch


def export(rows, path):
    with path.with_suffix(".tmp").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[k for k in next(iter(rows.values())) if k != "trading_time"],
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows.values())
    path.with_suffix(".tmp").replace(path)


log = logging.getLogger("ggold")


review_request = ContextVar("review_request", default=False)


def require_analysis():
    if review_request.get():
        raise PermissionError("复盘任务只读")


class TokenAuth:
    def __init__(self, app, token, review_token=None):
        self.review_token = review_token
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            key = dict(scope["headers"]).get(b"authorization", b"")
            if self.review_token and secrets.compare_digest(key, b"Bearer " + self.review_token.encode()):
                token = review_request.set(True)
                try:
                    return await self.app(scope, receive, send)
                finally:
                    review_request.reset(token)
            if not secrets.compare_digest(key, b"Bearer " + self.token.encode()):
                return await Response(status_code=401)(scope, receive, send)
        await self.app(scope, receive, send)


def build_mcp(engine):
    state, market, cfg = engine.state, engine.market, engine.cfg
    url = urlparse(cfg["tq_mcp"]["url"])
    mcp = FastMCP(
        "GGold", stateless_http=True, json_response=True, streamable_http_path=url.path
    )

    @mcp.tool()
    async def market_snapshot(
        offset: int = 0, limit: int = 40, main_only: bool = False, product: str = ""
    ) -> dict:
        """当前合约列表及基础行情。product 如 SHFE.au。完整全市场快照可直接读研究目录 market.csv。"""
        rows, coverage = market.snapshot
        items = [
            q
            for q in rows.values()
            if (not main_only or q["main"]) and (not product or product == q["product"])
        ]
        start = max(0, offset)
        page = items[start : start + min(100, max(1, limit))]
        if not review_request.get():
            engine.queried.update(q["symbol"] for q in page)
        return dict(
            coverage=coverage,
            count=len(items),
            rows=page,
        )

    @mcp.tool()
    async def get_quotes(symbols: list[str]) -> list[dict]:
        """按实际合约代码批量读取最新行情、交易时段、合约资料和主力标记。"""
        rows = market.snapshot[0]
        if len(symbols) > 100 or any(s not in rows for s in symbols):
            raise ValueError("请使用配置范围内的实际合约，每次最多100个")
        if not review_request.get():
            engine.queried.update(symbols)
        return [rows[s] for s in symbols]

    @mcp.tool()
    async def trading_calendar() -> dict:
        """交易日历及当前交易日。日期和交易时段均为北京时间。"""
        return dict(
            coverage=market.snapshot[1],
            days={str(d): v for d, v in market.days.items()},
        )

    @mcp.tool()
    async def history(
        symbol: str,
        kind: Literal["klines", "ticks"] = "klines",
        seconds: int = 300,
        count: int = 100,
        save_file: bool = False,
    ) -> dict:
        """天勤K线或Tick，datetime 为 Unix 纳秒，最后一根K线可能未完成。超过200条自动写入研究目录 CSV。"""
        if seconds <= 0:
            raise ValueError("周期需为正数")
        try:
            data = await market.request(kind, symbol, seconds, count)
        except Exception as exc:
            log.warning("history %s %s seconds=%d count=%d error=%s",
                        symbol, kind, seconds, count, type(exc).__name__)
            raise
        log.info("history %s %s seconds=%d count=%d rows=%d",
                 symbol, kind, seconds, count, len(data))
        if not review_request.get():
            engine.queried.add(symbol)
        if data and (save_file or count > 200):
            target = state.work / "experiments" if review_request.get() else state.work
            path = target / f"{symbol}-{kind}-{seconds}-{count}.csv"
            export(dict(enumerate(data)), path)
            return dict(file=str(path), count=len(data))
        return dict(rows=data)

    @mcp.tool()
    async def batch_history(symbols: list[str], seconds: int = 300, count: int = 100,
                            kind: Literal["klines", "ticks"] = "klines") -> dict[str, dict]:
        """批量原始K线或Tick，逐合约返回CSV路径或错误。每批最多20个，最后一根可能未完成。"""
        if not 1 <= len(symbols) <= 20:
            raise ValueError("每批需1至20个合约")
        slots = asyncio.Semaphore(4)

        async def fetch(symbol):
            async with slots:
                try:
                    return await history(symbol, kind, seconds, count, True)
                except Exception as exc:
                    return {"error": type(exc).__name__}

        unique = list(dict.fromkeys(symbols))
        tasks = [asyncio.create_task(fetch(s)) for s in unique]
        try:
            _, pending = await asyncio.wait(tasks, timeout=40)
            return {s: ({"error": "TimeoutError"} if t in pending else t.result())
                    for s, t in zip(unique, tasks)}
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @mcp.tool()
    async def trade_ledger(limit: int = 30, plan_id: str | None = None) -> list[dict]:
        """模拟账本，最新在前。可按计划编号查询。费用未知时净收益为空。"""
        rows = reversed(trades(state.db))
        return [r for r in rows if not plan_id or r["plan_id"] == plan_id][:max(1, min(limit, 200))]

    @mcp.tool()
    async def list_plans(include_closed: bool = False) -> list[dict]:
        """按 plan_id 查看已保存的最新计划状态，默认仅显示未结束计划。"""
        return state.plans(include_closed)

    if cfg["analysis"]["history"] == "on_demand":

        @mcp.tool()
        async def past_advice(limit: int = 5, before: int | None = None) -> list[dict]:
            """读取过往建议，before 为向前翻页的报告 ID。"""
            return state.history(limit, before)

    if cfg["watches"]["enabled"] and cfg["watches"]["managed_by_agent"]:

        @mcp.tool()
        async def set_watch(watch: Watch) -> dict:
            """自主设置关注，稳定 id 用于更新。行情用实际 symbol、op、threshold，定时用带时区的 at。
            bar_close 用 symbol、seconds（周期秒数）、op、threshold 比较上一根已完成K线收盘价，
            下一根出现后确认，休市前最后一根可能延迟。仅为预警，需复核完整条件。
            脚本为研究目录中的 Python 文件，在 stdout 输出一行 {"match":true,"evidence":"说明"}。
            条件由假转真时重新唤醒分析。建议为短期关注设置 expires。"""
            require_analysis()
            if watch.symbol and watch.symbol not in market.snapshot[0]:
                raise ValueError("未找到该合约")
            return state.upsert(watch)

        @mcp.tool()
        async def list_watches() -> list[dict]:
            """列出持久化关注及触发状态。"""
            return list(state.watches.values())

        @mcp.tool()
        async def manage_watch(
            id: str, action: Literal["pause", "resume", "delete"]
        ) -> str:
            """暂停、恢复或撤销一条关注。"""
            require_analysis()
            state.control(id, action)
            return "OK"

    if cfg["runtime"]["background_jobs"]:

        @mcp.tool()
        async def start_research(script: str) -> dict:
            """异步运行研究目录下的 Python 脚本，返回日志文件名。跨分析轮次运行，服务退出时终止。"""
            require_analysis()
            return dict(log=state.background(script))

    return TokenAuth(mcp.streamable_http_app(), engine.token, engine.review_token)
