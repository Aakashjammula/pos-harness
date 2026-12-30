import { API_URL } from "./config";
import type { PermissionMode } from "./modes";

export interface BubbleState {
  running: boolean;
  /** Why the bubble can't open on this computer, or null. */
  unavailable: string | null;
}

async function call<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_URL}/bubble${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  if (!res.ok) {
    const detail = await res.json().then((d) => d?.detail, () => null);
    throw new Error(typeof detail === "string" ? detail : `Request failed (HTTP ${res.status}).`);
  }
  return res.json();
}

export const fetchBubble = () => call<BubbleState>("GET", "");
export const startBubble = (model: string | null, permissionMode: PermissionMode, threadId?: string | null) =>
  call<{ running: boolean }>("POST", "/start", {
    model,
    permission_mode: permissionMode,
    ...(threadId ? { thread_id: threadId } : {}),
  });
export const stopBubble = () => call<{ stopped: boolean }>("POST", "/stop");
