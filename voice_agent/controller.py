import asyncio
import json
import os
import sys
from contextlib import suppress
from pathlib import Path

from voice_agent.bridge import Bridge, RpcError, UncertainOutcome
from voice_agent.store import Store, now, uid

ACTIVE = {"recorded", "running", "waiting", "resolving", "stopping", "unknown"}
READ_ONLY_TOOLS = {"read_file", "list_directory", "search_files"}
STATUS = {
    "success": "succeeded",
    "succeeded": "succeeded",
    "failure": "failed",
    "failed": "failed",
    "cancelled": "cancelled",
    "interrupted": "cancelled",
    "approval_requested": "waiting",
    "awaiting_approval": "waiting",
    "clarification_requested": "waiting",
    "running": "running",
    "created": "running",
}


class Conflict(Exception):
    pass


def text(value, limit=16000):
    return (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))[:limit]


class Controller:
    def __init__(self, config):
        self.config = config
        config.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.store = Store(config.data_dir / "voice.sqlite")
        self.generation = uid()
        self.bridge = None
        self.profiles = []
        self.selected = None
        self.error = None
        self.lock = asyncio.Lock()
        self.jobs = set()
        self.monitor = None
        self.media = None

    def error_message(self, exc, limit=500):
        message = str(exc)
        values = [self.config.deepgram_key, self.config.openai_key, self.config.token]
        values.extend(
            v
            for k, v in os.environ.items()
            if k.endswith(("_KEY", "_TOKEN", "_SECRET", "_PASSWORD"))
        )
        for value in values:
            if value:
                message = message.replace(value, "[redacted]")
        return message[:limit]

    def supervise(self, coro):
        job = asyncio.create_task(coro)
        self.jobs.add(job)
        job.add_done_callback(self.jobs.discard)
        return job

    async def start(self):
        try:
            command = self.config.bridge_command
            if self.config.mode == "demo":
                command = [sys.executable, "-m", "voice_agent.simulator"]
            elif self.config.mode != "bridge":
                raise ValueError("VOICE_MODE must be bridge or demo")
            elif not command:
                raise ValueError(
                    "Set AGENT_BRIDGE_COMMAND to your AdaptiveAgent bridge executable."
                )
            if self.config.mode == "bridge":
                if not self.config.settings_path or not self.config.profile_id:
                    raise ValueError("Set AGENT_SETTINGS_PATH and AGENT_PROFILE_ID for the pilot.")
                # Check host policy only. SDK still owns profile loading and tool validation.
                settings = json.loads(Path(self.config.settings_path).read_text())
                if settings.get("defaults", {}).get("autoApproveAll") is not False:
                    raise ValueError(
                        "Pilot settings must explicitly set defaults.autoApproveAll=false."
                    )
                if settings.get("taskPreparation", {}).get("mode") != "never":
                    raise ValueError("Pilot settings must set taskPreparation.mode=never.")
            self.bridge = Bridge(command, str(self.config.workspace))
            await self.bridge.start()
            discovery = await self.bridge.call("agents/list", self.discovery_params())
            self.profiles = [
                p
                for p in discovery["agents"]
                if (
                    p.get("validationState") == "valid"
                    and not p.get("archived")
                    and "run" in p.get("invocationModes", [])
                    and not p.get("delegates")
                    and set(p.get("tools", [])) <= READ_ONLY_TOOLS
                    and (self.config.mode == "demo" or p["id"] == self.config.profile_id)
                )
            ]
            if not self.profiles:
                raise ValueError(
                    "No eligible read-only profile. Only read_file, list_directory, "
                    "search_files and no delegates are allowed in this pilot."
                )
            previous = self.store.get("profile")
            if previous:
                await self.select(previous["id"], expected=previous)
            self.monitor = asyncio.create_task(self._notifications())
        except Exception as exc:
            self.error = self.error_message(exc)
            if self.bridge:
                await self.bridge.close()
                self.bridge = None

    def discovery_params(self):
        return {
            "cwd": str(self.config.workspace),
            **(
                {"settingsConfigPath": self.config.settings_path}
                if self.config.settings_path
                else {}
            ),
        }

    async def select(self, profile_id, expected=None):
        async with self.lock:
            if self.selected:
                if self.selected["id"] != profile_id:
                    raise Conflict("The pilot pins one profile until the application restarts.")
                return
            profile = next((p for p in self.profiles if p["id"] == profile_id), None)
            if not profile or not self.bridge:
                raise Conflict("Select an eligible profile returned by discovery.")
            selection = {k: profile[k] for k in ("id", "configPath", "configurationFingerprint")}
            if expected and selection != expected:
                raise Conflict(
                    "Selected profile changed. Restore the original profile before recovery."
                )
            await self.bridge.call(
                "runtime/initialize",
                {
                    **self.discovery_params(),
                    "agentSelection": selection,
                    "runtimeMode": "sqlite",
                    "sqlitePath": str(self.config.data_dir / "runtime.sqlite"),
                    "approvalMode": "manual",
                    "clarificationMode": "interactive",
                    "inferenceMode": "byok",
                },
                timeout=60,
            )
            self.selected = profile
            self.store.set("profile", selection)
            self.store.event("profile.selected", {"name": profile["name"]})

    def check_generation(self, generation):
        if generation != self.generation:
            raise Conflict("This control is stale. Reload the current conversation.")

    def task(self, command_id):
        record = self.store.command(command_id)
        if not record:
            raise Conflict("Task does not belong to this conversation.")
        return json.loads(record["task"])

    async def submit(self, command_id, goal, generation):
        async with self.lock:
            self.check_generation(generation)
            payload = json.dumps(
                {"goal": goal, "profile": self.store.get("profile")}, sort_keys=True
            )
            previous = self.store.command(command_id)
            if previous:
                if previous["payload"] != payload:
                    raise Conflict("Command ID already belongs to different input.")
                return json.loads(previous["task"])
            if not self.selected or not self.bridge:
                raise Conflict("Select a profile before starting work.")
            if any(t["status"] in ACTIVE for t in self.store.tasks()):
                raise Conflict("One task at a time. Resolve or inspect the current task first.")
            task = {
                "commandId": command_id,
                "executionId": uid(),
                "runId": None,
                "goal": goal,
                "status": "recorded",
                "created": now(),
                "pending": None,
                "note": "Recorded for dispatch. Runtime acceptance is not yet confirmed.",
                "profile": self.selected["name"],
                "generation": self.generation,
            }
            self.store.record(command_id, payload, task)
            self.supervise(self._dispatch(command_id))
            return task

    async def _dispatch(self, command_id):
        task = self.task(command_id)
        if task["status"] != "recorded":
            return
        task.update(status="running", note="Dispatching to AdaptiveAgent.")
        self.store.save_task(task)
        await self._await_result(
            command_id,
            "agent/run",
            {
                "executionId": task["executionId"],
                "sessionId": self.store.get("sessionId"),
                "goal": task["goal"],
            },
        )

    async def _await_result(self, command_id, method, params):
        operation = self.task(command_id).get("operation", 0)
        try:
            result = await self.bridge.call(method, params, timeout=3600)
            if self.task(command_id).get("operation", 0) == operation:
                if result.get("resolved") and "result" not in result:
                    await self.inspect(command_id)
                else:
                    self.apply_result(command_id, result)
        except asyncio.CancelledError:
            if self.task(command_id).get("operation", 0) == operation:
                self.mark_unknown(command_id, "Application stopped while a response was pending.")
            raise
        except (RpcError, UncertainOutcome, OSError) as exc:
            # A failed RPC may follow side effects. Preserve uncertainty rather than re-submit.
            if self.task(command_id).get("operation", 0) == operation:
                self.mark_unknown(
                    command_id, f"Inspect runtime before recovery. {self.error_message(exc, 400)}"
                )

    def mark_unknown(self, command_id, note):
        task = self.task(command_id)
        if task["status"] not in ACTIVE:
            return
        task.update(status="unknown", note=note)
        self.store.save_task(task)
        self.store.event("task.unknown", {"commandId": command_id})

    def pending(self, task, kind, run_id, payload):
        previous = task.get("pending")
        identity = payload.get("approvalId") if kind == "approval" else payload.get("message")
        if previous and (previous["kind"], previous["runId"], previous.get("identity")) == (
            kind,
            run_id,
            identity,
        ):
            return
        task["pending"] = {
            "handle": uid(),
            "kind": kind,
            "runId": run_id,
            "identity": identity,
            "approvalId": payload.get("approvalId"),
            "toolName": payload.get("toolName"),
            "message": text(
                payload.get("message") or "Confirm the requested read operation.", 2000
            ),
            "input": text(payload["input"], 3000) if "input" in payload else None,
        }

    def apply_result(self, command_id, envelope):
        task = self.task(command_id)
        result = envelope.get("result") if isinstance(envelope.get("result"), dict) else envelope
        status = result.get("status", envelope.get("status"))
        if "outcome" in envelope and status is None:
            task.update(
                status="unknown",
                pending=None,
                note=text(
                    envelope.get("reason")
                    or f"Recovery outcome: {envelope['outcome']}. Inspect before continuing.",
                    2000,
                ),
            )
            self.store.save_task(task)
            return
        run_id = result.get("runId") or envelope.get("finalRunId") or task.get("runId")
        task.update(runId=run_id, status=STATUS.get(status, "unknown"))
        if status in {"approval_requested", "clarification_requested"}:
            self.pending(
                task,
                "approval" if status == "approval_requested" else "clarification",
                run_id,
                result,
            )
        else:
            task["pending"] = None
        if status in {"success", "succeeded"}:
            task["output"] = text(result.get("output", "Task completed."))
            task["note"] = "Result ready. Playback does not confirm that you heard it."
            self.store.turn(f"result:{command_id}", "assistant", task["output"])
        elif status in {"failure", "failed"}:
            task["status"] = "cancelled" if result.get("code") == "INTERRUPTED" else "failed"
            task["note"] = text(result.get("error", "Runtime reported failure."), 2000)
        else:
            task["note"] = (
                "Runtime is waiting for you." if task["pending"] else "Inspect runtime state."
            )
        self.store.save_task(task)
        self.store.event("task.result", {"commandId": command_id, "status": task["status"]})

    def apply_event(self, event):
        kind, run_id, payload = event.get("type"), event.get("runId"), event.get("payload", {})
        task = next(
            (
                t
                for t in self.store.tasks()
                if run_id in {t["executionId"], t["runId"]}
                or payload.get("rootRunId") in {t["executionId"]}
            ),
            None,
        )
        allowed = {
            "run.started",
            "run.completed",
            "run.failed",
            "run.interrupted",
            "run.steered",
            "step.started",
            "step.completed",
            "tool.started",
            "tool.completed",
            "approval.requested",
            "approval.resolved",
            "clarification.requested",
        }
        if not task or kind not in allowed:
            return
        source = f"{run_id}:{event.get('id') or str(event.get('seq')) + ':' + kind}"
        safe = {
            "commandId": task["commandId"],
            "runId": run_id,
            "toolName": payload.get("toolName"),
        }
        if not self.store.event(kind, safe, source):
            return
        task["runId"] = run_id
        if kind in {"approval.requested", "clarification.requested"}:
            self.pending(
                task,
                "approval" if kind == "approval.requested" else "clarification",
                run_id,
                payload,
            )
            task.update(status="waiting", note="Runtime is waiting for you.")
        elif kind == "approval.resolved":
            if task.get("pending", {}) and task["pending"].get("approvalId") == payload.get(
                "approvalId"
            ):
                task.update(pending=None, status="running", note="Runtime recorded the decision.")
        elif kind == "run.interrupted":
            task.update(status="cancelled", pending=None, note="Runtime confirmed interruption.")
        elif kind == "run.completed":
            task.update(
                status="succeeded",
                pending=None,
                output=text(payload.get("output", "Done.")),
                note="Result ready. Speech delivery is separate from task completion.",
            )
            self.store.turn(f"result:{task['commandId']}", "assistant", task["output"])
        elif kind == "run.failed":
            task.update(
                status="failed", pending=None, note=text(payload.get("error", "Run failed."))
            )
        elif task["status"] not in {"waiting", "stopping", "cancelled", "succeeded", "failed"}:
            task.update(status="running", note=f"Runtime: {kind.replace('.', ' ')}")
        self.store.save_task(task)

    async def _notifications(self):
        while True:
            try:
                event = await asyncio.wait_for(self.bridge.notifications.get(), 1)
                self.apply_event(event)
            except TimeoutError:
                pass
            if self.bridge.gap:
                self.bridge.gap = False
                for task in self.store.tasks():
                    if task["status"] in ACTIVE:
                        try:
                            await self.inspect(task["commandId"])
                        except (RpcError, UncertainOutcome):
                            self.mark_unknown(
                                task["commandId"], "Bridge disconnected. Restart and inspect."
                            )

    async def inspect(self, command_id):
        task = self.task(command_id)
        before = dict(task)
        if not self.bridge or not self.selected:
            raise Conflict("Runtime is not initialized.")
        evidence = await self.bridge.call("execution/inspect", {"executionId": task["executionId"]})
        replay = None
        run_id = task["runId"] or evidence.get("finalRunId")
        if evidence.get("status") != "not_found" and run_id:
            replay = await self.bridge.call("run/replay", {"runId": run_id})
        # Notifications and controls can advance state while the read-only calls wait.
        # Never overwrite that newer evidence with an earlier snapshot.
        if self.task(command_id) != before:
            return self.task(command_id)
        if evidence.get("status") == "not_found":
            task.update(
                status="unknown",
                pending=None,
                note="Execution not found. No automatic re-submission is safe.",
            )
        else:
            task["runId"] = run_id
            runtime_status = ((replay or {}).get("run") or {}).get("status") or evidence.get(
                "status"
            )
            task["status"] = STATUS.get(runtime_status, "unknown")
            if replay:
                self.store.save_task(task)
                for event in replay.get("events", []):
                    self.apply_event(event)
                task = self.task(command_id)
                run = replay.get("run") or {}
                if run.get("status") == "succeeded":
                    self.apply_result(
                        command_id,
                        {
                            "status": "success",
                            "runId": task["runId"],
                            "output": run.get("result", "Completed."),
                        },
                    )
                    task = self.task(command_id)
                elif task["status"] == "waiting" and not task.get("pending"):
                    task["note"] = (
                        "Interaction details unavailable. Do not answer a stale interaction."
                    )
        task["inspectedAt"] = now()
        if task.get("generation") != self.generation and (
            ((replay or {}).get("run") or {}).get("status") or evidence.get("status")
        ) in {
            "running",
            "queued",
            "planning",
            "interrupted",
        }:
            task.update(
                status="unknown",
                pending=None,
                note="Unfinished runtime work belongs to an earlier worker. Preview recovery; an active lease may block it.",
            )
        self.store.save_task(task)
        self.store.event("task.inspected", {"commandId": command_id, "status": task["status"]})
        return task

    async def control(self, command_id, action_id, action, generation, **args):
        async with self.lock:
            self.check_generation(generation)
            payload = json.dumps(
                {"commandId": command_id, "action": action, **args}, sort_keys=True
            )
            key = f"action:{action_id}"
            previous = self.store.get(key)
            if previous:
                if previous["payload"] != payload:
                    raise Conflict("Action ID already belongs to different input.")
                return previous["receipt"]
            task = self.task(command_id)
            if not self.bridge or not self.selected:
                raise Conflict("Runtime is unavailable. Restart and inspect first.")
            if action == "stop":
                if task["status"] not in ACTIVE:
                    raise Conflict("Task already finished.")
                if task["status"] == "recorded":
                    method, params = None, {}
                    task.update(status="cancelled", note="Cancelled before dispatch.")
                else:
                    method, params = "execution/interrupt", {"executionId": task["executionId"]}
                    task.update(
                        status="stopping", note="Stop requested. Side effects are not rolled back."
                    )
            elif action == "steer":
                if task["status"] != "running" or not task["runId"]:
                    raise Conflict(
                        "Steer requires a known running task. Submit a follow-up after completion."
                    )
                method, params = "run/steer", {"runId": task["runId"], "message": args["message"]}
            elif action in {"approve", "reject", "answer"}:
                pending = task.get("pending")
                if (
                    not pending
                    or task["status"] != "waiting"
                    or args.get("handle") != pending["handle"]
                ):
                    raise Conflict("Interaction changed or was already answered. Refresh first.")
                if (action == "answer") != (pending["kind"] == "clarification"):
                    raise Conflict("Wrong control for this interaction.")
                params = {"runId": pending["runId"]}
                if action == "answer":
                    method = "interaction/resolveClarification"
                    params["answer"] = args["message"]
                else:
                    method = "interaction/resolveApproval"
                    params.update(approvalId=pending["approvalId"], approved=action == "approve")
                task.update(
                    status="resolving", pending=None, note="Decision recorded for dispatch."
                )
            elif action == "recover":
                if task["status"] != "unknown":
                    raise Conflict(
                        "Only uncertain tasks use recovery. Resolve pending interactions directly."
                    )
                preview = self.store.get(f"preview:{command_id}")
                if not preview or args.get("handle") != preview["handle"]:
                    raise Conflict("Preview recovery before confirming it.")
                if preview["result"].get("outcome") != "planned":
                    raise Conflict("Runtime did not offer a safe recovery plan.")
                method, params = "agent/recover", self.recovery_params(task)
                task.update(status="resolving", note="Recovery recorded for dispatch.")
            else:
                raise Conflict("Unsupported control.")
            if action != "steer":
                task["operation"] = task.get("operation", 0) + 1
                task["generation"] = self.generation
            receipt = {"actionId": action_id, "status": "recorded"}
            self.store.record_control(
                key,
                payload,
                receipt,
                task,
                args.get("message"),
                {
                    "commandId": command_id,
                    "action": action,
                    "actor": "local-user",
                    "generation": generation,
                },
            )
            if method:
                self.supervise(self._control_result(command_id, method, params, action))
            return receipt

    def recovery_params(self, task):
        # This pilot runs direct tasks. Session executionId selectors target catalog
        # orchestration, not direct root runs. Keep recovery on this task's lineage.
        return {"runId": task.get("runId") or task["executionId"]}

    async def recovery_preview(self, command_id):
        task = self.task(command_id)
        if not self.bridge or not self.selected or task["status"] != "unknown":
            raise Conflict("Inspect an uncertain task before previewing recovery.")
        evidence = await self.bridge.call("execution/inspect", {"executionId": task["executionId"]})
        if evidence.get("status") == "not_found":
            result = {
                "outcome": "not_found",
                "reason": "No runtime execution exists. Work was not re-submitted.",
            }
        else:
            result = await self.bridge.call(
                "agent/recover", {**self.recovery_params(task), "dryRun": True}
            )
        if "executable" in result:
            result = {
                "outcome": "planned" if result["executable"] else "blocked",
                "reason": result.get("reason"),
                "plans": [
                    {k: result[k] for k in ("runId", "status", "action", "executable", "reason")}
                ],
            }
        # Recovery evidence is data; only the explicit confirm endpoint can mutate execution.
        preview = {
            "handle": uid(),
            "result": {
                k: result[k]
                for k in ("outcome", "reason", "plans", "target", "candidates")
                if k in result
            },
        }
        self.store.set(f"preview:{command_id}", preview)
        return preview

    async def _control_result(self, command_id, method, params, action):
        if action in {"answer", "approve", "reject", "recover"}:
            await self._await_result(command_id, method, params)
        else:
            try:
                await self.bridge.call(method, params)
                self.store.event("control.accepted", {"commandId": command_id, "action": action})
                if action == "stop":
                    await self.inspect(command_id)
            except (RpcError, UncertainOutcome) as exc:
                self.mark_unknown(command_id, self.error_message(exc, 400))

    def snapshot(self):
        return {
            "conversationId": self.store.get("conversationId"),
            "generation": self.generation,
            "mode": self.config.mode,
            "error": self.error,
            "bridgeOnline": bool(self.bridge and self.bridge.process.returncode is None),
            "profile": self.selected["id"] if self.selected else None,
            "profiles": [
                {k: p.get(k) for k in ("id", "name", "description", "tools")} for p in self.profiles
            ],
            "tasks": self.store.tasks(),
            "turns": self.store.turns(),
            "cursor": self.store.cursor(),
            "voiceConfigured": bool(
                self.config.deepgram_key and self.config.openai_key and self.config.mode == "bridge"
            ),
        }

    async def close(self):
        if self.media:
            await self.media.close()
        if self.monitor:
            self.monitor.cancel()
            with suppress(asyncio.CancelledError):
                await self.monitor
        for job in list(self.jobs):
            job.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
        if self.bridge:
            await self.bridge.close()
        self.store.close()
