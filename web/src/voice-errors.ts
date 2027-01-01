export async function voiceErrorMessage(error: unknown): Promise<string> {
  // The SDK can reject with an HTTP Response, either directly or as a cause.
  const response = error instanceof Response
    ? error
    : error instanceof Error && error.cause instanceof Response
      ? error.cause
      : undefined;
  if (response) {
    let detail = response.statusText || "Voice connection request rejected";
    try {
      const body = await response.clone().json();
      if (typeof body?.detail === "string") detail = body.detail;
    } catch { /* Keep the status if the response is not JSON or was already read. */ }
    return `HTTP ${response.status}: ${detail}`;
  }
  if (error instanceof Error && error.message.trim()) return error.message;
  if (typeof error === "string" && error.trim()) return error;
  // onError receives an RTVI message rather than a JavaScript Error.
  if (error && typeof error === "object" && "data" in error) {
    const data = error.data;
    if (data && typeof data === "object") {
      for (const key of ["message", "error"] as const) {
        const value = (data as Record<string, unknown>)[key];
        if (typeof value === "string" && value.trim()) return value;
      }
    }
  }
  return "The browser did not provide error details; see the console";
}
