import { API_URL } from "./config";

export type HfSource = "oauth" | "pasted" | "env" | "hf-cli";

/** pos's Hugging Face login, used to download gated models (e.g. Phonon). Never holds the token. */
export interface HfStatus {
  logged_in: boolean;
  /** "oauth"/"pasted": pos's own login; "env": HF_TOKEN; "hf-cli": `hf auth login`. */
  source: HfSource | null;
  name: string | null;
  /** Whether the token may download gated models; null when unknown. */
  can_read_gated: boolean | null;
  /** Unix seconds, for a "Sign in with Hugging Face" login. */
  expires_at: number | null;
  /** Set when a token exists but Hugging Face refused it or couldn't be reached. */
  error: string | null;
  /** An outside token (HF_TOKEN / CLI) pos was told to stop using. */
  ignored_source: "env" | "hf-cli" | null;
  /** pos's own sign-in expired and couldn't be renewed; another login may be in use. */
  signin_expired: boolean;
  /** Whether "Sign in with Hugging Face" is set up (POS_HF_OAUTH_CLIENT_ID). */
  oauth_available: boolean;
}

export interface HfDeviceFlow {
  id: string;
  user_code: string;
  verification_uri: string;
  verification_uri_complete: string;
  expires_in: number;
  state: "pending" | "done" | "denied" | "expired" | "cancelled" | "error";
  error: string | null;
  status?: HfStatus;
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

async function call<T>(path: string, fallback: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, init);
  if (!res.ok) throw new Error(await detail(res, fallback));
  return res.json();
}

const post = (body?: unknown): RequestInit => ({
  method: "POST",
  headers: body === undefined ? undefined : { "Content-Type": "application/json" },
  body: body === undefined ? undefined : JSON.stringify(body),
});

export const fetchHfStatus = () => call<HfStatus>("/hf/status", "Could not check the Hugging Face login");
export const hfLogin = (token: string) => call<HfStatus>("/hf/login", "Login failed", post({ token }));
export const hfLogout = () => call<HfStatus & { stopped: HfSource | null }>("/hf/logout", "Logout failed", post());
export const hfUseExternal = () => call<HfStatus>("/hf/use-external", "Could not switch it back on", post());
export const hfDeviceStart = () => call<HfDeviceFlow>("/hf/device/start", "Could not start the sign-in", post());
export const hfDevicePoll = (id: string) =>
  call<HfDeviceFlow>(`/hf/device/poll?id=${encodeURIComponent(id)}`, "Sign-in check failed");
export const hfDeviceCancel = (id: string) =>
  call<{ cancelled: boolean }>("/hf/device/cancel", "Could not cancel", post({ id }));

export const HF_TOKENS_URL = "https://huggingface.co/settings/tokens";
/** Prefilled form for a fine-grained token that can read gated repos. */
export const HF_NEW_TOKEN_URL =
  "https://huggingface.co/settings/tokens/new?tokenType=fineGrained&displayName=pos&canReadGatedRepos=true";
export const HF_CONNECTED_APPS_URL = "https://huggingface.co/settings/connected-applications";
