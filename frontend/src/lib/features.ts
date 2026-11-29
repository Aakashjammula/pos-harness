import { API_URL } from "./config";

/** A plan made in plan mode and what building it changed. */
export interface Feature {
  id: string;
  folder: string;
  slug: string;
  title: string;
  status: "planning" | "approved" | "building" | "done" | "abandoned";
  thread_id: string;
  project_kind: "new" | "existing";
  start_snapshot: string | null;
  end_snapshot: string | null;
  created: string;
  updated: string;
  private: boolean;
}

export interface DocTab {
  name: string;
  key: string;
  path: string;
  markdown: string;
}

export interface FileStat {
  path: string;
  added: number;
  removed: number;
  status: "A" | "M" | "D";
}

/** Where a diff comes from: the user's git now, one turn, or one feature. */
export type DiffSource =
  | { source: "current" }
  | { source: "turn"; thread_id: string; snapshot: string }
  | { source: "feature"; feature_id: string };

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

const qs = (params: Record<string, string>) => new URLSearchParams(params).toString();

export const listFeatures = (folder: string) =>
  send<{ features: Feature[] }>("GET", `/features?${qs({ folder })}`).then((d) => d.features);
export const featureDocs = (id: string) => send<{ feature: Feature; tabs: DocTab[] }>("GET", `/features/${encodeURIComponent(id)}/docs`);
export const finishFeature = (id: string) => send<Feature>("POST", `/features/${encodeURIComponent(id)}/done`);
export const abandonFeature = (id: string) => send<Feature>("POST", `/features/${encodeURIComponent(id)}/abandon`);
export const featureSettings = (folder: string) =>
  send<{ private: boolean; kind: "new" | "existing" }>("GET", `/features/settings?${qs({ folder })}`);
export const setDocsPrivate = (folder: string, isPrivate: boolean) =>
  send<{ private: boolean; kind: "new" | "existing" }>("PUT", "/features/settings", { folder, private: isPrivate });

const diffParams = (folder: string, src: DiffSource) => ({ folder, ...src }) as Record<string, string>;
export const diffFiles = (folder: string, src: DiffSource) =>
  send<{ files: FileStat[]; note: string }>("GET", `/diff?${qs(diffParams(folder, src))}`);
export const diffOne = (folder: string, src: DiffSource, path: string) =>
  send<{ diff: string }>("GET", `/diff/file?${qs({ ...diffParams(folder, src), path })}`).then((d) => d.diff);
