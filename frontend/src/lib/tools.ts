import { API_URL } from "./config";

export interface ToolInfo {
  name: string;
  description: string;
  source: "filesystem" | "web" | string;
  active: boolean;
}

export interface SkillInfo {
  name: string;
  description: string;
  /** Where it came from (an upstream repo URL), or "". */
  source: string;
  /** On unless the skill says `default: off`. */
  default_on: boolean;
  /** On right now: only these reach the prompt. */
  enabled: boolean;
}

/** Whether the agent's shell commands run sandboxed, and if not, why. */
export interface SandboxInfo {
  ok: boolean;
  reason: string;
  /** POS_REQUIRE_SANDBOX: unsandboxed commands are refused, not asked about. */
  required: boolean;
  /** pos's default for chats: "on"/"off", or an older level name (strict,
   * local, packages, network, off) -- see normalizeSandbox. */
  level?: string;
  /** Whether shell commands can be sandboxed here at all. When the backend
   * leaves it out, `ok` is used. */
  available?: boolean;
  /** What commands can reach: "none", "only localhost", "full"… */
  network?: string;
}

export async function fetchTools(): Promise<{
  tools: ToolInfo[];
  skills: SkillInfo[];
  model: string;
  sandbox?: SandboxInfo;
  /** Each connector's state: "running", "failed: …", "not configured: …". */
  mcp?: Record<string, string>;
}> {
  const res = await fetch(`${API_URL}/tools`);
  if (!res.ok) throw new Error(`GET /tools failed: ${res.status}`);
  return res.json();
}

export async function fetchSystemPrompt(): Promise<string> {
  const res = await fetch(`${API_URL}/system-prompt`);
  if (!res.ok) throw new Error(`GET /system-prompt failed: ${res.status}`);
  const data = await res.json();
  return data?.prompt ?? "";
}

/** How desktop control may work (src/pos/desktop/options.py). */
export interface DesktopOptions {
  guide_only?: boolean;
  private_apps?: string[];
  only_app?: string;
  area?: "all" | "left" | "right" | "top" | "bottom";
  mouse?: "instant" | "visible" | "slow";
  speak?: boolean;
  dexter_url?: string;
  nitrogen_url?: string;
}

export interface UiSettings {
  /** Show the agent's browser window instead of running it headless. */
  browser_visible: boolean;
  /** The browser keeps sign-ins (cookies) across restarts. */
  browser_keep_logins: boolean;
  /** The agent may use the apps on this desktop (Linux); off by default. */
  desktop_control: boolean;
  desktop: DesktopOptions;
  /** Connectors switched off. */
  disabled: string[];
  /** The model offered when an image goes to one that can't see. */
  vision_model: string;
  /** What a model that can't see gets for an image: nothing (a note), its text, or a vision model's description. */
  image_reader: "off" | "ocr" | "vision";
  /** For "ocr": "" = Tesseract, else an OCR-tuned vision model (e.g. PaddleOCR-VL). */
  ocr_model: string;
  /** Skills switched on/off by the user, by name (the rest use their default). */
  skills: Record<string, boolean>;
}

export async function fetchSettings(): Promise<UiSettings> {
  const res = await fetch(`${API_URL}/settings`);
  if (!res.ok) throw new Error(`GET /settings failed: ${res.status}`);
  return res.json();
}

export async function saveSettings(changes: Partial<UiSettings>): Promise<UiSettings> {
  const res = await fetch(`${API_URL}/settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  });
  if (!res.ok) throw new Error(`PUT /settings failed: ${res.status}`);
  return res.json();
}
