"""Read-only market MCP and a local replica for the analysis engine."""

import asyncio
import logging
import secrets
from datetime import date
from typing import Any, Literal

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp import FastMCP
from starlette.middleware.gzip import GZipMiddleware

from .market import now, stats
from .tools import TokenAuth

log = logging.getLogger("ggold")


def market_mcp(market, token, host):
    mcp = FastMCP(
        "GGold Market",
        host=host,
        stateless_http=True,
        json_response=True,
        streamable_http_path="/mcp",
    )
    previous = {}
    cursor = None

    @mcp.tool()
    async def snapshot(
        since: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """全市场行情和交易日历。携带上一版游标可只取变化的行。"""
        nonlocal previous, cursor
        if refresh:
            await market.request("refresh")
        rows, coverage = market.snapshot
        if market.error or not rows:
            return {"ready": False}
        # A missed delta, a changed universe or a server restart requires a full copy.
        full = not since or since != cursor or rows.keys() != previous.keys() or refresh
        payload = rows if full else {}
        if rows is not previous:
            if not full:
                payload = {s: q for s, q in rows.items() if q != previous.get(s)}
            previous = rows
            cursor = secrets.token_hex(12)
        return {
            "ready": True,
            "cursor": cursor,
            "full": full,
            "coverage": coverage,
            "rows": payload,
            "days": {str(k): v for k, v in market.days.items()},
        }

    @mcp.tool()
    async def history(
        symbol: str,
        kind: Literal["klines", "ticks"] = "klines",
        seconds: int = 300,
        count: int = 100,
    ) -> dict[str, Any]:
        """读取实际合约的 K 线或 Tick，直接返回数据，不读写研究文件。"""
        if seconds <= 0 or not 1 <= count <= 10000 or symbol not in market.snapshot[0]:
            raise ValueError("合约或周期、数量无效")
        return {"rows": await market.request(kind, symbol, seconds, count)}

    return TokenAuth(
        GZipMiddleware(mcp.streamable_http_app(), minimum_size=1024, compresslevel=2),
        token,
    )


class RemoteMarket:
    def __init__(self, options, token):
        self.options = options
        self.token = token
        self.session = None
        self.lock = asyncio.Lock()
        self.reset("等待远程行情")

    def reset(self, error):
        self.error = error
        self.snapshot = ({}, {})
        self.days = {}
        self.cursor = None

    async def call(self, name, **kwargs):
        if not self.session:
            raise ConnectionError("行情尚未连接")
        async with asyncio.timeout(self.options["timeout_seconds"]):
            result = await self.session.call_tool(name, kwargs)
        if result.isError or result.structuredContent is None:
            raise ValueError("远端行情请求失败")
        return result.structuredContent

    async def sync(self, refresh=False):
        async with self.lock:
            data = await self.call("snapshot", since=self.cursor, refresh=refresh)
            if not data["ready"]:
                self.reset("等待远端天勤连接")
                return
            rows = data["rows"] if data["full"] else self.snapshot[0] | data["rows"]
            if not rows or len(rows) != data["coverage"]["total"]:
                raise ValueError("远端行情不完整")
            days = {date.fromisoformat(d): v for d, v in data["days"].items()}
            self.snapshot = (rows, stats(rows, now(), days))
            self.cursor = data["cursor"]
            self.days = days
            self.error = None

    async def request(self, kind, symbol="", seconds=300, count=100):
        if kind == "refresh":
            await self.sync(True)
            if self.error:
                raise ConnectionError(self.error)
            return self.snapshot
        return (
            await self.call(
                "history", symbol=symbol, kind=kind, seconds=seconds, count=count
            )
        )["rows"]

    async def run(self):
        opts = self.options
        while True:
            try:
                async with httpx.AsyncClient(
                    headers={"Authorization": "Bearer " + self.token},
                    timeout=opts["timeout_seconds"],
                    trust_env=False,
                ) as http:
                    async with streamable_http_client(
                        opts["url"], http_client=http
                    ) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            async with asyncio.timeout(opts["timeout_seconds"]):
                                await session.initialize()
                            self.session = session
                            while True:
                                await self.sync()
                                await asyncio.sleep(opts["poll_seconds"])
            except Exception as exc:
                self.reset("远程行情断开，请检查网络、令牌及行情服务")
                while isinstance(exc, BaseExceptionGroup):
                    exc = exc.exceptions[0]
                if isinstance(
                    exc, httpx.HTTPStatusError
                ) and exc.response.status_code in (401, 403):
                    self.error = "行情端拒绝访问，请核对双方的令牌和地址"
                log.warning("%s (%s)", self.error, type(exc).__name__)
                if not opts["reconnect"]:
                    return
            finally:
                self.session = None
            await asyncio.sleep(opts["retry_seconds"])
