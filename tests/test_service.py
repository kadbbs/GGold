import asyncio
import sys
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from ggold.__main__ import load_config, website
from ggold.agent import Advice, AnalysisError, Engine, Idea
from ggold.market import now, select, session, stats
from ggold.state import State, Watch
from ggold.tools import build_mcp


@pytest.fixture
def engine(tmp_path):
    cfg = load_config()
    cfg["runtime"].update(work_dir=str(tmp_path), python_env=sys.prefix)
    cfg["watches"]["store"] = str(tmp_path / "db")
    state = State(cfg)
    q = dict(
        symbol="SHFE.au2702",
        last_price=100,
        datetime=now().strftime("%F %T.%f"),
        main=True,
        product="SHFE.au",
        trading_time=dict(day=[], night=[]),
    )
    rows = {q["symbol"]: q}
    snap = (rows, stats(rows, now(), {}))
    market = SimpleNamespace(
        snapshot=snap, request=AsyncMock(return_value=snap), error=None, days={}
    )
    yield Engine(state, market)
    state.db.close()


def test_selection():
    cfg = load_config()["market"]
    symbols = ["CZCE.SR609", "SHFE.au2702", "SHFE.au2704"]
    assert select(symbols, cfg, set()) == symbols
    cfg.update(include_products=["SHFE.au"], main_only=True)
    assert select(symbols, cfg, {symbols[1]}) == symbols[1:2]
    cfg["exclude_products"] = ["SHFE.au"]
    assert not select(symbols, cfg, {symbols[1]})


def test_night_and_break():
    periods = {"day": [["09:00:00", "10:15:00"]], "night": [["21:00:00", "26:30:00"]]}
    fri, mon = date(2026, 12, 18), date(2026, 12, 21)
    cal = {fri: True, mon: True}

    def active(value):
        return session(datetime.fromisoformat(value), periods, cal)

    assert active("2026-12-18 10:14") == fri
    assert not active("2026-12-18 10:15")
    assert active("2026-12-18 23:12") == active("2026-12-19 01:15") == mon
    assert not active("2026-12-19 02:30")
    cal[mon] = False
    assert not active("2026-12-18 21:00")


def test_watches(engine):
    state = engine.state
    rows, coverage = engine.market.snapshot
    row = next(iter(rows.values()))
    watch = Watch(
        id="level",
        reason="测试",
        kind="market_update",
        symbol=row["symbol"],
        threshold=100,
        cooldown_seconds=0,
    )
    state.upsert(watch)
    state.tick(rows, coverage, engine.request)
    assert engine.signal.is_set() and len(engine.pending) == 1
    s2 = State(state.cfg)
    calls = []
    s2.tick(rows, coverage, calls.append)
    assert len(calls) == 0
    row["last_price"] = 80
    s2.tick(rows, coverage, calls.append)
    row["last_price"] = 120
    s2.tick(rows, coverage, calls.append)
    assert len(calls) == 1
    s2.control("level", "delete")
    s2.upsert(
        Watch(id="at", kind="at_time", reason="测试", at=now() - timedelta(seconds=30))
    )
    s2.tick(rows, coverage, calls.append)
    assert not s2.watches["at"]["enabled"] and len(calls) == 2
    s2.db.close()


def test_script(engine):
    s = engine.state
    (s.work / "test.py").write_text('print(\'{"match": true, "evidence":"ok"}\')')
    with pytest.raises(ValueError):
        s.script("../outside.py")
    s.upsert(Watch(id="run", kind="script", reason="测试", script="test.py"))

    async def run():
        s.tick(*engine.market.snapshot, engine.request)
        await asyncio.gather(*s.jobs.values())
        assert next(iter(engine.pending.values()))["evidence"] == "ok"
        name = s.background("test.py")
        await s.jobs[name]
        assert "exit=0" in (s.work / name).read_text()

    asyncio.run(run())


