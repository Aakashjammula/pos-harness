import { useRef, useState } from "react";
import { useClickOutside } from "@/hooks/useClickOutside";
import type { SandboxLevel } from "@/lib/chatStream";

const LEVELS: { key: SandboxLevel; label: string; detail: string }[] = [
  { key: "strict", label: "Strict", detail: "No network. Commands see only this folder." },
  { key: "local", label: "Local", detail: "This machine's allowed ports only, no internet." },
  { key: "packages", label: "Packages", detail: "Package registries only: PyPI, npm, crates.io, GitHub." },
  { key: "network", label: "Network", detail: "Full internet. Still kept inside this folder." },
];

const LABELS: Record<string, string> = Object.fromEntries(LEVELS.map((l) => [l.key, l.label]));

/**
 * The chat's sandbox level, beside the permission mode. `level` is the one
 * picked for this chat, else pos's default (POS_SANDBOX). Where shell
 * commands can't be sandboxed at all, it only says so.
 */
export function SandboxPicker({
  level,
  available,
  onChange,
}: {
  level: string;
  available: boolean;
  onChange: (l: SandboxLevel) => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useClickOutside(ref, () => setOpen(false), open);
  if (!available) {
    return (
      <span className="rounded-md px-2 py-1 text-[12.5px] text-danger" title="Shell commands are not sandboxed here">
        No sandbox
      </span>
    );
  }
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`rounded-md px-2 py-1 text-[12.5px] ${level === "network" ? "text-danger" : "text-text-muted hover:text-text"}`}
        title="Sandbox level for this chat's commands"
      >
        {LABELS[level] ?? level}
      </button>
      {open && (
        <div className="absolute right-0 bottom-full z-20 mb-1.5 w-[290px] rounded-xl border border-border bg-bg p-1.5 shadow-xl">
          <div className="px-2 pt-1 pb-1.5 text-[11.5px] text-text-faint">Sandbox for this chat</div>
          {LEVELS.map((l) => (
            <button
              key={l.key}
              type="button"
              onClick={() => {
                setOpen(false);
                onChange(l.key);
              }}
              className={`flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-surface-sunken ${level === l.key ? "bg-surface-sunken" : ""}`}
            >
              <span className="grid flex-1 gap-0.5">
                <span className="text-[13px] text-text">{l.label}</span>
                <span className="text-[11.5px] leading-snug text-text-faint">{l.detail}</span>
              </span>
              {level === l.key && <span className="text-accent">✓</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
