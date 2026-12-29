import type { ModelInfo } from "./models";

/** A model as the picker shows it: names for people, not ids or file paths. */
export interface ModelLabel {
  /** What is sent to pos, e.g. "llamacpp:/models/Qwen4-35B-A3B-Q4.gguf". */
  id: string;
  name: string; // "Qwen4 35B A3B"
  detail: string; // "UD-IQ2_XXS · 64K context", or what the provider says of it
  provider: string; // "llama.cpp"
  providerId: string; // raw provider key, e.g. "llamacpp", "openai"
  local: boolean;
  vision: boolean;
  /** A pinned earlier version: behind "Older versions". */
  older: boolean;
}

const WORDS: Record<string, string> = { gpt: "GPT", glm: "GLM", oss: "OSS", vl: "VL", it: "IT", moe: "MoE", deepseek: "DeepSeek" };
const QUANT = /[-_.]((?:UD-)?(?:I?Q\d(?:_[A-Z0-9]+)*|BF16|FP?16|FP?32|[48]bit))$/i;

function word(w: string): string {
  if (WORDS[w.toLowerCase()]) return WORDS[w.toLowerCase()];
  if (/^[ae]?\d+(\.\d+)?[bm]$/i.test(w)) return w.toUpperCase(); // 35b, a3b
  return w.charAt(0).toUpperCase() + w.slice(1);
}

/** An id or a model file's path as a name, and its quantization if it names one. */
export function prettyModel(raw: string): { name: string; quant: string } {
  let base = raw.split(/[\\/]/).pop() || raw;
  base = base.replace(/\.gguf$/i, "").replace(/-\d{5}-of-\d{5}$/, "").replace(/:latest$/, "");
  const quant = QUANT.exec(base)?.[1] ?? "";
  if (quant) base = base.slice(0, -quant.length - 1);
  base = base
    .replace(/-20\d{6}$/, "") // a release date
    .replace(/^(claude-.*\d)-(\d{1,2})(?=-|$)/, "$1.$2"); // claude-opus-5-6
  const name = base.split(/[-_: ]+/).filter(Boolean).map(word).join(" ").replace(/^GPT (?=\d)/, "GPT-");
  return { name: name || raw, quant };
}

function size(tokens: number): string {
  return tokens >= 1_000_000 ? `${+(tokens / 1_000_000).toFixed(1)}M` : `${Math.round(tokens / (tokens % 1000 ? 1024 : 1000))}K`;
}

function idOf(m: ModelInfo): string {
  return m.name.startsWith(`${m.provider}:`) ? m.name.slice(m.provider.length + 1) : m.name;
}

/** The models to offer, each once: one named in .env without its provider is the same model again. */
export function labelModels(models: ModelInfo[]): ModelLabel[] {
  const seen = new Set<string>();
  const out: ModelLabel[] = [];
  for (const m of models) {
    const id = idOf(m);
    const key = `${m.provider}:${id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const path = /^([\\/]|[a-z]:\\)/i.test(id) || /\.gguf$/i.test(id);
    const { name, quant } = prettyModel(id);
    const maker = !path && id.includes("/") ? id.split("/")[0] : "";
    const context = m.context_window ? `${size(m.context_window)} context` : "";
    out.push({
      id: m.name,
      // An Azure deployment has the name its owner gave it.
      name: m.label || (m.provider === "azure_openai" ? id : name),
      detail: m.detail || [maker, m.label ? "" : quant, context].filter(Boolean).join(" · "),
      provider: (m.provider_name || m.provider).replace(/\s*\(.*\)$/, ""),
      providerId: m.provider,
      local: !!m.local,
      vision: !!m.vision,
      older: m.provider === "claude_plan" && id.startsWith("claude-"),
    });
  }
  return out;
}

/** The entry a selected id stands for, also when the list kept its twin. */
export function findLabel(labels: ModelLabel[], id: string): ModelLabel | undefined {
  const exact = labels.find((l) => l.id === id);
  if (exact) return exact;
  return labels.find(
    (l) =>
      !!l.providerId &&
      (l.id === `${l.providerId}:${id}` ||
        (!l.id.startsWith(`${l.providerId}:`) && id === `${l.providerId}:${l.id}`)),
  );
}
