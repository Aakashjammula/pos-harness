"use client";

import { useState } from "react";
import { addServer, checkServer, startLogin, type CheckResult } from "@/lib/mcp";

/** "Add custom connector", the way claude.ai does it: name and URL, a live
 * check of the server's sign-in chain, then how to authenticate. */
export function AddConnector({ onClose, onAdded }: { onClose: () => void; onAdded: () => void }) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [checking, setChecking] = useState(false);
  const [check, setCheck] = useState<CheckResult | null>(null);
  const [step, setStep] = useState<"url" | "auth">("url");
  const [auth, setAuth] = useState<"oauth" | "none">("oauth");
  const [headers, setHeaders] = useState<{ key: string; value: string }[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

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
      <div className="w-[min(520px,96vw)] rounded-2xl border border-border bg-bg p-5 shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="mb-1 flex items-center justify-between">
          <h2 className="m-0 text-[15px] font-semibold text-text">Add custom connector</h2>
          <button type="button" onClick={onClose} aria-label="Close" className="text-text-muted hover:text-text">✕</button>
        </div>
        <p className="mt-0 mb-4 text-[12.5px] text-text-faint">Connect pos to an MCP server: its tools join the agent&apos;s.</p>

        {step === "url" ? (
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
          {step === "auth" && (
            <button type="button" onClick={() => setStep("url")} className="rounded-lg border border-border px-3 py-1.5 text-[13px] text-text-muted hover:text-text">Back</button>
          )}
          <button type="button" onClick={onClose} className="rounded-lg border border-border px-3 py-1.5 text-[13px] text-text-muted hover:text-text">Cancel</button>
          {step === "url" ? (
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
