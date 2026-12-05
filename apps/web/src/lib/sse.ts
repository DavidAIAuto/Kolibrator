import { apiFetch } from "./api-client";

export interface SSEEvent {
  event: string;
  data: Record<string, unknown>;
}

/** Parse a text/event-stream response body into events. */
async function* readSSE(res: Response): AsyncGenerator<SSEEvent> {
  if (!res.body) return;
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const raw = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      let event = "message";
      let data = "";
      for (const line of raw.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7).trim();
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (!data && event === "message") continue; // comment / keep-alive frame
      try {
        yield { event, data: data ? JSON.parse(data) : {} };
      } catch {
        /* ignore malformed frame */
      }
    }
  }
}

/** POST + parse a text/event-stream body (EventSource cannot send auth headers). */
export async function* postSSE(path: string, body: unknown, signal?: AbortSignal): AsyncGenerator<SSEEvent> {
  const res = await apiFetch(path, { method: "POST", body: JSON.stringify(body), signal });
  yield* readSSE(res);
}

/** GET + parse a long-lived text/event-stream (e.g. the live alert feed). */
export async function* getSSE(path: string, signal?: AbortSignal): AsyncGenerator<SSEEvent> {
  const res = await apiFetch(path, { signal });
  if (!res.ok) throw new Error(`stream failed: ${res.status}`);
  yield* readSSE(res);
}
