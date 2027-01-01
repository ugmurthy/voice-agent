import { PipecatClient } from "@pipecat-ai/client-js";
import { SmallWebRTCTransport } from "@pipecat-ai/small-webrtc-transport";
import { MicrophoneMediaManager } from "./microphone";
import { voiceErrorMessage } from "./voice-errors";
import "./style.css";

interface Pending {
  handle: string;
  kind: string;
  message: string;
  toolName?: string;
  input?: string;
}
interface Task {
  commandId: string;
  executionId: string;
  goal: string;
  status: string;
  note: string;
  pending?: Pending;
  output?: string;
  runId?: string;
}
interface Snapshot {
  csrf: string;
  generation: string;
  conversationId: string;
  mode: string;
  error?: string;
  bridgeOnline: boolean;
  profile?: string;
  voiceConfigured: boolean;
  voiceInstalled: boolean;
  profiles: {
    id: string;
    name: string;
    description: string;
    tools: string[];
  }[];
  tasks: Task[];
  turns: { id: string; role: string; text: string; created: string }[];
  cursor: number;
}
interface HostEvent {
  seq: number;
  kind: string;
  data: { toolName?: string; message?: string };
  created: string;
}
const $ = <T extends HTMLElement = HTMLElement>(id: string) =>
  document.getElementById(id) as T;
const escape = (value: unknown) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ]!,
  );
const time = (value: string) =>
  new Date(value).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });
let state: Snapshot | undefined;
let csrf = "";
let authenticated = false;
let refreshing: Promise<void> | null = null;
let events: HostEvent[] = [];
let eventCursor = 0;
let lastTurns = "",
  lastProfile = "",
  lastTask = "",
  lastInteraction = "";
let busy = false;
let voice: PipecatClient | null = null;
let voiceConnected = false,
  voiceBusy = false,
  micMuted = false;
let toastTimer: number;
const active = new Set([
  "recorded",
  "running",
  "waiting",
  "resolving",
  "stopping",
  "unknown",
]);
const currentTask = () => state?.tasks[0];

function toast(message: string) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => {
    $("toast").hidden = true;
  }, 7000);
}
class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}
async function api<T = unknown>(
  path: string,
  body?: unknown,
  method = body === undefined ? "GET" : "POST",
): Promise<T> {
  const response = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(65000),
  });
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401) {
      authenticated = false;
      $("unlock").hidden = false;
      if (!$<HTMLDialogElement>("unlock").open)
        $<HTMLDialogElement>("unlock").showModal();
    }
    throw new ApiError(
      typeof result.detail === "string"
        ? result.detail
        : "The server rejected this input.",
      response.status,
    );
  }
  return result;
}

