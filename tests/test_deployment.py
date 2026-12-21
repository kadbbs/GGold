"""Loopback integration with real processes, no upstream logins or live data."""

import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import yaml

from ggold.__main__ import load_config

ROOT = Path(__file__).resolve().parents[1]
# Replace only the two external dependencies, leaving HTTP/MCP, scheduler and SQL intact.
FIXTURES = """
import os
from ggold.market import Market,now,stats
def serve(self):
    q=dict(symbol="SHFE.au2702",last_price=100,datetime=now().strftime("%F %T.%f"),
           main=True,product="SHFE.au",trading_time=dict(day=[],night=[]))
    self.days={now().date():True}
    self.snapshot=({q["symbol"]:q},stats({q["symbol"]:q},now(),self.days))
    self.error=None
    while not self.stopped.wait(.15):
        q=dict(q,last_price=q['last_price']+1,datetime=now().strftime("%F %T.%f"))
        self.snapshot=({q['symbol']:q},self.snapshot[1])
async def request(self,kind,symbol="",seconds=300,count=100):
    if kind=='refresh':return self.snapshot
    return [dict(datetime=1234567890123456789,close=42)]
Market.worker=serve
Market.request=request
if os.getenv('STUB_AGENT'):
    from ggold.agent import Engine,Advice
    from ggold.state import Watch
    async def codex(self,prompt,day):
        assert 'GGOLD_MARKET_TOKEN' not in os.environ
        symbol='SHFE.au2702'
        assert (self.state.work/'market.csv').exists()
        assert (await self.market.request('klines',symbol))[0]['datetime']==1234567890123456789
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        import httpx
        async with httpx.AsyncClient(headers={"Authorization":"Bearer "+self.token}) as http:
            async with streamable_http_client(self.cfg['tq_mcp']['url'],http_client=http) as (read,write,_):
                async with ClientSession(read,write) as session:
                    await session.initialize()
                    result=await session.call_tool('history',dict(symbol=symbol,kind='ticks',save_file=True))
                    assert not result.isError
                    assert (self.state.work/f"{symbol}-ticks-300-100.csv").is_file()
        if not self.state.watches:
            self.state.upsert(Watch(id='auto',kind='market_update',symbol=symbol,reason='test',
                threshold=self.market.snapshot[0][symbol]['last_price']+1))
        return Advice(should_notify=False,summary='smoke',ideas=[])
    Engine.codex=codex
"""


def ports():
    sockets = [socket.socket() for _ in range(3)]
    try:
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


@pytest.mark.parametrize("split", [False, True])
def test_processes(tmp_path, split):
    port, web, local = ports()
    url = f"http://127.0.0.1:{port}/mcp"
    token = secrets.token_urlsafe(32)
    cfg = load_config()
    cfg["market_server"].update(port=port)
    cfg["market_client"].update(
        url=url, poll_seconds=0.15, retry_seconds=0.3, timeout_seconds=4
    )
    cfg["output"]["web"]["port"] = web
    cfg["output"]["feishu"]["enabled"] = False  # Never use local notification settings in subprocess tests.
    cfg["tq_mcp"]["url"] = f"http://127.0.0.1:{local}/mcp"
    cfg["schedule"]["trading_sessions_only"] = False
    procs = []
    for mode in ("agent", "market") if split else ("standalone",):
        d = tmp_path / mode
        (d / "config").mkdir(parents=True)
        (d / "config/settings.yaml").write_text(yaml.safe_dump(cfg))
        (d / "ggold").symlink_to(ROOT / "ggold")
        (d / ".venv").symlink_to(sys.prefix)
        (d / "sitecustomize.py").write_text(FIXTURES)
        shutil.copy(ROOT / "run.sh", d)

    def start(mode):
        d = tmp_path / mode
        env = dict(
            PATH=os.environ["PATH"],
            HOME=str(d),
            PYTHONPATH=str(d),
        )
        if split:
            env["GGOLD_MARKET_TOKEN"] = token
        if mode != "agent":
            env.update(TQ_USERNAME="stub", TQ_PASSWORD="stub")
        if mode != "market":
            env["STUB_AGENT"] = "1"
        p = subprocess.Popen(
            ["./run.sh", mode] if split else ["./run.sh"], cwd=d, env=env
        )
        procs.append(p)
        return p

    def stop(p):
        p.terminate()
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            pytest.fail("shutdown timeout")

    with httpx.Client(trust_env=False, timeout=2) as client:

        def wait(predicate, timeout=18):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    data = (
                        client.get(f"http://127.0.0.1:{web}/api/status")
                        .raise_for_status()
                        .json()
                    )
                    if predicate(data):
                        return data
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            pytest.fail("status timeout")

        try:
            if not split:
                start("standalone")
                wait(lambda d: d["market"].get("total") == 1, timeout=45)
                wait(lambda d: len(d["reports"]) > 0)
                assert (tmp_path / "standalone/var/research/market.csv").exists()
                return
            server = start("market")
            start("agent")
            # Cold-start imports in two separate interpreters can outlast the watch check.
            wait(lambda d: d["market"].get("total") == 1, timeout=45)
            wait(lambda d: any("watch" in r["triggers"] for r in d["reports"]))
            assert (
                client.get(url, headers={"Authorization": "Bearer wrong"}).status_code
                == 401
            )
            assert not (tmp_path / "market/var/research").exists()
            assert not (tmp_path / "market/var/watches.sqlite3").exists()
            stop(server)
            wait(lambda d: d["market_error"] and not d["market"])
            start("market")
            wait(lambda d: d["market"].get("total") == 1 and not d["market_error"], timeout=45)
        finally:
            for proc in reversed(procs):
                if proc.poll() is None:
                    stop(proc)


def test_modes(tmp_path, monkeypatch):
    cfg = load_config()
    assert cfg["deployment"]["mode"] == "standalone"
    cfg["deployment"]["mode"] = "market"
    (tmp_path / "config").mkdir()
    file = tmp_path / "config/settings.yaml"
    file.write_text(yaml.safe_dump(cfg))
    monkeypatch.chdir(tmp_path)
    assert load_config()["deployment"]["mode"] == "market"
    assert load_config("agent")["deployment"]["mode"] == "agent"
    with pytest.raises(ValueError):
        load_config("invalid")
    for url in ["http://untrusted.invalid/mcp", "http://127.0.0.1:8001/mcp"]:
        cfg["market_client"]["url"] = url
        file.write_text(yaml.safe_dump(cfg))
        with pytest.raises(ValueError):
            load_config("agent")
