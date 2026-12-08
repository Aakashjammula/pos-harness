import { useCallback, useEffect, useRef, useState } from "react";
import { useClickOutside } from "@/hooks/useClickOutside";
import { chooseFolder, listFolders, type FolderListing } from "@/hooks/useWorkspaceFolder";
import { FolderIcon } from "./icons";

interface FolderChooserProps {
  /** Called with the chosen folder's path once the backend has taken it. */
  onChosen: (path: string) => void;
  onCancel: () => void;
}

/**
 * Picks a folder inside the workspace from the browser, for when the
 * backend can't open a native dialog (in Docker, POST /fs/pick is 501).
 * Lists the folder's subfolders to click into, with Up and a breadcrumb;
 * "Open this folder" registers it with POST /fs/choose.
 */
export function FolderChooser({ onChosen, onCancel }: FolderChooserProps) {
  const cardRef = useRef<HTMLDivElement>(null);
  const [listing, setListing] = useState<FolderListing | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useClickOutside(cardRef, onCancel, !busy);

  const go = useCallback((path?: string) => {
    setLoading(true);
    setError(null);
    listFolders(path)
      .then(setListing)
      .catch((e) => setError(e instanceof Error ? e.message : "Couldn't list folders."))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the first listing loads on open
    go();
  }, [go]);

  const open = async () => {
    if (!listing) return;
    setBusy(true);
    setError(null);
    try {
      onChosen(await chooseFolder(listing.path));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't open that folder.");
      setBusy(false);
    }
  };

  // The path below the workspace root, as clickable steps.
  const crumbs: { name: string; path: string }[] = [];
  if (listing) {
    const root = listing.root.replace(/[/\\]+$/, "");
    const sep = listing.path.includes("\\") && !listing.path.includes("/") ? "\\" : "/";
    crumbs.push({ name: root.split(/[/\\]/).pop() || root, path: root });
    const rest = listing.path.startsWith(root) ? listing.path.slice(root.length) : "";
    let at = root;
    for (const part of rest.split(/[/\\]/).filter(Boolean)) {
      at = `${at}${sep}${part}`;
      crumbs.push({ name: part, path: at });
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div
        ref={cardRef}
        role="dialog"
        aria-modal="true"
        aria-label="Open a folder"
        className="flex max-h-[min(560px,85dvh)] w-full max-w-[460px] flex-col rounded-xl border border-border bg-bg p-4 shadow-[var(--shadow)]"
      >
        <div className="flex items-center justify-between">
          <h2 className="m-0 text-[14.5px] font-semibold text-text">Open a folder</h2>
          <button type="button" onClick={onCancel} aria-label="Close" className="text-text-muted hover:text-text">
            ✕
          </button>
        </div>
        <p className="mt-1 mb-3 text-[12.5px] leading-[1.5] text-text-muted">
          Pick the folder this chat works in. Only folders inside the workspace are listed.
        </p>

        <nav aria-label="Current folder" className="mb-2 flex min-w-0 flex-wrap items-center gap-0.5 text-[12.5px]">
          {crumbs.map((c, i) => (
            <span key={c.path} className="flex min-w-0 items-center gap-0.5">
              {i > 0 && <span className="text-text-faint">/</span>}
              {i === crumbs.length - 1 ? (
                <span className="truncate font-medium text-text" title={c.path}>
                  {c.name}
                </span>
              ) : (
                <button
                  type="button"
                  onClick={() => go(c.path)}
                  title={c.path}
                  className="truncate rounded px-0.5 text-text-muted hover:text-text hover:underline"
                >
                  {c.name}
                </button>
              )}
            </span>
          ))}
        </nav>

        <div className="min-h-[160px] flex-1 overflow-y-auto rounded-lg border border-border">
          {listing?.parent != null && (
            <button
              type="button"
              onClick={() => go(listing.parent!)}
              className="flex w-full items-center gap-2 border-b border-border px-3 py-2 text-left text-[13px] text-text-muted hover:bg-surface-sunken hover:text-text"
            >
              <span className="w-4 text-center">↑</span>
              Up
            </button>
          )}
          {loading && !listing ? (
            <div className="px-3 py-2 text-[12.5px] text-text-faint">Loading…</div>
          ) : listing && listing.folders.length === 0 ? (
            <div className="px-3 py-2 text-[12.5px] text-text-faint">No folders in here.</div>
          ) : (
            listing?.folders.map((f) => (
              <button
                key={f.path}
                type="button"
                onClick={() => go(f.path)}
                className="flex w-full items-center gap-2 border-b border-border px-3 py-2 text-left text-[13px] text-text last:border-b-0 hover:bg-surface-sunken"
              >
                <FolderIcon className="h-4 w-4 shrink-0 text-text-faint" />
                <span className="min-w-0 flex-1 truncate">{f.name}</span>
              </button>
            ))
          )}
        </div>

        {error && (
          <p role="alert" className="mt-2 mb-0 text-[12.5px] text-danger">
            {error}
          </p>
        )}

        <div className="mt-4 flex justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted hover:bg-surface-sunken hover:text-text"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={open}
            disabled={!listing || busy || loading}
            className="rounded-lg bg-accent px-3 py-1.5 text-[12.5px] font-medium text-white hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? "Opening…" : "Open this folder"}
          </button>
        </div>
      </div>
    </div>
  );
}