def test_valid_advice(engine):
    engine.codex = AsyncMock(return_value=Advice(should_notify=False, summary="观望", ideas=[]))
    report = asyncio.run(engine.analyse([{"source": "schedule"}]))
    assert (
        report["summary"] == "观望"
        and "SHFE.au2702" in (engine.state.work / "market.csv").read_text()
    )
    engine.codex.return_value.ideas = [
        Idea(execution=None, plan_id="test", revision=1, status="等待", symbols=["bad"], direction="观望", advice="等待", risk="无")
    ]
    with pytest.raises(AnalysisError):
        asyncio.run(engine.analyse([]))
    assert len(engine.state.history()) == 1
    assert len(list((engine.state.work / "snapshots").glob("*.csv"))) == 2
    engine.market.snapshot[1]["valid"] = False
    with pytest.raises(AnalysisError):
        asyncio.run(engine.analyse([]))
    assert engine.codex.await_count == 2


def test_web(engine):
    async def test():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=website(engine)),
            base_url="http://127.0.0.1",
        ) as client:
            assert (await client.get("/")).status_code == 200
            assert (await client.post("/api/analyse")).status_code == 403
            for code in [200, 409]:
                assert (
                    await client.post("/api/analyse", headers={"X-GGold": "manual"})
                ).status_code == code
            assert not (await client.get("/api/status")).json()["reports"]

    asyncio.run(test())


def test_mcp(engine):
    async def test():
        app = build_mcp(engine)
        async with app.app.router.lifespan_context(app.app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app)
            ) as client:
                url = "http://127.0.0.1:8001/mcp"
                assert (await client.get(url)).status_code == 401
                client.headers["Authorization"] = "Bearer " + engine.token
                async with streamable_http_client(url, http_client=client) as (
                    read,
                    write,
                    _,
                ):
                    async with ClientSession(read, write) as m:
                        await m.initialize()
                        tools = {t.name for t in (await m.list_tools()).tools}
                        assert {
                            "history",
                            "batch_history",
                            "list_plans",
                            "market_snapshot",
                            "set_watch",
                            "start_research",
                        } <= tools
                        result = await m.call_tool(
                            "get_quotes", {"symbols": ["SHFE.au2702"]}
                        )
                        assert (
                            not result.isError
                            and "SHFE.au2702" in result.content[0].text
                        )
                        engine.market.request.side_effect = [
                            [dict(datetime=1234567890123456789, close=42)], TimeoutError()
                        ]
                        result = await m.call_tool(
                            "batch_history", {"symbols": ["SHFE.au2702", "SHFE.ag2702"]}
                        )
                        assert not result.isError
                        assert result.structuredContent["SHFE.au2702"]["count"] == 1
                        assert result.structuredContent["SHFE.ag2702"]["error"] == "TimeoutError"
                        result = await m.call_tool(
                            "set_watch",
                            {
                                "watch": dict(
                                    id="smoke",
                                    kind="market_update",
                                    symbol="SHFE.au2702",
                                    threshold=100,
                                    reason="测试",
                                )
                            },
                        )
                        assert not result.isError and "smoke" in engine.state.watches

    asyncio.run(test())


@pytest.mark.parametrize("secret", [None, "", "test-secret"])
def test_feishu_signature_and_changed_content(engine, monkeypatch, secret):
    import base64
    import hashlib
    import hmac

    requests = []

    class Fake:
        def __init__(self, **opts):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, json):
            requests.append(json)
            return httpx.Response(
                200, json={"code": 0}, request=httpx.Request("POST", url)
            )

    monkeypatch.setattr(httpx, "AsyncClient", Fake)
    engine.notify = ("https://example.invalid/test", secret)
    engine.cfg["output"]["feishu"]["push"] = "on_change"
    report = {"summary": "测试内容", "ideas": [], "created": "12:00"}
    asyncio.run(engine.push(report))
    asyncio.run(engine.push({**report, "created": "12:05"}))
    assert len(requests) == 1
    body = requests[0]
    if not secret:
        assert set(body) == {"msg_type", "content"}
        assert report["summary"] in body["content"]["text"]
        return
    digest = hmac.new(
        (body["timestamp"] + "\ntest-secret").encode(), b"", hashlib.sha256
    ).digest()
    assert body["sign"] == base64.b64encode(digest).decode()
    assert report["summary"] in body["content"]["text"]


