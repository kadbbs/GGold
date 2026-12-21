import asyncio
import json
import operator
import os
import signal
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .ledger import record
from .market import TZ, now

OPS = {"gt": operator.gt, "lt": operator.lt, "ge": operator.ge, "le": operator.le}


class Watch(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(pattern=r"^[\w.-]{1,80}$")
    reason: str = Field(min_length=1, max_length=500)
    kind: Literal["bar_close", "market_update", "at_time", "script"]
    symbol: str | None = None
    field: Literal[
        "last_price", "volume", "open_interest", "bid_price1", "ask_price1"
    ] = "last_price"
    op: Literal["gt", "lt", "ge", "le"] = "ge"
    threshold: float | None = None
    at: datetime | None = None
    script: str | None = None
    seconds: int = Field(default=60, gt=0)
    interval_seconds: int | None = Field(default=None, ge=1)
    cooldown_seconds: int | None = Field(default=None, ge=0)
    expires: datetime | None = None
    enabled: bool = True

    @model_validator(mode="after")
    def check(self):
        if self.kind in ("market_update", "bar_close") and (not self.symbol or self.threshold is None):
            raise ValueError("行情条件需要 symbol 和 threshold")
        if self.kind == "at_time" and not self.at:
            raise ValueError("定时条件需要 at")
        if self.kind == "script" and not self.script:
            raise ValueError("脚本条件需要 script")
        for dt in (self.at, self.expires):
            if dt and dt.tzinfo is None:
                raise ValueError("日期时间必须包含时区，如 +08:00")
        return self


class State:
    def __init__(self, cfg):
        self.cfg = cfg
        self.work = Path(cfg["runtime"]["work_dir"]).resolve()
        self.work.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.python = Path(cfg["runtime"]["python_env"]).absolute() / "bin/python"
        file = Path(cfg["watches"]["store"])
        file.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(file, isolation_level=None)
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS reports(id INTEGER PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS watches(id TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS trades(plan TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        self.watches = {
            k: json.loads(v) for k, v in self.db.execute("SELECT id,body FROM watches")
        }
        self.jobs = {}
        self.checking = set()

    def history(self, limit=30, before=None):
        data = self.db.execute(
            "SELECT id,body FROM reports WHERE id < ? ORDER BY id DESC LIMIT ?",
            (before or 2**62, min(200, max(1, limit))),
        )
        return [dict(json.loads(body), id=i) for i, body in data]

    def plans(self, include_closed=False):
        rows = self.db.execute("""
            SELECT idea FROM (
              SELECT item.value AS idea, row_number() OVER (
                PARTITION BY json_extract(item.value, '$.plan_id') ORDER BY reports.id DESC
              ) AS rank FROM reports, json_each(reports.body, '$.ideas') item
              WHERE json_extract(item.value, '$.plan_id') IS NOT NULL
            ) WHERE rank=1
        """)
        active = {"等待", "已触发", "模拟入场"}
        return [i for (body,) in rows if (i := json.loads(body))["status"] in active or include_closed]

    def save(self, report, rows=None):
        with self.db:
            self.db.execute("BEGIN")
            if rows is not None:
                for idea in report["ideas"]:
                    record(self.db, report, idea, rows)
            return self.db.execute(
                "INSERT INTO reports(body) VALUES (?)",
                (json.dumps(report, ensure_ascii=False),),
            ).lastrowid

    def get(self, key):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    def persist(self, w):
        self.db.execute(
            "INSERT OR REPLACE INTO watches VALUES (?,?)", (w["id"], json.dumps(w))
        )
        self.watches[w["id"]] = w

    def script(self, path):
        p = (self.work / path).resolve()
        if not p.is_relative_to(self.work) or not p.is_file() or p.suffix != ".py":
            raise ValueError("仅执行研究目录下已有的 .py 文件")
        return p

    def upsert(self, watch):
        opts = self.cfg["watches"]
        if watch.kind not in opts["triggers"]:
            raise ValueError("未启用该类型")
        if watch.kind == "script":
            self.script(watch.script)
        w = watch.model_dump(mode="json")
        if watch.kind != "bar_close":
            w.pop("seconds")
        old = self.watches.get(watch.id)
        if old and all(old.get(k) == v for k, v in w.items()):
            return old
        w.update(high=False, last_fire=0, next_check=0, error=None)
        self.persist(w)
        return w

    def control(self, key, op):
        w = self.watches[key].copy()
        if op == "delete":
            self.db.execute("DELETE FROM watches WHERE id=?", (key,))
            del self.watches[key]
        else:
            w["enabled"] = op == "resume"
            self.persist(w)

    async def execute(self, script, logfile=None):
        proc = await asyncio.create_subprocess_exec(
            str(self.python),
            str(self.script(script)),
            cwd=self.work,
            stdout=logfile or asyncio.subprocess.PIPE,
            stderr=logfile or asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            if logfile:
                return await proc.wait()
            async with asyncio.timeout(30):
                line = await proc.stdout.readline()
                if await proc.wait():
                    raise RuntimeError("脚本返回非零")
                result = json.loads(line)
                if type(result.get("match")) is not bool:
                    raise ValueError("脚本应输出布尔 match")
                return result["match"], str(result.get("evidence", ""))[:500]
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()

    def background(self, script):
        self.script(script)
        name = f"job-{time.time_ns()}.log"

        async def run():
            with (self.work / name).open("w") as stream:
                try:
                    code = await self.execute(script, stream)
                    print(f"exit={code}", file=stream)
                except Exception as exc:
                    print(type(exc).__name__, file=stream)

        task = asyncio.create_task(run())
        self.jobs[name] = task
        task.add_done_callback(lambda _: self.jobs.pop(name, None))
        return name

    def update(self, w, match, evidence, trigger):
        if self.watches.get(w["id"]) is not w:
            return
        previous = w["high"]
        changed = previous != match or bool(w["error"])
        w.update(high=match, error=None)
        cooldown = w["cooldown_seconds"]
        if cooldown is None:
            cooldown = self.cfg["watches"]["cooldown_seconds"]
        stamp = time.time()
        if match and not previous and stamp - w["last_fire"] >= cooldown:
            w["last_fire"] = stamp
            if w["kind"] == "at_time":
                w["enabled"] = False
            trigger(
                dict(
                    source="watch",
                    id=w["id"],
                    reason=w["reason"],
                    evidence=evidence,
                    time=now().isoformat(timespec="seconds"),
                )
            )
        if changed:
            self.persist(w)

    async def check_script(self, w, trigger):
        try:
            match, info = await self.execute(w["script"])
            self.update(w, match, info, trigger)
        except Exception as exc:
            if self.watches.get(w["id"]) is w:
                w["error"] = type(exc).__name__
                self.persist(w)
        finally:
            self.checking.discard(w["id"])

    async def check_bar(self, w, trigger, market):
        try:
            seconds = w["seconds"]
            bars = await market.request("klines", w["symbol"], seconds, 3)
            # A newer bar confirms the preceding bar has closed.
            if len(bars) < 2:
                raise ValueError("缺少已收盘K线")
            bar, current = bars[-2:]
            stamp = current["datetime"]
            if not 0 <= time.time() - stamp / 1e9 < seconds:
                return
            if bar["datetime"] >= stamp or bar.get("close") is None:
                raise ValueError("无有效收盘价")
            if w.get("last_bar") == stamp:
                return
            if w["expires"] and datetime.fromisoformat(w["expires"]) <= now():
                return
            w["last_bar"] = stamp
            value = bar["close"]
            self.update(w, OPS[w["op"]](value, w["threshold"]),
                        f"{w['symbol']} {seconds}s start_ns={bar['datetime']} close={value}", trigger)
        except Exception as exc:
            if self.watches.get(w["id"]) is w:
                w["error"] = type(exc).__name__
                self.persist(w)
        finally:
            self.checking.discard(w["id"])

    def tick(self, rows, stats, trigger, market=None):
        opts = self.cfg["watches"]
        if not opts["enabled"] or not (
            stats.get("active") or opts["active_outside_sessions"]
        ):
            return
        for w in list(self.watches.values()):
            if not w["enabled"] or w["kind"] not in opts["triggers"]:
                continue
            if w["expires"] and datetime.fromisoformat(w["expires"]) <= now():
                self.control(w["id"], "pause")
                continue
            if w["kind"] == "market_update":
                q = rows.get(w["symbol"])
                if not q or not q["datetime"] or q.get(w["field"]) is None:
                    continue
                age = (
                    now() - datetime.fromisoformat(q["datetime"]).replace(tzinfo=TZ)
                ).total_seconds()
                if not -10 <= age <= 90:
                    continue
                value = q[w["field"]]
                self.update(
                    w,
                    OPS[w["op"]](value, w["threshold"]),
                    f"{w['symbol']} {w['field']}={value} @ {q['datetime']}",
                    trigger,
                )
            elif w["kind"] == "at_time":
                self.update(
                    w, now() >= datetime.fromisoformat(w["at"]), w["at"], trigger
                )
            elif w["id"] not in self.checking and time.time() >= w["next_check"]:
                if w["kind"] == "bar_close":
                    if not market or not stats.get("active") or not stats.get("valid"):
                        continue
                    delay = w["interval_seconds"] or min(5, w["seconds"])
                    check = self.check_bar(w, trigger, market)
                else:
                    delay = w["interval_seconds"] or opts["script_interval_seconds"]
                    check = self.check_script(w, trigger)
                w["next_check"] = time.time() + delay
                self.checking.add(w["id"])
                task = asyncio.create_task(check)
                name = "watch:" + w["id"]
                self.jobs[name] = task
                task.add_done_callback(lambda _, k=name: self.jobs.pop(k, None))
