"""Bounded concurrent JSON-RPC stdio transport; no notification work on the reader."""

import asyncio
import json
from collections import deque
from contextlib import suppress
from uuid import uuid4

PROTOCOL = "1.20"
REQUIRED = {
    "agents/list",
    "runtime/initialize",
    "agent/run",
    "execution/inspect",
    "execution/interrupt",
    "run/inspect",
    "run/replay",
    "run/steer",
    "interaction/resolveApproval",
    "interaction/resolveClarification",
    "agent/recover",
}


class UncertainOutcome(Exception):
    """Delivery may have occurred. Mutations must not be retried automatically."""


class RpcError(Exception):
    def __init__(self, error):
        self.error = error
        super().__init__(error.get("message", "Bridge rejected request"))


class Bridge:
    def __init__(self, command, cwd):
        self.command, self.cwd = command, cwd
        self.process = None
        self.pending = {}
        self.writer = asyncio.Lock()
        self.notifications = asyncio.Queue(maxsize=256)
        self.gap = False
        self.stderr = deque(maxlen=20)
        self.readers = []

    async def start(self):
        self.process = await asyncio.create_subprocess_exec(
            *self.command,
            cwd=self.cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=2**21,
        )
        self.readers = [asyncio.create_task(self._stdout()), asyncio.create_task(self._stderr())]
        result = await self.call(
            "initialize",
            {
                "protocolVersion": PROTOCOL,
                "clientInfo": {"name": "voice-copilot", "version": "0.1.0"},
            },
        )
        if result.get("protocolVersion") != PROTOCOL:
            raise RuntimeError("Desktop bridge must negotiate protocol 1.20")
        if not REQUIRED <= set(result.get("capabilities", {}).get("methods", [])):
            raise RuntimeError("Desktop bridge is missing required capabilities")

    async def call(self, method, params=None, timeout=30):
        if not self.process or self.process.returncode is not None:
            raise UncertainOutcome("Bridge is offline; inspect before retrying")
        ident = str(uuid4())
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = future
        frame = (
            json.dumps(
                {"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}}
            ).encode()
            + b"\n"
        )
        if len(frame) > 65536:
            self.pending.pop(ident)
            raise ValueError("Request exceeds 64 KiB")
        try:
            async with self.writer:
                self.process.stdin.write(frame)
                await self.process.stdin.drain()
            return await asyncio.wait_for(asyncio.shield(future), timeout)
        except (TimeoutError, BrokenPipeError, ConnectionError) as exc:
            raise UncertainOutcome("Bridge response lost; outcome needs reconciliation") from exc
        finally:
            self.pending.pop(ident, None)
            if not future.done():
                future.cancel()

    async def _stdout(self):
        try:
            while line := await self.process.stdout.readline():
                if len(line) > 2**21:
                    raise ValueError("Bridge frame exceeds 2 MiB")
                msg = json.loads(line)
                if msg.get("jsonrpc") != "2.0":
                    raise ValueError("Invalid JSON-RPC frame")
                if "id" in msg:
                    future = self.pending.get(msg["id"])
                    if future and not future.done():
                        if "error" in msg:
                            future.set_exception(RpcError(msg["error"]))
                        else:
                            future.set_result(msg.get("result"))
                elif msg.get("method") == "agent/event":
                    try:
                        self.notifications.put_nowait(msg["params"])
                    except asyncio.QueueFull:
                        self.gap = True
        except (ValueError, KeyError, TypeError):
            self.gap = True
        finally:
            for future in list(self.pending.values()):
                if not future.done():
                    future.set_exception(UncertainOutcome("Bridge exited or sent an invalid frame"))
            self.gap = True
            if self.process.returncode is None:
                self.process.terminate()

    async def _stderr(self):
        # Drain bytes, not lines: even an unterminated diagnostic must not block the child.
        while chunk := await self.process.stderr.read(4096):
            self.stderr.append(chunk.decode(errors="replace"))

    async def close(self):
        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 6)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
        for reader in self.readers:
            reader.cancel()
            with suppress(asyncio.CancelledError):
                await reader
