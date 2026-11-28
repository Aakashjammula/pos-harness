"use client";

interface FolderMissingNoticeProps {
  folder: string;
  busy: boolean;
  error: string | null;
  onRecreate: () => void;
  onKeepReadOnly: () => void;
  /** False for a chat not saved yet: there's no stored folder to recreate. */
  canRecreate: boolean;
  onChooseFolder: () => void;
}

/** Shown above the composer when the open chat's folder no longer exists.
 * The chat stays readable; it can't run until the folder is recreated. */
export function FolderMissingNotice({
  folder,
  busy,
  error,
  onRecreate,
  onKeepReadOnly,
  canRecreate,
  onChooseFolder,
}: FolderMissingNoticeProps) {
  if (!canRecreate) {
    return (
      <div role="status" className="mb-2 rounded-xl border border-border bg-surface-sunken p-3">
        <p className="m-0 text-[13.5px] font-semibold text-text">This folder no longer exists.</p>
        <p className="mt-1 mb-0 text-[12.5px] leading-[1.5] text-text-muted">Choose another folder to start this chat.</p>
        <p className="mt-1 mb-0 break-all font-mono text-[11.5px] text-text-faint">{folder}</p>
        <div className="mt-3 flex justify-end">
          <button
            type="button"
            onClick={onChooseFolder}
            className="rounded-lg bg-accent px-3 py-1.5 text-[12.5px] font-medium text-white hover:opacity-90"
          >
            Choose folder
          </button>
        </div>
      </div>
    );
  }
  return (
    <div role="status" className="mb-2 rounded-xl border border-border bg-surface-sunken p-3">
      <p className="m-0 text-[13.5px] font-semibold text-text">This chat&apos;s folder was deleted.</p>
      <p className="mt-1 mb-0 text-[12.5px] leading-[1.5] text-text-muted">
        To keep working, recreate the folder (it will be empty), or keep this chat read-only.
      </p>
      <p className="mt-1 mb-0 break-all font-mono text-[11.5px] text-text-faint">{folder}</p>
      {error && <p className="mt-1.5 mb-0 text-[12.5px] text-danger">{error}</p>}
      <div className="mt-3 flex flex-wrap justify-end gap-2">
        <button
          type="button"
          onClick={onKeepReadOnly}
          disabled={busy}
          className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted hover:bg-bg hover:text-text disabled:cursor-wait disabled:opacity-60"
        >
          Keep read-only
        </button>
        <button
          type="button"
          onClick={onRecreate}
          disabled={busy}
          className="rounded-lg bg-accent px-3 py-1.5 text-[12.5px] font-medium text-white hover:opacity-90 disabled:cursor-wait disabled:opacity-60"
        >
          Recreate folder
        </button>
      </div>
    </div>
  );
}
