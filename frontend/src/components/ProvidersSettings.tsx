import { useCallback, useEffect, useRef, useState } from "react";
import {
  deleteProvider,
  listProviderCatalog,
  listProviders,
  patchProvider,
  saveProvider,
  testProvider,
  type ProviderCatalogItem,
  type ProviderInfo,
  type ProviderProtocol,
  type ProviderStatus,
  type ProviderWireApi,
} from "@/lib/providers";

interface ProvidersSettingsProps {
  onProvidersChanged: () => void;
}

// Run on a subscription through the vendor's own program and login: there is
// no key or URL to configure here.
const PLAN_HINTS: Partial<Record<ProviderProtocol, string>> = {
  claude_plan: "Uses your Claude plan through the Claude Code installed where pos runs. Sign in there with `claude auth login`.",
  codex_plan: "Uses your ChatGPT plan through the Codex installed where pos runs. Sign in there with `codex login`.",
};

function StatusBadge({ status, count }: { status: ProviderStatus; count: number }) {
  if (status === "online") {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11.5px] font-medium text-emerald-500">
        <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
        Online{count > 0 ? ` · ${count}` : ""}
      </span>
    );
  }
  if (status === "loading") {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-amber-500/15 px-2 py-0.5 text-[11.5px] font-medium text-amber-500">
        <span className="h-1.5 w-1.5 rounded-full bg-amber-500" />
        Loading model…
      </span>
    );
  }
  if (status === "offline") {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-surface-sunken px-2 py-0.5 text-[11.5px] text-text-faint">
        <span className="h-1.5 w-1.5 rounded-full bg-text-faint/60" />
        Offline
      </span>
    );
  }
  if (status === "error") {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-red-500/15 px-2 py-0.5 text-[11.5px] font-medium text-red-400">
        <span className="h-1.5 w-1.5 rounded-full bg-red-400" />
        Error
      </span>
    );
  }
  if (status === "disabled") {
    return <span className="rounded-full bg-surface-sunken px-2 py-0.5 text-[11.5px] text-text-faint">Off</span>;
  }
  return <span className="rounded-full bg-surface-sunken px-2 py-0.5 text-[11.5px] text-text-faint">Not set up</span>;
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

