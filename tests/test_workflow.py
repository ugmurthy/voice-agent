import asyncio

import pytest

from conftest import until
from voice_agent.config import Config
from voice_agent.controller import Conflict, Controller


async def test_receipt_dedup_and_concurrent_interrupt(controller):
    c = controller
    task = await c.submit("user-turn-1", "Review the workspace", c.generation)
    assert task["status"] == "recorded"
    duplicate = await c.submit("user-turn-1", "Review the workspace", c.generation)
    assert duplicate["executionId"] == task["executionId"]
    with pytest.raises(Conflict, match="different input"):
        await c.submit("user-turn-1", "Different objective", c.generation)
    with pytest.raises(Conflict, match="One task"):
        await c.submit("user-turn-2", "Another objective", c.generation)
    await until(lambda: c.task("user-turn-1")["runId"])
    # Interrupt must travel while agent/run remains pending. A serial RPC client deadlocks here.
    async with asyncio.timeout(1):
        receipt = await c.control("user-turn-1", "stop-1", "stop", c.generation)
        assert receipt["status"] == "recorded"
        await until(lambda: c.task("user-turn-1")["status"] == "cancelled")
    assert len([t for t in c.store.turns() if t["role"] == "user"]) == 1
    assert (await c.control("user-turn-1", "stop-1", "stop", c.generation)) == receipt


@pytest.mark.parametrize(
    "goal,kind,action",
    [
        ("Ask for approval", "approval", "approve"),
        ("Ask for clarification", "clarification", "answer"),
    ],
)
async def test_interactions_are_targeted_once_and_survive_reconnect(controller, goal, kind, action):
    c = controller
    await c.submit("interact", goal, c.generation)
    await until(lambda: c.task("interact")["status"] == "waiting")
    pending = c.snapshot()["tasks"][0]["pending"]
    assert pending["kind"] == kind
    # A media/browser reconnect is just a snapshot. No new dispatch, turn or generation.
    assert c.snapshot()["generation"] == c.generation
    assert c.snapshot()["tasks"][0]["pending"]["handle"] == pending["handle"]
    with pytest.raises(Conflict, match="stale"):
        await c.control("interact", "bad-gen", action, "previous-process", handle=pending["handle"])
    with pytest.raises(Conflict, match="changed"):
        await c.control("interact", "bad-handle", action, c.generation, handle="other-interaction")
    receipt = await c.control(
        "interact",
        "answer-1",
        action,
        c.generation,
        handle=pending["handle"],
        message="Review src only",
    )
    assert receipt["status"] == "recorded"
    assert (
        await c.control(
            "interact",
            "answer-1",
            action,
            c.generation,
            handle=pending["handle"],
            message="Review src only",
        )
        == receipt
    )
    with pytest.raises(Conflict, match="already answered"):
        await c.control(
            "interact",
            "answer-2",
            action,
            c.generation,
            handle=pending["handle"],
            message="Review src only",
        )
    await until(lambda: c.task("interact")["status"] == "succeeded")
    assert "Simulated review complete" in c.task("interact")["output"]
    assert len([t for t in c.store.turns() if t["id"] == "result:interact"]) == 1
    await c.inspect("interact")
    assert len([t for t in c.store.turns() if t["id"] == "result:interact"]) == 1


