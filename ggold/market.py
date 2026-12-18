"""One owner thread for TqApi. Only plain Python copies cross the thread boundary."""

import asyncio
import json
import logging
import math
import queue
import re
import threading
import time
import traceback
from concurrent.futures import Future
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
log = logging.getLogger("ggold")
FIELDS = (
    "last_price",
    "open",
    "highest",
    "lowest",
    "pre_settlement",
    "pre_close",
    "volume",
    "amount",
    "open_interest",
    "pre_open_interest",
    "bid_price1",
    "ask_price1",
    "bid_volume1",
    "ask_volume1",
    "upper_limit",
    "lower_limit",
    "volume_multiple",
    "price_tick",
    "expire_datetime",
)


def now():
    return datetime.now(TZ)


def product(symbol):
    return re.sub(r"\d+$", "", symbol)


def select(symbols, cfg, mains):
    allow, deny = cfg["include_products"], cfg["exclude_products"]
    return sorted(
        s
        for s in symbols
        if (not allow or product(s) in allow)
        and product(s) not in deny
        and (not cfg["main_only"] or s in mains)
    )


def session(dt, periods, calendar):
    """Return trading date for an active session, including Friday nights."""
    today = dt.date()
    hour = dt.hour
    if 3 <= hour < 18:
        if calendar.get(today) and any(
            a <= dt.strftime("%H:%M:%S") < b for a, b in periods["day"]
        ):
            return today
        return None
    evening = today - timedelta(days=int(hour < 3))
    clock = f"{hour + 24 * (hour < 3):02d}:{dt:%M:%S}"
    if not calendar.get(evening) or not any(
        a <= clock < b for a, b in periods["night"]
    ):
        return None
    target = evening + timedelta(days=3 if evening.weekday() == 4 else 1)
    return target if calendar.get(target) else None


def stats(rows, dt, days):
    open_day = None
    latest, active_latest = "", ""
    priced = 0
    for q in rows.values():
        day = session(dt, q["trading_time"], days)
        if day:
            open_day = day
        if q["last_price"] is not None:
            priced += 1
            latest = max(latest, q["datetime"])
            if day:
                active_latest = max(active_latest, q["datetime"])
    stamp = active_latest if open_day else latest
    age = (
        (dt - datetime.fromisoformat(stamp).replace(tzinfo=TZ)).total_seconds()
        if stamp
        else None
    )
    return dict(
        total=len(rows),
        priced=priced,
        latest=stamp,
        trading_day=str(open_day or dt.date()),
        active=bool(open_day),
        valid=bool(stamp and (not open_day or -10 <= age <= 90)),
    )


def connection_error(exc):
    # SDK exceptions can include credentials, URLs or entire response bodies.
    message = str(exc)
    auth = re.match(r"用户权限认证失败 [(]([0-9]{3}),", message)
    if auth:
        return f"用户权限认证失败 HTTP {auth[1]}"
    for prefix in ("调用名称服务失败", "您的账户不支持查看", "交易日历可以处理的范围为",
                   "合约范围为空", "快期账户不能为空", "快期账户密码不能为空"):
        if message.startswith(prefix):
            return {"您的账户不支持查看": "行情权限不足",
                    "交易日历可以处理的范围为": "交易日历超出支持范围"}.get(prefix, prefix)
    if "Failed to resolve" in message or "Name or service not known" in message:
        return "域名解析失败"
    return type(exc).__name__


class Market:
    def __init__(self, cfg, credentials):
        self.cfg = cfg
        self.credentials = credentials
        self.snapshot = ({}, {})
        self.error = "等待天勤连接"
        self.tasks = queue.Queue()
        self.stopped = threading.Event()
        self.days = {}

    def start(self):
        self.thread = threading.Thread(target=self.worker, daemon=True)
        self.thread.start()

    def close(self):
        self.stopped.set()
        if hasattr(self, "thread"):
            self.thread.join(3)

    def worker(self):
        from tqsdk import TqApi, TqAuth, TqSim

        while not self.stopped.is_set():
            try:
                auth = TqAuth(*self.credentials)
                with TqApi(
                    account=TqSim(), auth=auth, debug=False, disable_print=True
                ) as api:
                    self.serve(api)
            except Exception as exc:
                self.error = "天勤连接异常，重试中 " + connection_error(exc)
                frame = traceback.extract_tb(exc.__traceback__)[-1]
                log.warning("%s (%s:%d %s)", self.error, frame.filename.rsplit("/", 1)[-1],
                            frame.lineno, frame.name)
                self.snapshot = ({}, {})
                self.stopped.wait(20)

    def serve(self, api):
        cfg = self.cfg["market"]

        def discover():
            all_symbols = api.query_quotes(
                ins_class="FUTURE", exchange_id=cfg["exchange_id"], expired=False
            )
            mains = set(api.query_cont_quotes())
            symbols = select(all_symbols, cfg, mains)
            if not symbols:
                raise ValueError("合约范围为空")
            quotes = dict(zip(symbols, api.get_quote_list(symbols), strict=True))
            d = now().date()
            cal = api.get_trading_calendar(
                d - timedelta(days=7), d + timedelta(days=14)
            )
            self.days = {
                item.date.date(): bool(item.trading) for item in cal.itertuples()
            }
            return quotes, mains

        def publish():
            rows = {}
            for s, q in quotes.items():
                data = {
                    k: v if math.isfinite(v) else None
                    for k in FIELDS
                    if (v := getattr(q, k, None)) is not None
                }
                rows[s] = dict(
                    data,
                    symbol=s,
                    datetime=q.datetime,
                    name=q.instrument_name,
                    main=s in mains,
                    product=product(s),
                    trading_time={p: list(q.trading_time[p]) for p in ("day", "night")},
                )
            self.snapshot = (rows, stats(rows, now(), self.days))
            self.error = None

        quotes, mains = discover()
        last = 0
        while not self.stopped.is_set():
            if time.monotonic() - last >= 1:
                publish()
                last = time.monotonic()
            try:
                fut, kind, symbol, seconds, count = self.tasks.get_nowait()
            except queue.Empty:
                api.wait_update(deadline=time.time() + 0.2)
                continue
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                if kind == "refresh":
                    quotes, mains = discover()
                    publish()
                    result = self.snapshot
                else:
                    if symbol not in quotes or not 1 <= count <= 10000:
                        raise ValueError("合约超出范围或条数无效")
                    frame = (
                        api.get_tick_serial(symbol, count)
                        if kind == "ticks"
                        else api.get_kline_serial(symbol, seconds, count)
                    )
                    frame = frame[frame.datetime > 0].tail(count)
                    result = json.loads(
                        frame.to_json(orient="records", double_precision=12)
                    )
                fut.set_result(result)
            except Exception as exc:
                log.warning("天勤请求 %s %s seconds=%s count=%s error=%s",
                            kind, symbol, seconds, count, type(exc).__name__)
                fut.set_exception(ValueError(f"行情请求失败 {type(exc).__name__}"))

    async def request(self, kind, symbol="", seconds=300, count=100):
        if self.error:
            raise RuntimeError(self.error)
        fut = Future()
        self.tasks.put((fut, kind, symbol, seconds, count))
        return await asyncio.wait_for(asyncio.wrap_future(fut), 38)