function render() {
  if (!state) return;
  const task = currentTask(),
    running = !!task && active.has(task.status);
  $("connection").textContent = state.bridgeOnline
    ? "Server connected"
    : "Bridge offline";
  $("connection").classList.toggle("online", state.bridgeOnline);
  const notice =
    state.error ||
    (state.mode === "demo"
      ? "SIMULATOR · No files, models, or speech providers are accessed. Try “review the workspace”, “ask for approval”, or “ask for clarification”."
      : "");
  $("notice").hidden = !notice;
  $("notice").textContent = notice;
  const profileJson = JSON.stringify([state.profile, state.profiles]);
  if (profileJson !== lastProfile) {
    lastProfile = profileJson;
    $<HTMLSelectElement>("profile").innerHTML =
      '<option value="">Choose a read-only profile</option>' +
      state.profiles
        .map(
          (p) => `<option value="${escape(p.id)}">${escape(p.name)}</option>`,
        )
        .join("");
    $<HTMLSelectElement>("profile").value = state.profile || "";
    $<HTMLSelectElement>("profile").disabled = !!state.profile;
    const selected = state.profiles.find((p) => p.id === state!.profile);
    $("profile-description").textContent =
      selected?.description || "Select a profile to enable task controls.";
    $("tools").innerHTML = (selected?.tools || [])
      .map((t) => `<span>${escape(t)}</span>`)
      .join("");
  }
  $("setup-state").textContent =
    state.mode === "demo"
      ? "Simulator active. Live voice is intentionally disabled."
      : `Bridge ${state.bridgeOnline ? "online" : "offline"} · Voice packages ${state.voiceInstalled ? "installed" : "not installed"} · Speech credentials ${state.voiceConfigured ? "configured (not verified)" : "missing"}`;
  if (!voiceConnected && !voiceBusy) {
    $("connect").textContent = state.mode === "demo"
      ? "Voice disabled in simulator"
      : state.voiceConfigured ? "↗  Connect voice" : "Voice needs server setup";
    $("voice-status").textContent = state.voiceConfigured
      ? "Not connected"
      : "Text mode";
    $("voice-help").textContent =
      state.mode === "demo"
        ? "This workspace is simulated. Use the text controls below to try the flow."
        : state.voiceConfigured
          ? "Connect your microphone when you’re ready. Text always works."
          : "Add speech credentials on the server to enable voice. Text controls remain available.";
  }
  $("voice-privacy").textContent = state.mode === "demo"
    ? "Simulator only · No audio, files, or provider calls"
    : "Audio goes to Deepgram · No raw audio saved · Barge-in stops speech, not work";
  $<HTMLButtonElement>("connect").disabled =
    voiceBusy ||
    (!voiceConnected &&
      (!state.voiceConfigured || !state.profile || !state.voiceInstalled));
  $<HTMLButtonElement>("send").disabled =
    busy || !state.profile || running || !state.bridgeOnline;
  $("composer-help").textContent = running
    ? "A task is active. Use the task controls to adjust or stop it."
    : "Text input · Enter to send, Shift + Enter for a new line";
  $("retry").hidden = !sessionStorage.getItem("relay-pending");
  $("retry-control").hidden = !sessionStorage.getItem("relay-action");
  const turnJson = JSON.stringify(state.turns);
  if (turnJson !== lastTurns) {
    lastTurns = turnJson;
    $("turn-count").textContent = String(state.turns.length);
    $("transcript").innerHTML = state.turns.length
      ? state.turns
          .map(
            (t) =>
              `<article class="turn ${t.role === "user" ? "user" : "assistant"}"><span class="turn-avatar">${t.role === "user" ? "You" : "r"}</span><div><div class="turn-meta">${t.role === "user" ? "You" : "Relay"}<time>${escape(time(t.created))}</time></div><div class="turn-text">${escape(t.text)}</div></div></article>`,
          )
          .join("")
      : `<div class="empty-conversation"><span class="empty-mark">↗</span><div><strong>Make room for your next idea.</strong><p>${state.mode === "demo" ? "Type a request" : "Speak or type a request"}. Your conversation and task results appear here.</p></div></div>`;
    $("transcript").scrollTop = $("transcript").scrollHeight;
  }
  const taskJson = JSON.stringify(task);
  if (taskJson !== lastTask) {
    if (task?.status !== "unknown" || task?.commandId !== JSON.parse(lastTask || "null")?.commandId)
      $("recovery").innerHTML = "";
    lastTask = taskJson;
    const labels: Record<string, string> = {
      recorded: "Recorded",
      running: "In progress",
      waiting: "Needs you",
      succeeded: "Complete",
      cancelled: "Stopped",
      failed: "Failed",
      unknown: "Uncertain",
      resolving: "Continuing",
      stopping: "Stopping",
    };
    $("task-status").textContent = task
      ? labels[task.status] || task.status
      : "Idle";
    $("task").innerHTML = task
      ? `<p class="task-goal">${escape(task.goal)}</p><p class="task-note">${escape(task.note)}</p><p class="task-id">Execution ${escape(task.executionId.slice(0, 8))} · ${escape(task.runId ? "Run " + task.runId.slice(0, 8) : "Awaiting run identity")}</p>${task.output ? `<div class="task-result"><strong>↳ RESULT READY</strong><p>${escape(task.output)}</p></div>` : ""}`
      : '<div class="idle-task"><span>⌁</span><h3>Nothing in flight. Yet.</h3><p>Your next task will appear here.<br>One thing at a time, with full visibility.</p></div>';
    $("task-controls").hidden = !task;
    $("steer-form").hidden = task?.status !== "running" || !task?.runId;
    $<HTMLButtonElement>("stop").disabled =
      !running || task?.status === "stopping";
    $("preview").hidden = task?.status !== "unknown";
  }
  const p = task?.status === "waiting" ? task.pending : undefined;
  const interactionJson = JSON.stringify(p);
  if (interactionJson !== lastInteraction) {
    lastInteraction = interactionJson;
    $("interaction").hidden = !p;
    if (p) {
      $("interaction").innerHTML =
        `<h3>${p.kind === "approval" ? "Approval required" : "A quick clarification"}</h3><p>${escape(p.message)}</p>${p.toolName ? `<p>Operation: <strong>${escape(p.toolName)}</strong></p>` : ""}${p.input ? `<pre>${escape(p.input)}</pre>` : ""}${p.kind === "approval" ? '<div class="actions"><button id="approve" class="primary">Allow once</button><button id="reject" class="danger">Reject</button></div>' : '<form id="answer-form"><label class="sr-only" for="answer">Your clarification answer</label><textarea id="answer" maxlength="8000" required placeholder="Your answer…"></textarea><button class="primary" type="submit">Send answer ↗</button></form>'}`;
      if (p.kind === "approval") {
        $("approve").onclick = () =>
          void performControl("approve", { handle: p.handle });
        $("reject").onclick = () =>
          void performControl("reject", { handle: p.handle });
      } else {
        $("answer-form").onsubmit = (e) => {
          e.preventDefault();
          void performControl("answer", {
            handle: p.handle,
            message: $<HTMLTextAreaElement>("answer").value.trim(),
          });
        };
      }
    }
  }
}

