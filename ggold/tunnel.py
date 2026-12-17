"""Own a foreground OpenSSH process for exactly one market connection."""

import asyncio
import logging
import os
import re
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger("ggold")


def check_target(target):
    # Ports, identities, proxy jumps and host-key aliases belong in ~/.ssh/config.
    if not re.fullmatch(
        r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*(?:@[a-zA-Z0-9_][a-zA-Z0-9_.-]*)?", target
    ):
        raise ValueError("请使用 SSH 别名或 user@host")
    return target


def ssh_args():
    key = Path("var/market_key").resolve()
    identity = ["-i", str(key), "-o", "IdentitiesOnly=yes"] if key.is_file() else []
    return [
        "ssh",
        *identity,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=12",
        "-o",
        "ServerAliveInterval=20",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ForkAfterAuthentication=no",
        "-S",
        "none",
        "-T",
    ]


def tunnel_command(cfg):
    local = urlparse(cfg["market_client"]["url"])
    remote = cfg["market_server"]["port"]
    if (
        local.scheme != "http"
        or local.hostname != "127.0.0.1"
        or not local.port
        or local.path != "/mcp"
    ):
        raise ValueError("SSH 模式的 market_client.url 应为 http://127.0.0.1:端口/mcp")
    if not 1 <= remote <= 65535:
        raise ValueError("行情机端口无效")
    mapping = f"127.0.0.1:{local.port}:127.0.0.1:{remote}"
    return [
        *ssh_args(),
        "-N",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "PermitLocalCommand=yes",
        "-o",
        "LocalCommand=echo GGOLD_READY",
        "-L",
        mapping,
        check_target(cfg["market_client"]["ssh_target"]),
    ]


async def stop_process(proc):
    if proc.returncode is not None:
        return
    try:
        proc.terminate()
        await asyncio.wait_for(proc.wait(), 5)
    except TimeoutError:
        proc.kill()
        await proc.wait()
    except ProcessLookupError:
        await proc.wait()


async def supervise(market, command):
    """Do not send a bearer token before our own SSH forward is listening."""
    while True:
        market.tunnel_status = "connecting"
        market.reset("正在建立 SSH 隧道")
        proc = None
        tasks = []
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                env={**os.environ, "LC_ALL": "C"},
            )
            ready = await asyncio.wait_for(proc.stdout.readline(), 25)
            if ready.strip() != b"GGOLD_READY" or proc.returncode is not None:
                raise ConnectionError("SSH 未就绪")
            market.tunnel_status = "connected"
            market.reset("SSH 已连接，等待行情")
            log.info("SSH 隧道已建立")
            client = asyncio.create_task(market.run())
            tasks = [client, asyncio.create_task(proc.wait())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if client in done:
                client.result()
                return
        except (OSError, TimeoutError) as exc:
            log.warning("SSH 连接失败 %s", type(exc).__name__)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if proc:
                await stop_process(proc)
            market.tunnel_status = "disconnected"
            market.reset("SSH 隧道断开，请检查主机、密钥和本地端口")
        if not market.options["reconnect"]:
            return
        await asyncio.sleep(market.options["retry_seconds"])
