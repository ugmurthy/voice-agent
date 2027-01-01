import type {
  PipecatClientOptions,
  RTVIEventCallbacks,
  Tracks,
} from "@pipecat-ai/client-js";

const participant = { id: "local", name: "", local: true };
type TrackCallback = (track: MediaStreamTrack, type: "audio") => void;

// SmallWebRTC sends these tracks directly. No Daily bootstrap, recorder, or
// audio worklet is needed; incoming audio plays through the page's audio element.
export class MicrophoneMediaManager {
  private options?: PipecatClientOptions;
  private callbacks: RTVIEventCallbacks = {};
  private stream?: MediaStream;
  private micEnabled = true;
  private deviceId = "";
  private request = 0;
  private onStarted?: TrackCallback;
  private onStopped?: TrackCallback;

  readonly supportsScreenShare = false;
  readonly mediaSupport = { mic: true, cam: false, screenShare: false };
  readonly selectedCam = {};
  readonly selectedSpeaker = {};
  readonly isCamEnabled = false;
  readonly isSharingScreen = false;
  selectedMic: MediaDeviceInfo | Record<string, never> = {};

  setClientOptions(options: PipecatClientOptions, override = false) {
    if (this.options && !override) return;
    this.options = options;
    this.callbacks = options.callbacks ?? {};
    this.micEnabled = options.enableMic ?? true;
  }

  registerTrackCallbacks(onStarted?: TrackCallback, onStopped?: TrackCallback) {
    this.onStarted = onStarted;
    this.onStopped = onStopped;
  }

  async initialize() {
    const request = ++this.request;
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: this.deviceId ? { deviceId: { exact: this.deviceId } } : true,
      video: false,
    });
    // A cancelled connection must not leave a late permission grant recording.
    if (request !== this.request) {
      stream.getTracks().forEach((track) => track.stop());
      throw new DOMException("Microphone connection cancelled", "AbortError");
    }
    const previous = this.stream;
    this.stream = stream;
    previous?.getTracks().forEach((track) => {
      track.stop();
      this.onStopped?.(track, "audio");
      this.callbacks.onTrackStopped?.(track, participant);
    });
    const track = stream.getAudioTracks()[0];
    track.enabled = this.micEnabled;
    this.onStarted?.(track, "audio");
    this.callbacks.onTrackStarted?.(track, participant);
    const mics = await this.getAllMics();
    const mic = mics.find((mic) => mic.deviceId === track.getSettings().deviceId);
    this.selectedMic = mic ?? {};
    this.callbacks.onAvailableMicsUpdated?.(mics);
    if (mic) this.callbacks.onMicUpdated?.(mic);
  }

  async connect() {
    if (!this.stream) await this.initialize();
  }

  async disconnect() {
    ++this.request;
    this.stream?.getTracks().forEach((track) => {
      track.stop();
      this.onStopped?.(track, "audio");
      this.callbacks.onTrackStopped?.(track, participant);
    });
    this.stream = undefined;
    this.selectedMic = {};
  }

  enableMic(enable: boolean) {
    this.micEnabled = enable;
    this.stream?.getAudioTracks().forEach((track) => {
      track.enabled = enable;
    });
  }

  get isMicEnabled() {
    return this.micEnabled;
  }

  tracks(): Tracks {
    return { local: { audio: this.stream?.getAudioTracks()[0] } };
  }

  async getAllMics() {
    const devices = await navigator.mediaDevices.enumerateDevices();
    return devices.filter((device) => device.kind === "audioinput");
  }

  async updateMic(deviceId: string) {
    this.deviceId = deviceId;
    await this.initialize();
  }

  // Required media-manager hooks for capabilities this audio-only UI does not use.
  setUserAudioCallback() {}
  async interruptBotAudio() {}
  bufferBotAudio() {
    return undefined;
  }
  async getAllCams() {
    return [];
  }
  async getAllSpeakers() {
    return [];
  }
  updateCam() {}
  updateSpeaker() {}
  enableCam() {}
  enableScreenShare() {}
}
