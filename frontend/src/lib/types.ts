export interface ToolCall {
  name: string;
  args?: Record<string, unknown>;
  result?: unknown;
  round?: number;
  // What this call added to the conversation: the growth in the next round's
  // input. Exact when its round made one call; a share of that growth when it
  // made several, which `cost_estimated` marks.
  cost_tokens?: number | null;
  cost_estimated?: boolean;
  /** The reply paused here for the user's approval; the call hasn't run. */
  awaiting?: boolean;
  /** Set while a call is in flight, cleared when its result arrives. */
  pending?: boolean;
  /** How much of its arguments has streamed so far -- a whole file, for
   * write_file -- while the model is still writing them. */
  progress_chars?: number;
}

/** One model call within a turn. A turn with tool calls has several. */
export interface Round {
  index: number;
  input_tokens: number;
  output_tokens: number;
  reasoning_tokens: number;
  cache_read: number;
  cache_creation: number;
  delta: number | null; // growth over the previous round; null on the first
  tool_calls: number;
  /** What the model said in this round, before its tool calls ran. */
  text: string;
  /** What it thought before that, for models that report it. Absent on
   * turns recorded before thinking was kept. */
  reasoning?: string;
  /** False when the provider said nothing about its cache: unknown, not a
   * miss. Absent on turns recorded before this was tracked. */
  cache_reported?: boolean;
  /** Milliseconds from this round's first streamed piece to its last. */
  gen_ms?: number | null;
}

export interface CallBreakdown {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number | null;
  cost_known: boolean;
  estimated: boolean;
}

export interface Usage {
  input_tokens?: number;
  output_tokens?: number;
  total_tokens?: number;
  context_window?: number;
  /** Estimated from list prices; null when no call's price was known. */
  cost_usd?: number | null;
  /** False when some call had no known price: `cost_usd` leaves it out.
   * Absent on turns recorded before this was tracked. */
  cost_known?: boolean;
  /** True when some call's tokens were counted here because the provider
   * reported none (a round that was stopped or failed). */
  estimated?: boolean;
  /** Every model call of the turn by what it was for: "chat", "compaction"
   * (summarizing a long chat), "retry", "title". */
  breakdown?: Record<string, CallBreakdown>;
  cache_read?: number;
  cache_creation?: number;
  // A breakdown of output_tokens, not an addition to it: hidden thinking,
  // billed at the output rate.
  reasoning_tokens?: number;
  // The last round's input: how big the conversation actually is. Distinct
  // from input_tokens, which sums every round and so overstates it.
  context_tokens?: number;
  model?: string | null;
  finish_reason?: string | null;
  reasoning_effort?: string;
  tool_calls?: ToolCall[];
  rounds?: Round[];
  ttft_ms?: number | null;
  total_ms?: number;
  /** Whether any round reported cache use (see Round.cache_reported). */
  cache_reported?: boolean;
  /** The rounds' generating time summed, tool runs left out. */
  gen_ms?: number | null;
  /** The folder snapshot taken before this turn, for undo. */
  snapshot?: string | null;
}

/** Milliseconds: until the first word (null if none came), and in all. */
export interface Latency {
  ttft: number | null;
  total: number;
}

/** The timing the server records with a turn's usage, if it has any. */
export function latencyOf(usage?: { ttft_ms?: number | null; total_ms?: number } | null): Latency | undefined {
  return usage?.total_ms != null ? { ttft: usage.ttft_ms ?? null, total: usage.total_ms } : undefined;
}

export interface TurnAttachment {
  filename: string;
  name: string;
  mime: string;
  kind: "image" | "file";
  url: string;
  path?: string;
}

export interface TranscriptLine {
  id: string;
  who: "you" | "bot" | "system" | "error";
  text: string;
  /** Images sent with your message, as data: or /sessions/.../attachments/... URLs. */
  images?: string[];
  /** Non-image file attachments (PDFs, docs, CSVs, etc.) saved in data/uploads/<thread_id>/. */
  attachments?: TurnAttachment[];
  /** Tool calls seen while the reply is still streaming. Replaced by
   * `usage.tool_calls` once the turn finishes. */
  liveCalls?: ToolCall[];
  /** The model's thinking per round while the reply is still streaming.
   * Replaced by each round's `reasoning` once the turn finishes. */
  liveThinkingRounds?: string[];
  usage?: Usage;
  latency?: Latency;
  /** Your messages: the stored turn's id, once the server has it. */
  turnId?: number;
  /** Your messages: the ids of this message's versions (edits, retries). */
  versions?: number[];
  /** False for messages from before pos kept versions: no Edit or Retry. */
  canEdit?: boolean;
  /** When it was sent, as the server stored it (UTC). */
  createdAt?: string;
}
