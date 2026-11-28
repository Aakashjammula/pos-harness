"use client";

import { useEffect, useMemo, useState } from "react";
import type { ModelInfo } from "@/lib/models";
import { fetchSettings, fetchTools, saveSettings, type SandboxInfo, type SkillInfo, type ToolInfo } from "@/lib/tools";
import { Dropdown } from "./Dropdown";
import { SystemPromptView } from "./SystemPromptView";
import { ToolGraph } from "./ToolGraph";
import { UsageDashboard } from "./UsageDashboard";

interface SettingsPageProps {
  models: ModelInfo[];
  model: string;
  onModelChange: (model: string) => void;
  levels: string[];
  level: string;
  onLevelChange: (level: string) => void;
  onBack: () => void;
}

type Tab = "general" | "usage" | "prompt" | "safety" | "plugins" | "skills" | "tools";

const NAV: (Tab | "-")[] = ["general", "usage", "-", "prompt", "safety", "-", "plugins", "skills", "tools"];
const LABELS: Record<Tab, string> = {
  general: "General",
  usage: "Usage",
  prompt: "System prompt",
  safety: "Safety",
  plugins: "Plugins",
  skills: "Skills",
  tools: "Tools",
};

/** One labelled line of a settings panel: label (and hint) left, control right. */
function Row({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 border-b border-border py-3 last:border-b-0">
      <div className="grid gap-0.5">
        <span className="text-[13.5px] text-text">{label}</span>
        {hint && <span className="text-[12px] text-text-faint">{hint}</span>}
      </div>
      <div className="shrink-0 text-[13px] text-text-muted">{children}</div>
    </div>
  );
}

function Heading({ children }: { children: React.ReactNode }) {
  return <h3 className="m-0 mb-1 text-[14px] font-semibold text-text">{children}</h3>;
}

