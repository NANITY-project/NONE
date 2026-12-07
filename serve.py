"""PLE harness entry point: a WebSocket server (docs/protocol.md) that runs the checks-first pipeline per task.

taskbridge.py (Apache-2.0, from the competition kit) speaks the protocol; the pipeline itself is in
ple_harness/entry.py and is synchronous, so it runs in a worker thread and reaches the task container
through ple_harness.remote.Remote.
"""
import asyncio
import functools
import tempfile
from pathlib import Path

import taskbridge
from ple_harness.config import config_from_env
from ple_harness.entry import solve_blocking
from ple_harness.llm import LLMClient
from ple_harness.remote import Remote


def make_client(cfg, remote) -> LLMClient:
    client = LLMClient.from_config(cfg)          # MODEL_BASE_URL / MODEL_API_KEY, set by the evaluator
    client.on_usage = remote.usage               # token usage goes to the evaluator after every model call
    return client


async def solve(session):
    loop = asyncio.get_running_loop()
    cfg = config_from_env()
    remote = Remote(session, loop, fatal=(taskbridge.Cancelled,), mcp_client_cls=taskbridge.MCPClient)
    client = make_client(cfg, remote)
    root = Path(tempfile.mkdtemp(prefix="ple-"))   # local mirror and harness state (writable /tmp, 1 GB)
    return await loop.run_in_executor(None, functools.partial(solve_blocking, remote, cfg, client, root))


if __name__ == "__main__":
    taskbridge.run(solve)s