function refresh(): Promise<void> {
  if (refreshing) return refreshing;
  refreshing = (async () => {
    state = await api<Snapshot>("/api/snapshot");
    csrf = state.csrf;
    if (sessionStorage.getItem("relay-conversation") !== state.conversationId) {
      eventCursor = 0;
      events = [];
      sessionStorage.setItem("relay-conversation", state.conversationId);
    }
    const batch = await api<{ events: HostEvent[] }>(
      `/api/events?after=${eventCursor}`,
    );
    if (batch.events.length) {
      eventCursor = batch.events.at(-1)!.seq;
      events = [...events, ...batch.events].slice(-40);
      $("events").innerHTML = [...events]
        .reverse()
        .map(
          (e) =>
            `<li>${escape(e.kind.replaceAll(".", " "))}${e.data.toolName ? " · " + escape(e.data.toolName) : ""}<time>${escape(time(e.created))}</time></li>`,
        )
        .join("");
      const speechError = batch.events.find((e) => e.kind === "speech.error");
      if (speechError) {
        toast(
          speechError.data.message ||
            "Voice failed. Text controls remain available.",
        );
        if (voice) void voice.disconnect().catch(() => {});
      }
    }
    render();
  })().finally(() => {
    refreshing = null;
  });
  return refreshing;
}

async function login(token: string) {
  try {
    const result = await api<{ csrf: string }>("/api/session", { token });
    csrf = result.csrf;
    authenticated = true;
    $<HTMLInputElement>("access-token").value = "";
    $<HTMLDialogElement>("unlock").close();
    await refresh();
  } catch (error) {
    $("login-error").textContent = (error as Error).message;
  }
}
$("login").onsubmit = (e) => {
  e.preventDefault();
  void login($<HTMLInputElement>("access-token").value);
};
$("demo-login").onclick = () => void login("");
$("unlock").addEventListener("cancel", (e) => e.preventDefault());
$("profile").onchange = async () => {
  try {
    await api("/api/profile", {
      profileId: $<HTMLSelectElement>("profile").value,
      generation: state!.generation,
    });
    await refresh();
  } catch (e) {
    toast((e as Error).message);
    lastProfile = "";
    render();
  }
};

