import { API_URL } from "./config";

export interface CheckStep {
  label: string;
  status: number | null;
  ok: boolean;
}

export interface CheckResult {
  steps: CheckStep[];
  result: "oauth" | "open" | "error";
  dcr: boolean;
  cimd: boolean;
  message: string;
}

export interface ServerInfo {
  name: string;
  builtin: boolean;
  status: string;
  url?: string;
  auth?: "oauth" | "none";
  headers?: string[];
}

async function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `${method} ${path} failed (${res.status})`);
  return data as T;
}

export const checkServer = (url: string) => send<CheckResult>("POST", "/mcp/check", { url });
export const listServers = () => send<{ servers: ServerInfo[] }>("GET", "/mcp/servers").then((d) => d.servers);
export const addServer = (b: { name: string; url: string; auth: "oauth" | "none"; headers: Record<string, string> }) =>
  send<{ name: string }>("POST", "/mcp/servers", b).then((d) => d.name);
export const removeServer = (name: string) => send<{ ok: boolean }>("DELETE", `/mcp/servers/${encodeURIComponent(name)}`);
export const startLogin = (name: string) => send<{ url: string }>("POST", `/mcp/servers/${encodeURIComponent(name)}/login`).then((d) => d.url);
