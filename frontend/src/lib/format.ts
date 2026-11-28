import type { Latency, Usage } from "./types";

/** 1048576 -> "1M", 200000 -> "200k", 4200 -> "4.2k". */
export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${+(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${+(n / 1_000).toFixed(1)}k`;
  return String(n);
}

const seconds = (ms: number) => `${(ms / 1000).toFixed(1)}s`;

/**
 * One short line under a reply, e.g.
 * "8.3s · 13.1k in · 99% cached · 49 answer + 180 thinking · 27 tok/s".
 *
 * Thinking is split out of the output: on a thinking model it is often most
 * of it. "cached" only appears when the provider reports cache use, and
 * cost only when there is one -- a local model's $0.0000 says nothing.
 * The exact numbers are in `formatUsageDetail`, shown on hover.
 */
export function formatUsageLine(usage?: Usage, latency?: Latency): string {
  const parts: string[] = [];
  if (latency) parts.push(seconds(latency.total));
  if (usage?.input_tokens != null && usage.output_tokens != null) {
    parts.push(`${formatTokens(usage.input_tokens)} in`);
    if (usage.cache_reported !== false && usage.input_tokens > 0 && usage.cache_read != null) {
      parts.push(`${Math.round((usage.cache_read / usage.input_tokens) * 100)}% cached`);
    }
    const thinking = usage.reasoning_tokens ?? 0;
    const answer = usage.output_tokens - thinking;
    parts.push(
      thinking > 0
        ? `${formatTokens(answer)} answer + ${formatTokens(thinking)} thinking`
        : `${formatTokens(usage.output_tokens)} out`
    );
    if (usage.gen_ms && usage.output_tokens) {
      parts.push(`${Math.round(usage.output_tokens / (usage.gen_ms / 1000))} tok/s`);
    }
  }
  if (usage?.cost_usd) parts.push(`$${usage.cost_usd.toFixed(4)}`);
  // The tokens above only count rounds that finished; say why it ends early.
  if (usage?.finish_reason === "stopped") parts.push("stopped");
  return parts.join(" · ");
}

/** The exact figures behind `formatUsageLine`, for its tooltip. */
export function formatUsageDetail(usage?: Usage, latency?: Latency): string {
  const lines: string[] = [];
  if (latency) {
    lines.push(`total time ${(latency.total / 1000).toFixed(2)}s`);
    lines.push(latency.ttft != null ? `first word after ${(latency.ttft / 1000).toFixed(2)}s` : "no answer text");
  }
  if (usage?.input_tokens != null) {
    lines.push(`input ${usage.input_tokens.toLocaleString()} tokens (all rounds)`);
    lines.push(
      usage.cache_reported === false
        ? "cache use not reported by this provider"
        : `from cache ${(usage.cache_read ?? 0).toLocaleString()}`
    );
  }
  if (usage?.output_tokens != null) {
    const thinking = usage.reasoning_tokens ?? 0;
    lines.push(`output ${usage.output_tokens.toLocaleString()} = ${(usage.output_tokens - thinking).toLocaleString()} answer + ${thinking.toLocaleString()} thinking`);
  }
  if (usage?.cost_usd != null) lines.push(`cost $${usage.cost_usd.toFixed(4)}`);
  return lines.join("\n");
}

export const TRACE_RESULT_MAX_CHARS = 200;

export function truncateToolResult(result: unknown): string {
  const str = result != null ? String(result) : "";
  return str.length > TRACE_RESULT_MAX_CHARS ? str.slice(0, TRACE_RESULT_MAX_CHARS) + "…" : str;
}
