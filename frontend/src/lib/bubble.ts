import { API_URL } from "./config";
import type { PermissionMode } from "./modes";

export interface BubbleState {
  running: boolean;
  /** The user closed it, and nothing new was asked since. */
  closed: boolean;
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
/** Opens the bubble on a chat; `working`: pos is answering there now. */
export const startBubble = (model: string | null, permissionMode: PermissionMode, threadId: string | null, working: boolean) =>
  call<{ running: boolean }>("POST", "/start", {
    model,
    permission_mode: permissionMode,
    working,
    ...(threadId ? { thread_id: threadId } : {}),
  });
/** Closes the bubble for now, not as its ×: it still opens the next time the
 * user leaves the page. */
export const hideBubble = () => call<{ stopped: boolean }>("POST", "/hide");
