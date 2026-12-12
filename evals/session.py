"""The NEBCC MCP server over stdio, driven from synchronous code (one server for a whole eval run)."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class McpSession:
    """Starts `python -m mcp_server.server` and exposes its instructions, tools and call_tool().

    The MCP client lives in one asyncio task on a background thread (its cancel scopes must open and
    close in the same task); call_tool() hands requests to that task through a queue.
    """

    def __init__(self, command: list[str] | None = None, timeout: float = 300.0):
        self.command = command or [sys.executable, "-m", "mcp_server.server"]
        self.timeout = timeout
        self.instructions = ""
        self.tools: list[dict] = []  # {"name", "description", "input_schema"}
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._queue: asyncio.Queue | None = None
        self._ready = threading.Event()
        self._main = None
        self._failure: BaseException | None = None

    def __enter__(self) -> McpSession:
        self._thread.start()
        self._main = asyncio.run_coroutine_threadsafe(self._serve(), self._loop)
        if not self._ready.wait(self.timeout):
            raise TimeoutError("the MCP server did not start")
        if self._failure:
            raise self._failure
        return self

    def __exit__(self, *exc) -> None:
        try:
            if self._queue is not None and not self._main.done():
                self._loop.call_soon_threadsafe(self._queue.put_nowait, None)
                self._main.result(30)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=10)

    async def _serve(self) -> None:
        from mcp import Client, StdioServerParameters

        try:
            params = StdioServerParameters(command=self.command[0], args=self.command[1:], cwd=str(ROOT))
            async with Client(params) as client:
                self.instructions = client.instructions or ""
                listed = await client.list_tools()
                self.tools = [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                              for t in listed.tools]  # fmt: skip
                self._queue = asyncio.Queue()
                self._ready.set()
                while (item := await self._queue.get()) is not None:
                    name, args, future = item
                    try:
                        r = await client.call_tool(name, args)
                        text = "\n".join(getattr(c, "text", "") for c in (r.content or []))
                        if not text and getattr(r, "structured_content", None) is not None:
                            text = json.dumps(r.structured_content)
                        future.set_result((text, bool(r.is_error)))
                    except Exception as e:  # unknown tool, bad arguments: the model sees the error and recovers
                        future.set_result((f"tool call failed: {e}", True))
        except BaseException as e:
            self._failure = e
            self._ready.set()
            raise

    def call_tool(self, name: str, args: dict) -> tuple[str, bool]:
        """Call one tool; returns (text, is_error)."""

        async def submit():
            future = self._loop.create_future()
            await self._queue.put((name, args, future))
            return await future

        return asyncio.run_coroutine_threadsafe(submit(), self._loop).result(self.timeout)
