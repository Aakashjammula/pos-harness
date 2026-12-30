import type { Approval } from "@/lib/chatStream";

interface ApprovalCardProps {
  approval: Approval;
  onAnswer: (decision: "approve" | "reject", always: boolean) => void;
}

const VERBS: Record<string, string> = {
  execute: "run a shell command",
  delete: "delete",
  schedule_task: "schedule a task",
  mcp__desktop__desktop_click: "press something on your desktop",
  mcp__desktop__desktop_type: "type on your desktop",
  mcp__desktop__desktop_open: "open an app",
  mcp__desktop__desktop_do: "use your mouse and keyboard",
};

function verbOf(tool: string): string {
  return VERBS[tool] ?? `use ${tool}`;
}

function detailOf(args: Record<string, unknown>): string {
  if (typeof args.app === "string" && typeof args.element === "string" && typeof args.ref === "string") {
    // Desktop control: which control, in which app, and what is typed.
    const where = `“${args.element}” in ${args.app}`;
    if (typeof args.text !== "string") return where;
    return `${where}${args.replace_all ? " (replaces everything in it)" : ""}\n\n${args.text}`;
  }
  if (typeof args.when === "string" && typeof args.prompt === "string") {
    // schedule_task: what will run, when, and what it may do.
    const perm = { read_only: "Read only", auto: "Auto", full: "Full" }[String(args.permission ?? "read_only")] ?? String(args.permission);
    return [
      `Schedule this? “${String(args.name ?? "Task")}”`,
      `When: ${args.when}`,
      `Permission: ${perm}${args.allow_browser ? ", may use the browser" : ""}${args.email_result ? ", emails you the result" : ""}`,
      "",
      String(args.prompt),
    ].join("\n");
  }
  if (typeof args.app === "string" && typeof args.steps === "string") return `In ${args.app}:\n${args.steps}`;
  if (typeof args.app === "string") return args.url ? `${String(args.url)} in ${args.app}` : args.app;
  return String(args.command ?? args.path ?? args.file_path ?? JSON.stringify(args));
}

/** What the agent wants to do and waits for: shown above the composer
 * when a reply paused at a shell command or a delete. */
export function ApprovalCard({ approval, onAnswer }: ApprovalCardProps) {
  // Every call the one answer covers -- "Always allow" applies to all of them.
  const items = approval.items?.length ? approval.items : [{ tool: approval.tool, args: approval.args }];
  return (
    <div role="alertdialog" aria-label="Approve tool call" className="mb-2 rounded-xl border border-accent-tint bg-surface-sunken p-3">
      <p className="m-0 text-[13.5px] font-semibold text-text">
        {items.length === 1 ? `The agent wants to ${verbOf(items[0].tool)}:` : `The agent wants to do ${items.length} things:`}
      </p>
      {items.map((item, i) => (
        <div key={i} className="mt-1.5">
          {items.length > 1 && <p className="m-0 text-[12px] text-text-muted">{verbOf(item.tool)}</p>}
          <pre className="mt-1 mb-0 max-h-40 overflow-auto rounded-lg bg-bg p-2 font-mono text-[12px] whitespace-pre-wrap break-all text-text">
            {detailOf(item.args)}
          </pre>
        </div>
      ))}
      <div className="mt-3 flex flex-wrap justify-end gap-2">
        <button
          type="button"
          onClick={() => onAnswer("reject", false)}
          className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted hover:bg-bg hover:text-text"
        >
          Reject
        </button>
        {/* Scheduling asks every time, so "always" would mean nothing there. */}
        {!items.some((i) => i.tool === "schedule_task") && (
          <button
            type="button"
            onClick={() => onAnswer("approve", true)}
            className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted hover:bg-bg hover:text-text"
          >
            Always allow in this chat
          </button>
        )}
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
