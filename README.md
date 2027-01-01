<img src="web/public/assets/relay.svg" alt="Relay logo" width="96" height="96" />

# Relay

A local-first browser voice copilot for [AdaptiveAgent](https://github.com/ugmurthy/adaptiveAgent). Python owns the conversation ledger and Pipecat media session. AdaptiveAgent's existing headless desktop-bridge owns agent execution, tools, policy, and runtime persistence. No AdaptiveAgent changes or Tauri installation are required.

This pilot supports one user, one pinned read-only profile, one active task, and English speech. It includes text controls, progress inspection, corrections, explicit stopping, browser approvals, clarification answers, and conservative restart recovery. A separate simulator lets you try the workflow without credentials. It never substitutes for a broken real bridge.

## Try the simulator without keys

Requirements: Python 3.11–3.13, [uv](https://docs.astral.sh/uv/), and Bun 1.4.4 (pinned in `.bun-version` for lockfile compatibility). Run these commands from this repository:

```sh copy Copy Demo Commands
uv sync
bun install --cwd web --frozen-lockfile
bun run --cwd web build
VOICE_MODE=demo VOICE_DATA_DIR=.data/demo uv run voice-copilot
```

Open `http://localhost:7860` on that computer, click **Open simulated workspace**, and choose **Workspace reader**. Try “review the workspace”, “ask for approval”, or “ask for clarification”. The simulator does not read files or call any speech/model provider. Live voice is disabled in this mode. Stop a running task or reload the page to exercise the independent controls and saved conversation.

The server serves the built frontend and API from the same origin. Rebuild `web` after frontend edits. The `voice-copilot` entry point is intended to run from this checkout with `uv run`; the Python wheel alone does not bundle the frontend.

## Repeatable Amp orb setup

Amp runs the executable `.agents/setup` in a fresh orb. It uses the base orb's uv, selects Python 3.13.5 from `.python-version`, ensures Bun 1.4.4 from `.bun-version`, installs missing system dependencies including ffmpeg, installs both lockfiles including the voice extra, and builds the browser. It reuses matching tools and installs Bun under `~/.bun` when needed, persisting only its executable path for later shells. It does not create or overwrite `.env`, request credentials, download AdaptiveAgent, or start a server. Re-running it is safe. CI reads the same toolchain pins. The real-bridge integration test still needs the separate AdaptiveAgent checkout described below.

Start the declared preview from this checkout:

```sh copy Copy Orb Preview Commands
amp orb services ensure
```

Open the portal URL that Amp prints, click **Open simulated workspace**, and choose **Workspace reader**. `.amp/services.yaml` supervises the preview, derives the allowed origin from Amp's `PUBLIC_URL`, and keeps its data in `.data/orb-preview`, separate from local real-work data. The preview always uses the simulator, even if speech credentials exist. It preserves the simulator's documented restart limitations. To rebuild after frontend edits, run `bun run --cwd web build`; restart with `amp orb service restart relay` after server edits. No resume hook is needed because Amp supervises the service.

These files configure future orbs once they reach the Amp project's default branch. Local edits or a local commit alone do not activate setup for other threads. Generated portal manifests and all private data remain ignored by Git.

## Connect a real read-only workspace

1. Install ffmpeg and run `uv sync --extra voice`. The pinned speech stack is Pipecat 1.19.0, JavaScript client 1.20.0, and SmallWebRTC transport 1.12.1. The lockfiles pin transitive dependencies.
2. Supply a protocol **1.20** AdaptiveAgent desktop-bridge executable, or a Bun source command. Compatibility was exercised against AdaptiveAgent [3b71cd6](https://github.com/ugmurthy/adaptiveAgent/commit/3b71cd614412151b4a63e81b14043dcd8eb2ccba).
3. Copy `.env.example` to `.env` and edit it locally. Keep credentials out of Git and the browser. Set `AGENT_WORKSPACE` to a workspace you are willing to let the agent read, and `AGENT_SETTINGS_PATH` to the settings file you prepared.
4. In the settings file, set **both** `agent.configPath` and `agents.dirs` to absolute profile paths. SDK discovery needs a default profile before exact selection. Relative paths resolve against `AGENT_WORKSPACE`, not the settings-file directory. The example's relative paths work only when the workspace is this repository.
5. Keep `defaults.autoApproveAll: false`, `taskPreparation.mode: "never"`, and the `voice-reader` profile's tool list limited to `read_file`, `list_directory`, and `search_files`. Do not configure delegates. Set `AGENT_PROFILE_ID` to the intended profile ID.
6. Run `uv run voice-copilot`. Open `http://localhost:7860`, enter the local session token from `.data/access-token`, and select the profile. If you supplied `VOICE_ACCESS_TOKEN`, use that instead. Treat this token as a password; do not paste it into a chat or commit it.

The real bridge and text controls work without speech keys if the agent's model is configured. **Connect voice** needs `DEEPGRAM_API_KEY` and a conversational model key. The example uses **`MESH_API_KEY` for both the AdaptiveAgent profile (`provider: mesh`) and the voice conversational model**, with `VOICE_LLM_PROVIDER=mesh` and `VOICE_LLM_MODEL=openai/gpt-4.1-mini`. Neither `OPENROUTER_API_KEY` nor `OPENAI_API_KEY` is needed for this setup. Mesh does not replace Deepgram transcription or speech playback; your Deepgram credits do not cover conversational/agent model calls, hosting, or TURN relay traffic.

When `VOICE_LLM_PROVIDER` is unset, a nonempty `MESH_API_KEY` selects Mesh automatically; otherwise the voice LLM uses direct OpenAI. Set `VOICE_LLM_PROVIDER=openai`, `OPENAI_API_KEY`, and `VOICE_LLM_MODEL=gpt-4.1-mini` to keep direct OpenAI voice requests even when a Mesh key is present. Explicit provider selection never falls back to another provider's key. The model defaults to `openai/gpt-4.1-mini` for Mesh and `gpt-4.1-mini` for direct OpenAI when `VOICE_LLM_MODEL` is unset. The AdaptiveAgent profile selects its provider independently; existing custom profiles are unchanged.

The media path uses Deepgram Flux STT with native turn detection, speculative/eager turns disabled, a conversational model over an OpenAI-compatible API, and streaming Aura-2 Helena TTS. Mesh requests use `https://api.meshapi.ai/v1` with the same `X-Mesh-Version: 2026-09` header as AdaptiveAgent. It retains no raw audio. Microphone audio and spoken-response text go to Deepgram; conversation context goes to the selected Mesh or OpenAI provider; agent context and allowed tool results go to the agent's configured provider. Provider retention is governed by your provider agreements. Flux TTS is not required.

### Run the reference bridge from source

In a **separate AdaptiveAgent checkout** at the revision above, install and build its gateway package dependencies:

```sh copy Copy Bridge Build Commands
bun install --frozen-lockfile
bun run --cwd packages/gateway-protocol build
bun run --cwd packages/gateway-client build
bun run --cwd packages/capability-gateway build
```

Set `AGENT_BRIDGE_COMMAND` to `bun run /absolute/path/to/adaptiveAgent/packages/desktop-bridge/src/main.ts`. Alternatively, build its compiled binary with `bun run --cwd packages/desktop-bridge compile`, and point to that executable. The subprocess inherits server environment credentials. It is private newline-delimited stdin/stdout JSON-RPC, not an HTTP endpoint.

## Receipts, speech, and task state are separate

- A task submission returns a durable **recorded for dispatch** receipt immediately. A supervised job awaits `agent/run` outside the media pipeline. Only runtime evidence establishes acceptance, progress, or success.
- A finalized user turn commits before a voice function can dispatch. Repeated function calls in that turn reuse one command slot. Synthetic result narration has no tools or task-control authority. New connections rebuild bounded context without replaying historical function calls.
- Barge-in and **Quiet playback** interrupt speech only. **Stop task** requests cooperative cancellation and cannot undo earlier effects. Disconnecting voice or closing the browser leaves work active while the server stays alive.
- Browser decisions target the pending interaction's actual run, approval ID, host handle, and current controller generation. Voice cannot approve tools. Approval resolution already resumes execution where appropriate; the host does not resume twice.
- Stable command/action IDs return the existing receipt for identical payloads and reject changed payloads. The browser retains an uncertain submission or control in session storage and offers an explicit same-ID retry. It never automatically creates a replacement command.
- Python SQLite stores conversation IDs, finalized turns, receipts, task links, host event cursors, and speech-delivery uncertainty. AdaptiveAgent has a separate durable runtime SQLite file. A runtime session ID is not chat history. Output audio does not prove a person heard it.

### Recover conservatively after a server restart

Keep the same `VOICE_DATA_DIR`, workspace, settings, and profile. A restart changes the controller generation and invalidates old UI controls. Commands that may have been dispatched become **Uncertain**; the server never silently resubmits them.

Use **Check progress** to inspect the known execution and replay runtime events. If the result already exists, it appears without another task/model invocation. If it remains uncertain, use **Preview recovery**. Only a runtime `planned` outcome exposes **Confirm recovery**. Blocked, busy, ambiguous, or missing outcomes stay unresolved. Wait for active runtime leases to expire if a crashed worker still holds one, then inspect again. Recovery is not an exactly-once guarantee for external effects.

The simulator's runtime is intentionally memory-only. After restarting it, the Python conversation survives, but simulated runtime inspection reports `not_found`; no safe recovery is offered. This is distinct from the real runtime's persistent SQLite behavior.

## Keep the pilot local

The default listener is loopback-only. Host and mutation Origin must exactly match `VOICE_ORIGIN`; browser sessions use an HttpOnly SameSite cookie and CSRF token. API requests, frames, queues, transcripts, and context projections have size bounds. The browser exposes typed allowlisted controls, never a raw RPC proxy, CLI execution, arbitrary settings writes, or deletion. Discovery passes back the exact profile fingerprint and refuses a changed profile during recovery.

Run one application process per data directory. The read-only allowlist reduces mutation risk; **it is not a filesystem or tenant sandbox**. Do not place secrets in an agent-readable workspace. Custom SDK tools, symlinks, external controllers, or a changed AdaptiveAgent implementation need separate security review. Store `.env` and the private data directory outside shared/synced folders and back up both SQLite stores together when stopped. Conversations and tool results persist on disk; this pilot has no retention/deletion UI.

Changing `PORT` also requires a matching `VOICE_ORIGIN`. Bind a non-loopback host only in an isolated development environment. A hosted product additionally needs user authentication, per-workspace workers and credentials, process/filesystem isolation, TLS, and reachable ICE/STUN/TURN media networking. An HTTPS proxy alone does not make WebRTC work, and a hosted worker cannot read your laptop's files. `VOICE_ICE_SERVERS` configures the server-side ICE list only; hosted client ICE credentials and ephemeral TURN issuance are not implemented. The supplied browser preview is suitable for simulation, not a public real-task deployment.

## Verification and remaining live checks

```sh copy Copy Test Commands
uv sync --extra voice
uv run ruff check voice_agent tests
uv run pytest -q
bun run --cwd web build
```

The default tests exercise the subprocess simulator, HTTP authentication/origin/CSRF and size limits, duplicate/lost receipts, out-of-order RPC replies, stderr/notification floods, targeted interactions, late-reply and inspection races, stopping, restart uncertainty, and offline Pipecat frame authorization/construction. Speech-specific tests skip without the voice extra.

An opt-in integration test starts the **real AdaptiveAgent bridge**, core runtime, SQLite persistence, and `read_file` tool against a local scripted streaming model endpoint. It verifies actual file contents, two model requests for the initial task, and reconciliation after restart without another request. It also drops a completed task's receipt, verifies that preview/inspection do not rerun it, then interrupts an in-flight model request and completes explicit same-run recovery after a controller restart. It does not contact a live model provider. After building the reference dependency, run:

```sh copy Copy Real Bridge Test
ADAPTIVE_AGENT_BRIDGE_COMMAND='bun run /absolute/path/to/adaptiveAgent/packages/desktop-bridge/src/main.ts' uv run pytest -q tests/test_adaptive_bridge.py
```

Offline tests verify Mesh/OpenAI credential selection, streamed conversational requests with voice tools, and the real bridge against a scripted local model endpoint. Live Mesh/Deepgram/OpenAI speech has not been verified. Before relying on voice, test microphone permissions, real Flux transcription, Aura-2 playback, barge-in, explicit stop, audio disconnect/reconnect during a task, names and file paths, and end-of-turn-to-first-audio latency on your actual machine. Verify Deepgram model/credit eligibility and provider billing. Hosted NAT traversal, real-account speech quality/latency, and production isolation remain unverified. Offline fixtures and browser simulation do not prove these properties.
