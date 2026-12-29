import { useCallback, useEffect, useState } from "react";
import type { ModelInfo } from "@/lib/models";
import { labelModels } from "@/lib/modelNames";
import {
  DAYS,
  TEMPLATES,
  browserZone,
  createSchedule,
  deleteSchedule,
  formatTokens,
  formatWhen,
  fromSpec,
  listSchedules,
  relative,
  runScheduleNow,
  scheduleRuns,
  schedulerStatus,
  toSpec,
  updateSchedule,
  type RunStatus,
  type Schedule,
  type ScheduleRun,
  type SchedulePermission,
  type SchedulerStatus,
  type Template,
  type WhenParts,
} from "@/lib/schedules";
import { Dropdown } from "./Dropdown";
import { ConfirmDialog } from "./ConfirmDialog";
import { ClockIcon, PencilIcon, TrashIcon } from "./icons";

interface ScheduledPageProps {
  /** Folders the user has worked in: the ones a task may run in. */
  folders: string[];
  currentFolder: string | null;
  models: ModelInfo[];
  defaultModel: string;
  onOpenChat: (threadId: string, folder: string) => void;
  onBack: () => void;
  onOpenSidebar?: () => void;
}

const PERMISSIONS: { value: SchedulePermission; label: string; hint: string }[] = [
  { value: "read_only", label: "Read only", hint: "Looks and runs commands (like tests), never changes files." },
  { value: "auto", label: "Auto", hint: "Runs what Auto mode runs; anything it would ask about is refused." },
  { value: "full", label: "Full", hint: "Runs everything, except unsandboxed shell commands." },
];

const STATUS: Record<RunStatus, { icon: string; label: string; tone: string }> = {
  queued: { icon: "…", label: "Queued", tone: "text-text-faint" },
  running: { icon: "◐", label: "Running", tone: "text-accent" },
  done: { icon: "✓", label: "Done", tone: "text-accent" },
  failed: { icon: "✕", label: "Failed", tone: "text-danger" },
  skipped: { icon: "↷", label: "Skipped", tone: "text-text-faint" },
  missed: { icon: "○", label: "Missed", tone: "text-text-faint" },
  interrupted: { icon: "⚠", label: "Interrupted", tone: "text-danger" },
};

function basename(path: string): string {
  return path.replace(/[/\\]+$/, "").split(/[/\\]/).pop() || path;
}

/** Asks once, on the first task you make, so a finished run can tell you. */
function askForNotifications() {
  try {
    if ("Notification" in window && Notification.permission === "default") void Notification.requestPermission();
  } catch {
    // not available here; the sidebar's dot still says it
  }
}

function Switch({ on, onChange, label }: { on: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      onClick={(e) => {
        e.stopPropagation();
        onChange(!on);
      }}
      className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${on ? "bg-accent" : "border border-border bg-surface-sunken"}`}
    >
      <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${on ? "left-[18px]" : "left-0.5"}`} />
    </button>
  );
}

const btn = "rounded-lg border border-border px-3 py-1.5 text-[12.5px] font-medium text-text-muted hover:bg-surface-sunken hover:text-text disabled:opacity-40";
const primary = "rounded-lg bg-accent px-3 py-1.5 text-[12.5px] font-medium text-white hover:opacity-90 disabled:opacity-40";
const field = "rounded-lg border border-border bg-surface-sunken px-3 py-1.5 text-[13px] text-text outline-none placeholder:text-text-faint focus:border-accent";
const input = `w-full ${field}`;

