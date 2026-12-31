// Permission modes and the sandbox switch, named and described as in Claude
// Code, so someone coming from it finds the same choices. The backend
// (src/pos/modes.py) also accepts pos's older names: `manual` = `default`,
// `full` = `bypassPermissions`. The UI sends only the new ones.

export type PermissionMode = "default" | "acceptEdits" | "plan" | "auto" | "dontAsk" | "bypassPermissions";

export const PERMISSION_MODES: { key: PermissionMode; label: string; detail: string }[] = [
  { key: "default", label: "Manual", detail: "Asks before edits, shell commands and network requests." },
  {
    key: "acceptEdits",
    label: "Accept edits",
    detail: "File edits and mkdir/touch/mv/cp in the project run without asking; other commands ask.",
  },
  { key: "plan", label: "Plan", detail: "Reads and explores, makes no changes until you approve a plan." },
  { key: "auto", label: "Auto", detail: "Runs without routine prompts; a safety-check model reviews risky actions first." },
  { key: "dontAsk", label: "Don't ask", detail: "Only pre-approved actions run; anything that would ask is denied." },
  {
    key: "bypassPermissions",
    label: "Bypass permissions",
    detail: "Runs everything without asking. Only for isolated environments.",
  },
];

export const CHAT_PERMISSION_MODES: { key: PermissionMode; label: string; detail: string }[] = [
  { key: "default", label: "Manual", detail: "Asks before running tools and web actions." },
  { key: "auto", label: "Auto", detail: "Runs tools without routine prompts; risky actions still ask." },
];

export const MODE_LABELS = Object.fromEntries(PERMISSION_MODES.map((m) => [m.key, m.label])) as Record<PermissionMode, string>;

/** What a new chat starts in, as in the Claude Code app. */
export const DEFAULT_PERMISSION_MODE: PermissionMode = "auto";

const ALIASES: Record<string, PermissionMode> = {
  manual: "default",
  full: "bypassPermissions",
  bypass: "bypassPermissions",
  accept_edits: "acceptEdits",
  dont_ask: "dontAsk",
};

/** A mode's current name, from a current or older (saved) value; null if unknown. */
export function normalizePermissionMode(raw: string | null | undefined): PermissionMode | null {
  if (!raw) return null;
  if (PERMISSION_MODES.some((m) => m.key === raw)) return raw as PermissionMode;
  return ALIASES[raw] ?? ALIASES[raw.toLowerCase()] ?? null;
}

/** An untrusted folder never runs on its own: the modes that act without
 * asking fall back to Manual. Plan and Don't ask are stricter already. */
export function restrictMode(mode: PermissionMode, restricted: boolean): PermissionMode {
  if (!restricted) return mode;
  return mode === "auto" || mode === "bypassPermissions" || mode === "acceptEdits" ? "default" : mode;
}

/** The sandbox is one switch, as in Claude Code. Sent as `sandbox_level`. */
export type SandboxSetting = "on" | "off";

/** A chat's sandbox setting from a current or older saved value (pos used
 * to have strict/local/packages/network/off levels): `off` stays off,
 * any other level is on. Empty means "not picked" (null). */
export function normalizeSandbox(raw: string | null | undefined): SandboxSetting | null {
  if (!raw) return null;
  return raw === "off" ? "off" : "on";
}