async def test_restart_never_resubmits_an_uncertain_command(controller):
    c = controller
    task = await c.submit("crash-turn", "Review workspace", c.generation)
    await until(lambda: c.task("crash-turn")["runId"])
    config = c.config
    conversation = c.snapshot()["conversationId"]
    old_generation = c.generation
    # Stop pending dispatch to model process loss. The durable receipt must survive.
    for job in list(c.jobs):
        job.cancel()
    await asyncio.gather(*c.jobs, return_exceptions=True)
    reopened = Controller(Config(mode="demo", data_dir=config.data_dir, workspace=config.workspace))
    try:
        await reopened.start()
        assert reopened.error is None
        assert reopened.snapshot()["conversationId"] == conversation
        assert reopened.generation != old_generation
        assert reopened.task("crash-turn")["status"] == "unknown"
        receipt = await reopened.submit("crash-turn", "Review workspace", reopened.generation)
        assert receipt["executionId"] == task["executionId"]
        assert not reopened.jobs  # A receipt retry did not create a second dispatch.
        await reopened.inspect("crash-turn")
        assert reopened.task("crash-turn")["status"] == "unknown"
        preview = await reopened.recovery_preview("crash-turn")
        assert preview["result"]["outcome"] == "not_found"
        with pytest.raises(Conflict, match="safe recovery"):
            await reopened.control(
                "crash-turn", "unsafe", "recover", reopened.generation, handle=preview["handle"]
            )
    finally:
        await reopened.close()


async def test_unrelated_and_duplicate_events_do_not_change_current_task(controller):
    c = controller
    task = await c.submit("events", "Review the workspace", c.generation)
    event = {
        "id": "external",
        "seq": 1,
        "runId": "other-conversation",
        "type": "run.completed",
        "payload": {"output": "Never insert this"},
    }
    c.apply_event(event)
    assert not c.task("events").get("output")
    await until(lambda: c.task("events")["runId"])
    event.update(
        id="progress",
        runId=task["executionId"],
        type="tool.started",
        payload={"toolName": "read_file", "reasoning": "DO NOT EXPOSE"},
    )
    c.apply_event(event)
    cursor = c.store.cursor()
    c.apply_event(event)
    assert c.store.cursor() == cursor
    assert "reasoning" not in str(c.store.events())


async def test_late_interaction_reply_cannot_resurrect_answered_approval(controller, monkeypatch):
    c = controller
    original = c.bridge.call
    ready, release = asyncio.Event(), asyncio.Event()

    async def delayed(method, *args, **kwargs):
        result = await original(method, *args, **kwargs)
        if method == "agent/run":
            ready.set()
            await release.wait()
        return result

    monkeypatch.setattr(c.bridge, "call", delayed)
    await c.submit("late", "Ask for approval", c.generation)
    await ready.wait()
    await until(lambda: c.task("late")["status"] == "waiting")
    pending = c.task("late")["pending"]
    await c.control("late", "decision", "approve", c.generation, handle=pending["handle"])
    await until(lambda: c.task("late")["status"] == "succeeded")
    release.set()
    await until(lambda: not c.jobs)
    assert c.task("late")["status"] == "succeeded"
    assert c.task("late")["pending"] is None


async def test_slow_inspection_cannot_overwrite_confirmed_stop(controller, monkeypatch):
    c = controller
    await c.submit("inspect-race", "Review workspace", c.generation)
    await until(lambda: c.task("inspect-race")["runId"])
    original = c.bridge.call
    ready, release = asyncio.Event(), asyncio.Event()

    async def delayed(method, *args, **kwargs):
        result = await original(method, *args, **kwargs)
        if method == "execution/inspect" and not ready.is_set():
            ready.set()
            await release.wait()
        return result

    monkeypatch.setattr(c.bridge, "call", delayed)
    inspection = asyncio.create_task(c.inspect("inspect-race"))
    await ready.wait()
    await c.control("inspect-race", "stop-race", "stop", c.generation)
    await until(lambda: c.task("inspect-race")["status"] == "cancelled")
    release.set()
    assert (await inspection)["status"] == "cancelled"
    assert c.task("inspect-race")["status"] == "cancelled"


async def test_stop_before_dispatch_never_starts_work(controller):
    c = controller
    await c.submit("not-sent", "Review workspace", c.generation)
    await c.control("not-sent", "stop-queued", "stop", c.generation)
    await until(lambda: not c.jobs)
    assert c.task("not-sent")["status"] == "cancelled"
    assert not any(e["kind"] == "run.started" for e in c.store.events())
