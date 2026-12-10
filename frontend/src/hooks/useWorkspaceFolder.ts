import { useCallback, useEffect, useRef, useState } from "react";
import { API_URL } from "@/lib/config";

/** A folder's subfolders, from GET /fs/folders: for choosing a folder in
 * the browser when the backend can't open a native dialog (Docker). */
export interface FolderListing {
  root: string;
  path: string;
  parent: string | null;
  folders: { name: string; path: string }[];
}

/** The server's `detail`, or a fallback naming the status. */
async function failure(res: Response, what: string): Promise<Error> {
  const detail = await res
    .json()
    .then((d: { detail?: unknown }) => (typeof d.detail === "string" ? d.detail : null))
    .catch(() => null);
  return new Error(detail ?? `${what} (HTTP ${res.status}).`);
}

/** Lists the subfolders of `path`, or of the workspace root. */
export async function listFolders(path?: string): Promise<FolderListing> {
  const query = path ? `?${new URLSearchParams({ path })}` : "";
  const res = await fetch(`${API_URL}/fs/folders${query}`);
  if (!res.ok) throw await failure(res, "Couldn't list folders");
  return (await res.json()) as FolderListing;
}

/** Registers a folder chosen in the browser; returns the path to use. */
export async function chooseFolder(path: string): Promise<string> {
  const res = await fetch(`${API_URL}/fs/choose`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
  if (!res.ok) throw await failure(res, "Couldn't open that folder");
  const data = (await res.json()) as { path: string | null };
  if (!data.path) throw new Error("Couldn't open that folder.");
  return data.path;
}

// Older versions remembered the folder here. Every visit now starts with no
// folder, so this key is only ever cleared.
const LEGACY_STORAGE_KEY = "pos.folderPath.v1";

/**
 * Like Codex/Claude Code: work happens inside a folder you explicitly
 * open. The native OS folder dialog is opened by the *backend*
 * (POST /fs/pick): the browser's own File System Access API can only hand
 * back a folder's name, never a real path -- deliberately, for security --
 * which is no use to the agent's filesystem tool.
 *
 * Where there is no desktop to show a dialog on (pos in Docker), /fs/pick
 * answers 501 and the in-app FolderChooser opens instead (`choosing`).
 *
 * The folder is not remembered: every visit, and every New chat, starts
 * with none, so a chat never silently runs in a folder chosen for another.
 */
export function useWorkspaceFolder(onPicked?: (path: string, previous: string | null) => void) {
  // The latest callback, so the picks below always call the current one.
  const onPickedRef = useRef(onPicked);
  useEffect(() => {
    onPickedRef.current = onPicked;
  });
  const [folderPath, setFolderPath] = useState<string | null>(null);
  const folderRef = useRef<string | null>(null);
  const [picking, setPicking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The in-app chooser is open, in place of the native dialog.
  const [choosing, setChoosing] = useState(false);
  const ready = true;

  useEffect(() => {
    try {
      localStorage.removeItem(LEGACY_STORAGE_KEY);
    } catch {
      // blocked storage: nothing to clear
    }
  }, []);

  const folderName = folderPath ? folderPath.replace(/[/\\]+$/, "").split(/[/\\]/).pop() || folderPath : null;

  /** Switches to a folder we already know the path of (e.g. opening a past
   * chat that belongs to a different folder). */
  const setFolder = useCallback((path: string | null) => {
    folderRef.current = path;
    setFolderPath(path);
  }, []);

  // A folder the user picked (dialog or chooser), as opposed to one set
  // for them (opening a past chat): the page may start a new chat for it.
  const picked = useCallback(
    (path: string) => {
      const previous = folderRef.current;
      setFolder(path);
      onPickedRef.current?.(path, previous);
    },
    [setFolder]
  );

  const openFolder = useCallback(async () => {
    setError(null);
    setPicking(true);
    try {
      const res = await fetch(`${API_URL}/fs/pick`, { method: "POST" });
      if (res.status === 501) {
        // No native dialog here: choose in the browser instead.
        setChoosing(true);
        return;
      }
      if (!res.ok) throw new Error(`Couldn't open the folder dialog (HTTP ${res.status}).`);
      const data = (await res.json()) as { path: string | null };
      if (data.path) picked(data.path);
      // no path back = the dialog was cancelled; leave the current folder as-is
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't reach the backend.");
    } finally {
      setPicking(false);
    }
  }, [picked]);

  /** The in-app chooser's outcome: a folder the backend accepted, or null
   * when it was closed without one. */
  const finishChoosing = useCallback(
    (path: string | null) => {
      setChoosing(false);
      if (path) picked(path);
    },
    [picked]
  );

  return { folderPath, folderName, ready, picking, error, openFolder, setFolder, choosing, finishChoosing };
}