export function ProvidersSettings({ onProvidersChanged }: ProvidersSettingsProps) {
  const [items, setItems] = useState<ProviderInfo[]>([]);
  const [catalog, setCatalog] = useState<ProviderCatalogItem[]>([]);
  const [catalogSearch, setCatalogSearch] = useState("");
  const [catalogCategory, setCatalogCategory] = useState<"all" | "frontier" | "cloud" | "local">("all");
  const [formEnvHint, setFormEnvHint] = useState("");
  const [loading, setLoading] = useState(true);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Edit / Add form state
  const [formId, setFormId] = useState("");
  const [formName, setFormName] = useState("");
  const [formProtocol, setFormProtocol] = useState<ProviderProtocol>("openai_compatible");
  const [formBaseUrl, setFormBaseUrl] = useState("");
  const [formApiKey, setFormApiKey] = useState("");
  const [formApiVersion, setFormApiVersion] = useState("");
  const [formModels, setFormModels] = useState("");
  const [formWireApi, setFormWireApi] = useState<ProviderWireApi>("chat_completions");
  const [formLocal, setFormLocal] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);

  const reload = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [list, cat] = await Promise.all([listProviders(true), listProviderCatalog().catch(() => [])]);
      setItems(list);
      setCatalog(cat);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load providers.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    reload();
  }, [reload]);

  const startEdit = (p: ProviderInfo) => {
    setAdding(false);
    setEditingId(p.id);
    setFormId(p.id);
    setFormName(p.name);
    setFormProtocol(p.protocol);
    setFormBaseUrl(p.base_url);
    setFormApiKey("");
    setFormApiVersion(p.api_version);
    setFormModels(p.models.join(", "));
    setFormWireApi(p.wire_api);
    setFormLocal(p.local);
    setError(null);
  };

  const startAdd = () => {
    setEditingId(null);
    setAdding(true);
    setFormId("");
    setFormName("");
    setFormProtocol("openai_compatible");
    setFormBaseUrl("");
    setFormApiKey("");
    setFormApiVersion("");
    setFormModels("");
    setFormWireApi("chat_completions");
    setFormLocal(false);
    setFormEnvHint("");
    setError(null);
  };

  const startAddFromCatalog = (preset: ProviderCatalogItem) => {
    setEditingId(null);
    setAdding(true);
    setFormId(preset.id);
    setFormName(preset.name);
    setFormProtocol(preset.protocol);
    setFormBaseUrl(preset.base_url);
    setFormApiKey("");
    setFormApiVersion("");
    setFormModels(preset.models.join(", "));
    setFormWireApi(preset.wire_api);
    setFormLocal(preset.local);
    setFormEnvHint(preset.env_var);
    setError(null);
    requestAnimationFrame(() => {
      formRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  };

  const handleToggle = async (p: ProviderInfo, enabled: boolean) => {
    setBusyId(p.id);
    setError(null);
    try {
      const updated = await patchProvider(p.id, { enabled });
      setItems((prev) => prev.map((x) => (x.id === p.id ? updated : x)));
      onProvidersChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Update failed.");
    } finally {
      setBusyId(null);
    }
  };

  const handleTest = async (p: ProviderInfo) => {
    setBusyId(p.id);
    setError(null);
    try {
      const res = await testProvider(p.id);
      setItems((prev) =>
        prev.map((x) =>
          x.id === p.id
            ? { ...x, status: res.status, discovered_models: res.models, status_error: res.error }
            : x,
        ),
      );
      onProvidersChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Test failed.");
    } finally {
      setBusyId(null);
    }
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    const id = (adding ? formId : editingId || "").trim().toLowerCase();
    if (!id) {
      setError("Provider ID is required (e.g. openrouter, vllm).");
      return;
    }
    setBusyId(id);
    setError(null);
    try {
      const models = formModels
        .split(",")
        .map((m) => m.trim())
        .filter(Boolean);
      const payload: Parameters<typeof saveProvider>[0] = {
        id,
        name: formName.trim() || id,
        protocol: formProtocol,
        base_url: formBaseUrl.trim(),
        api_version: formApiVersion.trim(),
        models,
        wire_api: formWireApi,
        local: formLocal,
        enabled: true,
      };
      if (formApiKey.trim()) {
        payload.api_key = formApiKey.trim();
      }
      const saved = await saveProvider(payload);
      setItems((prev) => {
        const exists = prev.some((x) => x.id === saved.id);
        return exists ? prev.map((x) => (x.id === saved.id ? saved : x)) : [...prev, saved];
      });
      setCatalog((prev) => prev.map((c) => (c.id === saved.id ? { ...c, added: true } : c)));
      setEditingId(null);
      setAdding(false);
      onProvidersChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Save failed.");
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (p: ProviderInfo) => {
    setBusyId(p.id);
    setError(null);
    try {
      await deleteProvider(p.id);
      setItems((prev) => prev.filter((x) => x.id !== p.id));
      setCatalog((prev) => prev.map((c) => (c.id === p.id ? { ...c, added: false } : c)));
      if (editingId === p.id) setEditingId(null);
      onProvidersChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Delete failed.");
    } finally {
      setBusyId(null);
    }
  };

  const inputCls =
    "w-full rounded-md border border-border bg-surface-sunken px-2.5 py-1.5 text-[13px] text-text placeholder:text-text-faint focus:border-accent focus:outline-none";

  const renderForm = (isNew: boolean, existing?: ProviderInfo) => (
    <form ref={formRef} onSubmit={handleSave} className="mt-3 grid gap-3 rounded-lg border border-border bg-surface-sunken/50 p-3.5">
      {isNew && (
        <div className="grid grid-cols-2 gap-3">
          <label className="grid gap-1 text-[12px] text-text-muted">
            ID (lowercase, e.g. openrouter, vllm)
            <input
              className={inputCls}
              value={formId}
              onChange={(e) => setFormId(e.target.value)}
              placeholder="openrouter"
              required
            />
          </label>
          <label className="grid gap-1 text-[12px] text-text-muted">
            Display name
            <input
              className={inputCls}
              value={formName}
              onChange={(e) => setFormName(e.target.value)}
              placeholder="OpenRouter"
            />
          </label>
        </div>
      )}

      {isNew && (
        <label className="grid gap-1 text-[12px] text-text-muted">
          Protocol
          <select
            className={inputCls}
            value={formProtocol}
            onChange={(e) => setFormProtocol(e.target.value as ProviderProtocol)}
          >
            <option value="openai_compatible">OpenAI-compatible (OpenRouter, DeepSeek, Groq, vLLM, …)</option>
            <option value="anthropic">Anthropic (Claude native)</option>
            <option value="google_genai">Google Gemini (native)</option>
            <option value="openai">OpenAI (native)</option>
            <option value="azure_openai">Azure OpenAI</option>
          </select>
        </label>
      )}

      {formProtocol !== "openai" && formProtocol !== "anthropic" && formProtocol !== "google_genai" && (
        <label className="grid gap-1 text-[12px] text-text-muted">
          {formProtocol === "azure_openai" ? "Azure Endpoint URL" : "Base URL"}
          <input
            className={inputCls}
            value={formBaseUrl}
            onChange={(e) => setFormBaseUrl(e.target.value)}
            placeholder={
              formProtocol === "azure_openai"
                ? "https://your-resource.openai.azure.com"
                : "http://127.0.0.1:8080/v1"
            }
          />
        </label>
      )}

      <label className="grid gap-1 text-[12px] text-text-muted">
        API Key{" "}
        {existing?.api_key_hint
          ? `(saved: ${existing.api_key_hint} — leave blank to keep)`
          : formEnvHint
            ? `(paste key or $${formEnvHint})`
            : "(optional for local servers, or $ENV_VAR)"}
        <input
          type="password"
          className={inputCls}
          value={formApiKey}
          onChange={(e) => setFormApiKey(e.target.value)}
          placeholder={
            existing?.has_api_key
              ? "Leave blank to keep existing key"
              : formEnvHint
                ? `Paste key or $${formEnvHint}`
                : "sk-... or $OPENAI_API_KEY"
          }
        />
      </label>

      {formProtocol === "azure_openai" && (
        <label className="grid gap-1 text-[12px] text-text-muted">
          API Version
          <input
            className={inputCls}
            value={formApiVersion}
            onChange={(e) => setFormApiVersion(e.target.value)}
            placeholder="2025-04-01-preview"
          />
        </label>
      )}

      <div className="grid grid-cols-2 gap-3">
        <label className="grid gap-1 text-[12px] text-text-muted">
          {formProtocol === "azure_openai" ? "Deployments (comma-separated)" : "Extra models (optional, comma-separated)"}
          <input
            className={inputCls}
            value={formModels}
            onChange={(e) => setFormModels(e.target.value)}
            placeholder={formProtocol === "azure_openai" ? "gpt-5, gpt-4o" : "Auto-discovered from /v1/models"}
          />
        </label>

        {formProtocol === "openai_compatible" && (
          <label className="grid gap-1 text-[12px] text-text-muted">
            Wire API
            <select
              className={inputCls}
              value={formWireApi}
              onChange={(e) => setFormWireApi(e.target.value as ProviderWireApi)}
            >
              <option value="responses">Responses API (LM Studio / llama.cpp)</option>
              <option value="chat_completions">Chat Completions (Ollama / OpenRouter / vLLM)</option>
            </select>
          </label>
        )}
      </div>

      {isNew && (
        <label className="flex items-center gap-2 text-[12.5px] text-text-muted">
          <input
            type="checkbox"
            checked={formLocal}
            onChange={(e) => setFormLocal(e.target.checked)}
          />
          Local server (free pricing, fast offline probe, single tool call at a time)
        </label>
      )}

      <div className="flex items-center justify-end gap-2 pt-1">
        <button
          type="button"
          onClick={() => {
            setEditingId(null);
            setAdding(false);
          }}
          className="rounded-md border border-border px-3 py-1 text-[12.5px] text-text-muted hover:bg-bg"
        >
          Cancel
        </button>
        <button
          type="submit"
          disabled={busyId !== null}
          className="rounded-md bg-accent px-3 py-1 text-[12.5px] font-medium text-white hover:opacity-90 disabled:opacity-50"
        >
          Save
        </button>
      </div>
    </form>
  );

  return (
    <div>
      <div className="mb-4 flex items-start justify-between gap-4">
        <div>
          <h2 className="m-0 text-[16px] font-semibold text-text">Providers</h2>
          <p className="m-0 mt-1 text-[12.5px] text-text-faint">
            Saved in ~/.config/pos/providers.json. All enabled providers appear together in the model picker — offline local servers are quietly skipped.
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            onClick={() => {
              reload();
              onProvidersChanged();
            }}
            className="rounded-md border border-border px-2.5 py-1 text-[12.5px] text-text-muted hover:bg-surface-sunken"
          >
            Refresh
          </button>
          <button
            type="button"
            onClick={startAdd}
            className="rounded-md bg-accent px-2.5 py-1 text-[12.5px] font-medium text-white hover:opacity-90"
          >
            + Add custom
          </button>
        </div>
      </div>

      {error && (
        <div className="mb-3 rounded-md border border-red-500/30 bg-red-500/10 px-3 py-2 text-[12.5px] text-red-400">
          {error}
        </div>
      )}

      {adding && renderForm(true)}

      {loading && items.length === 0 ? (
        <div className="py-8 text-center text-[13px] text-text-faint">Checking providers…</div>
      ) : (
        <div className="divide-y divide-border">
          {items.map((p) => (
            <div key={p.id} className="py-3.5">
              <div className="flex items-center justify-between gap-4">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[13.5px] font-medium text-text">{p.name}</span>
                    <span className="font-mono text-[11.5px] text-text-faint">{p.id}</span>
                    <StatusBadge status={p.status} count={p.discovered_models.length} />
                  </div>
                  <div className={`mt-0.5 text-[12px] text-text-faint ${PLAN_HINTS[p.protocol] ? "" : "truncate"}`}>
                    {PLAN_HINTS[p.protocol] ||
                      p.base_url ||
                      (p.protocol === "openai"
                        ? "https://api.openai.com/v1"
                        : p.protocol === "anthropic"
                          ? "https://api.anthropic.com"
                          : p.protocol === "google_genai"
                            ? "https://generativelanguage.googleapis.com"
                            : "No endpoint set")}
                    {p.status_error && p.status !== "offline" ? ` — ${p.status_error}` : ""}
                  </div>
                </div>

                <div className="flex shrink-0 items-center gap-2">
                  <button
                    type="button"
                    disabled={busyId === p.id}
                    onClick={() => handleTest(p)}
                    className="rounded-md border border-border px-2 py-1 text-[12px] text-text-muted hover:bg-surface-sunken disabled:opacity-40"
                  >
                    Test
                  </button>
                  {!PLAN_HINTS[p.protocol] && (
                    <button
                      type="button"
                      onClick={() => (editingId === p.id ? setEditingId(null) : startEdit(p))}
                      className="rounded-md border border-border px-2 py-1 text-[12px] text-text-muted hover:bg-surface-sunken"
                    >
                      {editingId === p.id ? "Close" : "Configure"}
                    </button>
                  )}
                  {!p.builtin && (
                    <button
                      type="button"
                      disabled={busyId === p.id}
                      onClick={() => handleDelete(p)}
                      className="rounded-md border border-border px-2 py-1 text-[12px] text-red-400 hover:bg-red-500/10 disabled:opacity-40"
                    >
                      Remove
                    </button>
                  )}
                  <Switch
                    on={p.enabled}
                    onChange={(v) => handleToggle(p, v)}
                    label={`Toggle ${p.name}`}
                  />
                </div>
              </div>

              {editingId === p.id && renderForm(false, p)}
            </div>
          ))}
        </div>
      )}

      {catalog.length > 0 && (
        <div className="mt-8 border-t border-border pt-6">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="m-0 text-[14px] font-semibold text-text">Provider catalog</h3>
              <p className="m-0 mt-0.5 text-[12px] text-text-faint">
                One-click presets for frontier APIs, cloud gateways, and local servers.
              </p>
            </div>
            <div className="flex items-center gap-1.5">
              {(["all", "frontier", "cloud", "local"] as const).map((cat) => (
                <button
                  key={cat}
                  type="button"
                  onClick={() => setCatalogCategory(cat)}
                  className={`rounded-md px-2 py-1 text-[11.5px] capitalize transition-colors ${
                    catalogCategory === cat
                      ? "bg-accent text-white"
                      : "border border-border text-text-muted hover:bg-surface-sunken"
                  }`}
                >
                  {cat}
                </button>
              ))}
            </div>
          </div>
          <input
            type="search"
            value={catalogSearch}
            onChange={(e) => setCatalogSearch(e.target.value)}
            placeholder="Search providers (Anthropic, Gemini, OpenRouter, DeepSeek, Groq, vLLM…)"
            className={`${inputCls} mb-3`}
          />
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {catalog
              .filter((c) => catalogCategory === "all" || c.category === catalogCategory)
              .filter((c) => {
                const q = catalogSearch.trim().toLowerCase();
                if (!q) return true;
                return (
                  c.name.toLowerCase().includes(q) ||
                  c.id.toLowerCase().includes(q) ||
                  c.description.toLowerCase().includes(q)
                );
              })
              .map((c) => (
                <div
                  key={c.id}
                  className="flex items-center justify-between gap-3 rounded-lg border border-border bg-surface-sunken/40 px-3 py-2.5"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="truncate text-[13px] font-medium text-text">{c.name}</span>
                      <span className="rounded bg-surface-sunken px-1.5 py-0.5 text-[10px] uppercase text-text-faint">
                        {c.category}
                      </span>
                    </div>
                    <p className="m-0 mt-0.5 truncate text-[11.5px] text-text-faint">{c.description}</p>
                  </div>
                  {c.added ? (
                    <span className="shrink-0 rounded-md bg-emerald-500/15 px-2 py-1 text-[11.5px] font-medium text-emerald-500">
                      Added
                    </span>
                  ) : (
                    <button
                      type="button"
                      onClick={() => startAddFromCatalog(c)}
                      className="shrink-0 rounded-md border border-border bg-bg px-2.5 py-1 text-[12px] font-medium text-text hover:border-accent hover:text-accent"
                    >
                      + Add
                    </button>
                  )}
                </div>
              ))}
          </div>
        </div>
      )}
    </div>
  );
}
