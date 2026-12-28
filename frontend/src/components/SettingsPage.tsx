import { useCallback, useEffect, useMemo, useRef, useState } from "react";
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
import { AddConnector } from "./AddConnector";
import { AddLocalConnector } from "./AddLocalConnector";
import { ProvidersSettings } from "./ProvidersSettings";
import { listTrustedFolders, setFolderTrust } from "@/lib/files";
import { addPermissionRule, getHooks, getPermissionRules, removePermissionRule } from "@/lib/commands";
import { fetchPresets, listServers, removeServer, startLogin, type LocalPreset, type Preset, type ServerInfo } from "@/lib/mcp";
import { Dropdown } from "./Dropdown";
import { SystemPromptView } from "./SystemPromptView";
import { SystemSettings } from "./SystemSettings";
import { Switch } from "./Switch";
import { DesktopOptions } from "./DesktopOptions";
import { ReadAloudSettings } from "./ReadAloudSettings";
import { VoiceSetup } from "./VoiceSetup";
import { ToolGraph, shortName } from "./ToolGraph";
import { UsageDashboard } from "./UsageDashboard";
import { exportSessionsUrl } from "@/lib/usage";
import { useClickOutside } from "@/hooks/useClickOutside";
import { normalizeSandbox } from "@/lib/modes";

interface SettingsPageProps {
  models: ModelInfo[];
  model: string;
  onModelChange: (model: string) => void;
  levels: string[];
  level: string;
  onLevelChange: (level: string) => void;
  onProvidersChanged: () => void;
  onTrustChanged?: () => void;
  initialTab?: Tab;
  onBack: () => void;
}

export type Tab = "general" | "providers" | "voice" | "readaloud" | "system" | "usage" | "prompt" | "safety" | "plugins" | "skills" | "tools";
/** Where you are in Settings: a page, plus what is open inside it. */
interface View {
  tab: Tab;
  plugin?: string; // a connector's detail, on the Plugins page
  group?: string; // a tool group, on the Tools page
}

const NAV: (Tab | "-")[] = ["general", "providers", "voice", "readaloud", "system", "usage", "-", "prompt", "safety", "-", "plugins", "skills", "tools"];
const LABELS: Record<Tab, string> = {
  general: "General",
  providers: "Providers",
  voice: "Voice input",
  readaloud: "Text to speech",
  system: "System",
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
export function SettingsPage({ models, model, onModelChange, levels, level, onLevelChange, onProvidersChanged, onTrustChanged, initialTab = "general", onBack }: SettingsPageProps) {
  const [history, setHistory] = useState<View[]>([{ tab: initialTab }]);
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
  const escapeInterceptRef = useRef<(() => boolean) | null>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (escapeInterceptRef.current?.()) return;
      onBack();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onBack]);

  // Connectors restart after a change; poll a few times so the new state shows
  // (a sign-in finishes whenever the user completes it in the other tab).
  const timersRef = useRef<ReturnType<typeof setTimeout>[]>([]);
  const scheduleReload = useCallback(
    (ms: number) => {
      const id = setTimeout(() => {
        timersRef.current = timersRef.current.filter((t) => t !== id);
        reload();
      }, ms);
      timersRef.current.push(id);
    },
    [reload],
  );
  useEffect(() => {
    return () => {
      timersRef.current.forEach(clearTimeout);
      timersRef.current = [];
    };
  }, []);

  const reloadSoon = useCallback(() => {
    [1500, 5000, 10000, 20000, 40000].forEach(scheduleReload);
  }, [scheduleReload]);
  // Saving restarts the connectors; their new state shows a few seconds later.
  const update = async (changes: Partial<UiSettings>) => {
    try {
      setSettings(await saveSettings(changes));
      scheduleReload(1500);
      scheduleReload(6000);
    } catch {
      // keep previous settings if save fails
    }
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
        <div className="flex min-h-0 flex-1 max-[680px]:flex-col">
          <nav className="flex w-[210px] shrink-0 flex-col gap-0.5 border-r border-border p-3 max-[680px]:max-h-[180px] max-[680px]:w-full max-[680px]:overflow-y-auto max-[680px]:border-r-0 max-[680px]:border-b">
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
              <General
                settings={settings}
                onUpdate={update}
                models={models}
                model={model}
                onModelChange={onModelChange}
                levels={levels}
                level={level}
                onLevelChange={onLevelChange}
              />
            )}
            {view.tab === "providers" && <ProvidersSettings onProvidersChanged={onProvidersChanged} />}
            {view.tab === "voice" && <VoiceSetup variant="settings" />}
            {view.tab === "readaloud" && (
              <>
                <Title sub="The speaker button under a reply reads it aloud with a voice that runs on this computer.">
                  Text to speech
                </Title>
                <ReadAloudSettings />
              </>
            )}
            {view.tab === "system" && <SystemSettings />}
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
            {view.tab === "safety" && <Safety sandbox={data?.sandbox} onTrustChanged={onTrustChanged} />}
            {view.tab === "plugins" &&
              (view.plugin ? (
                <PluginDetail
                  name={view.plugin}
                  data={data}
                  settings={settings}
                  onUpdate={update}
                  onReload={reloadSoon}
                  onRemoved={() => {
                    reloadSoon();
                    go({ tab: "plugins" });
                  }}
                />
              ) : (
                <Plugins
                  data={data}
                  settings={settings}
                  onUpdate={update}
                  onReload={reloadSoon}
                  onOpen={(p) => go({ tab: "plugins", plugin: p })}
                  escapeInterceptRef={escapeInterceptRef}
                />
              ))}
            {view.tab === "skills" && (
              <Plugins
                key="skills"
                initialKind="skills"
                data={data}
                settings={settings}
                onUpdate={update}
                onReload={reloadSoon}
                onOpen={(p) => go({ tab: "plugins", plugin: p })}
                escapeInterceptRef={escapeInterceptRef}
              />
            )}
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

