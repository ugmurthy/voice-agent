"""Offline Pipecat frames and controller checks, not live speech/provider tests."""

import importlib.util
from types import SimpleNamespace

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


async def test_pinned_voice_stack_constructs_without_a_provider_or_turn_model_download(controller):
    from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
    from voice_agent.speech import VoiceSession

    controller.config.deepgram_key = "offline-fixture-key"
    controller.config.openai_key = "offline-fixture-key"
    connection = SmallWebRTCConnection(ice_servers=[])
    try:
        session = VoiceSession(controller, connection)
        assert session.worker is not None
        assert session.turn_id is None
    finally:
        await connection.disconnect()
