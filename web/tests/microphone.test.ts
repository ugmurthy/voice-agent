import { afterEach, expect, test } from "bun:test";
import { MicrophoneMediaManager } from "../src/microphone";

const originalNavigator = Object.getOwnPropertyDescriptor(globalThis, "navigator");

afterEach(() => {
  if (originalNavigator) Object.defineProperty(globalThis, "navigator", originalNavigator);
  else Reflect.deleteProperty(globalThis, "navigator");
});

function mediaFixture(getUserMedia?: (constraints: MediaStreamConstraints) => Promise<MediaStream>) {
  const track = {
    kind: "audio", enabled: true, readyState: "live",
    stop() { this.readyState = "ended"; },
    getSettings() { return { deviceId: "microphone-2" }; },
  };
  const stream = {
    getTracks: () => [track],
    getAudioTracks: () => [track],
  } as unknown as MediaStream;
  const requests: MediaStreamConstraints[] = [];
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: {
      mediaDevices: {
        getUserMedia: getUserMedia ?? (async (constraints: MediaStreamConstraints) => {
          requests.push(constraints);
          return stream;
        }),
        enumerateDevices: async () => [
          { kind: "audioinput", deviceId: "microphone-1" },
          { kind: "audioinput", deviceId: "microphone-2" },
          { kind: "videoinput", deviceId: "camera-1" },
        ],
      },
    },
  });
  return { track, stream, requests };
}

test("audio-only capture exposes the selected mic, mutes its track, and releases it on disconnect", async () => {
  const { track, requests } = mediaFixture();
  const media = new MicrophoneMediaManager();
  await media.initialize();
  await media.connect();
  expect(requests).toEqual([{ audio: true, video: false }]);
  expect(media.tracks().local.audio).toBe(track);
  expect(media.selectedMic.deviceId).toBe("microphone-2");
  expect(media.tracks().local.video).toBeUndefined();
  media.enableMic(false);
  expect(track.enabled).toBe(false);
  media.enableMic(true);
  expect(track.enabled).toBe(true);
  await media.disconnect();
  expect(track.readyState).toBe("ended");
  expect(media.tracks().local.audio).toBeUndefined();
});

test("disconnect releases a microphone granted after the connection was cancelled", async () => {
  let grant!: (stream: MediaStream) => void;
  const permission = new Promise<MediaStream>((resolve) => { grant = resolve; });
  const { track, stream } = mediaFixture(() => permission);
  const media = new MicrophoneMediaManager();
  const starting = media.initialize();
  const rejected = starting.catch((error) => error);
  await media.disconnect();
  grant(stream);
  expect(await rejected).toMatchObject({ name: "AbortError" });
  expect(track.readyState).toBe("ended");
  expect(media.tracks().local.audio).toBeUndefined();
});

test("permission denial reaches the caller and permits a later retry", async () => {
  mediaFixture(async () => { throw new DOMException("Microphone denied", "NotAllowedError"); });
  const media = new MicrophoneMediaManager();
  await expect(media.initialize()).rejects.toMatchObject({ name: "NotAllowedError" });
  expect(media.tracks().local.audio).toBeUndefined();
  const { track } = mediaFixture();
  await media.initialize();
  expect(media.tracks().local.audio).toBe(track);
  await media.disconnect();
  expect(track.readyState).toBe("ended");
});
