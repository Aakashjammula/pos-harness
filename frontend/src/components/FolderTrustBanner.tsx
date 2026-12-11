interface FolderTrustBannerProps {
  folder: string;
  risks: string[];
  busy: boolean;
  onTrust: () => void;
  onStayRestricted: () => void;
}

export function FolderTrustBanner({ folder, risks, busy, onTrust, onStayRestricted }: FolderTrustBannerProps) {
  const name = folder.replace(/[/\\]+$/, "").split(/[/\\]/).pop() || folder;
  return (
    <div className="mb-3 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-[13px]">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="font-medium text-text">Do you trust the files in {name}?</div>
          <p className="m-0 mt-1 text-[12px] leading-relaxed text-text-muted">
            Untrusted folders run in restricted mode (<strong>Manual</strong> approval, <strong>Offline</strong> sandbox, and repo <code className="font-mono">AGENTS.md</code> ignored).
          </p>
          {risks.length > 0 && (
            <p className="m-0 mt-1 text-[11.5px] text-amber-400">
              Detected in this folder: <span className="font-mono">{risks.join(", ")}</span>
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={onStayRestricted}
            className="rounded-lg border border-border bg-bg px-2.5 py-1 text-[12px] text-text-muted hover:text-text disabled:opacity-50"
          >
            Stay restricted
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={onTrust}
            className="rounded-lg bg-accent px-3 py-1 text-[12px] font-medium text-white hover:opacity-90 disabled:opacity-50"
          >
            {busy ? "Saving…" : "Trust folder"}
          </button>
        </div>
      </div>
    </div>
  );
}