def test_timeout_and_merge(engine):
    async def delayed(events):
        assert {e["source"] for e in events} == {"manual", "watch"}
        assert len(events) == 2
        await asyncio.sleep(1)

    async def test():
        engine.cfg["schedule"]["timeout_seconds"] = 0.02
        engine.analyse = delayed
        engine.request({"source": "manual"})
        for _ in range(2):
            engine.request({"source": "watch", "id": "same"})
        task = asyncio.create_task(engine.run())
        await asyncio.sleep(0.1)
        assert "超时" in engine.error
        assert not engine.running and not engine.state.history()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(test())


def test_stale_data():
    dt = datetime.fromisoformat("2026-12-18T09:05:00+08:00")
    q = {
        "datetime": "2026-12-18 09:00:00.000000",
        "last_price": 100,
        "trading_time": {"day": [["09:00:00", "10:15:00"]], "night": []},
    }
    assert not stats({"q": q}, dt, {dt.date(): True})["valid"]


def test_plan_notifications(engine, monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr("ggold.agent.send_feishu", send)
    engine.notify = ("unused", "")
    idea = dict(plan_id="eg", revision=1, status="等待", symbols=["DCE.eg2702"],
                direction="偏空", advice="等收盘确认", risk="假突破")
    report = dict(should_notify=True, summary="4919", ideas=[idea], created="21:19")
    engine.state.save(report)
    assert engine.state.plans() == [idea]
    asyncio.run(engine.push(report))
    asyncio.run(engine.push({**report, "summary": "4927"}))
    assert send.await_count == 1
    idea.update(revision=2)
    asyncio.run(engine.push({**report, "should_notify": False}))
    assert send.await_count == 1
    asyncio.run(engine.push(report))
    idea.update(status="到期")
    asyncio.run(engine.push(report))
    assert send.await_count == 3
    engine.state.save(report)
    assert not engine.state.plans()
    assert engine.state.plans(True) == [idea]


def test_closed_bar(engine):
    state = engine.state
    watch = state.upsert(Watch(id="close", kind="bar_close", symbol="SHFE.au2702",
                               reason="测试", op="lt", threshold=100))
    stamp = int(now().timestamp()) * 10**9
    bars = [dict(datetime=stamp - 60 * 10**9, close=101), dict(datetime=stamp, close=98)]
    engine.market.request.return_value = bars
    events = []
    asyncio.run(state.check_bar(watch, events.append, engine.market))
    assert not events
    bars[0].update(close=99)
    bars[1].update(datetime=stamp + 1)
    asyncio.run(state.check_bar(watch, events.append, engine.market))
    assert len(events) == 1 and "close=99" in events[0]["evidence"]


def test_review_read_only(engine):
    async def test():
        app = build_mcp(engine)
        async with app.app.router.lifespan_context(app.app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                    headers={"Authorization": "Bearer " + engine.review_token}) as client:
                async with streamable_http_client(engine.cfg["tq_mcp"]["url"], http_client=client) as (read, write, _):
                    async with ClientSession(read, write) as m:
                        await m.initialize()
                        assert not (await m.call_tool("trade_ledger", {})).isError
                        result = await m.call_tool("set_watch", {"watch": dict(
                            id="blocked", kind="market_update", symbol="SHFE.au2702",
                            threshold=100, reason="测试")})
                        assert result.isError and not engine.state.watches
                        await m.call_tool("get_quotes", {"symbols": ["SHFE.au2702"]})
                        assert not engine.queried
    asyncio.run(test())


def test_accounting_and_review(engine):
    from ggold.ledger import trades, totals, local
    from ggold.review import Findings, memory

    rows = {"SHFE.au2702": {"volume_multiple": 10}}
    fill = dict(time="2026-12-18 22:00:00", side="空", symbol="SHFE.au2702",
                lots=1, price=99, stop=101, reference=100, thesis="原始依据",
                evidence="报价记录", exit=None)
    idea = dict(status="模拟入场", plan_id="one", symbols=list(rows),
                advice="模拟入场", execution=fill)
    report = dict(ideas=[idea], created="2026-12-18 22:00:10",
                  coverage={"trading_day": "2026-12-21"})
    state = engine.state
    state.save(report, rows)
    assert totals(trades(state.db))["closed"] == 0
    idea.update(status="止损", advice="退出")
    report.update(created="2026-12-18 22:10:00")
    fill.update(exit=dict(time="2026-12-18 22:09:00", price=102, reference=101,
                          best_close=98, worst_close=102, fees=4, after_report=98))
    fill.update(stop=103)
    with pytest.raises(ValueError):
        state.save(report, rows)
    assert len(state.history()) == 1
    fill.update(stop=101)
    state.save(report, rows)
    with pytest.raises(ValueError):
        state.save(report, rows)
    row, = trades(state.db)
    assert row["gross"] == -30 and row["net"] == -34 and row["slippage"] == 20
    assert row["best_r"] == 0.5 and row["worst_r"] == -1.5
    assert row["lag_seconds"] == 10 and row["delay_cost"] == 10
    for name in ["two", "three"]:
        idea.update(plan_id=name)
        state.save(report, rows)

    engine.codex = AsyncMock(side_effect=TimeoutError())
    stamp = local("2026-12-19 03:00")
    with pytest.raises(TimeoutError):
        asyncio.run(engine.reviewer.once(stamp))
    assert not state.get("review_done")
    engine.codex = AsyncMock(return_value=Findings(summary="样本有限", facts=["3笔"],
        mistakes=[], validated=[], rejected=[], hypotheses=["检验延迟"], experiments=[]))
    asyncio.run(engine.reviewer.once(stamp))
    review = engine.reviewer.dashboard()["reports"][0]
    assert set(review["groups"]) == {"trade", "loss/three", "session/2026-12-19-夜盘"}
    assert "检验延迟" in memory(state.db)
    assert engine.codex.call_args.kwargs["review"]
    engine = Engine(State(state.cfg), engine.market)
    engine.codex = AsyncMock(return_value=Findings.model_validate(
        {k: review[k] for k in Findings.model_fields}))
    asyncio.run(engine.reviewer.once(stamp))
    assert not engine.codex.called
    asyncio.run(engine.reviewer.once(local("2026-12-25 15:01")))
    assert set(engine.reviewer.dashboard()["reports"][0]["groups"]) == {
        "daily/2026-12-21", "weekly/2026-12-25"}
    engine.state.db.close()


def test_local_tick_audit(tmp_path):
    from ggold.ledger import audit_ticks, local
    entry = "2026-12-18 21:00:00"
    row = dict(entry=entry, exit="2026-12-18 21:00:02", published="2026-12-18 21:00:01",
               price=101, exit_price=104, lots=1, symbol="SHFE.au2702",
               multiplier=10, risk=20, side="多")
    stamp = int(local(entry).timestamp())
    path = tmp_path / "SHFE.au2702-ticks-300-3.csv"
    ticks = ["datetime,id,bid_price1,bid_volume1,ask_price1,ask_volume1\n"] + [
        f"{(stamp+i)*10**9},{i},{price},2,{price+1},1\n"
        for i, price in enumerate([100, 98, 104])]
    path.write_text("".join(ticks))
    audit = audit_ticks(tmp_path, row)
    assert (audit["best_r"], audit["worst_r"], audit["delay_cost"]) == (1.5, -1.5, -20)
    path.write_text("".join(ticks[:2]+ticks[3:]))
    assert not audit_ticks(tmp_path, row)
