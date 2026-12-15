import { API_URL } from "./config";

/** pos's Hugging Face login, used to download gated models (e.g. Phonon). */
export interface HfStatus {
  logged_in: boolean;
  /** Where the token came from: pos's own copy, HF_TOKEN, or `hf auth login`. */
  source: "pos" | "env" | "hf-cli" | null;
  name: string | null;
  /** Set when a token exists but Hugging Face refused it or couldn't be reached. */
  error: string | null;
}

async function detail(res: Response, fallback: string): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string") return body.detail;
  } catch {
    // not JSON
  }
  return `${fallback} (${res.status})`;
}

export async function fetchHfStatus(): Promise<HfStatus> {
  const res = await fetch(`${API_URL}/hf/status`);
  if (!res.ok) throw new Error(await detail(res, "Could not check the Hugging Face login"));
  return res.json();
}

export async function hfLogin(token: string): Promise<HfStatus> {
  const res = await fetch(`${API_URL}/hf/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
  });
  if (!res.ok) throw new Error(await detail(res, "Login failed"));
  return res.json();
}

export async function hfLogout(): Promise<HfStatus> {
  const res = await fetch(`${API_URL}/hf/logout`, { method: "POST" });
  if (!res.ok) throw new Error(await detail(res, "Logout failed"));
  return res.json();
}

export const HF_TOKENS_URL = "https://huggingface.co/settings/tokens";
