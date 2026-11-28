"use client";

import { useCallback, useEffect, useState } from "react";
import { API_URL } from "@/lib/config";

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
 * The folder is not remembered: every visit, and every New chat, starts
 * with none, so a chat never silently runs in a folder chosen for another.
 */
export function useWorkspaceFolder() {
  const [folderPath, setFolderPath] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const [error, setError] = useState<string | null>(null);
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
    setFolderPath(path);
  }, []);

  const openFolder = useCallback(async () => {
    setError(null);
    setPicking(true);
    try {
      const res = await fetch(`${API_URL}/fs/pick`, { method: "POST" });
      if (!res.ok) throw new Error(`Couldn't open the folder dialog (HTTP ${res.status}).`);
      const data = (await res.json()) as { path: string | null };
      if (data.path) setFolder(data.path);
      // no path back = the dialog was cancelled; leave the current folder as-is
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't reach the backend.");
    } finally {
      setPicking(false);
    }
  }, [setFolder]);

  return { folderPath, folderName, ready, picking, error, openFolder, setFolder };
}