/** Tasks that run on their own at set times, like claude.ai's Scheduled page. */
export function ScheduledPage({ folders, currentFolder, models, defaultModel, onOpenChat, onBack, onOpenSidebar }: ScheduledPageProps) {
  const [tab, setTab] = useState<"yours" | "templates">("yours");
  const [items, setItems] = useState<Schedule[] | null>(null);
  const [status, setStatus] = useState<SchedulerStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The form: a new task (maybe from a template), or one being edited.
  const [editing, setEditing] = useState<{ schedule?: Schedule; template?: Template } | null>(null);
  const [pendingDelete, setPendingDelete] = useState<Schedule | null>(null);
  const [openHistory, setOpenHistory] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());

  const refresh = useCallback(async () => {
    try {
      const [list, st] = await Promise.all([listSchedules(), schedulerStatus()]);
      setItems(list);
      setStatus(st);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
      setItems((prev) => prev ?? []);
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state only when the fetch completes
    refresh();
    const poll = setInterval(refresh, 10_000);
    const tick = setInterval(() => setNow(Date.now()), 5_000);
    return () => {
      clearInterval(poll);
      clearInterval(tick);
    };
  }, [refresh]);

  const act = async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
    await refresh();
  };

  return (
    <main className="flex min-w-0 flex-1 flex-col overflow-hidden bg-bg">
      <div className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-2.5">
        {onOpenSidebar && (
          <button type="button" onClick={onOpenSidebar} className="rounded p-1 text-text-muted hover:text-text min-[901px]:hidden" aria-label="Open chats">
            ☰
          </button>
        )}
        <ClockIcon className="h-4 w-4 text-text-muted" />
        <h1 className="m-0 text-[14.5px] font-semibold">Scheduled</h1>
        <div className="flex-1" />
        <button type="button" onClick={onBack} className={btn} aria-label="Close scheduled tasks">
          Back to chat
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-[820px] px-5 py-6">
          <div className="mb-1 flex flex-wrap items-end justify-between gap-3">
            <div>
              <h2 className="m-0 text-[20px] font-semibold text-text">Scheduled tasks</h2>
              <p className="m-0 mt-1 text-[12.5px] text-text-faint">
                A prompt that runs on its own, each time in a new chat. Runs only while pos is running.
                {status && (
                  <span className={status.running ? "" : "text-danger"}>
                    {" "}
                    {status.running
                      ? status.last_tick
                        ? `Timer checked ${relative(status.last_tick, now).replace("in ", "")}.`
                        : "Timer starting…"
                      : "The timer isn't running."}
                    {status.last_error && ` Last error: ${status.last_error}`}
                  </span>
                )}
                {status?.daily_token_limit != null && (
                  <span className={status.tokens_today >= status.daily_token_limit ? "text-danger" : ""}>
                    {" "}
                    Today: {formatTokens(status.tokens_today)} of {formatTokens(status.daily_token_limit)} tokens.
                  </span>
                )}
              </p>
            </div>
            <button type="button" className={primary} onClick={() => setEditing({})}>
              + New task
            </button>
          </div>

          <div className="mt-4 mb-4 flex gap-1 border-b border-border" role="tablist">
            {(["yours", "templates"] as const).map((t) => (
              <button
                key={t}
                type="button"
                role="tab"
                aria-selected={tab === t}
                onClick={() => setTab(t)}
                className={`-mb-px border-b-2 px-3 py-2 text-[13px] ${tab === t ? "border-accent font-medium text-text" : "border-transparent text-text-muted hover:text-text"}`}
              >
                {t === "yours" ? "Yours" : "Templates"}
              </button>
            ))}
          </div>

          {error && <p className="mb-3 rounded-lg border border-border bg-surface-sunken px-3 py-2 text-[12.5px] text-danger">{error}</p>}

          {tab === "templates" ? (
            <div className="grid gap-3 sm:grid-cols-2">
              {TEMPLATES.map((t) => (
                <button
                  key={t.key}
                  type="button"
                  onClick={() => setEditing({ template: t })}
                  className="rounded-xl border border-border bg-surface-sunken p-4 text-left transition-colors hover:border-text-muted"
                >
                  <div className="text-[13.5px] font-semibold text-text">{t.name}</div>
                  <div className="mt-1 text-[12.5px] leading-snug text-text-muted">{t.blurb}</div>
                  <div className="mt-2 flex flex-wrap gap-1.5 text-[11px] text-text-faint">
                    <span className="rounded-full border border-border px-2 py-0.5">{PERMISSIONS.find((p) => p.value === t.permission)?.label}</span>
                    {t.allow_browser && <span className="rounded-full border border-border px-2 py-0.5">Browser</span>}
                  </div>
                </button>
              ))}
            </div>
          ) : items === null ? (
            <p className="text-[13px] text-text-faint">Loading…</p>
          ) : items.length === 0 ? (
            <div className="flex flex-col items-center rounded-2xl border border-dashed border-border px-6 py-12 text-center">
              <ClockIcon className="h-8 w-8 text-text-faint" />
              <p className="m-0 mt-3 text-[14px] font-medium text-text">No scheduled tasks yet</p>
              <p className="m-0 mt-1 max-w-[420px] text-[12.5px] text-text-faint">
                Start from a template, set one up yourself, or ask in any chat: “every weekday at 8, tell me what changed here”.
              </p>
              <div className="mt-4 flex gap-2">
                <button type="button" className={btn} onClick={() => setTab("templates")}>
                  Browse templates
                </button>
                <button type="button" className={primary} onClick={() => setEditing({})}>
                  Set up manually
                </button>
              </div>
            </div>
          ) : (
            <ul className="m-0 flex list-none flex-col gap-2 p-0">
              {items.map((s) => (
                <li key={s.id} className="rounded-xl border border-border bg-surface-sunken">
                  <div className="flex items-start gap-3 p-3.5">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className={`text-[14px] font-semibold ${s.enabled ? "text-text" : "text-text-faint"}`}>{s.name}</span>
                        <span className="text-[12px] text-text-muted">{s.when_text}</span>
                        {s.last_run && (
                          <span className={`text-[12px] ${STATUS[s.last_run.status].tone}`} title={s.last_run.error ?? undefined}>
                            {STATUS[s.last_run.status].icon} {STATUS[s.last_run.status].label}
                          </span>
                        )}
                      </div>
                      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[12px] text-text-faint">
                        <span title={s.folder}>{basename(s.folder)}</span>
                        <span>{s.model}</span>
                        <span>{PERMISSIONS.find((p) => p.value === s.permission)?.label}</span>
                        {s.allow_browser && <span>Browser</span>}
                        {s.email_result && <span>Emails result</span>}
                        <span title="Spending limit per run">≤ {formatTokens(s.token_limit)} tokens</span>
                        <span>
                          {s.enabled ? `Next: ${formatWhen(s.next_run_at)} (${relative(s.next_run_at, now)})` : "Paused"}
                        </span>
                      </div>
                    </div>
                    <Switch
                      on={s.enabled}
                      label={s.enabled ? `Pause ${s.name}` : `Turn on ${s.name}`}
                      onChange={(on) => act(() => updateSchedule(s.id, { enabled: on }))}
                    />
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 border-t border-border px-3.5 py-2">
                    <button type="button" className={btn} onClick={() => act(() => runScheduleNow(s.id))}>
                      Run now
                    </button>
                    <button
                      type="button"
                      className={btn}
                      aria-expanded={openHistory === s.id}
                      onClick={() => setOpenHistory(openHistory === s.id ? null : s.id)}
                    >
                      History
                    </button>
                    <div className="flex-1" />
                    <button type="button" className="rounded p-1.5 text-text-faint hover:text-text" aria-label={`Edit ${s.name}`} title="Edit" onClick={() => setEditing({ schedule: s })}>
                      <PencilIcon className="h-4 w-4" />
                    </button>
                    <button type="button" className="rounded p-1.5 text-text-faint hover:text-danger" aria-label={`Delete ${s.name}`} title="Delete" onClick={() => setPendingDelete(s)}>
                      <TrashIcon className="h-4 w-4" />
                    </button>
                  </div>
                  {openHistory === s.id && (
                    <History scheduleId={s.id} folder={s.folder} version={s.last_run?.id ?? 0} lastStatus={s.last_run?.status} onOpenChat={onOpenChat} />
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {editing && (
        <ScheduleForm
          schedule={editing.schedule}
          template={editing.template}
          // A task's folder stays offered even with no chat left in it.
          folders={[...new Set([...folders, ...(items ?? []).map((s) => s.folder)])]}
          currentFolder={currentFolder}
          models={models}
          defaultModel={defaultModel}
          status={status}
          onCancel={() => setEditing(null)}
          onSaved={async () => {
            if (!editing.schedule) askForNotifications();
            setEditing(null);
            setTab("yours");
            await refresh();
          }}
        />
      )}
      {pendingDelete && (
        <ConfirmDialog
          title={`Delete "${pendingDelete.name}"?`}
          body="The task and its run history go. Chats its runs made stay in the sidebar."
          confirmLabel="Delete"
          danger
          onConfirm={() => {
            const s = pendingDelete;
            setPendingDelete(null);
            void act(() => deleteSchedule(s.id));
          }}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </main>
  );
}

function History({
  scheduleId,
  folder,
  version,
  lastStatus,
  onOpenChat,
}: {
  scheduleId: number;
  folder: string;
  version: number;
  lastStatus?: RunStatus;
  onOpenChat: (threadId: string, folder: string) => void;
}) {
  const [runs, setRuns] = useState<ScheduleRun[] | null>(null);
  useEffect(() => {
    let cancelled = false;
    scheduleRuns(scheduleId)
      .then((r) => !cancelled && setRuns(r))
      .catch(() => !cancelled && setRuns([]));
    return () => {
      cancelled = true;
    };
    // Reload when a new run appears or the latest one changes state.
  }, [scheduleId, version, lastStatus]);

  if (runs === null) return <p className="m-0 border-t border-border px-3.5 py-2 text-[12px] text-text-faint">Loading…</p>;
  if (runs.length === 0) return <p className="m-0 border-t border-border px-3.5 py-2 text-[12px] text-text-faint">No runs yet.</p>;
  return (
    <ul className="m-0 list-none border-t border-border p-0">
      {runs.map((r) => {
        const st = STATUS[r.status];
        return (
          <li key={r.id} className="flex items-start gap-2.5 border-b border-border px-3.5 py-2 text-[12.5px] last:border-b-0">
            <span className={`w-4 shrink-0 text-center ${st.tone}`} aria-hidden="true">
              {st.icon}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-x-2">
                <span className="text-text">{formatWhen(r.started_at ?? r.due_at)}</span>
                <span className={st.tone}>{st.label}</span>
                {r.cost != null && r.cost > 0 && (
                  <span className="text-text-faint" title="Estimated from list prices">
                    ~${r.cost.toFixed(4)}
                  </span>
                )}
                {r.cost == null && r.tokens != null && r.tokens > 0 && r.status !== "running" && (
                  <span className="text-text-faint">cost unknown</span>
                )}
                {r.tokens != null && r.tokens > 0 && <span className="text-text-faint">{formatTokens(r.tokens)} tokens</span>}
              </div>
              {r.error && <div className="mt-0.5 text-text-faint">{r.error}</div>}
              {r.email_status && (
                <div className={`mt-0.5 ${r.email_status.startsWith("failed") ? "text-danger" : "text-text-faint"}`}>Email {r.email_status}</div>
              )}
            </div>
            {r.thread_id && (r.status === "done" || r.status === "failed" || r.status === "running") && (
              <button type="button" className="shrink-0 text-[12px] text-accent hover:underline" onClick={() => onOpenChat(r.thread_id!, folder)}>
                Open chat
              </button>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function ScheduleForm({
  schedule,
  template,
  folders,
  currentFolder,
  models,
  defaultModel,
  status,
  onCancel,
  onSaved,
}: {
  schedule?: Schedule;
  template?: Template;
  folders: string[];
  currentFolder: string | null;
  models: ModelInfo[];
  defaultModel: string;
  status: SchedulerStatus | null;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const labels = labelModels(models.filter((m) => !m.error));
  const usable = labels.map((m) => m.id);
  const [name, setName] = useState(schedule?.name ?? template?.name ?? "");
  const [prompt, setPrompt] = useState(schedule?.prompt ?? template?.prompt ?? "");
  const [folder, setFolder] = useState(schedule?.folder ?? currentFolder ?? folders[0] ?? "");
  const [model, setModel] = useState(schedule?.model ?? defaultModel);
  const [when, setWhen] = useState<WhenParts>(
    schedule ? fromSpec(schedule.when_spec) : template?.when ?? { frequency: "weekdays", time: "08:00", days: ["mon"], every: 2, unit: "hours" }
  );
  const [permission, setPermission] = useState<SchedulePermission>(schedule?.permission ?? template?.permission ?? "read_only");
  const [browser, setBrowser] = useState(schedule?.allow_browser ?? template?.allow_browser ?? false);
  const [catchUp, setCatchUp] = useState(schedule?.catch_up ?? template?.catch_up ?? true);
  const [catchUpTouched, setCatchUpTouched] = useState(!!schedule);
  const [email, setEmail] = useState(schedule?.email_result ?? false);
  const emailReady = !!status?.email_configured;
  // In thousands of tokens: easier to type than 500000.
  const [limitK, setLimitK] = useState(String(Math.round((schedule?.token_limit ?? status?.default_token_limit ?? 500_000) / 1000)));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const folderOptions = [...new Set([folder, ...folders].filter(Boolean))];

  const setFrequency = (frequency: WhenParts["frequency"]) => {
    setWhen((w) => ({ ...w, frequency }));
    // Catching up suits a daily or weekly task; an interval runs again soon anyway.
    if (!catchUpTouched) setCatchUp(frequency !== "every");
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    const input = {
      name,
      prompt,
      folder,
      model,
      when_spec: toSpec(when),
      permission,
      allow_browser: browser,
      catch_up: catchUp,
      email_result: email,
      token_limit: Math.round(Number(limitK) * 1000),
      ...(schedule ? {} : { timezone: browserZone() }),
    };
    try {
      if (schedule) await updateSchedule(schedule.id, input);
      else await createSchedule(input);
      onSaved();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const label = "mb-1 block text-[12px] font-medium text-text-muted";
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4" onClick={onCancel}>
      <div
        role="dialog"
        aria-label={schedule ? "Edit scheduled task" : "New scheduled task"}
        className="flex max-h-[92vh] w-[min(560px,96vw)] flex-col overflow-hidden rounded-2xl border border-border bg-bg shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="border-b border-border px-5 py-3 text-[14.5px] font-semibold">{schedule ? "Edit task" : "New scheduled task"}</div>
        <div className="flex flex-col gap-3.5 overflow-y-auto px-5 py-4">
          <div>
            <label className={label} htmlFor="st-name">Name</label>
            <input id="st-name" className={input} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} placeholder="Daily briefing" />
          </div>
          <div>
            <label className={label} htmlFor="st-prompt">What should it do?</label>
            <textarea
              id="st-prompt"
              className={`${input} min-h-[110px] resize-y`}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder="Summarise what changed in this folder since yesterday."
            />
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <span className={label}>Folder</span>
              {folderOptions.length ? (
                <Dropdown value={folder} options={folderOptions} onChange={setFolder} labels={Object.fromEntries(folderOptions.map((f) => [f, basename(f)]))} />
              ) : (
                <p className="m-0 text-[12px] text-text-faint">Open a folder first.</p>
              )}
            </div>
            <div>
              <span className={label}>Model</span>
              <Dropdown value={model} options={usable.length ? usable : [model]} onChange={setModel} labels={Object.fromEntries(labels.map((m) => [m.id, `${m.name} · ${m.provider}`]))} />
            </div>
          </div>
          <div>
            <span className={label}>When</span>
            <div className="flex flex-wrap items-center gap-2">
              <Dropdown
                value={when.frequency}
                options={["daily", "weekdays", "weekly", "every"]}
                labels={{ daily: "Every day", weekdays: "Weekdays", weekly: "Weekly", every: "Every" }}
                onChange={(v) => setFrequency(v as WhenParts["frequency"])}
              />
              {when.frequency === "every" ? (
                <>
                  <input
                    type="number"
                    aria-label="Interval"
                    min={1}
                    className={`${field} w-20`}
                    value={when.every}
                    onChange={(e) => setWhen({ ...when, every: Math.max(1, Number(e.target.value) || 1) })}
                  />
                  <Dropdown value={when.unit} options={["minutes", "hours"]} onChange={(v) => setWhen({ ...when, unit: v as "minutes" | "hours" })} />
                </>
              ) : (
                <>
                  <span className="text-[12.5px] text-text-muted">at</span>
                  <input type="time" aria-label="Time" className={`${field} w-28`} value={when.time} onChange={(e) => setWhen({ ...when, time: e.target.value })} />
                </>
              )}
            </div>
            {when.frequency === "weekly" && (
              <div className="mt-2 flex flex-wrap gap-1">
                {DAYS.map((d) => {
                  const on = when.days.includes(d);
                  return (
                    <button
                      key={d}
                      type="button"
                      aria-pressed={on}
                      onClick={() => setWhen({ ...when, days: on ? when.days.filter((x) => x !== d) : [...when.days, d] })}
                      className={`rounded-lg border px-2.5 py-1 text-[12px] capitalize ${on ? "border-accent bg-accent-tint text-text" : "border-border text-text-muted"}`}
                    >
                      {d}
                    </button>
                  );
                })}
              </div>
            )}
            {when.frequency === "every" && <p className="m-0 mt-1 text-[11.5px] text-text-faint">Counted from midnight; at least 15 minutes.</p>}
          </div>
          <div>
            <span className={label}>While it runs, nobody can approve anything</span>
            <div className="grid gap-1.5">
              {PERMISSIONS.map((p) => (
                <label key={p.value} className={`flex cursor-pointer items-start gap-2 rounded-lg border px-3 py-2 ${permission === p.value ? "border-accent" : "border-border"}`}>
                  <input type="radio" name="st-permission" className="mt-0.5" checked={permission === p.value} onChange={() => setPermission(p.value)} />
                  <span>
                    <span className="block text-[13px] text-text">{p.label}</span>
                    <span className="block text-[11.5px] text-text-faint">{p.hint}</span>
                  </span>
                </label>
              ))}
            </div>
          </div>
          <label className="flex items-center gap-2 text-[13px] text-text">
            <input type="checkbox" checked={browser} onChange={(e) => setBrowser(e.target.checked)} />
            Let it use the browser (for reading web pages)
          </label>
          <div className="flex items-center justify-between gap-4">
            <span className="text-[13px] text-text">
              Email me the result
              <span className="block text-[11.5px] text-text-faint">
                {emailReady
                  ? "Sent when a run finishes, unless it had nothing new."
                  : "Set POS_SMTP_HOST and POS_SMTP_FROM in .env to turn this on (see .env.example)."}
              </span>
            </span>
            <Switch on={email} label="Email me the result" onChange={(v) => setEmail(v && emailReady)} />
          </div>
          <div className="flex items-center justify-between gap-4">
            <label className="text-[13px] text-text" htmlFor="st-limit">
              Spending limit per run
              <span className="block text-[11.5px] text-text-faint">
                Tokens in and out over all its model calls; the run stops when it reaches this.
                {status?.daily_token_limit != null && ` All tasks together: ${formatTokens(status.daily_token_limit)} a day.`}
              </span>
            </label>
            <span className="flex shrink-0 items-center gap-1.5 text-[12.5px] text-text-muted">
              <input
                id="st-limit"
                type="number"
                min={10}
                max={50000}
                step={10}
                className={`${field} w-24`}
                value={limitK}
                onChange={(e) => setLimitK(e.target.value)}
              />
              k tokens
            </span>
          </div>
          <div className="flex items-center justify-between gap-4">
            <span className="text-[13px] text-text">
              Run when pos opens if missed
              <span className="block text-[11.5px] text-text-faint">Once, for the latest time missed in the last 7 days.</span>
            </span>
            <Switch
              on={catchUp}
              label="Run when pos opens if missed"
              onChange={(v) => {
                setCatchUp(v);
                setCatchUpTouched(true);
              }}
            />
          </div>
          {error && <p className="m-0 text-[12.5px] text-danger">{error}</p>}
        </div>
        <div className="flex justify-end gap-2 border-t border-border px-5 py-3">
          <button type="button" className={btn} onClick={onCancel}>
            Cancel
          </button>
          <button type="button" className={primary} disabled={saving || !name.trim() || !prompt.trim() || !folder} onClick={save}>
            {saving ? "Saving…" : schedule ? "Save" : "Create task"}
          </button>
        </div>
      </div>
    </div>
  );
}
