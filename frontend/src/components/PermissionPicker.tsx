"use client";

import { useRef, useState } from "react";
import { useClickOutside } from "@/hooks/useClickOutside";
import { ConfirmDialog } from "./ConfirmDialog";

export type PermissionMode = "manual" | "auto" | "full" | "plan";

const MODES: { key: PermissionMode; label: string; detail: string }[] = [
  { key: "manual", label: "Manual", detail: "Asks before running commands, deleting, or acting in the browser." },
  { key: "auto", label: "Auto (safe)", detail: "Runs on its own and pauses to ask if anything looks unsafe." },
  { key: "full", label: "Full auto", detail: "Never asks. Runs every command, edit and website on its own, inside the sandbox." },
  { key: "plan", label: "Plan", detail: "Researches and writes a plan with HLD/LLD; changes nothing until you approve." },
];

export const MODE_LABELS: Record<PermissionMode, string> = Object.fromEntries(MODES.map((m) => [m.key, m.label])) as Record<
  PermissionMode,
  string
>;

const FULL_AUTO_WARNING =
  "Full auto: the AI will run every command, edit or delete any file in this folder and open any website without asking you. " +
  "A malicious web page or file could make it do harmful things. The sandbox still keeps it inside this folder.";

/** Permission mode, beside the model and thinking pickers (like claude.ai). */
export function PermissionPicker({ mode, onChange }: { mode: PermissionMode; onChange: (m: PermissionMode) => void }) {
  const [open, setOpen] = useState(false);
  const [confirmFull, setConfirmFull] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useClickOutside(ref, () => setOpen(false), open);
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`rounded-md px-2 py-1 text-[12.5px] ${
          mode === "full" ? "border border-danger text-danger" : mode === "manual" ? "text-text-muted hover:text-text" : "bg-accent-tint text-accent"
        }`}
        title="Permission mode"
      >
        {MODE_LABELS[mode]}
      </button>
      {confirmFull && (
        <ConfirmDialog
          title="Turn on Full auto?"
          body={FULL_AUTO_WARNING}
          confirmLabel="Turn on Full auto"
          danger
          onConfirm={() => {
            setConfirmFull(false);
            onChange("full");
          }}
          onCancel={() => setConfirmFull(false)}
        />
      )}
      {open && (
        <div className="absolute right-0 bottom-full z-20 mb-1.5 w-[290px] rounded-xl border border-border bg-bg p-1.5 shadow-xl">
          <div className="px-2 pt-1 pb-1.5 text-[11.5px] text-text-faint">Permission mode</div>
          {MODES.map((m) => (
            <button
              key={m.key}
              type="button"
              onClick={() => {
                setOpen(false);
                // Every time it is turned on, never silently.
                if (m.key === "full" && mode !== "full") setConfirmFull(true);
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
