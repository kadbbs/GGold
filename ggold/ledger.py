"""Simulation accounting. Prices include execution slippage, fees are separate."""
import json
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .market import TZ

CLOSED = {"止盈", "止损", "已退出"}


class Exit(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    time: str
    price: float
    reference: float | None
    fees: float | None
    best_close: float | None
    worst_close: float | None
    after_report: float | None


class Execution(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    symbol: str
    side: Literal["多", "空"]
    lots: int
    time: str
    price: float
    stop: float
    reference: float | None
    thesis: str
    evidence: str
    exit: Exit | None


def local(value):
    dt = datetime.fromisoformat(value)
    return dt.astimezone(TZ) if dt.tzinfo else dt.replace(tzinfo=TZ)


def calculate(fill, multiplier, published, reported):
    direction = 1 if fill.side == "多" else -1
    unit = multiplier * fill.lots
    risk = (fill.price - fill.stop) * direction
    entered = local(fill.time)
    if (min(multiplier, fill.lots, risk, fill.price) <= 0 or entered > local(published)
            or not fill.thesis.strip() or not fill.evidence.strip()):
        raise ValueError("入场时间、数量、风险或依据无效")
    row = dict(symbol=fill.symbol, side=fill.side, lots=fill.lots,
               entry=entered.isoformat(), price=fill.price, stop=fill.stop,
               multiplier=multiplier, risk=round(risk * unit, 6),
               thesis=fill.thesis, evidence=fill.evidence, published=published,
               lag_seconds=(local(published) - entered).total_seconds(),
               reference=fill.reference, exit=None)
    out = fill.exit
    if out is None:
        return row
    if (not entered <= local(out.time) <= local(reported) or out.price <= 0
            or out.fees is not None and out.fees < 0):
        raise ValueError("退出时间、价格或费用无效")
    def change(price, scale):
        return None if price is None else round(direction * (price - fill.price) * scale, 6)

    best, worst = change(out.best_close, 1 / risk), change(out.worst_close, 1 / risk)
    result = change(out.price, 1 / risk)
    if best is not None and best < result or worst is not None and worst > result:
        raise ValueError("最佳或最差平仓报价与退出价矛盾")
    gross = change(out.price, unit)
    slippage = None
    if fill.reference is not None and out.reference is not None:
        slippage = round(((fill.price - fill.reference) + (out.reference - out.price))
                         * direction * unit, 6)
    row.update(exit=local(out.time).isoformat(), exit_price=out.price,
               exit_reference=out.reference, fees=out.fees, slippage=slippage,
               best_r=best, worst_r=worst, after_report=out.after_report,
               delay_cost=change(out.after_report, unit), gross=gross, gross_r=result,
               net=None if out.fees is None else round(gross - out.fees, 6))
    return row


def record(db, report, idea, rows):
    plan = idea["plan_id"]
    found = db.execute("SELECT body FROM trades WHERE plan=?", (plan,)).fetchone()
    old = json.loads(found[0]) if found else None
    status = idea["status"]
    if status not in CLOSED | {"模拟入场"}:
        if idea.get("execution") or old and status != "复盘":
            raise ValueError("成交与计划状态冲突，请检查计划编号")
        return
    fill = Execution.model_validate(idea["execution"])
    if (fill.symbol not in idea["symbols"] or (fill.exit is not None) != (status in CLOSED)
            or old and old["exit"]):
        raise ValueError("模拟成交的合约、状态或编号不一致")
    created = report["created"]
    published = old["published"] if old else created
    row = calculate(fill, rows[fill.symbol]["volume_multiple"], published, created)
    if old:
        for key in ("symbol", "side", "lots", "entry", "price", "stop", "multiplier", "reference"):
            if row[key] != old[key]:
                raise ValueError("不允许改写已记录的模拟入场")
        row.update(thesis=old["thesis"], evidence=old["evidence"])
    row.update(plan_id=plan, status=status, trading_day=report["coverage"]["trading_day"],
               entry_note=old["entry_note"] if old else idea["advice"],
               exit_note=idea["advice"] if fill.exit else None, updated=created)
    if fill.exit:
        row["exit_evidence"] = fill.evidence
    db.execute("INSERT OR REPLACE INTO trades VALUES (?,?)",
               (plan, json.dumps(row, ensure_ascii=False)))


def trades(db):
    data = [json.loads(body) for body, in db.execute("SELECT body FROM trades")]
    return sorted(data, key=lambda r: local(r["exit"] or r["entry"]))


def totals(rows):
    closed = [r for r in rows if r["exit"]]
    return dict(closed=len(closed), wins=sum(r["gross"] > 0 for r in closed),
                losses=sum(r["gross"] < 0 for r in closed),
                gross=round(sum(r["gross"] for r in closed), 6),
                gross_r=round(sum(r["gross_r"] for r in closed), 4),
                net=round(sum(r["net"] for r in closed), 6)
                if closed and all(r["net"] is not None for r in closed) else None)


def audit_ticks(work, row):
    """Verify a single-lot simulation only when the local tick sequence is complete."""
    import csv
    import math
    from decimal import Decimal

    if not row["exit"] or row["lots"] != 1:
        return {}
    start, end = (round(local(row[k]).timestamp() * 1000) for k in ("entry", "exit"))
    published = round(local(row["published"]).timestamp() * 1000)
    ticks = {}
    for path in work.glob(row["symbol"] + "-ticks-*.csv"):
        with path.open() as f:
            for tick in csv.DictReader(f):
                stamp = round(Decimal(tick["datetime"]) / 1000000)
                if start <= stamp <= end:
                    ticks[stamp, int(float(tick["id"]))] = tick
    keys = sorted(ticks)
    if not keys or keys[0][0] != start or keys[-1][0] != end:
        return {}
    if any(b[1] != a[1] + 1 for a, b in zip(keys, keys[1:])):
        return {}
    d = 1 if row["side"] == "多" else -1
    entry, close = ("ask", "bid") if d == 1 else ("bid", "ask")

    def quote(key, side):
        tick = ticks[key]
        value = float(tick[side + "_price1"] or 0)
        if value > 0 and math.isfinite(value) and float(tick[side + "_volume1"] or 0) >= 1:
            return value

    if quote(keys[0], entry) != row["price"] or quote(keys[-1], close) != row["exit_price"]:
        return {"tick_check": "端点报价不一致或缺少挂量"}
    prices = [p for k in keys if (p := quote(k, close)) is not None]
    moves = [d * (price - row["price"]) * row["multiplier"] / row["risk"] for price in prices]
    result = dict(tick_check="逐笔报价核对一致", best_r=round(max(moves), 6),
                  worst_r=round(min(moves), 6))
    later = next((k for k in keys if k[0] >= published), None)
    if later and (price := quote(later, entry)) is not None:
        result.update(after_report=price, delay_cost=round(
            d * (price - row["price"]) * row["multiplier"], 6))
    return result
