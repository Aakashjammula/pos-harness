import { API_URL } from "./config";
import type { TurnAttachment } from "./types";

export interface FileEntry {
  name: string;
  /** Relative to the open folder, forward slashes, no leading slash. */
  path: string;
  type: "dir" | "file";
  size: number | null;
  /** A usually-generated folder (node_modules, .git…): shown, greyed. */
  heavy: boolean;
  /** Listed but not openable: a .env, or a link pointing outside. */
  locked: boolean;
}

export interface DirListing {
  path: string;
  entries: FileEntry[];
  truncated: boolean;
  preview_key: string;
}

async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      detail = (await res.json()).detail || detail;
    } catch {
      // not JSON: keep the status
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

/** One folder's entries. The tree asks for each level as it is expanded. */
export function fetchDir(folder: string, path = ""): Promise<DirListing> {
  const q = new URLSearchParams({ folder, path });
  return getJson(`${API_URL}/fs/tree?${q}`);
}

/** One file's text. Fails with the backend's reason for binaries, big
 * files, .env files and anything outside the folder. */
export async function fetchFile(folder: string, path: string): Promise<string> {
  const q = new URLSearchParams({ folder, path });
  return (await getJson<{ content: string }>(`${API_URL}/fs/file?${q}`)).content;
}

/** Where a file runs as itself, sandboxed. The folder travels in the path
 * (as `key`) so the page's own relative links resolve too. */
export function previewUrl(key: string, path: string): string {
  return `${API_URL}/fs/preview/${key}/${path.split("/").map(encodeURIComponent).join("/")}`;
}

/**
 * A path as the agent writes it ("/src/app.py") in the panel's terms
 * ("src/app.py"), or null for the folder itself. Every path the file tools
 * see is the user's: the app's skills and memory are not mounted there.
 */
export function projectPath(agentPath: string, root?: string | null): string | null {
  return toolPath(agentPath, root).replace(/^\/+/, "") || null;
}

/**
 * A path as the file tools see it: a real path inside the open folder
 * ("/home/me/proj/src/a.py") becomes "/src/a.py", the way the backend
 * rewrites it before the tool runs. Anything else is returned unchanged.
 */
export function toolPath(path: string, root?: string | null): string {
  const base = root?.replace(/\/+$/, "");
  if (!base) return path;
  if (path === base) return "/";
  return path.startsWith(`${base}/`) ? path.slice(base.length) : path;
}

/** Tools that can change what is on disk -- the panel reloads after them. */
export const WRITING_TOOLS = new Set(["write_file", "edit_file", "delete", "execute"]);

/** Files and folders matching what was typed after "@", best first. */
export async function searchFiles(folder: string, q: string, signal?: AbortSignal): Promise<FileEntry[]> {
  const params = new URLSearchParams({ folder, q });
  const res = await fetch(`${API_URL}/fs/search?${params}`, { signal });
  if (!res.ok) return [];
  return ((await res.json()) as { entries: FileEntry[] }).entries;
}

/** A file's bytes as base64, without the data: prefix. */
export function readBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] ?? "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

/** Saves a document or image into data/uploads/<thread_id>/ (works in Chat and Code mode). */
export async function uploadThreadAttachment(
  file: File,
  threadId?: string | null,
): Promise<TurnAttachment & { thread_id: string }> {
  const res = await fetch(`${API_URL}/attachments/upload`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ...(threadId ? { thread_id: threadId } : {}),
      name: file.name,
      mime: file.type || "application/octet-stream",
      data: await readBase64(file),
    }),
  });
  if (!res.ok) {
    const detail = await res.json().then((d) => d.detail).catch(() => null);
    throw new Error(typeof detail === "string" ? detail : `Upload failed (${res.status})`);
  }
  return res.json();
}

export interface FolderTrustInfo {
  folder: string;
  trusted: boolean;
  risks: string[];
}

export async function checkFolderTrust(folder: string): Promise<FolderTrustInfo> {
  const res = await fetch(`${API_URL}/fs/trust?folder=${encodeURIComponent(folder)}`);
  if (!res.ok) throw new Error(`GET /fs/trust failed: ${res.status}`);
  return res.json();
}

export async function setFolderTrust(folder: string, trusted: boolean): Promise<{ folder: string; trusted: boolean }> {
  const res = await fetch(`${API_URL}/fs/trust`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ folder, trusted }),
  });
  if (!res.ok) throw new Error(`POST /fs/trust failed: ${res.status}`);
  return res.json();
}

export async function listTrustedFolders(): Promise<{ folder: string; trusted_at: string }[]> {
  const res = await fetch(`${API_URL}/fs/trusted`);
  if (!res.ok) return [];
  const data = await res.json();
  return data.folders ?? [];
}
