import { useEffect, useMemo, useRef, useState } from "react";
import { useClickOutside } from "@/hooks/useClickOutside";
import { findLabel, type ModelLabel } from "@/lib/modelNames";
import { CheckIcon, ChevronIcon, EyeIcon } from "./icons";
import { Switch } from "./Switch";

interface ModelPickerProps {
  models: ModelLabel[];
  model: string;
  onModelChange: (id: string) => void;
  levels: string[]; // the model's thinking levels; ["Off", "On"] is a switch
  level: string;
  onLevelChange: (level: string) => void;
}

const SEARCH_FROM = 12; // fewer models than this need no search field
const LEVEL_NAMES: Record<string, string> = { Xhigh: "Extra high" };
const levelName = (level: string) => LEVEL_NAMES[level] ?? level;

const ROW = "flex w-full items-center gap-3 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-surface-sunken focus-visible:bg-surface-sunken focus-visible:outline-none";

/** The model and how hard it thinks, in one menu, as on claude.ai. */
export function ModelPicker({ models, model, onModelChange, levels, level, onLevelChange }: ModelPickerProps) {
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState<"models" | "effort">("models");
  const [query, setQuery] = useState("");
  const [showOlder, setShowOlder] = useState<Set<string>>(() => new Set());
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  useClickOutside(rootRef, () => setOpen(false), open);

  // Opens at the model in use, however long the list; moves focus into the effort
  // page when switching so the unmounted Effort button doesn't drop focus to body.
  useEffect(() => {
    if (!open) return;
    if (page === "models") {
      rootRef.current?.querySelector('[role="option"][aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
    } else if (page === "effort") {
      const target =
        rootRef.current?.querySelector<HTMLElement>('[role="option"][aria-selected="true"]') ??
        rootRef.current?.querySelector<HTMLElement>("[data-row]");
      target?.focus();
    }
  }, [open, page]);

  // Capture-phase Escape handler while open so Esc always closes the picker
  // and never bubbles to the global reply-stop shortcut even if focus leaves rootRef.
  useEffect(() => {
    if (!open) return;
    const onWindowKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onWindowKeyDown, true);
    return () => window.removeEventListener("keydown", onWindowKeyDown, true);
  }, [open]);

  const current = findLabel(models, model);
  const isSwitch = levels.length === 2 && levels.includes("Off") && levels.includes("On");
  const shownLevel = isSwitch ? (level === "On" ? "Thinking" : "") : levelName(level);

  const needle = query.trim().toLowerCase();
  const groups = useMemo(() => {
    const byProvider = new Map<string, ModelLabel[]>();
    for (const m of models) {
      if (needle && !`${m.name} ${m.provider} ${m.id}`.toLowerCase().includes(needle)) continue;
      byProvider.set(m.provider, [...(byProvider.get(m.provider) ?? []), m]);
    }
    return [...byProvider.entries()];
  }, [models, needle]);

  const toggle = () => {
    setPage("models");
    setQuery("");
    setShowOlder(current?.older ? new Set([current.provider]) : new Set());
    setOpen((v) => !v);
  };
  const close = () => {
    setOpen(false);
    triggerRef.current?.focus();
  };

  // Up and Down move between the rows; Esc closes this and leaves a running reply alone.
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (!open) return;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const rows = [...(rootRef.current?.querySelectorAll<HTMLElement>("[data-row]") ?? [])];
      const at = rows.indexOf(document.activeElement as HTMLElement);
      const next = e.key === "ArrowDown" ? at + 1 : at < 0 ? rows.length - 1 : at - 1;
      rows[(next + rows.length) % rows.length]?.focus();
    }
  };

  const row = (m: ModelLabel) => (
    <button
      key={m.id}
      type="button"
      data-row
      role="option"
      aria-selected={m === current}
      title={m.id}
      onClick={() => {
        onModelChange(m.id);
        close();
      }}
      className={ROW}
    >
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-1.5">
          <span className="truncate text-[13px] text-text">{m.name}</span>
          {m.vision && (
            <span title="Sees images" className="shrink-0 text-text-faint">
              <EyeIcon className="h-3.5 w-3.5" />
            </span>
          )}
        </span>
        {m.detail && <span className="block truncate text-[11.5px] leading-snug text-text-muted">{m.detail}</span>}
      </span>
      {m === current && <CheckIcon className="h-4 w-4 shrink-0 text-accent" />}
    </button>
  );

  return (
    <div ref={rootRef} className="relative min-w-0" onKeyDown={onKeyDown}>
      <button
        ref={triggerRef}
        type="button"
        onClick={toggle}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={`Model: ${current?.name ?? model}${shownLevel ? `, ${shownLevel}` : ""}`}
        title={current ? `${current.provider} · ${current.name}` : model}
        className={`flex max-w-[280px] items-center gap-1.5 rounded-lg px-2 py-1 text-[12.5px] outline-none transition-colors hover:bg-border focus-visible:bg-border ${open ? "bg-border" : ""}`}
      >
        <span className="truncate font-medium text-text">{current?.name ?? (model || "No model")}</span>
        {shownLevel && <span className="shrink-0 text-text-muted">{shownLevel}</span>}
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Model"
          className="absolute right-0 bottom-full z-20 mb-2 flex max-h-[min(460px,calc(100dvh-140px))] w-[330px] flex-col overflow-hidden rounded-xl border border-border bg-bg shadow-xl max-[600px]:fixed max-[600px]:inset-x-3 max-[600px]:bottom-28 max-[600px]:mb-0 max-[600px]:w-auto"
        >
          {page === "effort" ? (
            <div className="overflow-y-auto p-1.5">
              <button type="button" data-row onClick={() => setPage("models")} className={`${ROW} gap-1.5 text-[13px] text-text-muted`}>
                <ChevronIcon className="h-3.5 w-3.5 rotate-180" />
                Effort
              </button>
              <div role="listbox" aria-label="Effort">
                {levels.map((l) => (
                  <button
                    key={l}
                    type="button"
                    data-row
                    role="option"
                    aria-selected={l === level}
                    onClick={() => {
                      onLevelChange(l);
                      close();
                    }}
                    className={ROW}
                  >
                    <span className="flex-1 text-[13px] text-text">{levelName(l)}</span>
                    {l === level && <CheckIcon className="h-4 w-4 shrink-0 text-accent" />}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <>
              {models.length >= SEARCH_FROM && (
                <input
                  autoFocus
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search models"
                  aria-label="Search models"
                  className="shrink-0 border-b border-border bg-transparent px-4 py-2.5 text-[13px] text-text outline-none placeholder:text-text-faint"
                />
              )}
              <div role="listbox" aria-label="Models" className="chat-scroll min-h-0 flex-1 overflow-y-auto p-1.5">
                {groups.length === 0 && <div className="px-2.5 py-2 text-[12.5px] text-text-faint">No model matches.</div>}
                {groups.map(([provider, items], i) => {
                  const older = needle ? [] : items.filter((m) => m.older);
                  const main = needle ? items : items.filter((m) => !m.older);
                  const olderOpen = showOlder.has(provider);
                  return (
                    <div key={provider} role="group" aria-label={provider} className={i ? "mt-1.5 border-t border-border pt-1.5" : ""}>
                      <div className="flex items-baseline justify-between px-2.5 pt-1 pb-0.5 text-[11.5px] text-text-faint">
                        <span className="font-medium">{provider}</span>
                        {items[0].local && <span>On this computer</span>}
                      </div>
                      {main.map(row)}
                      {older.length > 0 && (
                        <button
                          type="button"
                          data-row
                          aria-expanded={olderOpen}
                          onClick={(e) => {
                            const button = e.currentTarget;
                            setShowOlder((prev) => {
                              const next = new Set(prev);
                              if (next.has(provider)) next.delete(provider);
                              else next.add(provider);
                              return next;
                            });
                            requestAnimationFrame(() => button.scrollIntoView({ block: olderOpen ? "nearest" : "start" }));
                          }}
                          className={`${ROW} text-[13px] text-text-muted`}
                        >
                          <span className="flex-1">Older versions</span>
                          <ChevronIcon className={`h-3.5 w-3.5 transition-transform ${olderOpen ? "rotate-90" : ""}`} />
                        </button>
                      )}
                      {olderOpen && older.map(row)}
                    </div>
                  );
                })}
              </div>
              {levels.length > 0 && (
                <div className="shrink-0 border-t border-border p-1.5">
                  {isSwitch ? (
                    <div className="flex items-center justify-between px-2.5 py-1.5 text-[13px] text-text">
                      Thinking
                      <Switch on={level === "On"} onChange={(on) => onLevelChange(on ? "On" : "Off")} label="Thinking" />
                    </div>
                  ) : (
                    <button type="button" data-row onClick={() => setPage("effort")} className={ROW}>
                      <span className="flex-1 text-[13px] text-text">Effort</span>
                      <span className="text-[12.5px] text-text-muted">{levelName(level)}</span>
                      <ChevronIcon className="h-3.5 w-3.5 text-text-muted" />
                    </button>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
