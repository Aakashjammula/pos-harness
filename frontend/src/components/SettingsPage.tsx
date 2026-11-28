"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import type { ModelInfo } from "@/lib/models";
import {
  fetchSettings,
  fetchTools,
  saveSettings,
  type SandboxInfo,
  type SkillInfo,
  type ToolInfo,
  type UiSettings,
} from "@/lib/tools";
import { Dropdown } from "./Dropdown";
import { SystemPromptView } from "./SystemPromptView";
import { ToolGraph, shortName } from "./ToolGraph";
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
/** Where you are in Settings: a page, plus what is open inside it. */
interface View {
  tab: Tab;
  plugin?: string; // a connector's detail, on the Plugins page
  group?: string; // a tool group, on the Tools page
}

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

interface ToolData {
  tools: ToolInfo[];
  skills: SkillInfo[];
  model: string;
  sandbox?: SandboxInfo;
  mcp?: Record<string, string>;
}

// -- small building blocks ---------------------------------------------------

function Row({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-6 border-b border-border py-3.5 last:border-b-0">
      <div className="grid min-w-0 gap-0.5">
        <span className="text-[13.5px] text-text">{label}</span>
        {hint && <span className="text-[12px] leading-snug text-text-faint">{hint}</span>}
      </div>
      <div className="shrink-0 text-[13px] text-text-muted">{children}</div>
    </div>
  );
}

function Title({ children, sub }: { children: React.ReactNode; sub?: string }) {
  return (
    <div className="mb-4">
      <h2 className="m-0 text-[16px] font-semibold text-text">{children}</h2>
      {sub && <p className="m-0 mt-1 text-[12.5px] text-text-faint">{sub}</p>}
    </div>
  );
}

