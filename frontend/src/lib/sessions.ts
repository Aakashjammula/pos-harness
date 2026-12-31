import { API_URL } from "./config";
import type { Approval, PendingPlan } from "./chatStream";
import type { ToolCall, TurnAttachment, Usage } from "./types";

export interface SessionSummary {
  id: string;
  folder: string | null;
  title: string | null;
  created_at: string;
  /** False when the chat's folder was deleted or moved: readable, not runnable. */
  folder_exists: boolean;
  /** Made in Desktop mode, which lists its own chats. */
  desktop?: boolean;
  /** Set when a scheduled task made this chat (one per run). */
  schedule_id?: number | null;
  /** A scheduled run's chat nobody has opened yet. */
  unread?: boolean;
}

/** Clears a scheduled run's unread dot. */
export async function markSessionRead(id: string): Promise<void> {
  await fetch(`${API_URL}/sessions/${id}/read`, { method: "POST" }).catch(() => {});
}

export async function fetchSessions(folder?: string | null): Promise<SessionSummary[]> {
  const url = folder ? `${API_URL}/sessions?folder=${encodeURIComponent(folder)}` : `${API_URL}/sessions`;
  const res = await fetch(url);
  if (!res.ok) throw new Error(`GET /sessions failed: ${res.status}`);
  return res.json();
}

export interface SessionSearchResult {
  id: string;
  title: string | null;
  folder: string | null;
  updated_at: string;
  match_type: "title" | "message";
  snippet: string;
}

export async function searchSessions(
  query: string,
  limit = 20,
  signal?: AbortSignal,
): Promise<SessionSearchResult[]> {
  const q = query.trim();
  if (!q) return [];
  const res = await fetch(
    `${API_URL}/sessions/search?q=${encodeURIComponent(q)}&limit=${encodeURIComponent(String(limit))}`,
    { signal },
  );
  if (!res.ok) throw new Error(`GET /sessions/search failed: ${res.status}`);
  const data: { results?: SessionSearchResult[] } = await res.json();
  return data.results ?? [];
}

export interface StoredTurn {
  id?: number;
  role: "user" | "assistant";
  text: string;
  model: string | null;
  finish_reason: string | null;
  reasoning_effort: string | null;
  usage: Usage | null;
  // Stored alongside usage rather than inside it -- the API returns them as
  // a sibling field.
  tool_calls: ToolCall[] | null;
  attachments?: TurnAttachment[];
  created_at: string;
  /** Your messages: ids of all its versions, this one included. */
  versions?: number[];
  can_edit?: boolean;
}

export async function fetchSession(
  id: string,
): Promise<{
  turns: StoredTurn[];
  pending_approval?: Approval | null;
  pending_plan?: PendingPlan | null;
  /** The sandbox picked for this chat: "on"/"off", or an older level name
   * (strict, local, packages, network, off) -- see normalizeSandbox. null = pos's default. */
  sandbox_level?: string | null;
  desktop?: boolean;
}> {
  const res = await fetch(`${API_URL}/sessions/${id}`);
  if (!res.ok) throw new Error(`GET /sessions/${id} failed: ${res.status}`);
  return res.json();
}

/** Whether a chat is answering now, and its newest turn. */
export async function fetchChatState(id: string): Promise<{ running: boolean; head: number | null }> {
  const res = await fetch(`${API_URL}/chat/state?thread_id=${encodeURIComponent(id)}`);
  if (!res.ok) throw new Error(`GET /chat/state failed: ${res.status}`);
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

/** Has a model name a chat from what was said in it; returns the name. */
export async function nameSession(id: string, model: string | null): Promise<string> {
  const res = await fetch(`${API_URL}/sessions/${id}/name`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model: model || null }),
  });
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error(typeof body?.detail === "string" ? body.detail : `Couldn't name the chat (HTTP ${res.status}).`);
  return body.title;
}

/** Shows another version of one of your messages; returns the chat as it
 * now reads, and whether the folder was put back as that version left it. */
export async function switchVersion(
  id: string,
  turnId: number,
): Promise<{ turns: StoredTurn[]; pending_approval?: Approval | null; pending_plan?: PendingPlan | null; files_restored: boolean }> {
  const res = await fetch(`${API_URL}/sessions/${id}/switch`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ turn_id: turnId }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(body?.detail || `Couldn't switch versions (HTTP ${res.status}).`);
  }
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