const IMAGE_MODES: Record<UiSettings["image_reader"], string> = {
  off: "Off",
  ocr: "Read the text (OCR)",
  vision: "Describe with a vision model",
};
const TESSERACT = "Tesseract (on this computer)";

function General({
  models,
  model,
  onModelChange,
  levels,
  level,
  onLevelChange,
  settings,
  onUpdate,
}: Omit<SettingsPageProps, "onBack" | "onProvidersChanged" | "onTrustChanged"> & {
  settings: UiSettings | null;
  onUpdate: (changes: Partial<UiSettings>) => void;
}) {
  const usable = models.filter((m) => !m.error);
  const selected = models.find((m) => m.name === model);
  const seeing = usable.filter((m) => m.vision).map((m) => m.name);
  const mode = settings?.image_reader ?? "off";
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
      <Row label="Image vision" hint="Whether the selected model accepts image attachments.">
        <span className={selected?.vision ? "text-text" : "text-text-faint"}>
          {selected?.vision ? "Available" : "Not available"}
        </span>
      </Row>
      <Row
        label="Images for models that can't see"
        hint="Off: the model is told it can't view the image. OCR: it gets the image's text. Vision model: it gets a description from a model that can see."
      >
        <Dropdown
          value={mode}
          options={Object.keys(IMAGE_MODES)}
          labels={IMAGE_MODES}
          onChange={(v) => onUpdate({ image_reader: v as UiSettings["image_reader"] })}
          triggerClassName="text-text"
        />
      </Row>
      {mode === "ocr" && (
        <Row label="OCR with" hint="Tesseract reads only the characters. An OCR-tuned vision model (e.g. PaddleOCR-VL) handles harder layouts.">
          <Dropdown
            value={settings?.ocr_model || TESSERACT}
            options={[TESSERACT, ...seeing]}
            onChange={(v) => onUpdate({ ocr_model: v === TESSERACT ? "" : v })}
            triggerClassName="text-text"
          />
        </Row>
      )}
      {mode === "vision" && (
        <Row label="Vision model" hint={seeing.length ? "Any model that can see; small ones are enough." : "No model that can see is set up yet: add one under Providers."}>
          {seeing.length ? (
            <Dropdown
              value={settings?.vision_model && seeing.includes(settings.vision_model) ? settings.vision_model : "Choose…"}
              options={seeing}
              onChange={(v) => onUpdate({ vision_model: v })}
              triggerClassName="text-text"
            />
          ) : (
            "—"
          )}
        </Row>
      )}
      <Row label="Session data" hint="Download stored chats, turns, tool calls, and usage stats as JSON.">
        <a
          href={exportSessionsUrl()}
          download="pos-sessions-export.json"
          className="rounded-md border border-border px-2.5 py-1 text-[12.5px] font-medium text-text hover:bg-surface-sunken"
        >
          Export JSON
        </a>
      </Row>
      {levels.length > 0 && (
        <Row label="Thinking" hint="Only the levels this model has.">
          <Dropdown value={level} options={levels} onChange={onLevelChange} triggerClassName="text-text" />
        </Row>
      )}
      {selected && (
        <>
          <Row label="Context window">{selected.context_window?.toLocaleString("en-US") ?? "unknown"}</Row>
          <Row label="Price per 1M tokens" hint={selected.known ? undefined : "No rates found: its cost shows as unknown. Map an Azure deployment to its model in .env (POS_MODELS=prod-chat=gpt-5)."}>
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

function Safety({ sandbox, onTrustChanged }: { sandbox?: SandboxInfo; onTrustChanged?: () => void }) {
  const sandboxAvailable = !!sandbox && (sandbox.available ?? sandbox.ok);
  const [trusted, setTrusted] = useState<{ folder: string; trusted_at: string }[]>([]);
  const [rules, setRules] = useState<string[]>([]);
  const [newRule, setNewRule] = useState("");
  const [ruleError, setRuleError] = useState<string | null>(null);
  const [hookCounts, setHookCounts] = useState<Record<string, number>>({});
  useEffect(() => {
    listTrustedFolders().then(setTrusted).catch(() => setTrusted([]));
    getPermissionRules().then((r) => setRules(r.global ?? [])).catch(() => setRules([]));
    getHooks()
      .then((h) => setHookCounts(Object.fromEntries(Object.entries(h).map(([k, v]) => [k, Array.isArray(v) ? v.length : 0]))))
      .catch(() => setHookCounts({}));
  }, []);
  const handleAddRule = async () => {
    const trimmed = newRule.trim();
    if (!trimmed) return;
    setRuleError(null);
    try {
      await addPermissionRule(trimmed, "global");
      setRules((prev) => (prev.includes(trimmed) ? prev : [...prev, trimmed]));
      setNewRule("");
    } catch (e) {
      setRuleError(e instanceof Error ? e.message : "Invalid rule.");
    }
  };
  const handleRemoveRule = async (rule: string) => {
    try {
      await removePermissionRule(rule, "global");
      setRules((prev) => prev.filter((r) => r !== rule));
    } catch {
      // keep rule if delete failed
    }
  };
  const revoke = async (folder: string) => {
    try {
      await setFolderTrust(folder, false);
      setTrusted((prev) => prev.filter((f) => f.folder !== folder));
      onTrustChanged?.();
    } catch {
      // keep folder in list if revoke fails
    }
  };
  return (
    <>
      <Title>Safety</Title>
      <Row
        label="Shell sandbox"
        hint={
          sandbox && !sandboxAvailable
            ? sandbox.reason
            : "Off by default, as in Claude Code; switch it on per chat beside the permission mode. When on, only the open folder is writable and secrets and other folders are hidden."
        }
      >
        {sandbox ? (
          sandboxAvailable ? (
            <Badge tone="ok">Available · new chats {normalizeSandbox(sandbox.level) ?? "off"}</Badge>
          ) : (
            <Badge tone="warn">{sandbox.required ? "Unavailable · refused" : "Unavailable · asks"}</Badge>
          )
        ) : (
          "—"
        )}
      </Row>
      {sandboxAvailable && (
        <Row label="Shell network" hint="What commands can reach while the sandbox is on.">
          {sandbox.network ?? "none"}
        </Row>
      )}
      <Row label="Asks before (Manual)" hint="“Always allow in this chat” skips the question for that chat.">
        edits, shell commands, network requests
      </Row>
      <Row label="Never reachable" hint="For file tools and shell commands alike.">
        .env, keys, ~/.ssh, pos&apos;s own data
      </Row>
      <div className="mt-6">
        <h3 className="m-0 text-[13.5px] font-semibold text-text">Trusted folders</h3>
        <p className="m-0 mt-1 text-[12px] text-text-faint">
          Untrusted folders ignore repo AGENTS.md and stay locked to Manual with the sandbox on until you trust them.
        </p>
        <div className="mt-2.5 divide-y divide-border rounded-xl border border-border">
          {trusted.length === 0 ? (
            <div className="px-3.5 py-2.5 text-[12.5px] text-text-faint">No trusted folders yet.</div>
          ) : (
            trusted.map((f) => (
              <div key={f.folder} className="flex items-center justify-between gap-3 px-3.5 py-2.5">
                <span className="min-w-0 truncate font-mono text-[12px] text-text">{f.folder}</span>
                <button
                  type="button"
                  onClick={() => revoke(f.folder)}
                  className="shrink-0 rounded-md border border-border px-2.5 py-1 text-[12px] text-text-muted hover:bg-surface-sunken hover:text-danger"
                >
                  Revoke
                </button>
              </div>
            ))
          )}
        </div>
      </div>

      <div className="mt-6">
        <h3 className="m-0 text-[13.5px] font-semibold text-text">Permission rules</h3>
        <p className="m-0 mt-1 text-[12px] text-text-faint">
          Persistent global allow/deny patterns (e.g. Allow(Bash(pytest *)) or Deny(Bash(rm -rf *))). Deny always wins.
        </p>
        <div className="mt-2.5 flex gap-2">
          <input
            value={newRule}
            onChange={(e) => setNewRule(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void handleAddRule();
            }}
            placeholder="Allow(Bash(pytest *))"
            className="min-w-0 flex-1 rounded-lg border border-border bg-surface-sunken px-3 py-1.5 font-mono text-[12px] text-text outline-none placeholder:text-text-faint focus:border-accent"
          />
          <button
            type="button"
            onClick={() => void handleAddRule()}
            className="shrink-0 rounded-lg border border-border px-3 py-1.5 text-[12px] font-medium text-text hover:bg-surface-sunken"
          >
            Add rule
          </button>
        </div>
        {ruleError && <div className="mt-1.5 text-[12px] text-danger">{ruleError}</div>}
        <div className="mt-2.5 divide-y divide-border rounded-xl border border-border">
          {rules.length === 0 ? (
            <div className="px-3.5 py-2.5 text-[12.5px] text-text-faint">No custom permission rules yet.</div>
          ) : (
            rules.map((r) => (
              <div key={r} className="flex items-center justify-between gap-3 px-3.5 py-2">
                <span className="min-w-0 truncate font-mono text-[12px] text-text">{r}</span>
                <button
                  type="button"
                  onClick={() => void handleRemoveRule(r)}
                  className="shrink-0 rounded-md border border-border px-2.5 py-1 text-[12px] text-text-muted hover:bg-surface-sunken hover:text-danger"
                >
                  Remove
                </button>
              </div>
            ))
          )}
        </div>
      </div>

      <div className="mt-6">
        <h3 className="m-0 text-[13.5px] font-semibold text-text">Lifecycle hooks</h3>
        <p className="m-0 mt-1 text-[12px] text-text-faint">
          Configured in ~/.config/pos/hooks.json (or .pos/hooks.json in trusted repos):{" "}
          {Object.values(hookCounts).reduce((a, b) => a + b, 0) === 0
            ? "none active."
            : Object.entries(hookCounts)
                .filter(([, n]) => n > 0)
                .map(([k, n]) => `${k} (${n})`)
                .join(" · ")}
        </p>
      </div>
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
  if (status === "needs sign-in") return <Badge tone="warn">Sign in needed</Badge>;
  return <Badge tone="warn">Failed</Badge>;
}

interface PluginProps {
  data: ToolData | null;
  settings: UiSettings | null;
  onUpdate: (changes: Partial<UiSettings>) => void;
}

function EnabledSwitch({ name, status, settings, onUpdate }: { name: string; status: string } & Omit<PluginProps, "data">) {
  // Desktop control starts off, so it has a setting of its own.
  const desktop = name === "desktop";
  const off = desktop ? !settings?.desktop_control : (settings?.disabled.includes(name) ?? false);
  return (
    <Switch
      label={`Enable ${name}`}
      on={!off}
      disabled={!settings || status.startsWith("not configured")}
      onChange={(on) =>
        settings && onUpdate(desktop ? { desktop_control: on } : { disabled: on ? settings.disabled.filter((d) => d !== name) : [...settings.disabled, name] })
      }
    />
  );
}

/** User-added connectors' details (URL, sign-in), refreshed with the list. */
function useServers(data: ToolData | null): ServerInfo[] {
  const [servers, setServers] = useState<ServerInfo[]>([]);
  useEffect(() => {
    listServers().then(setServers).catch(() => {});
  }, [data]);
  return servers;
}

/** A brand logo shipped with the app (public/icons), or the letter tile
 * when there is none or it fails to load. Nothing is fetched from outside. */
function Logo({ src, name }: { src?: string | null; name: string }) {
  const [broken, setBroken] = useState(false);
  if (!src || broken) return <Initial name={name} />;
  return (
    <span className="flex h-8 w-8 shrink-0 items-center justify-center overflow-hidden rounded-lg border border-border bg-white">
      <img src={src} alt="" width={20} height={20} className="h-5 w-5 object-contain" onError={() => setBroken(true)} />
    </span>
  );
}

const SKILL_ORGS = new Set(["anthropics", "obra"]);
const BUILTIN_ICONS = new Set(["playwright", "tavily"]);
const CATEGORY_TITLES: Record<string, string> = {
  dev: "Developer tools",
  docs: "Docs & knowledge",
  productivity: "Productivity",
  design: "Design",
  crm: "CRM & support",
  finance: "Finance",
  data: "Data & analytics",
  search: "Search & web",
  comms: "Chat & meetings",
};

/** "https://github.com/obra/superpowers/tree/..." -> "obra". */
const sourceOrg = (url: string) => url.match(/github\.com\/([^/]+)/)?.[1] ?? "";
const skillIcon = (s: SkillInfo) => (SKILL_ORGS.has(sourceOrg(s.source)) ? `/icons/skills/${sourceOrg(s.source)}.png` : null);
const host = (url: string) => url.replace(/^https?:\/\//, "").split("/")[0];
const matches = (q: string, ...fields: string[]) => {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  const text = fields.join(" ").toLowerCase();
  return words.every((w) => text.includes(w));
};

/** One tile in the catalog grid: logo, name, description, byline; + on hover. */
function CatalogCard({ icon, name, description, byline, onAdd, label }: { icon?: string | null; name: string; description: string; byline: string; onAdd: () => void; label: string }) {
  return (
    <div
      role="button"
      tabIndex={0}
      onClick={onAdd}
      onKeyDown={(e) => e.key === "Enter" && onAdd()}
      className="group relative flex cursor-pointer items-start gap-3 rounded-xl px-3 py-3 hover:bg-surface-sunken"
    >
      <Logo src={icon} name={name} />
      <div className="grid min-w-0 flex-1 gap-0.5 pr-7">
        <span className="text-[13.5px] font-medium text-text">{name}</span>
        <span className="truncate text-[12px] text-text-muted">{description}</span>
        <span className="truncate text-[11.5px] text-text-faint">{byline}</span>
      </div>
      <button
        type="button"
        aria-label={label}
        onClick={(e) => {
          e.stopPropagation();
          onAdd();
        }}
        className="absolute top-3 right-3 flex h-6 w-6 items-center justify-center rounded-md border border-border bg-bg text-[15px] leading-none text-text-muted opacity-0 group-hover:opacity-100 hover:text-text focus:opacity-100"
      >
        +
      </button>
    </div>
  );
}

function Section({ title, action, children }: { title: string; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="mt-6">
      <div className="mb-1 flex items-center justify-between">
        <h3 className="m-0 text-[13.5px] font-semibold text-text">{title}</h3>
        {action}
      </div>
      {children}
    </section>
  );
}

type Kind = "all" | "connectors" | "skills";

/** Plugins, the way claude.ai lays them out: what you have first, then
 * everything you can add -- connectors by category, and skills that are off. */
function Plugins({
  data,
  settings,
  onUpdate,
  onOpen,
  onReload,
  initialKind = "all",
  escapeInterceptRef,
}: PluginProps & {
  onOpen: (name: string) => void;
  onReload: () => void;
  initialKind?: Kind;
  escapeInterceptRef?: React.RefObject<(() => boolean) | null>;
}) {
  const [q, setQ] = useState("");
  const [kind, setKind] = useState<Kind>(initialKind);
  const [adding, setAdding] = useState<{ preset?: Preset } | null>(null);
  const [addingLocal, setAddingLocal] = useState<{ preset?: LocalPreset } | null>(null);
  const [addMenu, setAddMenu] = useState(false);
  const addMenuRef = useRef<HTMLDivElement>(null);
  const closeAddMenu = useCallback(() => setAddMenu(false), []);
  useClickOutside(addMenuRef, closeAddMenu, addMenu);
  useEffect(() => {
    if (!escapeInterceptRef) return;
    escapeInterceptRef.current = () => {
      if (adding) {
        setAdding(null);
        return true;
      }
      if (addingLocal) {
        setAddingLocal(null);
        return true;
      }
      if (addMenu) {
        setAddMenu(false);
        return true;
      }
      return false;
    };
    return () => {
      escapeInterceptRef.current = null;
    };
  }, [escapeInterceptRef, adding, addingLocal, addMenu]);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [catalog, setCatalog] = useState<{ presets: Preset[]; local_presets?: LocalPreset[]; categories: string[] } | null>(null);
  const servers = useServers(data);
  useEffect(() => {
    fetchPresets().then(setCatalog).catch(() => setCatalog({ presets: [], local_presets: [], categories: [] }));
  }, [data]);

  const custom = new Map(servers.filter((s) => s.url || s.command).map((s) => [s.name, s]));
  const presetByUrl = new Map((catalog?.presets ?? []).map((p) => [p.url.replace(/\/$/, ""), p]));
  const localPresetByName = new Map(
    (catalog?.local_presets ?? []).flatMap((p) => [
      [p.id, p],
      [p.name.toLowerCase().replace(/[^a-z0-9]+/g, "_"), p],
    ]),
  );
  const connectorIcon = (name: string) => {
    const url = custom.get(name)?.url;
    if (url) {
      const icon = presetByUrl.get(url.replace(/\/$/, ""))?.icon;
      return icon ? `/${icon}` : null;
    }
    const localIcon = localPresetByName.get(name)?.icon;
    if (localIcon) return `/${localIcon}`;
    return BUILTIN_ICONS.has(name) ? `/icons/connectors/${name}.png` : null;
  };
  const overrides = settings?.skills ?? {};
  const skillOn = (s: SkillInfo) => overrides[s.name] ?? s.enabled;
  const setSkill = (name: string, on: boolean) => onUpdate({ skills: { ...overrides, [name]: on } });

  const connectors = useConnectors(data).filter((c) => matches(q, c.name, custom.get(c.name)?.url ?? ""));
  const skills = (data?.skills ?? []).filter((s) => matches(q, s.name, s.description));
  const yourSkills = skills.filter(skillOn);
  const moreSkills = skills.filter((s) => !skillOn(s));
  const presets = (catalog?.presets ?? []).filter((p) => !p.added && matches(q, p.name, p.description, p.category, CATEGORY_TITLES[p.category] ?? ""));
  const localPresets = (catalog?.local_presets ?? []).filter(
    (p) => !p.added && matches(q, p.name, p.description, p.category, "local", "uvx", "stdio", "database"),
  );
  const showConnectors = kind !== "skills";
  const showSkills = kind !== "connectors";
  type Mine = { kind: "connector"; c: Connector } | { kind: "skill"; s: SkillInfo };
  const mine: Mine[] = [
    ...(showConnectors ? connectors.map((c): Mine => ({ kind: "connector", c })) : []),
    ...(showSkills ? yourSkills.map((s): Mine => ({ kind: "skill", s })) : []),
  ];
  const toggle = (key: string) => setExpanded((prev) => {
    const next = new Set(prev);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    return next;
  });
  const showAll = (key: string, total: number) =>
    total > 6 ? (
      <button type="button" onClick={() => toggle(key)} className="text-[12.5px] text-text-muted hover:text-text">
        {expanded.has(key) ? "Show less" : `Show all ${total} →`}
      </button>
    ) : null;
  const limit = <T,>(key: string, items: T[]) => (q || expanded.has(key) ? items : items.slice(0, 6));

  const chip = (k: Kind, label: string) => (
    <button
      key={k}
      type="button"
      onClick={() => setKind(k)}
      className={`rounded-md px-2.5 py-1 text-[13px] ${kind === k ? "bg-surface-sunken font-medium text-text" : "text-text-muted hover:text-text"}`}
    >
      {label}
    </button>
  );

  return (
    <>
      <div className="flex items-start justify-between gap-3">
        <Title sub="Connectors give the agent tools from outside; skills teach it how to do specific kinds of work.">Plugins</Title>
        <div ref={addMenuRef} className="relative">
          <button type="button" onClick={() => setAddMenu((v) => !v)} className="rounded-lg bg-text px-3 py-1.5 text-[13px] font-medium text-bg">
            Add ▾
          </button>
          {addMenu && (
            <div className="absolute right-0 z-10 mt-1 w-[210px] overflow-hidden rounded-lg border border-border bg-bg py-1 shadow-xl">
              <button
                type="button"
                onClick={() => {
                  setAddMenu(false);
                  setAdding({});
                }}
                className="block w-full px-3 py-1.5 text-left text-[13px] text-text-muted hover:bg-surface-sunken hover:text-text"
              >
                Custom connector (URL)
              </button>
              <button
                type="button"
                onClick={() => {
                  setAddMenu(false);
                  setAddingLocal({});
                }}
                className="block w-full px-3 py-1.5 text-left text-[13px] text-text-muted hover:bg-surface-sunken hover:text-text"
              >
                Local command (uvx / stdio)
              </button>
            </div>
          )}
        </div>
      </div>
      {adding && (
        <AddConnector
          preset={adding.preset}
          onClose={() => setAdding(null)}
          onAdded={onReload}
        />
      )}
      {addingLocal && (
        <AddLocalConnector
          preset={addingLocal.preset}
          onClose={() => setAddingLocal(null)}
          onAdded={onReload}
        />
      )}
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <div className="min-w-[200px] flex-1 [&>input]:mb-0">
          <SearchBox value={q} onChange={setQ} />
        </div>
        <div className="flex gap-0.5">
          {chip("all", "All")}
          {chip("connectors", "Connectors")}
          {chip("skills", "Skills")}
        </div>
      </div>
      {!data && <p className="text-[13px] text-text-faint">Loading…</p>}

      <Section title="Your plugins" action={!q && showAll("yours", mine.length)}>
        <div className="overflow-hidden rounded-xl border border-border">
          {limit("yours", mine).map((item) =>
            item.kind === "connector" ? (
              (({ c }) => (
              <div
                key={c.name}
                role="button"
                tabIndex={0}
                onClick={() => onOpen(c.name)}
                onKeyDown={(e) => e.key === "Enter" && onOpen(c.name)}
                className="flex cursor-pointer items-center gap-3 border-b border-border px-4 py-3 last:border-b-0 hover:bg-surface-sunken"
              >
                <Logo src={connectorIcon(c.name)} name={c.name} />
                <div className="grid min-w-0 flex-1 gap-0.5">
                  <span className="text-[13.5px] font-medium capitalize text-text">{c.name}</span>
                  <span className="truncate text-[12px] text-text-faint">
                    {custom.has(c.name)
                      ? custom.get(c.name)?.url
                        ? `Custom connector · ${host(custom.get(c.name)?.url ?? "")}`
                        : `Local connector · ${custom.get(c.name)?.command ?? ""}`
                      : "Connector · built in"} ·{" "}
                    {c.status === "running"
                      ? `${c.tools.length} tool${c.tools.length === 1 ? "" : "s"}`
                      : c.status.replace(/^not configured: /, "")}
                  </span>
                </div>
                {statusBadge(c.status)}
                <EnabledSwitch name={c.name} status={c.status} settings={settings} onUpdate={onUpdate} />
                <span className="text-text-faint">›</span>
              </div>
              ))(item)
            ) : (
              (({ s }) => (
              <div key={s.name} className="flex items-center gap-3 border-b border-border px-4 py-3 last:border-b-0">
                <Logo src={skillIcon(s)} name={s.name} />
                <div className="grid min-w-0 flex-1 gap-0.5">
                  <span className="text-[13.5px] font-medium text-text">{s.name}</span>
                  <span className="truncate text-[12px] text-text-faint">Skill{s.source ? ` · ${sourceLabel(s.source)}` : ""}</span>
                </div>
                <Switch label={`Enable ${s.name} skill`} on disabled={!settings} onChange={(on) => setSkill(s.name, on)} />
              </div>
              ))(item)
            ),
          )}
          {data && mine.length === 0 && (
            <p className="m-0 px-4 py-3 text-[13px] text-text-faint">Nothing here{q ? " matches" : " yet"}.</p>
          )}
        </div>
      </Section>

      {showConnectors && localPresets.length > 0 && (
        <Section title="Local & Databases (uvx)" action={!q && showAll("local", localPresets.length)}>
          <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
            {limit("local", localPresets).map((p) => (
              <CatalogCard
                key={p.id}
                icon={p.icon ? `/${p.icon}` : undefined}
                name={p.name}
                description={p.description}
                byline={`Local · ${p.command} ${p.args[0] ?? ""}`}
                label={`Add ${p.name}`}
                onAdd={() => setAddingLocal({ preset: p })}
              />
            ))}
          </div>
        </Section>
      )}

      {showConnectors &&
        (catalog?.categories ?? []).map((cat) => {
          const items = presets.filter((p) => p.category === cat);
          if (!items.length) return null;
          return (
            <Section key={cat} title={CATEGORY_TITLES[cat] ?? cat} action={!q && showAll(cat, items.length)}>
              <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
                {limit(cat, items).map((p) => (
                  <CatalogCard
                    key={p.name}
                    icon={`/${p.icon}`}
                    name={p.name}
                    description={p.description}
                    byline={`Connector · ${p.own_app ? "your own app · " : ""}${p.domain}`}
                    label={`Add ${p.name}`}
                    onAdd={() => setAdding({ preset: p })}
                  />
                ))}
              </div>
            </Section>
          );
        })}

      {showSkills && moreSkills.length > 0 && (
        <Section title="More skills" action={!q && showAll("skills", moreSkills.length)}>
          <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
            {limit("skills", moreSkills).map((s) => (
              <CatalogCard
                key={s.name}
                icon={skillIcon(s)}
                name={s.name}
                description={s.description}
                byline={`Skill${s.source ? ` · ${sourceLabel(s.source)}` : ""}`}
                label={`Turn on ${s.name}`}
                onAdd={() => setSkill(s.name, true)}
              />
            ))}
          </div>
        </Section>
      )}

      <p className="mt-6 text-[12px] text-text-faint">
        Tavily and SearXNG switch on with TAVILY_API_KEY / SEARXNG_URL in .env. Connectors you add are kept in data/mcp.json.
      </p>
    </>
  );
}

function PluginDetail({ name, data, settings, onUpdate, onReload, onRemoved }: PluginProps & { name: string; onReload: () => void; onRemoved: () => void }) {
  const c = useConnectors(data).find((x) => x.name === name);
  const info = useServers(data).find((s) => s.name === name && !s.builtin);
  const [note, setNote] = useState<string | null>(null);
  if (!c) return <p className="text-[13px] text-text-faint">{data ? "Not found." : "Loading…"}</p>;
  const signIn = async () => {
    setNote(null);
    try {
      const page = await startLogin(name);
      if (page) window.open(page, "_blank", "noopener");
      setNote("Finish signing in in the new tab; this page updates when it's done.");
      onReload();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "Sign-in failed.");
    }
  };
  return (
    <>
      <div className="mb-5 flex items-center gap-3">
        <Initial name={c.name} />
        <div className="grid flex-1 gap-0.5">
          <h2 className="m-0 text-[16px] font-semibold capitalize text-text">{c.name}</h2>
          <span className="text-[12px] text-text-faint">
            {info
              ? info.url
                ? `Custom connector · ${info.url}`
                : `Local connector · ${[info.command, ...(info.args ?? [])].filter(Boolean).join(" ")}`
              : "Connector · built in"}
          </span>
        </div>
        {statusBadge(c.status)}
      </div>
      <Row label="Enabled" hint={c.status.startsWith("not configured") ? c.status : "Off removes its tools from the agent."}>
        <EnabledSwitch name={c.name} status={c.status} settings={settings} onUpdate={onUpdate} />
      </Row>
      {c.name === "desktop" && (
        <p className="m-0 border-b border-border py-3 text-[12.5px] text-text-faint">
          Lets the agent read and use the apps open on this computer. What it reads goes to the model you chat with. It asks
          before each action in Manual mode, and always for payments, credentials and terminals. While on, your desktop&apos;s
          accessibility service is switched on.
        </p>
      )}
      {c.name === "desktop" && <DesktopOptions settings={settings} onUpdate={onUpdate} />}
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
      {c.name === "playwright" && (
        <Row label="Stay signed in" hint="Keep sites logged in after a restart, so scheduled jobs can use them. Off starts each time signed out.">
          <Switch
            label="Stay signed in"
            on={settings?.browser_keep_logins ?? true}
            disabled={!settings}
            onChange={(v) => onUpdate({ browser_keep_logins: v })}
          />
        </Row>
      )}
      {c.status.startsWith("failed") && <Row label="Error">{c.status.replace(/^failed: /, "")}</Row>}
      {info?.auth === "oauth" && (
        <Row label="Sign-in" hint={c.status === "needs sign-in" ? "Sign in to use its tools." : "Signed in with the server's own login."}>
          <button type="button" onClick={signIn} className="rounded-lg border border-border px-2.5 py-1 text-[12.5px] text-text hover:bg-surface-sunken">
            {c.status === "needs sign-in" ? "Sign in" : "Sign in again"}
          </button>
        </Row>
      )}
      {info && info.headers && info.headers.length > 0 && <Row label="Request headers">{info.headers.join(", ")}</Row>}
      {info && (
        <Row label="Remove" hint="Deletes it and its sign-in from pos.">
          <button
            type="button"
            onClick={async () => {
              setNote(null);
              try {
                await removeServer(name);
                onRemoved();
              } catch (e) {
                setNote(e instanceof Error ? e.message : "Could not remove connector.");
              }
            }}
            className="rounded-lg border border-border px-2.5 py-1 text-[12.5px] text-danger hover:bg-surface-sunken"
          >
            Remove
          </button>
        </Row>
      )}
      {note && <p className="text-[12.5px] text-text-muted">{note}</p>}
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

/** "https://github.com/obra/superpowers/tree/main/skills/tdd" -> "obra/superpowers". */
function sourceLabel(url: string): string {
  const m = url.match(/github\.com\/([^/]+\/[^/]+)/);
  return m ? m[1] : url.replace(/^https?:\/\//, "");
}