async function send(retry = false) {
  if (busy || !state) return;
  let saved = sessionStorage.getItem("relay-pending");
  if (retry && !saved) return;
  const pending: { commandId: string; goal: string } = retry
    ? JSON.parse(saved!)
    : {
        commandId: crypto.randomUUID(),
        goal: $<HTMLTextAreaElement>("goal").value.trim(),
      };
  if (!pending.goal) return;
  if (saved && !retry) {
    toast("Resolve the uncertain submission with the safe retry button first.");
    return;
  }
  sessionStorage.setItem("relay-pending", JSON.stringify(pending));
  busy = true;
  render();
  try {
    await api("/api/commands", { ...pending, generation: state.generation });
    sessionStorage.removeItem("relay-pending");
    $<HTMLTextAreaElement>("goal").value = "";
    await refresh();
  } catch (error) {
    if (error instanceof ApiError && error.status >= 400 && error.status < 500)
      sessionStorage.removeItem("relay-pending");
    toast(
      (error as Error).message +
        " No new command ID will be submitted automatically.",
    );
  } finally {
    busy = false;
    render();
  }
}
$("composer").onsubmit = (e) => {
  e.preventDefault();
  void send();
};
$("goal").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    void send();
  }
};
$("retry").onclick = () => void send(true);

async function performControl(
  action: string,
  args: Record<string, string> = {},
  retry = false,
) {
  const task = currentTask();
  if (!task || busy) return;
  const saved = sessionStorage.getItem("relay-action");
  if (saved && !retry) {
    toast("Resolve the uncertain control with the safe retry button first.");
    return;
  }
  if (retry && !saved) return;
  const pending = retry ? JSON.parse(saved!) : {
    commandId: task.commandId,
    actionId: crypto.randomUUID(),
    action,
    ...args,
  };
  const { commandId, ...body } = pending;
  sessionStorage.setItem("relay-action", JSON.stringify(pending));
  busy = true;
  render();
  try {
    await api(`/api/tasks/${encodeURIComponent(commandId)}/control`, {
      ...body,
      generation: state!.generation,
    });
    sessionStorage.removeItem("relay-action");
    toast(
      pending.action === "stop"
        ? "Stop recorded. Waiting for runtime confirmation."
        : "Control recorded for dispatch.",
    );
    await refresh();
  } catch (e) {
    if (e instanceof ApiError && e.status >= 400 && e.status < 500)
      sessionStorage.removeItem("relay-action");
    toast((e as Error).message);
    await refresh().catch(() => {});
  } finally {
    busy = false;
    render();
  }
}
$("retry-control").onclick = () => void performControl("", {}, true);
$("stop").onclick = () => void performControl("stop");
$("inspect").onclick = async () => {
  try {
    await api(`/api/tasks/${currentTask()!.commandId}/inspect`, {});
    await refresh();
    toast("Runtime state refreshed.");
  } catch (e) {
    toast((e as Error).message);
  }
};
$("steer-form").onsubmit = (e) => {
  e.preventDefault();
  const message = $<HTMLTextAreaElement>("correction").value.trim();
  if (message) void performControl("steer", { message });
};
$("preview").onclick = async () => {
  try {
    const preview = await api<{ handle: string; result: { outcome: string } }>(
      `/api/tasks/${currentTask()!.commandId}/recovery-preview`,
      {},
    );
    $("recovery").innerHTML =
      `<pre>${escape(JSON.stringify(preview.result, null, 2))}</pre>${preview.result.outcome === "planned" ? '<button class="primary" id="recover-confirm">Confirm recovery</button>' : "<p>No safe recovery is offered. No work has been re-submitted.</p>"}`;
    if (preview.result.outcome === "planned")
      $("recover-confirm").onclick = () =>
        void performControl("recover", { handle: preview.handle });
  } catch (e) {
    toast((e as Error).message);
  }
};

