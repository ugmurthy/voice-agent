"""Explicitly simulated bridge, never used as fallback for a failing real bridge."""

import asyncio
import json
import sys

from voice_agent.bridge import REQUIRED


class Simulator:
    def __init__(self):
        self.runs = {}
        self.seq = 0

    def emit(self, run_id, kind, payload):
        self.seq += 1
        event = {
            "id": f"sim-{self.seq}",
            "seq": self.seq,
            "runId": run_id,
            "type": kind,
            "payload": payload,
            "schemaVersion": 1,
        }
        self.runs[run_id]["events"].append(event)
        print(json.dumps({"jsonrpc": "2.0", "method": "agent/event", "params": event}), flush=True)

    async def call(self, method, p):
        if method == "initialize":
            return {"protocolVersion": "1.20", "capabilities": {"methods": sorted(REQUIRED)}}
        if method == "agents/list":
            return {
                "agents": [
                    {
                        "id": "demo-reader",
                        "name": "Workspace reader",
                        "description": "Simulated read-only agent. No files or models are accessed.",
                        "configPath": "/simulated/reader.json",
                        "configurationFingerprint": "demo-v1",
                        "validationState": "valid",
                        "active": True,
                        "archived": False,
                        "invocationModes": ["run"],
                        "tools": ["read_file", "list_directory"],
                        "delegates": [],
                    }
                ],
                "diagnostics": [],
            }
        if method == "runtime/initialize":
            return {"initialized": True}
        if method == "agent/run":
            ident = p["executionId"]
            run = {"id": ident, "status": "running", "goal": p["goal"], "events": []}
            self.runs[ident] = run
            self.emit(ident, "run.started", {})
            await asyncio.sleep(1)
            self.emit(ident, "step.started", {"toolName": "list_directory"})
            if "approval" in p["goal"].lower():
                run.update(status="awaiting_approval", approvalId=f"approve-{ident}")
                self.emit(
                    ident,
                    "approval.requested",
                    {
                        "approvalId": run["approvalId"],
                        "toolName": "read_file",
                        "input": {"path": "README.md"},
                    },
                )
                return {
                    "executionId": ident,
                    "status": "approval_requested",
                    "finalRunId": ident,
                    "result": {
                        "status": "approval_requested",
                        "runId": ident,
                        "approvalId": run["approvalId"],
                        "toolName": "read_file",
                        "message": "Allow the simulated read of README.md?",
                    },
                }
            if "clarif" in p["goal"].lower():
                run["status"] = "clarification_requested"
                self.emit(
                    ident, "clarification.requested", {"message": "Which folder should I review?"}
                )
                return {
                    "status": "clarification_requested",
                    "runId": ident,
                    "message": "Which folder should I review?",
                }
            await asyncio.sleep(3)
            if run["status"] == "cancelled":
                return {
                    "status": "failure",
                    "runId": ident,
                    "code": "INTERRUPTED",
                    "error": "Task stopped by you.",
                }
            return self.complete(ident)
        if method == "execution/inspect":
            ident = p["executionId"]
            return {
                "executionId": ident,
                "finalRunId": ident,
                "status": self.runs.get(ident, {}).get("status", "not_found"),
            }
        if method in {"run/inspect", "run/replay"}:
            run = self.runs.get(p["runId"])
            return {"run": run, "events": run["events"] if run else []}
        if method == "execution/interrupt":
            ident = p["executionId"]
            self.runs[ident]["status"] = "cancelled"
            self.emit(ident, "run.interrupted", {})
            return {"interrupted": True}
        if method == "run/steer":
            self.emit(p["runId"], "run.steered", {"message": p["message"]})
            return {"accepted": True}
        if method.startswith("interaction/"):
            ident = p["runId"]
            if p.get("approved") is False:
                self.runs[ident]["status"] = "failed"
                return {"status": "failure", "runId": ident, "error": "Approval rejected"}
            self.runs[ident]["status"] = "running"
            await asyncio.sleep(1)
            return self.complete(ident)
        if method == "agent/recover":
            return {"outcome": "not_found", "reason": "Simulator state is not durable."}
        raise ValueError(f"Unsupported simulated method {method}")

    def complete(self, ident):
        output = (
            "Simulated review complete. The browser, durable ledger, and bridge controls are "
            "connected. This is a demo result; no workspace files were read. "
            "Configure AdaptiveAgent and provider credentials to run real work."
        )
        self.runs[ident].update(status="succeeded", result=output)
        self.emit(ident, "run.completed", {"output": output})
        return {
            "executionId": ident,
            "status": "success",
            "finalRunId": ident,
            "result": {"status": "success", "runId": ident, "output": output},
        }


async def main():
    simulator = Simulator()
    jobs = set()

    async def handle(request):
        try:
            result = await simulator.call(request["method"], request.get("params", {}))
            message = {"result": result}
        except Exception as exc:
            message = {"error": {"code": -32011, "message": str(exc)}}
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], **message}), flush=True)

    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await asyncio.get_running_loop().connect_read_pipe(lambda: protocol, sys.stdin)
    while line := await reader.readline():
        job = asyncio.create_task(handle(json.loads(line)))
        jobs.add(job)
        job.add_done_callback(jobs.discard)
    await asyncio.gather(*jobs)


if __name__ == "__main__":
    asyncio.run(main())
