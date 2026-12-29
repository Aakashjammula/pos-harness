import { API_URL } from "./config";

export interface ModelRates {
  input: number;
  cached: number;
  cache_write: number;
  output: number;
}

export interface ModelInfo {
  /** As configured -- may carry its provider, e.g. "openai:gpt-5". */
  name: string;
  provider: string;
  provider_name?: string;
  /** Runs on this computer. */
  local?: boolean;
  /** The provider's own name for it and a line about it, where it gives them. */
  label?: string | null;
  detail?: string | null;
  /** Why it can't be called (its provider's key is missing), or null. */
  error: string | null;
  context_window: number | null;
  max_output: number | null;
  reasoning: boolean;
  /** The thinking levels it offers, in its provider's words ("off"/"on",
   * "low".."high"); empty when there is nothing to choose. */
  thinking: string[];
  /** The level it uses when not told, or null if unknown. */
  thinking_default: string | null;
  /** Accepts images in a message. */
  vision?: boolean;
  /** False when neither the catalogue nor .env knew this model -- its rates
   * are zero, so costs will read $0.0000. */
  known: boolean;
  rates: { short: ModelRates; long: ModelRates; long_threshold: number | null };
}

export interface ModelList {
  provider: string;
  default: string;
  models: ModelInfo[];
  /** Null when the backend is usable; otherwise names what to set in .env. */
  config_error: string | null;
}

export async function fetchModels(): Promise<ModelList> {
  const res = await fetch(`${API_URL}/models`);
  if (!res.ok) throw new Error(`GET /models failed: ${res.status}`);
  return res.json();
}
