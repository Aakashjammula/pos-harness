import { useState } from "react";
import { addLocalServer, type LocalPreset } from "@/lib/mcp";

interface AddLocalConnectorProps {
  preset?: LocalPreset;
  onClose: () => void;
  onAdded: () => void;
}

export function AddLocalConnector({ preset, onClose, onAdded }: AddLocalConnectorProps) {
  const [name, setName] = useState(preset?.name ?? "");
  const [command, setCommand] = useState(preset?.command ?? "uvx");
  const [rawArgs, setRawArgs] = useState((preset?.args ?? []).join(" "));
  const [argValues, setArgValues] = useState<Record<string, string>>(() =>
    Object.fromEntries((preset?.arg_fields ?? []).map((f) => [f.placeholder_token, ""])),
  );
  const [envValues, setEnvValues] = useState<Record<string, string>>(() =>
    Object.fromEntries((preset?.env ?? []).map((f) => [f.key, ""])),
  );
  const [customEnv, setCustomEnv] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    if (!name.trim()) {
      setError("Name is required.");
      return;
    }
    if (!command.trim()) {
      setError("Command is required (e.g. uvx, npx).");
      return;
    }

    let finalArgs: string[];
    if (preset) {
      for (const f of preset.arg_fields ?? []) {
        if (f.required && !argValues[f.placeholder_token]?.trim()) {
          setError(`${f.label} is required.`);
          return;
        }
      }
      finalArgs = preset.args.map((a) => {
        let out = a;
        for (const [token, val] of Object.entries(argValues)) {
          out = out.replace(token, val.trim());
        }
        return out;
      });
    } else {
      finalArgs = rawArgs
        .trim()
        .split(/\s+/)
        .filter(Boolean);
    }

    const env: Record<string, string> = {};
    if (preset) {
      for (const f of preset.env) {
        const val = (envValues[f.key] ?? "").trim();
        if (f.required && !val) {
          setError(`${f.label} is required.`);
          return;
        }
        if (val) env[f.key] = val;
      }
    } else if (customEnv.trim()) {
      for (const line of customEnv.split("\n")) {
        const trimmed = line.trim();
        if (!trimmed || trimmed.startsWith("#")) continue;
        const eq = trimmed.indexOf("=");
        if (eq > 0) {
          env[trimmed.slice(0, eq).trim()] = trimmed.slice(eq + 1).trim();
        }
      }
    }

    setBusy(true);
    try {
      await addLocalServer({
        name: name.trim(),
        command: command.trim(),
        args: finalArgs,
        ...(Object.keys(env).length ? { env } : {}),
      });
      onAdded();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add connector.");
    } finally {
      setBusy(false);
    }
  };

  const inputCls =
    "w-full rounded-lg border border-border bg-surface-sunken px-3 py-1.5 text-[13px] text-text outline-none placeholder:text-text-faint focus:border-accent";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      onClick={onClose}
    >
      <form
        onSubmit={handleSubmit}
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-[480px] rounded-xl border border-border bg-bg p-5 shadow-2xl"
      >
        <div className="mb-3 flex items-start justify-between gap-3">
          <div>
            <h3 className="m-0 text-[15px] font-semibold text-text">
              {preset ? `Add ${preset.name}` : "Add local connector (stdio)"}
            </h3>
            {preset && <p className="m-0 mt-1 text-[12.5px] text-text-faint">{preset.description}</p>}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="rounded px-1.5 py-0.5 text-text-faint hover:bg-surface-sunken hover:text-text"
          >
            ✕
          </button>
        </div>

        <div className="grid gap-3">
          <label className="grid gap-1 text-[12px] text-text-muted">
            Name
            <input
              className={inputCls}
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="postgres"
              required
            />
          </label>

          {preset ? (
            <>
              {(preset.arg_fields ?? []).map((f) => (
                <label key={f.placeholder_token} className="grid gap-1 text-[12px] text-text-muted">
                  {f.label}
                  <input
                    className={inputCls}
                    value={argValues[f.placeholder_token] ?? ""}
                    onChange={(e) => setArgValues((prev) => ({ ...prev, [f.placeholder_token]: e.target.value }))}
                    placeholder={f.placeholder}
                    required={f.required}
                  />
                </label>
              ))}
              {preset.env.map((f) => (
                <label key={f.key} className="grid gap-1 text-[12px] text-text-muted">
                  {f.label} <span className="font-mono text-[11px] text-text-faint">({f.key})</span>
                  <input
                    type={f.secret ? "password" : "text"}
                    className={inputCls}
                    value={envValues[f.key] ?? ""}
                    onChange={(e) => setEnvValues((prev) => ({ ...prev, [f.key]: e.target.value }))}
                    placeholder={f.placeholder}
                    required={f.required}
                  />
                </label>
              ))}
              <div className="rounded-lg border border-border bg-surface-sunken px-3 py-2 font-mono text-[11.5px] text-text-faint">
                {preset.command} {preset.args.join(" ")}
              </div>
              {preset.note && <p className="m-0 text-[12px] leading-relaxed text-text-faint">{preset.note}</p>}
              {preset.docs && (
                <a
                  href={preset.docs}
                  target="_blank"
                  rel="noreferrer"
                  className="text-[12px] text-accent hover:underline"
                >
                  Documentation ↗
                </a>
              )}
            </>
          ) : (
            <>
              <div className="grid grid-cols-3 gap-2">
                <label className="grid gap-1 text-[12px] text-text-muted">
                  Command
                  <input
                    className={inputCls}
                    value={command}
                    onChange={(e) => setCommand(e.target.value)}
                    placeholder="uvx"
                    required
                  />
                </label>
                <label className="col-span-2 grid gap-1 text-[12px] text-text-muted">
                  Arguments (space-separated)
                  <input
                    className={inputCls}
                    value={rawArgs}
                    onChange={(e) => setRawArgs(e.target.value)}
                    placeholder="postgres-mcp --access-mode=restricted"
                  />
                </label>
              </div>
              <label className="grid gap-1 text-[12px] text-text-muted">
                Environment variables (optional, KEY=VALUE per line)
                <textarea
                  rows={3}
                  className={`${inputCls} font-mono text-[12px]`}
                  value={customEnv}
                  onChange={(e) => setCustomEnv(e.target.value)}
                  placeholder={"DATABASE_URI=postgresql://user:pass@localhost:5432/mydb"}
                />
              </label>
            </>
          )}

          {error && (
            <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-[12.5px] text-red-400">
              {error}
            </div>
          )}

          <div className="mt-1 flex items-center justify-end gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-border px-3 py-1.5 text-[12.5px] text-text-muted hover:bg-surface-sunken"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={busy}
              className="rounded-lg bg-accent px-3.5 py-1.5 text-[12.5px] font-medium text-white hover:opacity-90 disabled:opacity-50"
            >
              {busy ? "Adding…" : "Add connector"}
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}
