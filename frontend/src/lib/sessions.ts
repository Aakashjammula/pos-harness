import { API_URL } from "./config";
import type { Approval, PendingPlan } from "./chatStream";
import type { ToolCall, Usage } from "./types";

export interface SessionSummary {
  id: string;
  folder: string | null;
  title: string | null;
  created_at: string;
  /** False when the chat's folder was deleted or moved: readable, not runnable. */
  folder_exists: boolean;
}

export async function fetchSessions(folder?: string | null): Promise<SessionSummary[]> {
  const url = folder ? `${API_URL}/sessions?folder=${encodeURIComponent(folder)}` : `${API_URL}/sessions`;
  const res = await fetch(url);
  if (!res.ok) throw new Error(`GET /sessions failed: ${res.status}`);
  return res.json();
}

export interface StoredTurn {
  role: "user" | "assistant";
  text: string;
  model: string | null;
  finish_reason: string | null;
  reasoning_effort: string | null;
  usage: Usage | null;
  // Stored alongside usage rather than inside it -- the API returns them as
  // a sibling field.
  tool_calls: ToolCall[] | null;
  created_at: string;
}

export async function fetchSession(
  id: string,
): Promise<{ turns: StoredTurn[]; pending_approval?: Approval | null; pending_plan?: PendingPlan | null }> {
  const res = await fetch(`${API_URL}/sessions/${id}`);
  if (!res.ok) throw new Error(`GET /sessions/${id} failed: ${res.status}`);
  return res.json();
}

export async function deleteSession(id: string): Promise<void> {
  const res = await fetch(`${API_URL}/sessions/${id}`, { method: "DELETE" });
  if (!res.ok) throw new Error(`DELETE /sessions/${id} failed: ${res.status}`);
}

/** Recreates a chat's folder (empty) at the path stored for it. */
export async function recreateFolder(id: string): Promise<{ folder: string }> {
  const res = await fetch(`${API_URL}/sessions/${id}/recreate-folder`, { method: "POST" });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(body?.detail || `Couldn't recreate the folder (HTTP ${res.status}).`);
  }
  return res.json();
}

/** Renames a chat; the server trims it and allows 1-100 characters. */
export async function renameSession(id: string, title: string): Promise<{ id: string; title: string }> {
  const res = await fetch(`${API_URL}/sessions/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  if (!res.ok) throw new Error(`Couldn't rename the chat (HTTP ${res.status}).`);
  return res.json();
}

/** Puts the chat's folder back as it was in `snapshot` (before a reply). */
export async function restoreSnapshot(id: string, snapshot: string): Promise<void> {
  const res = await fetch(`${API_URL}/sessions/${id}/restore`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ snapshot }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(body?.detail || `Couldn't undo (HTTP ${res.status}).`);
  }
}
