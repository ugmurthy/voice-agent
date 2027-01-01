import { expect, test } from "bun:test";
import { voiceErrorMessage } from "../src/voice-errors";

test("voice failures preserve HTTP status and server details, including wrapped SDK responses", async () => {
  const response = Response.json({ detail: "CSRF token missing or stale" }, { status: 403 });
  expect(await voiceErrorMessage(response)).toBe("HTTP 403: CSRF token missing or stale");
  expect(await voiceErrorMessage(new Error("Offer failed", { cause: response })))
    .toBe("HTTP 403: CSRF token missing or stale");
  expect(await response.json()).toEqual({ detail: "CSRF token missing or stale" });
  expect(await voiceErrorMessage(new Response("Internal Server Error", { status: 500 })))
    .toBe("HTTP 500: Voice connection request rejected");
});

test("voice failures preserve strings, browser exceptions, and RTVI messages", async () => {
  expect(await voiceErrorMessage("Peer connection is not initialized"))
    .toBe("Peer connection is not initialized");
  expect(await voiceErrorMessage(new DOMException("Microphone denied", "NotAllowedError")))
    .toBe("Microphone denied");
  expect(await voiceErrorMessage({ data: { error: "Speech provider disconnected", fatal: true } }))
    .toBe("Speech provider disconnected");
  expect(await voiceErrorMessage({ data: { message: "Connection closed" } }))
    .toBe("Connection closed");
  for (const error of [undefined, null, {}, { data: {} }, "", new Error("")]) {
    expect(await voiceErrorMessage(error))
      .toBe("The browser did not provide error details; see the console");
  }
});
