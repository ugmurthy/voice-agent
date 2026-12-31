"""Offline Pipecat frames and controller checks, not live speech/provider tests."""

import importlib.util
import json
from types import SimpleNamespace

import httpx
import pytest

from conftest import until

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("pipecat") is None, reason="Voice extra not installed"
)


async def test_only_final_user_frames_authorize_dispatch_and_narration_has_no_authority(controller):
    from pipecat.frames.frames import (
        EndFrame,
        InterruptionFrame,
        LLMContextFrame,
        LLMContextUserTurnFrame,
    )
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.pipeline.worker import PipelineWorker
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.workers.runner import WorkerRunner

    from voice_agent.speech import TurnGate, VoiceSession

    c = controller
    session = SimpleNamespace(
        controller=c,
        context=LLMContext(
            [{"role": "assistant", "content": None, "tool_calls": [{"id": "historical"}]}]
        ),
        turn_id=None,
        user_speaking=False,
        bot_speaking=False,
    )
    gate = TurnGate(session)
    worker = PipelineWorker(Pipeline([gate]), enable_rtvi=False)
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await worker.queue_frames(
        [
            LLMContextUserTurnFrame(
                text="Interim must not dispatch", timestamp="", speculation=True
            ),
            LLMContextUserTurnFrame(text="Review the workspace", timestamp=""),
            LLMContextFrame(session.context),
            LLMContextFrame(session.context),  # An LLM tool follow-up is not a second user turn.
            InterruptionFrame(),
            EndFrame(),
        ]
    )
    await runner.run()
    assert [t["text"] for t in c.store.turns()] == ["Review the workspace"]
    assert all("tool_calls" not in m for m in session.context.messages)
    answers = []

    async def answer(result):
        answers.append(result)

    params = SimpleNamespace(
        function_name="start_task",
        arguments={"goal": "Review workspace"},
        context=LLMContext([]),
        result_callback=answer,
    )
    await VoiceSession.function(session, params)
    assert "No committed user turn" in answers[-1]["error"]
    assert not c.store.tasks()
    params.context = session.context
    await VoiceSession.function(session, params)
    assert answers[-1]["status"] == "recorded"
    await VoiceSession.function(session, params)
    assert len(c.store.tasks()) == 1  # A repeated model function uses the same durable slot.
    await until(lambda: c.task(session.turn_id)["runId"])
    await c.control(session.turn_id, "text-stop", "stop", c.generation)
    await until(lambda: c.task(session.turn_id)["status"] == "cancelled")


@pytest.mark.parametrize(
    "provider,model,url",
    [
        ("mesh", "openai/gpt-4.1-mini", "https://api.meshapi.ai/v1/chat/completions"),
        ("openai", "gpt-4.1-mini", "https://api.openai.com/v1/chat/completions"),
    ],
)
async def test_voice_stack_streams_with_selected_credentials_and_tools(
    controller, monkeypatch, provider, model, url
):
    from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

    from voice_agent.speech import VoiceSession

    requests = []

    def respond(request):
        requests.append(request)
        chunk = {
            "id": "fixture-completion",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": model,
            "choices": [{"index": 0, "delta": {"content": "Ready."}, "finish_reason": "stop"}],
        }
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
        )

    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "wrong-key-must-not-be-used")
    monkeypatch.setattr(
        "pipecat.services.openai.base_llm.DefaultAsyncHttpxClient",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs),
    )
    controller.config.deepgram_key = "offline-fixture-key"
    controller.config.llm_provider = provider
    controller.config.llm_key = "selected-model-key"
    controller.config.model = model
    connection = SmallWebRTCConnection(ice_servers=[])
    session = None
    try:
        session = VoiceSession(controller, connection)
        assert session.worker is not None
        assert session.turn_id is None
        session.context.add_message({"role": "user", "content": "Are you ready?"})
        stream = await session.llm.get_chat_completions(session.context)
        chunks = [chunk async for chunk in stream]
        assert chunks[0].choices[0].delta.content == "Ready."
        assert len(requests) == 1
        request = requests[0]
        assert str(request.url) == url
        assert request.headers["Authorization"] == "Bearer selected-model-key"
        assert request.headers.get("X-Mesh-Version") == ("2026-09" if provider == "mesh" else None)
        body = json.loads(request.content)
        assert body["model"] == model
        assert body["stream"] is True
        assert body["messages"][-1] == {"role": "user", "content": "Are you ready?"}
        assert {tool["function"]["name"] for tool in body["tools"]} == {
            "start_task",
            "task_status",
            "stop_task",
            "steer_task",
            "answer_clarification",
        }
    finally:
        if session:
            await session.llm.cleanup()
        await connection.disconnect()