function setVoice(connected: boolean) {
  voiceConnected = connected;
  $("connect").textContent = connected
    ? "Disconnect voice"
    : "↗  Connect voice";
  $("voice-status").textContent = connected ? "Connected" : "Not connected";
  $("voice-title").textContent = connected
    ? "You’re connected. Go ahead."
    : "A conversation, at your pace.";
  $("voice-orb").classList.toggle("listening", connected && !micMuted);
  $<HTMLButtonElement>("mute").disabled = !connected;
  $<HTMLButtonElement>("quiet").disabled = !connected;
  if (!connected) $("interim").textContent = "";
  render();
}
$("connect").onclick = async () => {
  voiceBusy = true;
  render();
  try {
    if (voiceConnected && voice) {
      await voice.disconnect();
      voice = null;
      setVoice(false);
      return;
    }
    const audio = $<HTMLAudioElement>("bot-audio");
    voice = new PipecatClient({
      transport: new SmallWebRTCTransport({ mediaManager: new MicrophoneMediaManager() }),
      enableCam: false,
      enableMic: true,
      callbacks: {
        onConnected: () => setVoice(true),
        onDisconnected: () => setVoice(false),
        onBotReady: () => {
          $("voice-help").textContent =
            "Speak naturally. Use “stop the task” to cancel work, or just interrupt to stop speech.";
        },
        onTrackStarted: (track, participant) => {
          if (track.kind === "audio" && !participant?.local) {
            audio.srcObject = new MediaStream([track]);
            void audio
              .play()
              .catch(() => toast("Allow audio playback in your browser."));
          }
        },
        onUserTranscript: (data) => {
          $("interim").textContent = data.final ? "" : data.text;
          if (data.final) void refresh().catch(() => {});
        },
        onError: (error) => {
          console.error("Voice connection failed:", error);
          void voiceErrorMessage(error).then((message) =>
            toast(`Voice unavailable: ${message}. Text controls remain available.`),
          );
          setVoice(false);
        },
      },
    });
    micMuted = false;
    $("mute").textContent = "Mute mic";
    await voice.connect({
      webrtcRequestParams: {
        endpoint: "/api/offer",
        headers: new Headers({ "X-CSRF-Token": csrf }),
      },
    });
  } catch (e) {
    console.error("Voice connection failed:", e);
    toast(
      `Voice unavailable: ${await voiceErrorMessage(e)}. Text controls remain available.`,
    );
    if (voice) await voice.disconnect().catch(() => {});
    setVoice(false);
  } finally {
    voiceBusy = false;
    render();
  }
};
$("mute").onclick = () => {
  micMuted = !micMuted;
  voice?.enableMic(!micMuted);
  $("mute").textContent = micMuted ? "Unmute mic" : "Mute mic";
  $("voice-orb").classList.toggle("listening", !micMuted && voiceConnected);
};
$("quiet").onclick = async () => {
  try {
    await api("/api/voice/quiet", {});
    toast("Speech interrupted. The task is unchanged.");
  } catch (e) {
    toast((e as Error).message);
  }
};

async function poll() {
  while (true) {
    if (authenticated && !document.hidden) {
      try {
        await refresh();
      } catch {
        $("connection").textContent = "Reconnecting…";
        $("connection").classList.remove("online");
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 1200));
  }
}
void (async () => {
  try {
    await refresh();
    authenticated = true;
  } catch {
    $<HTMLDialogElement>("unlock").showModal();
    try {
      const info = await api<{ demo: boolean }>("/api/session");
      $("demo-login").hidden = !info.demo;
    } catch {
      /* Offline state stays on the unlock screen. */
    }
  }
  void poll();
})();