/** Settings as a window over the chat, menu on the left (like claude.ai). */
export function SettingsPage({ models, model, onModelChange, levels, level, onLevelChange, onBack }: SettingsPageProps) {
  const [tab, setTab] = useState<Tab>("general");
  const [query, setQuery] = useState("");
  const [data, setData] = useState<{ tools: ToolInfo[]; skills: SkillInfo[]; sandbox?: SandboxInfo; mcp?: Record<string, string> } | null>(null);

  useEffect(() => {
    fetchTools().then(setData).catch(() => setData(null));
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onBack();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onBack]);

  const shown = NAV.filter((t) => t === "-" || !query || LABELS[t].toLowerCase().includes(query.toLowerCase()));

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-6" onClick={onBack}>
      <div
        className="flex h-[min(760px,92vh)] w-[min(1020px,96vw)] flex-col overflow-hidden rounded-xl border border-border bg-bg shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex shrink-0 items-center justify-between border-b border-border px-4 py-3">
          <div className="text-[14.5px] font-semibold">Settings</div>
          <button type="button" onClick={onBack} aria-label="Close" className="rounded-md px-2 py-1 text-text-muted hover:bg-surface-sunken hover:text-text">
            ✕
          </button>
        </div>
        <div className="flex min-h-0 flex-1">
          <nav className="flex w-[200px] shrink-0 flex-col gap-0.5 border-r border-border p-3">
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search"
              className="mb-2 rounded-lg border border-border bg-surface-sunken px-2.5 py-1.5 text-[13px] text-text outline-none placeholder:text-text-faint"
            />
            {shown.map((t, i) =>
              t === "-" ? (
                <div key={`sep-${i}`} className="mx-2 my-2 border-t border-border" />
              ) : (
                <button
                  key={t}
                  type="button"
                  onClick={() => setTab(t)}
                  className={`rounded-lg px-2.5 py-1.5 text-left text-[13.5px] ${
                    tab === t ? "bg-surface-sunken font-medium text-text" : "text-text-muted hover:bg-surface-sunken hover:text-text"
                  }`}
                >
                  {LABELS[t]}
                </button>
              )
            )}
          </nav>
          <div className="min-w-0 flex-1 overflow-y-auto px-6 py-5">
            {tab === "general" && (
              <General models={models} model={model} onModelChange={onModelChange} levels={levels} level={level} onLevelChange={onLevelChange} />
            )}
            {tab === "usage" && (
              <>
                <Heading>Usage</Heading>
                <p className="mt-0 text-[12.5px] text-text-faint">Tokens, cost and activity, from your own stored chats.</p>
                <UsageDashboard />
              </>
            )}
            {tab === "prompt" && (
              <>
                <Heading>System prompt</Heading>
                <p className="mt-0 text-[12.5px] text-text-faint">What every chat starts with. Edit it in src/pos/prompt.py.</p>
                <SystemPromptView />
              </>
            )}
            {tab === "safety" && <Safety sandbox={data?.sandbox} />}
            {tab === "plugins" && (
              <Plugins
                data={data}
                onChanged={() => setTimeout(() => fetchTools().then(setData).catch(() => {}), 4000)}
              />
            )}
            {tab === "skills" && <Skills skills={data?.skills} />}
            {tab === "tools" && (
              <>
                <Heading>Tools</Heading>
                <p className="mt-0 text-[12.5px] text-text-faint">Everything the agent can call right now.</p>
                <ToolGraph />
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function General({ models, model, onModelChange, levels, level, onLevelChange }: Omit<SettingsPageProps, "onBack">) {
  const usable = models.filter((m) => !m.error);
  const selected = models.find((m) => m.name === model);
  return (
    <>
      <Heading>Model</Heading>
      <Row label="Default model">
        {usable.length > 1 ? (
          <Dropdown value={model} options={usable.map((m) => m.name)} onChange={onModelChange} triggerClassName="text-text" />
        ) : (
          model || "—"
        )}
      </Row>
      {levels.length > 0 && (
        <Row label="Thinking" hint="Only the levels this model has.">
          <Dropdown value={level} options={levels} onChange={onLevelChange} triggerClassName="text-text" />
        </Row>
      )}
      {selected && (
        <>
          <Row label="Context window">{selected.context_window?.toLocaleString() ?? "unknown"}</Row>
          <Row label="Price per 1M tokens" hint={selected.known ? undefined : "No rates found: costs show as $0."}>
            ${selected.rates.short.input} in · ${selected.rates.short.output} out · ${selected.rates.short.cached} cached
          </Row>
        </>
      )}
      {models.some((m) => m.error) && (
        <ul className="mt-3 grid list-none gap-1 p-0 text-[12px] text-text-faint">
          {models.filter((m) => m.error).map((m) => (
            <li key={m.name}>{m.error}</li>
          ))}
        </ul>
      )}
    </>
  );
}

function Safety({ sandbox }: { sandbox?: SandboxInfo }) {
  return (
    <>
      <Heading>Safety</Heading>
      <Row label="Shell sandbox" hint={sandbox && !sandbox.ok ? sandbox.reason : "Only the open folder is writable; secrets and other folders are hidden."}>
        {sandbox ? (sandbox.ok ? "On (bubblewrap)" : sandbox.required ? "Off — commands refused" : "Off — every command asks") : "—"}
      </Row>
      <Row label="Asks before" hint="'Always allow in this chat' skips the question for that chat.">
        shell commands, deletes, browser actions
      </Row>
      <Row label="Never reachable" hint="For file tools and shell commands alike.">
        .env, keys, ~/.ssh, pos&apos;s own data
      </Row>
    </>
  );
}

function Plugins({
  data,
  onChanged,
}: {
  data: { tools: ToolInfo[]; mcp?: Record<string, string> } | null;
  onChanged: () => void;
}) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [visible, setVisible] = useState<boolean | null>(null);
  useEffect(() => {
    fetchSettings().then((s) => setVisible(s.browser_visible)).catch(() => {});
  }, []);
  const toggleVisible = async () => {
    const saved = await saveSettings({ browser_visible: !visible });
    setVisible(saved.browser_visible);
    onChanged(); // connectors restart; their list comes back in a few seconds
  };

  const connectors = useMemo(() => {
    const byServer = new Map<string, ToolInfo[]>();
    for (const t of data?.tools ?? []) {
      if (t.source.startsWith("mcp:")) {
        const s = t.source.slice(4);
        byServer.set(s, [...(byServer.get(s) ?? []), t]);
      }
    }
    const names = new Set([...Object.keys(data?.mcp ?? {}), ...byServer.keys()]);
    return [...names].sort().map((name) => ({ name, status: data?.mcp?.[name] ?? "running", tools: byServer.get(name) ?? [] }));
  }, [data]);
  const shown = connectors.filter((c) => !q || c.name.toLowerCase().includes(q.toLowerCase()));

  return (
    <>
      <Heading>Plugins</Heading>
      <Row label="Show the browser window" hint="Watch the agent browse. Off runs it hidden. Restarts the connectors.">
        <button
          type="button"
          role="switch"
          aria-checked={!!visible}
          disabled={visible === null}
          onClick={toggleVisible}
          className={`relative h-5 w-9 rounded-full transition-colors ${visible ? "bg-accent" : "bg-surface-sunken border border-border"}`}
        >
          <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${visible ? "left-[18px]" : "left-0.5"}`} />
        </button>
      </Row>
      <div className="mt-3" />
      <SearchBox value={q} onChange={setQ} />
      {!data && <p className="text-[13px] text-text-faint">Loading…</p>}
      {shown.map((c) => {
        const ok = c.status === "running";
        return (
          <div key={c.name} className="border-b border-border py-3">
            <button type="button" onClick={() => setOpen(open === c.name ? null : c.name)} className="flex w-full items-center justify-between gap-3 text-left">
              <div className="grid gap-0.5">
                <span className="text-[13.5px] font-medium text-text">{c.name}</span>
                <span className="text-[12px] text-text-faint">
                  Connector · {ok ? `${c.tools.length} tool${c.tools.length === 1 ? "" : "s"}` : c.status}
                </span>
              </div>
              <span className={`text-[12px] ${ok ? "text-text-muted" : "text-text-faint"}`}>{ok ? "● running" : "○ off"}</span>
            </button>
            {open === c.name && c.tools.length > 0 && (
              <ul className="mt-2 grid list-none gap-1 p-0 pl-2 text-[12px]">
                {c.tools.map((t) => (
                  <li key={t.name} className="text-text-muted">
                    <span className="font-mono">{t.name.replace(`mcp__${c.name}__`, "")}</span>
                    <span className="text-text-faint"> — {t.description.split("\n")[0].slice(0, 90)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        );
      })}
      <p className="mt-4 text-[12px] text-text-faint">
        Add connectors in data/mcp.json (Claude Code&apos;s .mcp.json format). Tavily and SearXNG switch on with TAVILY_API_KEY / SEARXNG_URL in .env.
      </p>
    </>
  );
}

function Skills({ skills }: { skills?: SkillInfo[] }) {
  const [q, setQ] = useState("");
  const shown = (skills ?? []).filter((s) => !q || `${s.name} ${s.description}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <>
      <Heading>Skills</Heading>
      <p className="mt-0 text-[12.5px] text-text-faint">Instructions the agent loads with the skill tool when a task fits. Folder: skills/.</p>
      <SearchBox value={q} onChange={setQ} />
      {!skills && <p className="text-[13px] text-text-faint">Loading…</p>}
      {shown.map((s) => (
        <div key={s.name} className="border-b border-border py-3">
          <div className="text-[13.5px] font-medium text-text">{s.name}</div>
          <div className="text-[12px] text-text-faint">{s.description.slice(0, 200)}</div>
        </div>
      ))}
    </>
  );
}

function SearchBox({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <input
      value={value}
      onChange={(e) => onChange(e.target.value)}
      placeholder="Search"
      className="mb-2 w-full rounded-lg border border-border bg-surface-sunken px-2.5 py-1.5 text-[13px] text-text outline-none placeholder:text-text-faint"
    />
  );
}
