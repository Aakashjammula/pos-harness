"use client";

import { useState } from "react";
import type { PendingPlan } from "@/lib/chatStream";

export type PlanAnswer = { plan: "approve_auto" | "approve_manual" } | { plan: "revise"; feedback: string };

/** Plan mode's approval: the docs as tabs, then build it or keep planning. */
export function PlanCard({ plan, onAnswer, onOpen, panelOpen }: {
  plan: PendingPlan;
  onAnswer: (a: PlanAnswer) => void;
  /** Shows the plan's docs in the side panel. */
  onOpen: () => void;
  panelOpen: boolean;
}) {
  const [revising, setRevising] = useState(false);
  const [feedback, setFeedback] = useState("");
  const btn = "rounded-lg border border-border px-3 py-1.5 text-[13px] text-text-muted hover:text-text";
  return (
    <div className="rounded-2xl border border-border bg-bg px-4 py-3 shadow-sm">
      <div className="flex items-center gap-3">
        <span className="min-w-0 flex-1 truncate text-[13.5px] text-text">
          <span className="font-medium">Plan ready:</span> {plan.title}
        </span>
        {!panelOpen && (
          <button type="button" onClick={onOpen} className="shrink-0 text-[12.5px] text-accent hover:underline">
            Open plan
          </button>
        )}
      </div>
      {revising ? (
        <div className="mt-3">
          <textarea
            value={feedback}
            onChange={(e) => setFeedback(e.target.value)}
            autoFocus
            rows={3}
            placeholder="Tell it what to change"
            className="w-full rounded-lg border border-border bg-surface-sunken px-3 py-2 text-[13px] text-text outline-none focus:border-accent"
          />
          <div className="mt-2 flex justify-end gap-2">
            <button type="button" onClick={() => setRevising(false)} className={btn}>Back</button>
            <button
              type="button"
              disabled={!feedback.trim()}
              onClick={() => onAnswer({ plan: "revise", feedback: feedback.trim() })}
              className="rounded-lg bg-text px-3 py-1.5 text-[13px] font-medium text-bg disabled:opacity-40"
            >
              Send changes
            </button>
          </div>
        </div>
      ) : (
        <div className="mt-3 flex flex-wrap justify-end gap-2">
          <button type="button" onClick={() => setRevising(true)} className={btn}>Keep planning</button>
          <button type="button" onClick={() => onAnswer({ plan: "approve_manual" })} className={btn}>Build it (ask each step)</button>
          <button type="button" onClick={() => onAnswer({ plan: "approve_auto" })} className="rounded-lg bg-text px-3 py-1.5 text-[13px] font-medium text-bg">
            Build it (Auto)
          </button>
        </div>
      )}
    </div>
  );
}