function Switch({ on, onChange, disabled, label }: { on: boolean; onChange: (v: boolean) => void; disabled?: boolean; label: string }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      disabled={disabled}
      onClick={(e) => {
        e.stopPropagation();
        onChange(!on);
      }}
      className={`relative h-5 w-9 shrink-0 rounded-full transition-colors disabled:opacity-40 ${on ? "bg-accent" : "border border-border bg-surface-sunken"}`}
    >
      <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${on ? "left-[18px]" : "left-0.5"}`} />
    </button>
  );
}

function SearchBox({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <input
      value={value}
      onChange={(e) => onChange(e.target.value)}
      placeholder="Search"
      className="mb-3 w-full rounded-lg border border-border bg-surface-sunken px-3 py-1.5 text-[13px] text-text outline-none placeholder:text-text-faint focus:border-accent"
    />
  );
}

function Badge({ children, tone = "muted" }: { children: React.ReactNode; tone?: "ok" | "muted" | "warn" }) {
  const color =
    tone === "ok" ? "text-accent border-accent-tint bg-accent-tint" : tone === "warn" ? "text-danger border-border" : "text-text-faint border-border";
  return <span className={`rounded-full border px-2 py-0.5 text-[11px] whitespace-nowrap ${color}`}>{children}</span>;
}

function Initial({ name }: { name: string }) {
  return (
    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border bg-surface-sunken text-[13px] font-semibold uppercase text-text-muted">
      {name[0]}
    </div>
  );
}

// -- the window --------------------------------------------------------------

/** Settings as a window over the chat, menu on the left (like claude.ai),
 * with back/forward through everything opened inside it. */
export function SettingsPage({ models, model, onModelChange, levels, level, onLevelChange, onBack }: SettingsPageProps) {
  const [history, setHistory] = useState<View[]>([{ tab: "general" }]);
  const [at, setAt] = useState(0);
  const view = history[at];
  const go = useCallback(
    (next: View) => {
      setHistory((h) => [...h.slice(0, at + 1), next]);
      setAt(at + 1);
    },
    [at]
  );
  const [query, setQuery] = useState("");
  const [data, setData] = useState<ToolData | null>(null);
  const [settings, setSettings] = useState<UiSettings | null>(null);

  const reload = useCallback(() => {
    fetchTools().then(setData).catch(() => setData(null));
  }, []);
  useEffect(() => {
    reload();
    fetchSettings().then(setSettings).catch(() => {});
  }, [reload]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onBack();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onBack]);

  // Saving restarts the connectors; their new state shows a few seconds later.
  const update = async (changes: Partial<UiSettings>) => {
    setSettings(await saveSettings(changes));
    setTimeout(reload, 1500);
    setTimeout(reload, 6000);
  };

  const shown = NAV.filter((t) => t === "-" || !query || LABELS[t].toLowerCase().includes(query.toLowerCase()));
  const navBtn =
    "rounded-md px-2 py-1 text-[14px] text-text-muted hover:bg-surface-sunken hover:text-text disabled:opacity-30 disabled:hover:bg-transparent";

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-6" onClick={onBack}>
      <div
        className="flex h-[min(760px,92vh)] w-[min(1040px,96vw)] flex-col overflow-hidden rounded-2xl border border-border bg-bg shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex shrink-0 items-center gap-1 border-b border-border px-3 py-2.5">
          <button type="button" className={navBtn} disabled={at === 0} onClick={() => setAt(at - 1)} aria-label="Back">
            ←
          </button>
          <button type="button" className={navBtn} disabled={at >= history.length - 1} onClick={() => setAt(at + 1)} aria-label="Forward">
            →
          </button>
          <div className="ml-2 text-[14.5px] font-semibold">Settings</div>
          <div className="flex-1" />
          <button type="button" onClick={onBack} aria-label="Close" className={navBtn}>
            ✕
          </button>
        </div>
        <div className="flex min-h-0 flex-1">
          <nav className="flex w-[210px] shrink-0 flex-col gap-0.5 border-r border-border p-3">
            <SearchBox value={query} onChange={setQuery} />
            {shown.map((t, i) =>
              t === "-" ? (
                <div key={`sep-${i}`} className="mx-2 my-2 border-t border-border" />
              ) : (
                <button
                  key={t}
                  type="button"
                  onClick={() => (view.tab !== t || view.plugin || view.group) && go({ tab: t })}
                  className={`rounded-lg px-3 py-1.5 text-left text-[13.5px] ${
                    view.tab === t ? "bg-surface-sunken font-medium text-text" : "text-text-muted hover:bg-surface-sunken hover:text-text"
                  }`}
                >
                  {LABELS[t]}
                </button>
              )
            )}
          </nav>
          <div className="min-w-0 flex-1 overflow-y-auto px-7 py-6">
            {view.tab === "general" && (
              <General models={models} model={model} onModelChange={onModelChange} levels={levels} level={level} onLevelChange={onLevelChange} />
            )}
            {view.tab === "usage" && (
              <>
                <Title sub="Tokens, cost and activity, from your own stored chats.">Usage</Title>
                <UsageDashboard />
              </>
            )}
            {view.tab === "prompt" && (
              <>
                <Title sub="What every chat starts with. Edit it in src/pos/prompt.py.">System prompt</Title>
                <SystemPromptView />
              </>
            )}
            {view.tab === "safety" && <Safety sandbox={data?.sandbox} />}
            {view.tab === "plugins" &&
              (view.plugin ? (
                <PluginDetail name={view.plugin} data={data} settings={settings} onUpdate={update} />
              ) : (
                <Plugins data={data} settings={settings} onUpdate={update} onOpen={(p) => go({ tab: "plugins", plugin: p })} />
              ))}
            {view.tab === "skills" && <Skills skills={data?.skills} />}
            {view.tab === "tools" && (
              <>
                <Title sub={view.group ? "Hover a tool for what it does. ← goes back to all groups." : "Click a group to see its tools."}>
                  {view.group ? `Tools · ${view.group}` : "Tools"}
                </Title>
                {data ? (
                  <ToolGraph tools={data.tools} model={data.model} group={view.group ?? null} onOpenGroup={(g) => go({ tab: "tools", group: g })} />
                ) : (
                  <p className="text-[13px] text-text-faint">Loading…</p>
                )}
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

// -- pages -------------------------------------------------------------------

function General({ models, model, onModelChange, levels, level, onLevelChange }: Omit<SettingsPageProps, "onBack">) {
  const usable = models.filter((m) => !m.error);
  const selected = models.find((m) => m.name === model);
  return (
    <>
      <Title>General</Title>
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
            ${selected.rates.short.input} in · ${selected.rates.short.output} out
          </Row>
        </>
      )}
      {models.some((m) => m.error) && (
        <ul className="mt-3 grid list-none gap-1 p-0 text-[12px] text-text-faint">
          {models
            .filter((m) => m.error)
            .map((m) => (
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
      <Title>Safety</Title>
      <Row label="Shell sandbox" hint={sandbox && !sandbox.ok ? sandbox.reason : "Only the open folder is writable; secrets and other folders are hidden."}>
        {sandbox ? sandbox.ok ? <Badge tone="ok">On</Badge> : <Badge tone="warn">{sandbox.required ? "Off · refused" : "Off · asks"}</Badge> : "—"}
      </Row>
      <Row label="Asks before" hint="“Always allow in this chat” skips the question for that chat.">
        shell commands, deletes, browser actions
      </Row>
      <Row label="Never reachable" hint="For file tools and shell commands alike.">
        .env, keys, ~/.ssh, pos&apos;s own data
      </Row>
    </>
  );
}

interface Connector {
  name: string;
  status: string;
  tools: ToolInfo[];
}

function useConnectors(data: ToolData | null): Connector[] {
  return useMemo(() => {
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
}

function statusBadge(status: string) {
  if (status === "running") return <Badge tone="ok">Running</Badge>;
  if (status === "starting") return <Badge>Starting…</Badge>;
  if (status === "disabled") return <Badge>Off</Badge>;
  if (status.startsWith("not configured")) return <Badge>Not set up</Badge>;
  return <Badge tone="warn">Failed</Badge>;
}

interface PluginProps {
  data: ToolData | null;
  settings: UiSettings | null;
  onUpdate: (changes: Partial<UiSettings>) => void;
}

function EnabledSwitch({ name, status, settings, onUpdate }: { name: string; status: string } & Omit<PluginProps, "data">) {
  const off = settings?.disabled.includes(name) ?? false;
  return (
    <Switch
      label={`Enable ${name}`}
      on={!off}
      disabled={!settings || status.startsWith("not configured")}
      onChange={(on) =>
        settings && onUpdate({ disabled: on ? settings.disabled.filter((d) => d !== name) : [...settings.disabled, name] })
      }
    />
  );
}

function Plugins({ data, settings, onUpdate, onOpen }: PluginProps & { onOpen: (name: string) => void }) {
  const [q, setQ] = useState("");
  const connectors = useConnectors(data).filter((c) => !q || c.name.toLowerCase().includes(q.toLowerCase()));
  return (
    <>
      <Title sub="Connectors give the agent tools from outside: a browser, web search, your own MCP servers.">Plugins</Title>
      <SearchBox value={q} onChange={setQ} />
      {!data && <p className="text-[13px] text-text-faint">Loading…</p>}
      <div className="overflow-hidden rounded-xl border border-border">
        {connectors.map((c) => (
          <div
            key={c.name}
            role="button"
            tabIndex={0}
            onClick={() => onOpen(c.name)}
            onKeyDown={(e) => e.key === "Enter" && onOpen(c.name)}
            className="flex cursor-pointer items-center gap-3 border-b border-border px-4 py-3 last:border-b-0 hover:bg-surface-sunken"
          >
            <Initial name={c.name} />
            <div className="grid min-w-0 flex-1 gap-0.5">
              <span className="text-[13.5px] font-medium capitalize text-text">{c.name}</span>
              <span className="truncate text-[12px] text-text-faint">
                Connector ·{" "}
                {c.status === "running"
                  ? `${c.tools.length} tool${c.tools.length === 1 ? "" : "s"}`
                  : c.status.replace(/^not configured: /, "")}
              </span>
            </div>
            {statusBadge(c.status)}
            <EnabledSwitch name={c.name} status={c.status} settings={settings} onUpdate={onUpdate} />
            <span className="text-text-faint">›</span>
          </div>
        ))}
      </div>
      <p className="mt-4 text-[12px] text-text-faint">
        Add your own in data/mcp.json (Claude Code&apos;s .mcp.json format). Tavily and SearXNG switch on with TAVILY_API_KEY / SEARXNG_URL in .env.
      </p>
    </>
  );
}

function PluginDetail({ name, data, settings, onUpdate }: PluginProps & { name: string }) {
  const c = useConnectors(data).find((x) => x.name === name);
  if (!c) return <p className="text-[13px] text-text-faint">{data ? "Not found." : "Loading…"}</p>;
  return (
    <>
      <div className="mb-5 flex items-center gap-3">
        <Initial name={c.name} />
        <div className="grid flex-1 gap-0.5">
          <h2 className="m-0 text-[16px] font-semibold capitalize text-text">{c.name}</h2>
          <span className="text-[12px] text-text-faint">Connector · built in</span>
        </div>
        {statusBadge(c.status)}
      </div>
      <Row label="Enabled" hint={c.status.startsWith("not configured") ? c.status : "Off removes its tools from the agent."}>
        <EnabledSwitch name={c.name} status={c.status} settings={settings} onUpdate={onUpdate} />
      </Row>
      {c.name === "playwright" && (
        <Row label="Show the browser window" hint="Watch the agent browse. Off runs it hidden.">
          <Switch
            label="Show the browser window"
            on={!!settings?.browser_visible}
            disabled={!settings}
            onChange={(v) => onUpdate({ browser_visible: v })}
          />
        </Row>
      )}
      {c.status.startsWith("failed") && <Row label="Error">{c.status.replace(/^failed: /, "")}</Row>}
      <h3 className="mb-2 mt-6 text-[13px] font-semibold text-text">Tools ({c.tools.length})</h3>
      <div className="overflow-hidden rounded-xl border border-border">
        {c.tools.map((t) => (
          <div key={t.name} className="border-b border-border px-4 py-2.5 last:border-b-0">
            <div className="font-mono text-[12.5px] text-text">{shortName(t)}</div>
            <div className="text-[12px] text-text-faint">{t.description.split("\n")[0].slice(0, 160)}</div>
          </div>
        ))}
        {c.tools.length === 0 && <div className="px-4 py-3 text-[12.5px] text-text-faint">No tools while it isn&apos;t running.</div>}
      </div>
    </>
  );
}

function Skills({ skills }: { skills?: SkillInfo[] }) {
  const [q, setQ] = useState("");
  const shown = (skills ?? []).filter((s) => !q || `${s.name} ${s.description}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <>
      <Title sub="Instructions the agent loads with the skill tool when a task fits. They live in skills/.">Skills</Title>
      <SearchBox value={q} onChange={setQ} />
      {!skills && <p className="text-[13px] text-text-faint">Loading…</p>}
      <div className="overflow-hidden rounded-xl border border-border">
        {shown.map((s) => (
          <div key={s.name} className="flex items-start gap-3 border-b border-border px-4 py-3 last:border-b-0">
            <Initial name={s.name} />
            <div className="grid min-w-0 gap-0.5">
              <span className="text-[13.5px] font-medium text-text">{s.name}</span>
              <span className="text-[12px] text-text-faint">{s.description.slice(0, 220)}</span>
            </div>
          </div>
        ))}
      </div>
    </>
  );
}
