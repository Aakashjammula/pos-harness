"use client";

import { useEffect, useState } from "react";
import { featureDocs, type DocTab, type Feature } from "@/lib/features";
import { Markdown } from "./Markdown";

/** A feature's design docs as tabs: Plan · HLD · LLD (· Changes).
 * Polls while the feature is being planned, so docs fill in as written. */
export function DocTabs({ featureId, onFeature, fill = false }: { featureId: string; onFeature?: (f: Feature) => void; fill?: boolean }) {
  const [tabs, setTabs] = useState<DocTab[] | null>(null);
  const [active, setActive] = useState("plan");
  const [raw, setRaw] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      try {
        const d = await featureDocs(featureId);
        if (!live) return;
        setTabs(d.tabs);
        setError(null);
        onFeature?.(d.feature);
        if (d.feature.status === "planning") timer = setTimeout(load, 2000);
      } catch (e) {
        if (live) setError(e instanceof Error ? e.message : "Couldn't load the plan.");
      }
    };
    load();
    return () => {
      live = false;
      if (timer) clearTimeout(timer);
    };
  }, [featureId, onFeature]);

  if (error) return <p className="text-[12.5px] text-danger">{error}</p>;
  if (!tabs) return <p className="text-[12.5px] text-text-faint">Loading the plan…</p>;
  const tab = tabs.find((t) => t.key === active) ?? tabs[0];
  return (
    <div className={`min-w-0 ${fill ? "flex h-full flex-col" : ""}`}>
      <div className={`mb-2 flex shrink-0 items-center gap-1 border-b border-border ${fill ? "px-4" : ""}`}>
        {tabs.map((t) => (
          <button
            key={t.key}
            type="button"
            onClick={() => setActive(t.key)}
            className={`-mb-px border-b-2 px-2.5 py-1.5 text-[12.5px] ${
              t.key === tab.key ? "border-text font-medium text-text" : "border-transparent text-text-muted hover:text-text"
            }`}
          >
            {t.name}
            {!t.markdown && <span className="ml-1 text-text-faint">·</span>}
          </button>
        ))}
        <button type="button" onClick={() => setRaw((v) => !v)} className="ml-auto px-2 text-[11.5px] text-text-faint hover:text-text">
          {raw ? "Rendered" : "Raw"}
        </button>
      </div>
      <div className={fill ? "min-h-0 flex-1 overflow-y-auto px-5 pb-8" : "max-h-[55vh] overflow-y-auto pr-1"}>
        <p className="mt-0 mb-2 font-mono text-[11px] text-text-faint">{tab.path}</p>
        {!tab.markdown ? (
          <p className="text-[12.5px] text-text-faint">Not written yet.</p>
        ) : raw ? (
          <pre className="overflow-x-auto rounded-lg border border-border bg-surface-sunken p-3 text-[12px] whitespace-pre-wrap">{tab.markdown}</pre>
        ) : (
          <div className="text-[13.5px] leading-relaxed text-text">
            <Markdown>{tab.markdown}</Markdown>
          </div>
        )}
      </div>
    </div>
  );
}
