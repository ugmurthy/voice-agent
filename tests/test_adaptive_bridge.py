"""Opt-in real bridge + real SQLite/tools, with a local scripted model HTTP fixture.

Set ADAPTIVE_AGENT_BRIDGE_COMMAND to a protocol 1.20 executable or Bun source command.
No Deepgram, OpenAI, or OpenRouter network traffic is used by this test.
"""

import asyncio
import json
import os
import shlex
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import until
from voice_agent.bridge import UncertainOutcome
from voice_agent.config import Config
from voice_agent.controller import Controller


@pytest.mark.skipif(
    not os.getenv("ADAPTIVE_AGENT_BRIDGE_COMMAND"), reason="Real bridge not configured"
)
async def test_real_bridge_tool_execution_and_durable_reconciliation(tmp_path):
    requests = []
    paused, release = threading.Event(), threading.Event()

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            requests.append(body)
            if "interrupt-fixture" in str(body["messages"]) and not paused.is_set():
                paused.set()
                release.wait(15)
            tool_messages = [m for m in body["messages"] if m["role"] == "tool"]
            if tool_messages:
                assert "fixture-marker-739" in str(tool_messages)
                message = {
                    "role": "assistant",
                    "content": "Read fixture-marker-739 from notes.txt.",
                }
                finish = "stop"
            else:
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "read-1",
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": json.dumps({"path": str(tmp_path / "notes.txt")}),
                            },
                        }
                    ],
                }
                finish = "tool_calls"
            if "tool_calls" in message:
                message["tool_calls"][0]["index"] = 0
            result = {
                "id": "fixture-completion",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "fixture",
                "choices": [{"index": 0, "delta": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
            data = ("data: " + json.dumps(result) + "\n\ndata: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass  # The real bridge aborts its in-flight HTTP request on interruption.

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    profile = json.loads(Path("examples/reader.agent.json").read_text())
    profile["model"].update(
        baseUrl=f"http://127.0.0.1:{server.server_port}/v1", apiKeyEnv="FIXTURE_KEY"
    )
    (tmp_path / "reader.agent.json").write_text(json.dumps(profile))
    (tmp_path / "notes.txt").write_text(
        "fixture-marker-739: a real read-only tool must read this file."
    )
    settings = json.loads(Path("examples/agent.settings.json").read_text())
    settings["agents"]["dirs"] = [str(tmp_path)]
    settings["agent"]["configPath"] = str(tmp_path / "reader.agent.json")
    settings["env"] = {"FIXTURE_KEY": "fixture-not-a-credential"}
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps(settings))
    config = Config(
        mode="bridge",
        data_dir=tmp_path / "state",
        workspace=tmp_path,
        bridge_command=shlex.split(os.environ["ADAPTIVE_AGENT_BRIDGE_COMMAND"]),
        settings_path=str(settings_path),
        profile_id="voice-reader",
    )
    c = Controller(config)
    try:
        await c.start()
        assert c.error is None, c.error
        assert c.profiles[0]["id"] == "voice-reader"
        await c.select("voice-reader")
        await c.submit("real-tool-turn", "Read notes.txt and report its marker.", c.generation)
        await until(lambda: c.task("real-tool-turn")["status"] not in {"recorded", "running"}, 25)
        task = c.task("real-tool-turn")
        assert task["status"] == "succeeded", task
        assert "fixture-marker-739" in task["output"]
        assert len(requests) == 2
        assert any(e["kind"] == "tool.completed" for e in c.store.events())
        execution = task["executionId"]
        await c.close()
        c = Controller(config)
        await c.start()
        assert c.error is None
        inspected = await c.inspect("real-tool-turn")
        assert inspected["status"] == "succeeded"
        assert inspected["executionId"] == execution
        assert "fixture-marker-739" in inspected["output"]
        assert len(requests) == 2  # Reconnect and replay did not call the model again.
        # Lose both notifications and the eventual receipt after real tool execution.
        # A direct-run recovery preview must find this run, not select an unrelated
        # orchestration through the session's executionId selector.
        c.monitor.cancel()
        await asyncio.gather(c.monitor, return_exceptions=True)
        original = c.bridge.call

        async def lost_receipt(method, *args, **kwargs):
            result = await original(method, *args, **kwargs)
            if method == "agent/run":
                raise UncertainOutcome("Injected lost receipt after actual execution")
            return result

        c.bridge.call = lost_receipt
        await c.submit("lost-real-receipt", "Read notes.txt again.", c.generation)
        await until(lambda: c.task("lost-real-receipt")["status"] == "unknown", 25)
        preview = await c.recovery_preview("lost-real-receipt")
        assert preview["result"]["outcome"] == "blocked"
        assert preview["result"]["plans"][0]["status"] == "succeeded"
        assert preview["result"]["plans"][0]["runId"] == c.task("lost-real-receipt")["executionId"]
        assert (await c.inspect("lost-real-receipt"))["status"] == "succeeded"
        assert len(requests) == 4  # Preview and inspect performed no execution or model call.
        await c.submit("interrupted-real", "Read notes.txt; interrupt-fixture", c.generation)
        await until(paused.is_set, 10)
        execution = c.task("interrupted-real")["executionId"]
        await original("execution/interrupt", {"executionId": execution})
        release.set()
        await until(lambda: c.task("interrupted-real")["status"] == "unknown", 15)
        await c.close()
        c = Controller(config)
        await c.start()
        assert c.error is None
        assert (await c.inspect("interrupted-real"))["status"] == "unknown"
        preview = await c.recovery_preview("interrupted-real")
        assert preview["result"]["outcome"] == "planned", preview
        assert preview["result"]["plans"][0]["action"] == "resume_same_run"
        before_recovery = len(requests)
        receipt = await c.control(
            "interrupted-real", "real-recovery", "recover", c.generation, handle=preview["handle"]
        )
        assert receipt["status"] == "recorded"
        await until(lambda: c.task("interrupted-real")["status"] == "succeeded", 25)
        recovered = await c.inspect("interrupted-real")
        assert recovered["status"] == "succeeded"
        assert recovered["executionId"] == execution
        assert "fixture-marker-739" in recovered["output"]
        assert len(requests) == before_recovery + 2
    finally:
        release.set()
        await c.close()
        await asyncio.to_thread(server.shutdown)
        server.server_close()
