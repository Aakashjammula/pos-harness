import { useState } from "react";
import type { DesktopOptions as Options, UiSettings } from "@/lib/tools";
import { Switch } from "./Switch";

const field =
  "w-52 rounded-lg border border-border bg-surface-sunken px-2.5 py-1.5 text-[12.5px] text-text outline-none placeholder:text-text-faint focus:border-accent";

function Line({ label, hint, children }: { label: string; hint: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-6 border-b border-border py-3.5">
      <div className="grid min-w-0 gap-0.5">
        <span className="text-[13.5px] text-text">{label}</span>
        <span className="text-[12px] leading-[1.5] text-text-faint">{hint}</span>
      </div>
      <div className="shrink-0">{children}</div>
    </div>
  );
}

/** Saved when you leave the field or press Enter, not at every letter. */
function TextField({ label, value, placeholder, onSave }: { label: string; value: string; placeholder: string; onSave: (text: string) => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  const save = () => {
    if (draft !== null && draft.trim() !== value) onSave(draft.trim());
    setDraft(null);
  };
  return (
    <input
      aria-label={label}
      className={field}
      value={draft ?? value}
      placeholder={placeholder}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={save}
      onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
    />
  );
}

interface Props {
  settings: UiSettings | null;
  onUpdate: (changes: Partial<UiSettings>) => void;
}

/** How desktop control may work: Settings → Plugins → desktop. */
export function DesktopOptions({ settings, onUpdate }: Props) {
  if (!settings) return null;
  const now = settings.desktop ?? {};
  const set = (changes: Options) => onUpdate({ desktop: { ...now, ...changes } });
  return (
    <>
      <Line label="Guide only" hint="pos shows you where to click, and never clicks or types itself.">
        <Switch label="Guide only" on={!!now.guide_only} onChange={(guide_only) => set({ guide_only })} />
      </Line>
      <Line
        label="Keep private"
        hint="Apps or window titles pos never reads or uses, black in its pictures. Separate them with commas. Password managers always are."
      >
        <TextField
          label="Keep private"
          value={(now.private_apps ?? []).join(", ")}
          placeholder="WhatsApp, Thunderbird"
          onSave={(text) => set({ private_apps: text.split(",").map((s) => s.trim()).filter(Boolean) })}
        />
      </Line>
      <Line label="Share only one app" hint="Everything else is black and off limits. By sight this needs KDE. Empty shares all apps.">
        <TextField label="Share only one app" value={now.only_app ?? ""} placeholder="All apps" onSave={(only_app) => set({ only_app })} />
      </Line>
      <Line label="Share part of the screen" hint="The rest is black in pictures, and pos can't click there.">
        <select aria-label="Share part of the screen" className={field} value={now.area ?? "all"} onChange={(e) => set({ area: e.target.value as Options["area"] })}>
          <option value="all">Whole screen</option>
          <option value="left">Left half</option>
          <option value="right">Right half</option>
          <option value="top">Top half</option>
          <option value="bottom">Bottom half</option>
        </select>
      </Line>
      <Line label="Mouse speed" hint="Slower lets you follow what pos does. Games always use the fastest.">
        <select aria-label="Mouse speed" className={field} value={now.mouse ?? "instant"} onChange={(e) => set({ mouse: e.target.value as Options["mouse"] })}>
          <option value="instant">Instant</option>
          <option value="visible">Easy to follow</option>
          <option value="slow">Slow</option>
        </select>
      </Line>
      <Line label="Read replies out loud" hint="In the bubble, with the voice from Settings → Voice.">
        <Switch label="Read replies out loud" on={!!now.speak} onChange={(speak) => set({ speak })} />
      </Line>
      <Line
        label="Pointer server (Dexter)"
        hint="Optional local Dexter-1 WebSocket URL for fast visual clicking and dragging on GPU. Empty turns it off."
      >
        <TextField
          label="Pointer server (Dexter)"
          value={now.dexter_url ?? ""}
          placeholder="ws://127.0.0.1:8765/ws"
          onSave={(dexter_url) => set({ dexter_url })}
        />
      </Line>
      <Line
        label="Fast check model"
        hint="Optional small model to verify when a desktop step is done, skipping a slow confirmation round. Empty uses the main model."
      >
        <TextField
          label="Fast check model"
          value={now.fast_decider ?? ""}
          placeholder="e.g. ollama:qwen3-vl:2b-instruct"
          onSave={(fast_decider) => set({ fast_decider })}
        />
      </Line>
    </>
  );
}
