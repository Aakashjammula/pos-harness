import { API_URL } from "./config";
import type { ToolCall, TurnAttachment, Usage } from "./types";

export interface ChatDone {
  text: string;
  model: string | null;
  finish_reason: string | null;
  reasoning_effort: string;
  usage: Usage;
  tool_calls: ToolCall[];
  /** Set when the reply paused for the user's approval of a tool call. */
  approval?: Approval | null;
  /** Set when plan mode submitted a plan for the user to approve. */
  plan?: PendingPlan | null;
}

export interface PendingPlan {
  feature_id: string;
  title: string;
}

export interface Approval {
  tool: string;
  args: Record<string, unknown>;
  /** How many calls in this batch wait on the one answer. */
  count: number;
  /** Every call the answer covers. */
  items?: { tool: string; args: Record<string, unknown> }[];
}

export interface Resume {
  decision?: "approve" | "reject";
  always?: boolean;
  /** An answer to a plan card instead of a tool approval. */
  plan?: "approve_auto" | "approve_manual" | "revise";
  feedback?: string;
}

export interface ChatHandlers {
  onSession: (id: string) => void;
  onToken: (text: string) => void;
  onReasoning: (text: string) => void;
  onActivity: (id: string, tool: string, args: Record<string, unknown>) => void;
  onActivityResult: (id: string, result: string) => void;
  /** A call's arguments still streaming in: `path` once readable. */
  onActivityProgress: (id: string, tool: string, path: string | null, chars: number) => void;
  onDone: (d: ChatDone) => void;
  /** Your message was stored: its id, its versions', and whether the server
   * will take an edit of it. Sent again once the reply has ended, when a new
   * chat's first message has become editable (or stayed not). */
  onTurn?: (id: number, versions: number[], canEdit?: boolean) => void;
  /** `usage` is the turn's totals re-stated to include the title call,
   * which is billed but happens after `done`. Null when titling produced
   * nothing. */
  onTitle: (title: string | null, usage: Usage | null) => void;
  /** `code` is set for errors the UI acts on, e.g. "folder_missing". */
  onError: (message: string, code?: string) => void;
}

export interface ChatRequest {
  message: string;
  thread_id: string | null;
  folder: string | null;
  reasoning_effort: string;
  model: string | null;
  resume?: Resume;
  /** Images for a vision model: base64 data without the data: prefix. */
  images?: ImageAttachment[];
  /** Uploaded document attachments saved in data/uploads/<thread_id>/. */
  attachments?: TurnAttachment[];
  permission_mode?: "manual" | "auto" | "full" | "plan";
  /** The chat's sandbox level; left out, the chat keeps its saved one. */
  sandbox_level?: SandboxLevel;
  /** Sent as a new version of this earlier message (Edit or Retry). */
  edit_of?: number;
  /** General Chat mode (no project folder required). */
  chat_mode?: boolean;
  /** Desktop mode: chat mode, set up to use the apps on this computer. */
  desktop_mode?: boolean;
  /** Untrusted folder: skip repo AGENTS.md, enforce Manual + Offline. */
  restricted?: boolean;
  /** Optional Chat Mode project id. */
  project_id?: string | null;
  /** True when this turn came from hands-free voice mode. */
  voice?: boolean;
  /** Optional client-measured voice turn timings. */
  voice_timing?: { speech_end_to_send_ms?: number };
}

/** The sandbox levels a chat can pick. `off` is only ever set in pos's .env. */
export type SandboxLevel = "strict" | "local" | "packages" | "network";

export interface ImageAttachment {
  name: string;
  mime: string;
  data: string;
}

/** Parse one SSE block ("event: x\ndata: {...}") into its name and JSON data.
 * Returns null for comments and blocks with no event/data. */
export function parseSseBlock(block: string): { event: string; data: unknown } | null {
  const event = /^event: (.+)$/m.exec(block)?.[1];
  const data = /^data: (.*)$/m.exec(block)?.[1];
  if (!event || data === undefined) return null;
  try {
    return { event, data: JSON.parse(data) };
  } catch {
    return null; // a malformed block shouldn't kill the whole stream
  }
}

function dispatch(event: string, d: Record<string, unknown>, h: ChatHandlers): void {
  if (event === "session") h.onSession(d.id as string);
  else if (event === "token") h.onToken(d.text as string);
  else if (event === "reasoning") h.onReasoning(d.text as string);
  else if (event === "activity")
    h.onActivity(d.id as string, d.tool as string, (d.args as Record<string, unknown>) ?? {});
  else if (event === "activity_progress")
    h.onActivityProgress(d.id as string, d.tool as string, (d.path as string) ?? null, (d.chars as number) ?? 0);
  else if (event === "activity_result") h.onActivityResult(d.id as string, (d.result as string) ?? "");
  else if (event === "done") h.onDone(d as unknown as ChatDone);
  else if (event === "turn") h.onTurn?.(d.id as number, (d.versions as number[]) ?? [], d.can_edit as boolean | undefined);
  else if (event === "title") h.onTitle((d.title as string) ?? null, (d.usage as Usage) ?? null);
  else if (event === "error") h.onError((d.message as string) || "Something went wrong.", (d.code as string) || undefined);
}

/**
 * Ask the server to stop a reply mid-way. The reply's own stream then ends
 * with its usual `done` (finish_reason "stopped"), so keep reading it: that
 * is what carries the partial text and its usage.
 */
export async function stopChat(threadId: string): Promise<void> {
  await fetch(`${API_URL}/chat/stop`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ thread_id: threadId }),
  });
}

/**
 * POST a message and stream the reply from POST /chat/stream.
 *
 * Problems found before streaming starts arrive as an ordinary HTTP error and
 * are reported through `onError`; failures after that arrive as `error` events.
 * Aborting `signal` stops the request.
 */
export async function streamChat(body: ChatRequest, handlers: ChatHandlers, signal: AbortSignal): Promise<void> {
  const res = await fetch(`${API_URL}/chat/stream`, {
    method: "POST",
    signal,
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
  });
  if (!res.ok || !res.body) {
    let detail = `Request failed (HTTP ${res.status}).`;
    try {
      detail = (await res.json()).detail || detail;
    } catch {
      // not JSON: keep the generic message
    }
    handlers.onError(detail);
    return;
  }

  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let sep = buffer.indexOf("\n\n");
    while (sep >= 0) {
      const parsed = parseSseBlock(buffer.slice(0, sep));
      buffer = buffer.slice(sep + 2);
      if (parsed) dispatch(parsed.event, parsed.data as Record<string, unknown>, handlers);
      sep = buffer.indexOf("\n\n");
    }
  }
}
