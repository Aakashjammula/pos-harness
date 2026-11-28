"use client";

import type { Approval } from "@/lib/chatStream";

interface ApprovalCardProps {
  approval: Approval;
  onAnswer: (decision: "approve" | "reject", always: boolean) => void;
}

const VERBS: Record<string, string> = {
  execute: "run a shell command",
  delete: "delete",
};

/** What the agent wants to do and waits for: shown above the composer
 * when a reply paused at a shell command or a delete. */
export function ApprovalCard({ approval, onAnswer }: ApprovalCardProps) {
  const verb = VERBS[approval.tool] ?? `use ${approval.tool}`;
  const detail = String(approval.args.command ?? approval.args.path ?? approval.args.file_path ?? JSON.stringify(approval.args));
  const more = approval.count > 1 ? ` (and ${approval.count - 1} more like it)` : "";
  return (
    <div role="alertdialog" aria-label="Approve tool call" className="mb-2 rounded-xl border border-accent-tint bg-surface-sunken p-3">
      <p className="m-0 text-[13.5px] font-semibold text-text">
        The agent wants to {verb}
        {more}:
      </p>
      <pre className="mt-1.5 mb-0 max-h-40 overflow-auto rounded-lg bg-bg p-2 font-mono text-[12px] whitespace-pre-wrap break-all text-text">
        {detail}
      </pre>
      <div className="mt-3 flex flex-wrap justify-end gap-2">
        <button
          type="button"
          onClick={() => onAnswer("reject", false)}
          className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted hover:bg-bg hover:text-text"
        >
          Reject
        </button>
        <button
          type="button"
          onClick={() => onAnswer("approve", true)}
          className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted hover:bg-bg hover:text-text"
        >
          Always allow in this chat
        </button>
        <button
          type="button"
          onClick={() => onAnswer("approve", false)}
          className="rounded-lg bg-accent px-3 py-1.5 text-[12.5px] font-medium text-white hover:opacity-90"
        >
          Approve
        </button>
      </div>
    </div>
  );
}
