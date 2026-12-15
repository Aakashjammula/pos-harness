import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchHfStatus,
  HF_CONNECTED_APPS_URL,
  HF_NEW_TOKEN_URL,
  HF_TOKENS_URL,
  hfDeviceCancel,
  hfDevicePoll,
  hfDeviceStart,
  hfLogin,
  hfLogout,
  hfUseExternal,
  type HfDeviceFlow,
  type HfSource,
  type HfStatus,
} from "@/lib/hf";

const SOURCE_LABEL: Record<HfSource, string> = {
  oauth: "signed in with pos",
  pasted: "pasted token",
  env: "from the HF_TOKEN setting",
  "hf-cli": "from the Hugging Face CLI",
};

const EXTERNAL_LABEL = { env: "the HF_TOKEN setting", "hf-cli": "your Hugging Face CLI login" } as const;

const btn = "shrink-0 rounded-lg border border-border px-2.5 py-1 text-[12px] text-text-muted hover:text-text disabled:opacity-40";
const btnPrimary =
  "shrink-0 rounded-lg bg-accent px-2.5 py-1 text-[12px] font-medium text-white hover:bg-accent-hover disabled:opacity-40";
const link = "text-accent underline";

function Ext({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer" className={link}>
      {children}
    </a>
  );
}

/** Log in to Hugging Face so pos can download gated models. */
export function HuggingFaceLogin({
  bare = false,
  onChange,
}: { bare?: boolean; onChange?: (st: HfStatus) => void } = {}) {
  const [st, setSt] = useState<HfStatus | null>(null);
  const [paste, setPaste] = useState(false);
  const [token, setToken] = useState("");
  const [flow, setFlow] = useState<HfDeviceFlow | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<React.ReactNode>(null);

  const onChangeRef = useRef(onChange);
  useEffect(() => {
    onChangeRef.current = onChange;
  }, [onChange]);
  const show = useCallback((s: HfStatus) => {
    setSt(s);
    onChangeRef.current?.(s);
  }, []);

  const load = useCallback(async () => {
    try {
      show(await fetchHfStatus());
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not check the login.");
    }
  }, [show]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state after an await
    void load();
  }, [load]);

  // While signing in, ask pos every 2 s whether Hugging Face approved it.
  const flowId = flow?.state === "pending" ? flow.id : null;
  useEffect(() => {
    if (!flowId) return;
    let stop = false;
    const timer = setInterval(async () => {
      try {
        const f = await hfDevicePoll(flowId);
        if (stop) return;
        if (f.state === "pending") return;
        setFlow(null);
        if (f.state === "done") {
          setNote(null);
          void load();
        } else if (f.state !== "cancelled") setErr(f.error ?? "Sign-in failed.");
      } catch (e) {
        if (stop) return;
        setFlow(null);
        setErr(e instanceof Error ? e.message : "Sign-in failed.");
      }
    }, 2000);
    return () => {
      stop = true;
      clearInterval(timer);
    };
  }, [flowId, load]);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setErr(null);
    try {
      await fn();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  };

  const login = () =>
    run(async () => {
      show(await hfLogin(token));
      setToken("");
      setPaste(false);
      setNote(null);
    });

  const signIn = () =>
    run(async () => {
      setNote(null);
      setPaste(false);
      setFlow(await hfDeviceStart());
    });

  const cancelSignIn = () => {
    if (flow) void hfDeviceCancel(flow.id).catch(() => {});
    setFlow(null);
  };

  const logout = () =>
    run(async () => {
      const out = await hfLogout();
      show(out);
      // pos's own login is gone but HF_TOKEN / the CLI login is still there: say so.
      const fallback =
        (out.stopped === "oauth" || out.stopped === "pasted") && (out.source === "env" || out.source === "hf-cli") ? (
          <>
            {" "}
            pos now uses your {out.source === "env" ? "HF_TOKEN setting" : "Hugging Face CLI login"}; choose
            &ldquo;Stop using in pos&rdquo; to stop that too.
          </>
        ) : null;
      setNote(
        out.stopped === "oauth" ? (
          <>
            Signed out. To also remove pos's access, open <Ext href={HF_CONNECTED_APPS_URL}>connected applications</Ext>.
            {fallback}
          </>
        ) : out.stopped === "pasted" ? (
          <>
            Token removed from pos. You can delete it at <Ext href={HF_TOKENS_URL}>huggingface.co/settings/tokens</Ext>.
            {fallback}
          </>
        ) : null,
      );
    });

  const resumeExternal = () =>
    run(async () => {
      show(await hfUseExternal());
      setNote(null);
    });

  const external = st?.source === "env" || st?.source === "hf-cli";
  const canSignIn = !!st?.oauth_available;

  let line: React.ReactNode;
  if (!st) line = err ? null : "Checking…";
  else if (st.logged_in) {
    line = (
      <>
        Logged in{st.name ? <> as <span className="font-medium text-text">{st.name}</span></> : null}
        {st.source ? ` · ${SOURCE_LABEL[st.source]}` : ""}
      </>
    );
  } else if (st.signin_expired) {
    line = <span className="text-warn">Your Hugging Face sign-in expired. Sign in again.</span>;
  } else if (st.ignored_source) {
    line = <>Not using {EXTERNAL_LABEL[st.ignored_source]}. Log in here, or use it again.</>;
  } else line = "Some models (like Phonon) need a free Hugging Face account to download.";

  let sub: React.ReactNode = null;
  if (st?.logged_in) {
    if (st.error)
      sub = (
        <span className="text-warn">
          {st.error}{" "}
          <button type="button" onClick={() => setPaste(true)} className={`${link} bg-transparent p-0`}>
            Log in again
          </button>
        </span>
      );
    else if (st.can_read_gated === false)
      sub = (
        <span className="text-warn">
          This token can't download gated models.{" "}
          <a
            href={HF_NEW_TOKEN_URL}
            target="_blank"
            rel="noreferrer"
            className={link}
            onClick={() => setPaste(true)}
          >
            Fix
          </a>{" "}
          — create one with "Read access to public gated repos", then paste it.
        </span>
      );
    else if (st.signin_expired)
      sub = <span className="text-warn">Your pos sign-in expired, so pos uses this login instead.</span>;
    else if (st.can_read_gated) sub = "Can download gated models. Used only for those downloads.";
    else sub = "Used only to download gated models.";
  } else if (st?.ignored_source) {
    sub = (
      <>
        <code className="font-mono">hf auth logout</code> signs out of Hugging Face everywhere.
      </>
    );
  }

  const loggedOut = !!st && !st.logged_in;

  return (
    <div className={bare ? "" : "border-t border-border pt-5"}>
      <div className="flex items-center justify-between gap-4">
        <div className="min-w-0">
          {!bare && <div className="text-[13.5px] font-medium text-text">Hugging Face</div>}
          {line && <p className="m-0 mt-0.5 text-[12px] text-text-faint">{line}</p>}
          {sub && <p className="m-0 mt-0.5 text-[12px] text-text-faint">{sub}</p>}
        </div>
        {st && !flow && (
          <div className="flex shrink-0 items-center gap-2">
            {st.logged_in && (
              <button type="button" disabled={busy} onClick={() => void logout()} className={btn}>
                {external ? "Stop using in pos" : "Log out"}
              </button>
            )}
            {!st.logged_in && st.ignored_source && (
              <button type="button" disabled={busy} onClick={() => void resumeExternal()} className={btn}>
                Use it again
              </button>
            )}
            {loggedOut && (
              <button type="button" onClick={() => setPaste((o) => !o)} className={btn}>
                {paste ? "Cancel" : canSignIn ? "Paste a token" : "Log in"}
              </button>
            )}
            {loggedOut && canSignIn && (
              <button type="button" disabled={busy} onClick={() => void signIn()} className={btnPrimary}>
                Sign in with Hugging Face
              </button>
            )}
          </div>
        )}
      </div>

      {flow && (
        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg bg-surface-sunken px-3 py-2.5">
          <div className="min-w-0 flex-1 text-[12px] text-text-muted">
            <div>
              Your code:{" "}
              <span className="select-all font-mono text-[14px] font-semibold tracking-wider text-text">
                {flow.user_code}
              </span>
            </div>
            <div className="mt-0.5 text-text-faint">Approve it on Hugging Face. Waiting…</div>
          </div>
          <a href={flow.verification_uri_complete} target="_blank" rel="noreferrer" className={btnPrimary}>
            Open Hugging Face
          </a>
          <button type="button" onClick={cancelSignIn} className={btn}>
            Cancel
          </button>
        </div>
      )}

      {paste && st && !flow && (
        <form
          className="mt-3 rounded-lg bg-surface-sunken px-3 py-2.5"
          onSubmit={(e) => {
            e.preventDefault();
            void login();
          }}
        >
          <ol className="m-0 mb-2 list-decimal pl-4 text-[12px] text-text-muted">
            <li>
              <Ext href={HF_NEW_TOKEN_URL}>Create a token</Ext> (the form is prefilled with "Read access to public
              gated repos").
            </li>
            <li>Paste it here. pos checks it with Hugging Face and keeps it on this computer only.</li>
          </ol>
          <div className="flex gap-2">
            <input
              type="password"
              autoComplete="off"
              spellCheck={false}
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="hf_…"
              aria-label="Hugging Face token"
              className="min-w-0 flex-1 rounded-lg border border-border bg-bg px-2.5 py-1.5 font-mono text-[12px] text-text outline-none focus:border-accent"
            />
            <button type="submit" disabled={busy || !token.trim()} className={btnPrimary.replace("py-1", "py-1.5")}>
              {busy ? "Checking…" : "Log in"}
            </button>
            {st.logged_in && (
              <button type="button" onClick={() => setPaste(false)} className={btn}>
                Cancel
              </button>
            )}
          </div>
          {st.logged_in && canSignIn && (
            <p className="m-0 mt-2 text-[12px] text-text-muted">
              Or{" "}
              <button type="button" disabled={busy} onClick={() => void signIn()} className={`${link} bg-transparent p-0`}>
                sign in with Hugging Face
              </button>
              .
            </p>
          )}
        </form>
      )}

      {note && <p className="m-0 mt-2 text-[12px] text-text-faint">{note}</p>}
      {err && (
        <div role="alert" className="mt-2 text-[12px] text-danger">
          {err}
        </div>
      )}
    </div>
  );
}
