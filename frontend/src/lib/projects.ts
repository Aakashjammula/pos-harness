import { API_URL } from "./config";

export interface ProjectFile {
  name: string;
  size: number;
  updated_at: string;
}

export interface ChatProject {
  id: string;
  name: string;
  instructions: string;
  created_at: string;
  updated_at: string;
  files: ProjectFile[];
}

async function readError(res: Response, fallback: string): Promise<string> {
  const body = await res.json().catch(() => null);
  return typeof body?.detail === "string" && body.detail ? body.detail : `${fallback} (HTTP ${res.status})`;
}

export async function listProjects(): Promise<ChatProject[]> {
  const res = await fetch(`${API_URL}/projects`);
  if (!res.ok) throw new Error(await readError(res, "Failed to load projects"));
  const data = (await res.json()) as { projects: ChatProject[] };
  return data.projects;
}

export async function getProject(id: string): Promise<ChatProject> {
  const res = await fetch(`${API_URL}/projects/${encodeURIComponent(id)}`);
  if (!res.ok) throw new Error(await readError(res, "Failed to load project"));
  const data = (await res.json()) as { project: ChatProject };
  return data.project;
}

export async function createProject(name: string, instructions = ""): Promise<ChatProject> {
  const res = await fetch(`${API_URL}/projects`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, instructions }),
  });
  if (!res.ok) throw new Error(await readError(res, "Failed to create project"));
  const data = (await res.json()) as { project: ChatProject };
  return data.project;
}

export async function updateProject(
  id: string,
  patch: { name?: string; instructions?: string },
): Promise<ChatProject> {
  const res = await fetch(`${API_URL}/projects/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(await readError(res, "Failed to update project"));
  const data = (await res.json()) as { project: ChatProject };
  return data.project;
}

export async function deleteProject(id: string): Promise<void> {
  const res = await fetch(`${API_URL}/projects/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(await readError(res, "Failed to delete project"));
}

export async function uploadProjectFile(
  projectId: string,
  file: File,
): Promise<{ file: ProjectFile; files: ProjectFile[] }> {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${API_URL}/projects/${encodeURIComponent(projectId)}/files`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) throw new Error(await readError(res, "Failed to upload file"));
  return (await res.json()) as { file: ProjectFile; files: ProjectFile[] };
}

export async function deleteProjectFile(
  projectId: string,
  filename: string,
): Promise<{ files: ProjectFile[] }> {
  const res = await fetch(
    `${API_URL}/projects/${encodeURIComponent(projectId)}/files/${encodeURIComponent(filename)}`,
    { method: "DELETE" },
  );
  if (!res.ok) throw new Error(await readError(res, "Failed to delete file"));
  return (await res.json()) as { files: ProjectFile[] };
}

export async function assignSessionProject(
  sessionId: string,
  projectId: string | null,
): Promise<{ session_id: string; project_id: string | null; project: ChatProject | null }> {
  const res = await fetch(`${API_URL}/projects/assign`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, project_id: projectId }),
  });
  if (!res.ok) throw new Error(await readError(res, "Failed to assign project"));
  return (await res.json()) as { session_id: string; project_id: string | null; project: ChatProject | null };
}

export async function getSessionProject(sessionId: string): Promise<ChatProject | null> {
  const res = await fetch(`${API_URL}/projects/session/${encodeURIComponent(sessionId)}`);
  if (!res.ok) throw new Error(await readError(res, "Failed to fetch session project"));
  const data = (await res.json()) as { project: ChatProject | null };
  return data.project;
}
