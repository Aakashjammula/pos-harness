import { useCallback, useEffect, useState } from "react";
import { fetchHfStatus, HF_TOKENS_URL, hfLogin, hfLogout, type HfStatus } from "@/lib/hf";

const SOURCE_LABEL: Record<NonNullable<HfStatus["source"]>, string> = {
  pos: "saved in pos",
  env: "from HF_TOKEN",
  "hf-cli": "from hf auth login",
};

/** Log in to Hugging Face so pos can download gated models. */
export function HuggingFaceLogin({ bare = false }: { bare?: boolean } = {}) {
  const [st, setSt] = useState<HfStatus | null>(null);
  const [open, setOpen] = useState(false);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setSt(await fetchHfStatus());
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not check the login.");
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sets state after an await
    void load();
  }, [load]);

  const login = async () => {
    setBusy(true);
    setErr(null);
    try {
      setSt(await hfLogin(token));
      setToken("");
      setOpen(false);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Login failed.");
    } finally {
      setBusy(false);
    }
  };

  const logout = async () => {
    setBusy(true);
    setErr(null);
    try {
      setSt(await hfLogout());
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Logout failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={bare ? "" : "border-t border-border pt-5"}>
      <div className="flex items-center justify-between gap-4">
        <div className="min-w-0">
          {!bare && <div className="text-[13.5px] font-medium text-text">Hugging Face</div>}
          <p className="m-0 mt-0.5 text-[12px] text-text-faint">
            {st?.logged_in ? (
              st.error ? (
                <span className="text-warn">{st.error}</span>
              ) : (
                <>
                  Logged in{st.name ? <> as <span className="font-medium text-text">{st.name}</span></> : null}
                  {st.source ? ` · ${SOURCE_LABEL[st.source]}` : ""}. Used only to download gated models.
                </>
              )
            ) : (
              "Some models (like Phonon) need a free Hugging Face account to download."
            )}
          </p>
        </div>
        {st?.logged_in && st.source === "pos" ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => void logout()}
            className="shrink-0 rounded-lg border border-border px-2.5 py-1 text-[12px] text-text-muted hover:text-text disabled:opacity-40"
          >
            Log out
          </button>
        ) : !st?.logged_in ? (
          <button
            type="button"
            onClick={() => setOpen((o) => !o)}
            className="shrink-0 rounded-lg border border-border px-2.5 py-1 text-[12px] font-medium text-text hover:border-text-muted"
          >
            {open ? "Cancel" : "Log in"}
          </button>
        ) : null}
      </div>

      {open && !st?.logged_in && (
        <form
          className="mt-3 rounded-lg bg-surface-sunken px-3 py-2.5"
          onSubmit={(e) => {
            e.preventDefault();
            void login();
          }}
        >
          <ol className="m-0 mb-2 list-decimal pl-4 text-[12px] text-text-muted">
            <li>
              Create a <span className="font-medium">Read</span> token at{" "}
              <a href={HF_TOKENS_URL} target="_blank" rel="noreferrer" className="text-accent underline">
                huggingface.co/settings/tokens
              </a>
              .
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
            <button
              type="submit"
              disabled={busy || !token.trim()}
              className="rounded-lg bg-accent px-3 py-1.5 text-[12px] font-medium text-white hover:bg-accent-hover disabled:opacity-40"
            >
              {busy ? "Checking…" : "Log in"}
            </button>
          </div>
        </form>
      )}

      {err && (
        <div role="alert" className="mt-2 text-[12px] text-danger">
          {err}
        </div>
      )}
    </div>
  );
}
