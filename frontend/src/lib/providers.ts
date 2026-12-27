import { API_URL } from "./config";

export type ProviderProtocol = "openai_compatible" | "openai" | "azure_openai" | "anthropic" | "google_genai" | "claude_plan" | "codex_plan";
export type ProviderWireApi = "responses" | "chat_completions";
export type ProviderStatus = "online" | "loading" | "offline" | "unconfigured" | "disabled" | "configured" | "error";

export interface ProviderInfo {
  id: string;
  name: string;
  protocol: ProviderProtocol;
  base_url: string;
  has_api_key: boolean;
  api_key_hint: string;
  api_version: string;
  models: string[];
  wire_api: ProviderWireApi;
  enabled: boolean;
  local: boolean;
  builtin: boolean;
  configured: boolean;
  status: ProviderStatus;
  discovered_models: string[];
  status_error: string | null;
}

export interface ProviderUpdate {
  id?: string;
  name?: string;
  protocol?: ProviderProtocol;
  base_url?: string;
  api_key?: string;
  api_version?: string;
  models?: string[];
  wire_api?: ProviderWireApi;
  enabled?: boolean;
  local?: boolean;
}

export async function listProviders(check = true): Promise<ProviderInfo[]> {
  const res = await fetch(`${API_URL}/providers?check=${check ? "true" : "false"}`);
  if (!res.ok) throw new Error(`GET /providers failed: ${res.status}`);
  const data = await res.json();
  return data.providers ?? [];
}

export async function saveProvider(payload: ProviderUpdate & { id: string }): Promise<ProviderInfo> {
  const res = await fetch(`${API_URL}/providers`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `POST /providers failed: ${res.status}`);
  }
  const data = await res.json();
  return data.provider;
}

export async function patchProvider(id: string, payload: ProviderUpdate): Promise<ProviderInfo> {
  const res = await fetch(`${API_URL}/providers/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `PATCH /providers/${id} failed: ${res.status}`);
  }
  const data = await res.json();
  return data.provider;
}

export async function deleteProvider(id: string): Promise<void> {
  const res = await fetch(`${API_URL}/providers/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `DELETE /providers/${id} failed: ${res.status}`);
  }
}

export interface ProviderCatalogItem {
  id: string;
  name: string;
  category: "frontier" | "cloud" | "local";
  description: string;
  protocol: ProviderProtocol;
  base_url: string;
  env_var: string;
  wire_api: ProviderWireApi;
  local: boolean;
  models: string[];
  added: boolean;
}

export async function listProviderCatalog(): Promise<ProviderCatalogItem[]> {
  const res = await fetch(`${API_URL}/providers/catalog`);
  if (!res.ok) throw new Error(`GET /providers/catalog failed: ${res.status}`);
  const data = await res.json();
  return data.catalog ?? [];
}

export async function testProvider(id: string): Promise<{ status: ProviderStatus; models: string[]; error: string | null }> {
  const res = await fetch(`${API_URL}/providers/${encodeURIComponent(id)}/test`, { method: "POST" });
  if (!res.ok) throw new Error(`POST /providers/${id}/test failed: ${res.status}`);
  return res.json();
}
