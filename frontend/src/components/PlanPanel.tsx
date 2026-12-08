import { useCallback, useState } from "react";
import type { Feature } from "@/lib/features";
import { DocTabs } from "./DocTabs";

/** A plan's docs beside the chat (like claude.ai's document panel):
 * Plan · HLD · LLD · Changes, the full height of the window, scrolling on its own. */
export function PlanPanel({ featureId, onClose }: { featureId: string; onClose: () => void }) {
  const [feature, setFeature] = useState<Feature | null>(null);
  const onFeature = useCallback((f: Feature) => setFeature(f), []);
  return (
    <aside
      className="flex h-dvh w-[min(680px,50vw)] shrink-0 flex-col border-l border-border bg-bg max-[900px]:fixed max-[900px]:inset-0 max-[900px]:z-40 max-[900px]:w-full max-[900px]:border-l-0"
      aria-label="Plan"
    >
      <div className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-3">
        <span className="min-w-0 flex-1 truncate text-[13.5px] font-medium text-text">{feature?.title ?? "Plan"}</span>
        {feature && (
          <span className="rounded-full border border-border px-2 py-0.5 text-[11px] text-text-faint">
            {feature.status}
            {feature.private ? " · private" : ""}
          </span>
        )}
        <button type="button" onClick={onClose} aria-label="Close the plan" className="px-1 text-text-muted hover:text-text">
          ✕
        </button>
      </div>
      <div className="min-h-0 flex-1 pt-2">
        <DocTabs featureId={featureId} onFeature={onFeature} fill />
      </div>
    </aside>
  );
}
