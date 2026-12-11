import { API_URL } from "./config";

export type SlashCommandId = "compact" | "init" | "memory" | "doctor" | "clear";

export interface SlashCommand {
  name: string;
  command: SlashCommandId;
  args?: string;
  description: string;
}

export const SLASH_COMMANDS: SlashCommand[] = [
  {
    name: "/compact",
    command: "compact",
    args: "[focus]",
    description: "Summarize earlier messages in this chat to free up context",
  },
  {
    name: "/init",
    command: "init",
    description: "Scan the project and generate an AGENTS.md guide",
  },
  {
    name: "/memory",
    command: "memory",
    description: "View and edit global or project AGENTS.md memory",
  },
  {
    name: "/doctor",
    command: "doctor",
    description: "Run diagnostics on model, sandbox, folder trust, MCP, and skills",
  },
  {
    name: "/clear",
    command: "clear",
    description: "Start a fresh chat in the current folder",
  },
];

export interface DoctorProviderSummary {
  id: string;
  name: string;
  configured: boolean;
  local: boolean;
  enabled: boolean;
}

export interface DoctorSandboxInfo {
  available: boolean;
  reason: string | null;
  level?: string;
  network?: string;
}

export interface DoctorFolderInfo {
  path: string;
  exists: boolean;
  trusted: boolean;
  risks: string[];
}

export interface DoctorReport {
  model: string;
  providers: DoctorProviderSummary[];
  sandbox: DoctorSandboxInfo;
  folder: DoctorFolderInfo | null;
  mcp: { total: number; enabled: number };
  skills: { count: number; dirs: string[] };
  database: { path: string; size_bytes: number };
}

export type MemoryScope = "global" | "project";

export interface MemoryPayload {
  global_path: string;
  global_content: string;
  project_path: string | null;
  project_content: string;
  project_allowed: boolean;
}

export interface SaveMemoryResult {
  saved: boolean;
  path: string;
  bytes: number;
}

export interface CompactResult {
  compacted: boolean;
  reason?: string;
  tokens_before?: number;
  tokens_after?: number;
  saved_tokens?: number;
  messages_compacted?: number;
  /** False when the model couldn't write the notes and automatic ones were used. */
  summarized?: boolean;
}

async function parseError(res: Response, fallback: string): Promise<string> {
  const err = await res.json().catch(() => ({}));
  return typeof err?.detail === "string" ? err.detail : `${fallback}: ${res.status}`;
}

export async function runDoctor(folder?: string | null, model?: string | null): Promise<DoctorReport> {
  const params = new URLSearchParams();
  if (folder) params.set("folder", folder);
  if (model) params.set("model", model);
  const qs = params.toString();
  const res = await fetch(`${API_URL}/commands/doctor${qs ? `?${qs}` : ""}`);
  if (!res.ok) throw new Error(await parseError(res, "GET /commands/doctor failed"));
  return res.json();
}

export async function getMemory(folder?: string | null): Promise<MemoryPayload> {
  const params = new URLSearchParams();
  if (folder) params.set("folder", folder);
  const qs = params.toString();
  const res = await fetch(`${API_URL}/commands/memory${qs ? `?${qs}` : ""}`);
  if (!res.ok) throw new Error(await parseError(res, "GET /commands/memory failed"));
  return res.json();
}

export async function saveMemory(
  scope: MemoryScope,
  content: string,
  folder?: string | null,
): Promise<SaveMemoryResult> {
  const res = await fetch(`${API_URL}/commands/memory`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scope, content, folder: folder ?? undefined }),
  });
  if (!res.ok) throw new Error(await parseError(res, "POST /commands/memory failed"));
  return res.json();
}

export async function compactThread(
  threadId: string,
  focus?: string,
  model?: string | null,
): Promise<CompactResult> {
  const res = await fetch(`${API_URL}/commands/compact`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      thread_id: threadId,
      focus: focus || undefined,
      model: model || undefined,
    }),
  });
  if (!res.ok) throw new Error(await parseError(res, "POST /commands/compact failed"));
  return res.json();
}
