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
  command?: string;
  args?: string[];
  env_keys?: string[];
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
export const addServer = (b: {
  name: string;
  url: string;
  auth: "oauth" | "none";
  headers: Record<string, string>;
  client_id?: string;
  client_secret?: string;
}) =>
  send<{ name: string }>("POST", "/mcp/servers", b).then((d) => d.name);
export const addLocalServer = (b: {
  name: string;
  command: string;
  args: string[];
  env?: Record<string, string>;
}) =>
  send<{ name: string }>("POST", "/mcp/servers", b).then((d) => d.name);

export const removeServer = (name: string) => send<{ ok: boolean }>("DELETE", `/mcp/servers/${encodeURIComponent(name)}`);
export const startLogin = (name: string) => send<{ url: string }>("POST", `/mcp/servers/${encodeURIComponent(name)}/login`).then((d) => d.url);

/** A ready-made connector offered in Add connector. */
export interface Preset {
  name: string;
  description: string;
  url: string;
  auth: "oauth" | "none" | "header";
  /** The header to send, for auth "header" (e.g. Authorization). */
  header?: string;
  /** Pre-filled start of the header value, e.g. "Bearer ". */
  value_prefix?: string;
  category: string;
  domain: string;
  /** Its logo, shipped with the app (path under public/). */
  icon: string;
  /** The vendor's page about its MCP server. */
  docs: string;
  /** A caveat shown when it is picked. */
  note?: string;
  /** No automatic registration: needs the user's own OAuth app (client ID/secret). */
  own_app?: boolean;
  /** A connector with this URL is already added. */
  added: boolean;
}

export interface LocalPresetEnvField {
  key: string;
  label: string;
  placeholder: string;
  secret?: boolean;
  required?: boolean;
}

export interface LocalPresetArgField {
  placeholder_token: string;
  label: string;
  placeholder: string;
  required?: boolean;
}

export interface LocalPreset {
  id: string;
  name: string;
  description: string;
  command: string;
  args: string[];
  env: LocalPresetEnvField[];
  arg_fields?: LocalPresetArgField[];
  category: string;
  icon?: string;
  docs: string;
  note?: string;
  added: boolean;
}

export const fetchPresets = () =>
  send<{ presets: Preset[]; local_presets?: LocalPreset[]; categories: string[]; redirect_uri: string }>("GET", "/mcp/presets");
