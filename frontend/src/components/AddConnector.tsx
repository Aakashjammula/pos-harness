"use client";

import { useEffect, useMemo, useState } from "react";
import { addServer, checkServer, fetchPresets, startLogin, type CheckResult, type Preset } from "@/lib/mcp";

const CATEGORY_LABELS: Record<string, string> = {
  dev: "Developer",
  docs: "Docs",
  productivity: "Productivity",
  design: "Design",
  crm: "CRM",
  finance: "Finance",
  data: "Data",
  search: "Search & web",
  comms: "Chat",
};

const AUTH_LABELS: Record<Preset["auth"], string> = { oauth: "Sign in", none: "No sign-in", header: "API key" };

/** "Add connector": browse ready-made ones (search, categories), or a custom
 * one the way claude.ai does it -- name and URL, a live check of the
 * server's sign-in chain, then how to authenticate. */
export function AddConnector({ onClose, onAdded, preset: initial }: { onClose: () => void; onAdded: () => void; preset?: Preset }) {
  const [catalog, setCatalog] = useState<{ presets: Preset[]; categories: string[]; redirect_uri: string } | null>(null);
  const [q, setQ] = useState("");
  const [category, setCategory] = useState("all");
  const [preset, setPreset] = useState<Preset | null>(initial ?? null);
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [advanced, setAdvanced] = useState(!!initial?.own_app);
  const [name, setName] = useState(initial?.name ?? "");
  const [url, setUrl] = useState(initial?.url ?? "");
  const [checking, setChecking] = useState(false);
  const [check, setCheck] = useState<CheckResult | null>(null);
  // From the Plugins page: a picked preset goes straight to sign-in; "Custom connector" to the URL form.
  const [step, setStep] = useState<"browse" | "url" | "auth">(initial ? "auth" : "url");
  const [auth, setAuth] = useState<"oauth" | "none">(initial && initial.auth !== "oauth" ? "none" : "oauth");
  const [headers, setHeaders] = useState<{ key: string; value: string }[]>(
    initial?.auth === "header" && initial.header ? [{ key: initial.header, value: initial.value_prefix ?? "" }] : [],
  );
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    fetchPresets()
      .then(setCatalog)
      .catch(() => {}); // no list: the custom form still works
  }, []);

  const shown = useMemo(() => {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    const hits = (catalog?.presets ?? []).filter(
      (p) =>
        (category === "all" || p.category === category) &&
        words.every((w) => `${p.name} ${p.description} ${p.category} ${CATEGORY_LABELS[p.category] ?? ""}`.toLowerCase().includes(w)),
    );
    // Name matches first ("lin" -> Linear before "pipelines").
    const named = (p: Preset) => words.length > 0 && words.every((w) => p.name.toLowerCase().includes(w));
    return [...hits.filter(named), ...hits.filter((p) => !named(p))];
  }, [catalog, q, category]);

  const pick = (p: Preset) => {
    setPreset(p);
    setName(p.name);
    setUrl(p.url);
    setAuth(p.auth === "oauth" ? "oauth" : "none");
    setHeaders(p.auth === "header" && p.header ? [{ key: p.header, value: p.value_prefix ?? "" }] : []);
    setAdvanced(!!p.own_app);
    setError(null);
    setStep("auth");
  };

  const custom = () => {
    setPreset(null);
    setName("");
    setUrl("");
    setHeaders([]);
    setAdvanced(false);
    setStep("url");
  };

  const runCheck = async () => {
    setError(null);
    setChecking(true);
    setCheck(null);
    try {
      const r = await checkServer(url.trim());
      setCheck(r);
      setAuth(r.result === "open" ? "none" : "oauth");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Check failed.");
    } finally {
      setChecking(false);
    }
  };

  const add = async () => {
    setBusy(true);
    setError(null);
    try {
      const key = await addServer({
        name: name.trim(),
        url: url.trim(),
        auth,
        headers: Object.fromEntries(headers.filter((h) => h.key.trim()).map((h) => [h.key.trim(), h.value])),
        ...(auth === "oauth" && clientId.trim() ? { client_id: clientId.trim(), client_secret: clientSecret.trim() || undefined } : {}),
      });
      if (auth === "oauth") {
        // The server's own login page, in a new tab; it comes back to pos.
        const page = await startLogin(key);
        if (page) window.open(page, "_blank", "noopener");
      }
      onAdded();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't add it.");
    } finally {
      setBusy(false);
    }
  };

  const input =
    "w-full rounded-lg border border-border bg-surface-sunken px-3 py-2 text-[13px] text-text outline-none placeholder:text-text-faint focus:border-accent";
  const detected = (k: "oauth" | "none") =>
    check && ((k === "oauth" && check.result === "oauth") || (k === "none" && check.result === "open")) ? (
      <span className="ml-2 rounded-full border border-border px-1.5 py-px text-[10.5px] text-text-faint">Detected</span>
    ) : null;

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 p-6" onClick={onClose}>
      <div className="w-[min(560px,96vw)] rounded-2xl border border-border bg-bg p-5 shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="mb-1 flex items-center justify-between">
          <h2 className="m-0 text-[15px] font-semibold text-text">{step === "browse" ? "Add connector" : preset ? `Add ${preset.name}` : "Add custom connector"}</h2>
          <button type="button" onClick={onClose} aria-label="Close" className="text-text-muted hover:text-text">✕</button>
        </div>
        <p className="mt-0 mb-4 text-[12.5px] text-text-faint">Connect pos to an MCP server: its tools join the agent&apos;s.</p>

        {step === "browse" ? (
          <>
            <input className={input} placeholder="Search connectors" value={q} onChange={(e) => setQ(e.target.value)} autoFocus aria-label="Search connectors" />
            <div className="mt-2 mb-2 flex flex-wrap gap-1.5">
              {["all", ...(catalog?.categories ?? [])].map((c) => (
                <button
                  key={c}
                  type="button"
                  onClick={() => setCategory(c)}
                  className={`rounded-full border px-2.5 py-0.5 text-[12px] ${
                    category === c ? "border-text bg-text text-bg" : "border-border text-text-muted hover:text-text"
                  }`}
                >
                  {c === "all" ? "All" : (CATEGORY_LABELS[c] ?? c)}
                </button>
              ))}
            </div>
            <div className="max-h-[52vh] overflow-y-auto rounded-xl border border-border">
              {!catalog && <p className="m-0 p-4 text-[13px] text-text-faint">Loading…</p>}
              {catalog && shown.length === 0 && <p className="m-0 p-4 text-[13px] text-text-faint">No connector matches. Try a custom one below.</p>}
              {shown.map((p) => (
                <button
                  key={p.name}
                  type="button"
                  disabled={p.added}
                  onClick={() => pick(p)}
                  className="flex w-full items-start gap-3 border-b border-border px-3.5 py-2.5 text-left last:border-b-0 hover:bg-surface-sunken disabled:cursor-default disabled:hover:bg-transparent"
                >
                  <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border bg-surface-sunken text-[13px] font-semibold uppercase text-text-muted">
                    {p.name[0]}
                  </span>
                  <span className="grid min-w-0 flex-1 gap-0.5">
                    <span className="text-[13.5px] font-medium text-text">{p.name}</span>
                    <span className="truncate text-[12px] text-text-faint">{p.description}</span>
                  </span>
                  <span className="shrink-0 rounded-full border border-border px-1.5 py-px text-[10.5px] text-text-faint">
                    {p.added ? "Added" : p.own_app ? "Own app" : AUTH_LABELS[p.auth]}
                  </span>
                </button>
              ))}
            </div>
            <p className="mt-3 mb-0 text-[11.5px] text-text-faint">
              Only use connectors from developers you trust: their tools can read and change things on your behalf.
            </p>
          </>
        ) : step === "url" ? (
          <>
            <input className={input} placeholder="Name" value={name} onChange={(e) => setName(e.target.value)} autoFocus />
            <p className="mt-1 mb-3 text-[11.5px] text-text-faint">Shown in the connectors list.</p>
            <input
              className={input}
              placeholder="MCP server URL"
              value={url}
              onChange={(e) => {
                setUrl(e.target.value);
                setCheck(null);
              }}
            />
            <p className="mt-1 mb-3 text-[11.5px] text-text-faint">
              The HTTPS address where the server accepts MCP requests, e.g. https://mcp.example.com/mcp.
            </p>
            {(checking || check) && (
              <div className="mb-3 rounded-xl border border-border p-3">
                <div className="mb-2 text-[12.5px] text-text-muted">{checking ? "Checking the server…" : "Checked"}</div>
                {check?.steps.map((s) => (
                  <div key={s.label} className="flex items-center justify-between py-1 text-[13px]">
                    <span className="text-text">
                      <span className={s.ok ? "text-accent" : "text-danger"}>{s.ok ? "✓" : "✕"}</span> {s.label}
                    </span>
                    <span className="rounded-md border border-border px-1.5 text-[11px] text-text-faint">{s.status ?? "—"}</span>
                  </div>
                ))}
                {check && <div className={`mt-2 text-[12.5px] ${check.result === "error" ? "text-danger" : "text-text-muted"}`}>{check.message}</div>}
              </div>
            )}
            <p className="text-[11.5px] text-text-faint">
              Only use connectors from developers you trust: their tools can read and change things on your behalf.
            </p>
          </>
        ) : (
          <>
            <div className="mb-3 text-[13px] text-text">
              {name} <span className="ml-1 font-mono text-[11.5px] text-text-faint">{url}</span>
            </div>
            {preset?.note && (
              <div className="mb-3 rounded-xl border border-border p-3 text-[12.5px] text-text-muted">
                {preset.note}{" "}
                <a href={preset.docs} target="_blank" rel="noopener noreferrer" className="text-accent underline">
                  Docs
                </a>
              </div>
            )}
            <div className="mb-2 text-[13px] font-medium text-text">Authentication</div>
            {(["oauth", "none"] as const).map((k) => (
              <label key={k} className="mb-2 flex cursor-pointer gap-2.5 text-[13px]">
                <input type="radio" checked={auth === k} onChange={() => setAuth(k)} className="mt-1" />
                <span>
                  <span className="text-text">{k === "oauth" ? "Sign in" : "No sign-in"}</span>
                  {detected(k)}
                  <span className="block text-[12px] text-text-faint">
                    {k === "oauth"
                      ? `Sign in through the server's own login page (OAuth${check?.dcr ? ", registers pos automatically" : ""}).`
                      : "For open servers, or ones that use an API key header instead."}
                  </span>
                </span>
              </label>
            ))}
            {auth === "oauth" && (
              <div className="mt-3">
                <button type="button" onClick={() => setAdvanced(!advanced)} className="text-[12.5px] text-text-muted hover:text-text">
                  {advanced ? "▾" : "▸"} Advanced: your own OAuth app
                </button>
                {advanced && (
                  <div className="mt-2">
                    <p className="mt-0 mb-2 text-[12px] text-text-faint">
                      For servers that don&apos;t register pos automatically. Create an OAuth app on the service with redirect URL{" "}
                      <span className="font-mono text-text-muted">{catalog?.redirect_uri ?? "/mcp/oauth/callback"}</span>, then paste its details.
                    </p>
                    <div className="flex gap-2">
                      <input className={input} placeholder="Client ID" value={clientId} onChange={(e) => setClientId(e.target.value)} />
                      <input className={input} placeholder="Client secret (if any)" type="password" value={clientSecret} onChange={(e) => setClientSecret(e.target.value)} />
                    </div>
                  </div>
                )}
              </div>
            )}
            <div className="mt-4 mb-1 text-[13px] font-medium text-text">Request headers</div>
            <p className="mt-0 mb-2 text-[12px] text-text-faint">Sent with every request, e.g. an API key. Stored in pos&apos;s data folder, never shown again.</p>
            {headers.map((h, i) => (
              <div key={i} className="mb-2 flex gap-2">
                <input className={input} placeholder="Header" value={h.key} onChange={(e) => setHeaders(headers.map((x, j) => (j === i ? { ...x, key: e.target.value } : x)))} />
                <input className={input} placeholder="Value" type="password" value={h.value} onChange={(e) => setHeaders(headers.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)))} />
                <button type="button" onClick={() => setHeaders(headers.filter((_, j) => j !== i))} className="text-text-faint hover:text-text">✕</button>
              </div>
            ))}
            {headers.length < 4 && (
              <button type="button" onClick={() => setHeaders([...headers, { key: "", value: "" }])} className="rounded-lg border border-border px-2.5 py-1 text-[12.5px] text-text-muted hover:text-text">
                + Add header
              </button>
            )}
          </>
        )}

        {error && <div className="mt-3 text-[12.5px] text-danger">{error}</div>}
        <div className="mt-5 flex justify-end gap-2">
          {step === "browse" && (
            <button type="button" onClick={custom} className="mr-auto rounded-lg border border-border px-3 py-1.5 text-[13px] text-text-muted hover:text-text">Custom connector…</button>
          )}
          {step !== "browse" && (catalog || step === "auth") && (
            <button type="button" onClick={() => setStep(step === "auth" && !preset ? "url" : "browse")} className="rounded-lg border border-border px-3 py-1.5 text-[13px] text-text-muted hover:text-text">Back</button>
          )}
          <button type="button" onClick={onClose} className="rounded-lg border border-border px-3 py-1.5 text-[13px] text-text-muted hover:text-text">Cancel</button>
          {step === "browse" ? null : step === "url" ? (
            check && check.result !== "error" ? (
              <button type="button" onClick={() => setStep("auth")} className="rounded-lg bg-text px-3 py-1.5 text-[13px] font-medium text-bg">Continue</button>
            ) : (
              <button type="button" disabled={!name.trim() || !url.trim() || checking} onClick={runCheck} className="rounded-lg bg-text px-3 py-1.5 text-[13px] font-medium text-bg disabled:opacity-40">
                {checking ? "Checking…" : "Check server"}
              </button>
            )
          ) : (
            <button type="button" disabled={busy} onClick={add} className="rounded-lg bg-text px-3 py-1.5 text-[13px] font-medium text-bg disabled:opacity-40">
              {busy ? "Adding…" : auth === "oauth" ? "Add and sign in" : "Add"}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
