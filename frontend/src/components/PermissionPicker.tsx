"use client";

import { useRef, useState } from "react";
import { useClickOutside } from "@/hooks/useClickOutside";

export type PermissionMode = "manual" | "auto";

const MODES: { key: PermissionMode; label: string; detail: string }[] = [
  { key: "manual", label: "Manual", detail: "Asks before running commands, deleting, or acting in the browser." },
  { key: "auto", label: "Auto", detail: "Runs on its own and pauses to ask if anything looks unsafe." },
];

/** Permission mode, beside the model and thinking pickers (like claude.ai). */
export function PermissionPicker({ mode, onChange }: { mode: PermissionMode; onChange: (m: PermissionMode) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useClickOutside(ref, () => setOpen(false), open);
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`rounded-md px-2 py-1 text-[12.5px] ${mode === "auto" ? "bg-accent-tint text-accent" : "text-text-muted hover:text-text"}`}
        title="Permission mode"
      >
        {mode === "auto" ? "Auto" : "Manual"}
      </button>
      {open && (
        <div className="absolute right-0 bottom-full z-20 mb-1.5 w-[270px] rounded-xl border border-border bg-bg p-1.5 shadow-xl">
          <div className="px-2 pt-1 pb-1.5 text-[11.5px] text-text-faint">Permission mode</div>
          {MODES.map((m) => (
            <button
              key={m.key}
              type="button"
              onClick={() => {
                onChange(m.key);
                setOpen(false);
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
