import { useRef, useState } from "react";
import { useClickOutside } from "@/hooks/useClickOutside";
import { ConfirmDialog } from "./ConfirmDialog";
import { CHAT_PERMISSION_MODES, MODE_LABELS, PERMISSION_MODES, type PermissionMode } from "@/lib/modes";

const BYPASS_WARNING =
  "Bypass permissions: the AI will run every command, edit or delete any file and open any website without asking you. " +
  "A malicious web page or file could make it do harmful things. Use it only in an isolated environment (a container or VM).";

/** Permission mode, beside the model and thinking pickers (like claude.ai). */
export function PermissionPicker({
  mode,
  onChange,
  chatOnly = false,
}: {
  mode: PermissionMode;
  onChange: (m: PermissionMode) => void;
  chatOnly?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [confirmBypass, setConfirmBypass] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useClickOutside(ref, () => setOpen(false), open);
  const modes = chatOnly ? CHAT_PERMISSION_MODES : PERMISSION_MODES;
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`rounded-md px-2 py-1 text-[12.5px] ${
          mode === "bypassPermissions" ? "border border-danger text-danger" : mode === "default" ? "text-text-muted hover:text-text" : "bg-accent-tint text-accent"
        }`}
        title="Permission mode"
      >
        {MODE_LABELS[mode]}
      </button>
      {confirmBypass && (
        <ConfirmDialog
          title="Turn on Bypass permissions?"
          body={BYPASS_WARNING}
          confirmLabel="Turn on Bypass permissions"
          danger
          onConfirm={() => {
            setConfirmBypass(false);
            onChange("bypassPermissions");
          }}
          onCancel={() => setConfirmBypass(false)}
        />
      )}
      {open && (
        <div className="absolute right-0 bottom-full z-20 mb-1.5 w-[320px] rounded-xl border border-border bg-bg p-1.5 shadow-xl">
          <div className="px-2 pt-1 pb-1.5 text-[11.5px] text-text-faint">Permission mode</div>
          {modes.map((m) => (
            <button
              key={m.key}
              type="button"
              onClick={() => {
                setOpen(false);
                // Every time it is turned on, never silently.
                if (m.key === "bypassPermissions" && mode !== "bypassPermissions") setConfirmBypass(true);
                else onChange(m.key);
              }}
              className={`flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-surface-sunken ${mode === m.key ? "bg-surface-sunken" : ""}`}
            >
              <span className="grid flex-1 gap-0.5">
                <span className="text-[13px] text-text">{m.label}</span>
                <span className="text-[11.5px] leading-snug text-text-faint">{m.detail}</span>
              </span>
              {mode === m.key && <span className="text-accent">✓</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
