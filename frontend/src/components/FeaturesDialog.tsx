"use client";

import { useCallback, useEffect, useState } from "react";
import {
  abandonFeature, diffFiles, diffOne, featureSettings, finishFeature, listFeatures, setDocsPrivate,
  type DiffSource, type Feature, type FileStat,
} from "@/lib/features";
import { DocTabs } from "./DocTabs";

const STATUS_DOT: Record<Feature["status"], string> = {
  planning: "bg-text-faint", approved: "bg-accent", building: "bg-accent", done: "bg-text", abandoned: "bg-border",
};

/** Files changed: a file list with +/− and the diff of the one picked. */
export function FilesChanged({ folder, sources }: { folder: string; sources: { label: string; src: DiffSource }[] }) {
  const [which, setWhich] = useState(0);
  // What was loaded, and for which source: a different source shows "Loading…".
  const [loaded, setLoaded] = useState<{ key: string; files: FileStat[]; note: string } | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [diff, setDiff] = useState("");
  const src = sources[Math.min(which, sources.length - 1)]?.src;
  const key = src ? `${folder}|${JSON.stringify(src)}` : "";
  const files = loaded?.key === key ? loaded.files : null;
  const note = loaded?.key === key ? loaded.note : "";

  useEffect(() => {
    if (!key) return;
    let live = true;
    const [dir, json] = [key.slice(0, key.indexOf("|")), key.slice(key.indexOf("|") + 1)];
    diffFiles(dir, JSON.parse(json) as DiffSource)
      .then((d) => live && setLoaded({ key, files: d.files, note: d.note }))
      .catch((e) => live && setLoaded({ key, files: [], note: e instanceof Error ? e.message : "Couldn't load changes." }));
    return () => {
      live = false;
    };
  }, [key]);

  const show = async (path: string) => {
    if (!src) return;
    setOpen(path === open ? null : path);
    if (path !== open) setDiff(await diffOne(folder, src, path).catch(() => "Couldn't load this diff."));
  };
  const added = (files ?? []).reduce((n, f) => n + f.added, 0);
  const removed = (files ?? []).reduce((n, f) => n + f.removed, 0);
  return (
    <div>
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-[13px] text-text">
          {files ? `${files.length} file${files.length === 1 ? "" : "s"} changed` : "Loading…"}{" "}
          {files && <span className="text-accent">+{added}</span>} {files && <span className="text-danger">−{removed}</span>}
        </span>
        <select
          value={which}
          onChange={(e) => setWhich(Number(e.target.value))}
          className="rounded-md border border-border bg-surface-sunken px-2 py-1 text-[12px] text-text"
          aria-label="Changes since"
        >
          {sources.map((s, i) => (
            <option key={s.label} value={i}>{s.label}</option>
          ))}
        </select>
      </div>
      {note && <p className="text-[12px] text-text-faint">{note}</p>}
      <div className="overflow-hidden rounded-xl border border-border">
        {(files ?? []).map((f) => (
          <div key={f.path} className="border-b border-border last:border-b-0">
            <button type="button" onClick={() => show(f.path)} className="flex w-full items-center gap-2 px-3 py-1.5 text-left font-mono text-[12px] hover:bg-surface-sunken">
              <span className="w-3 text-text-faint">{f.status}</span>
              <span className="min-w-0 flex-1 truncate text-text">{f.path}</span>
              <span className="text-accent">+{f.added}</span>
              <span className="text-danger">−{f.removed}</span>
            </button>
            {open === f.path && (
              <pre className="max-h-[40vh] overflow-auto border-t border-border bg-surface-sunken p-2 text-[11.5px] leading-snug">
                {diff.split("\n").map((line, i) => (
                  <div key={i} className={line.startsWith("+") && !line.startsWith("+++") ? "text-accent" : line.startsWith("-") && !line.startsWith("---") ? "text-danger" : "text-text-muted"}>
                    {line || " "}
                  </div>
                ))}
              </pre>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

/** The open folder's features: each plan's docs, what building it changed,
 * and marking it done. Also where design docs are made private. */
export function FeaturesDialog({ folder, threadId, lastSnapshot, onClose, onOpenPlan }: {
  folder: string; threadId: string | null; lastSnapshot: string | null; onClose: () => void;
  /** Shows a feature's docs in the side panel beside the chat. */
  onOpenPlan?: (featureId: string) => void;
}) {
  const [list, setList] = useState<Feature[] | null>(null);
  const [picked, setPicked] = useState<Feature | null>(null);
  const [isPrivate, setIsPrivate] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(() => {
    listFeatures(folder).then(setList).catch((e) => setError(e instanceof Error ? e.message : "Couldn't load features."));
  }, [folder]);
  useEffect(() => {
    reload();
    featureSettings(folder).then((s) => setIsPrivate(s.private)).catch(() => {});
  }, [folder, reload]);

  const sources: { label: string; src: DiffSource }[] = [
    ...(picked?.start_snapshot ? [{ label: "This feature", src: { source: "feature", feature_id: picked.id } as DiffSource }] : []),
    ...(threadId && lastSnapshot ? [{ label: "This turn", src: { source: "turn", thread_id: threadId, snapshot: lastSnapshot } as DiffSource }] : []),
    { label: "Current (git)", src: { source: "current" } },
  ];
  const act = async (fn: (id: string) => Promise<Feature>) => {
    if (!picked) return;
    setPicked(await fn(picked.id));
    reload();
  };
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 p-6" onClick={onClose}>
      <div className="flex max-h-[90vh] w-[min(960px,96vw)] flex-col rounded-2xl border border-border bg-bg p-5 shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="mb-3 flex items-center justify-between">
          <h2 className="m-0 text-[15px] font-semibold text-text">{picked ? picked.title : "Features"}</h2>
          <div className="flex items-center gap-3">
            {isPrivate !== null && (
              <label className="flex items-center gap-1.5 text-[12px] text-text-muted" title="Keep plan, HLD and LLD in pos's data folder instead of docs/ in the project">
                <input
                  type="checkbox"
                  checked={isPrivate}
                  onChange={(e) => setDocsPrivate(folder, e.target.checked).then((s) => setIsPrivate(s.private)).catch(() => {})}
                />
                Keep design docs private
              </label>
            )}
            <button type="button" onClick={onClose} aria-label="Close" className="text-text-muted hover:text-text">✕</button>
          </div>
        </div>
        {error && <p className="text-[12.5px] text-danger">{error}</p>}
        <div className="min-h-0 flex-1 overflow-y-auto">
          {!picked ? (
            <>
              {list && list.length === 0 && (
                <p className="text-[13px] text-text-faint">No features yet. Switch the mode to Plan and describe what you want built.</p>
              )}
              <div className="overflow-hidden rounded-xl border border-border">
                {(list ?? []).map((f) => (
                  <button key={f.id} type="button" onClick={() => setPicked(f)} className="flex w-full items-center gap-3 border-b border-border px-4 py-2.5 text-left last:border-b-0 hover:bg-surface-sunken">
                    <span className={`h-2 w-2 shrink-0 rounded-full ${STATUS_DOT[f.status]}`} />
                    <span className="min-w-0 flex-1 truncate text-[13.5px] text-text">{f.title}</span>
                    <span className="text-[11.5px] text-text-faint">{f.status}{f.private ? " · private" : ""} · {f.created.slice(0, 10)}</span>
                  </button>
                ))}
              </div>
              <div className="mt-5">
                <FilesChanged folder={folder} sources={sources} />
              </div>
            </>
          ) : (
            <div className="grid gap-5">
              <div className="flex items-center gap-2">
                <button type="button" onClick={() => setPicked(null)} className="text-[12.5px] text-text-muted hover:text-text">← All features</button>
                <span className="text-[12px] text-text-faint">{picked.status}</span>
                {onOpenPlan && (
                  <button type="button" onClick={() => onOpenPlan(picked.id)} className="text-[12.5px] text-accent hover:underline">
                    Open beside chat
                  </button>
                )}
                {(picked.status === "building" || picked.status === "approved") && (
                  <span className="ml-auto flex gap-2">
                    <button type="button" onClick={() => act(abandonFeature)} className="rounded-lg border border-border px-2.5 py-1 text-[12.5px] text-text-muted hover:text-text">Abandon</button>
                    <button type="button" onClick={() => act(finishFeature)} className="rounded-lg bg-text px-2.5 py-1 text-[12.5px] font-medium text-bg">Mark done</button>
                  </span>
                )}
              </div>
              <DocTabs featureId={picked.id} />
              <FilesChanged folder={folder} sources={sources} />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
