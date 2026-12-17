import asyncio
import io
import os
import sys
import tarfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ggold.__main__ import load_config
from ggold.deploy import package
from ggold.tunnel import check_target, supervise, tunnel_command


def test_tunnel_options(monkeypatch):
    monkeypatch.setenv("GGOLD_SSH_TARGET", "alice@market")
    cfg = load_config("agent")
    cfg["market_server"]["port"] = 9800
    args = tunnel_command(cfg)
    assert args[-1] == "alice@market"
    assert "127.0.0.1:8011:127.0.0.1:9800" in args
    assert "StrictHostKeyChecking=yes" in args
    assert "ExitOnForwardFailure=yes" in args
    for target in ["-oProxyCommand=foo", "user@x;exit", "x\ny"]:
        with pytest.raises(ValueError):
            check_target(target)
    cfg["market_client"]["url"] = "https://example.org/mcp"
    with pytest.raises(ValueError):
        tunnel_command(cfg)


def test_market_package():
    with tarfile.open(fileobj=io.BytesIO(package("a" * 64))) as tar:
        assert tar.getmember("var/market.env").mode == 0o600
        assert {k for k in tar.getnames() if k.startswith("var/")} == {"var/market.env"}
        assert not {".env", "ggold/agent.py", "ggold/deploy.py"}.intersection(
            tar.getnames()
        )


def test_no_fallback_to_occupied_port():
    market = SimpleNamespace(
        options={"reconnect": False}, run=AsyncMock(), reset=Mock()
    )
    asyncio.run(supervise(market, [sys.executable, "-c", "raise SystemExit(1)"]))
    market.run.assert_not_called()
    assert market.tunnel_status == "disconnected"


def test_reconnect_and_stop(tmp_path):
    async def run():
        reached = asyncio.Event()

        async def listen():
            reached.set()
            await asyncio.Event().wait()

        market = SimpleNamespace(
            options={"reconnect": True, "retry_seconds": 0.02}, run=listen, reset=Mock()
        )
        pid = tmp_path / "pid"
        script = """import os,time,sys
from pathlib import Path
pid=Path(sys.argv[1])
first=not pid.exists()
pid.write_text(str(os.getpid()))
if first:sys.exit(1)
print("GGOLD_READY",flush=True)
time.sleep(20)
"""
        task = asyncio.create_task(
            supervise(market, [sys.executable, "-c", script, str(pid)])
        )
        try:
            await asyncio.wait_for(reached.wait(), 5)
            assert market.tunnel_status == "connected"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid.read_text()), 0)

    asyncio.run(run())
