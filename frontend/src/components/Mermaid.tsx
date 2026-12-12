import { useEffect, useId, useState } from "react";
import { CopyButton } from "./CopyButton";

const drawn = new Map<string, string>();

/** A Mermaid diagram from fenced ```mermaid text. Rendered in the browser
 * with strict security (no HTML labels, no scripts in the diagram); a
 * diagram that doesn't parse shows its code and the error instead. */
export function Mermaid({ code }: { code: string }) {
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  const dark = typeof window !== "undefined" && !!window.matchMedia?.("(prefers-color-scheme: dark)").matches;
  const key = `${dark ? "dark" : "light"}\n${code}`;
  // What the last draw gave, for the key it was drawn for. A diagram already
  // drawn comes straight from the cache, so the effect only draws new ones.
  const [result, setResult] = useState<{ key: string; svg?: string; error?: string } | null>(null);
  const cached = drawn.get(key);
  const mine = result?.key === key ? result : null;
  const svg = cached ?? mine?.svg ?? null;
  const error = cached ? null : (mine?.error ?? null);

  useEffect(() => {
    if (drawn.has(key)) return;
    let live = true;
    (async () => {
      try {
        const mermaid = (await import("mermaid")).default;
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          htmlLabels: false,
          suppressErrorRendering: true,
          theme: dark ? "dark" : "default",
        });
        const out = await mermaid.render(`m${id}`, code);
        drawn.set(key, out.svg);
        if (live) setResult({ key, svg: out.svg });
      } catch (e) {
        if (live) setResult({ key, error: e instanceof Error ? e.message.split("\n")[0] : "Diagram error" });
      }
    })();
    return () => {
      live = false;
    };
  }, [code, id, dark, key]);

  if (error)
    return (
      <div className="my-2">
        <pre className="overflow-x-auto rounded-lg border border-border bg-surface-sunken p-3 text-[12px]">{code}</pre>
        <p className="mt-1 text-[11.5px] text-danger">Diagram error: {error}</p>
      </div>
    );
  if (!svg) return <div className="my-2 text-[12px] text-text-faint">Drawing diagram…</div>;
  // Mermaid's own output, sanitized by it (securityLevel "strict").
  return (
    <div className="my-4 overflow-hidden rounded-xl border border-border first:mt-0 last:mb-0">
      <div className="flex items-center justify-between border-b border-border px-3 py-1.5 text-[12px] text-text-muted">
        <span>Diagram</span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() =>
              window.dispatchEvent(
                new CustomEvent("pos:preview-artifact", {
                  detail: { language: "mermaid", code },
                }),
              )
            }
            className="rounded-md border border-border px-2 py-0.5 text-[11.5px] font-medium text-text hover:border-accent hover:text-accent"
          >
            Preview
          </button>
          <CopyButton
            text={code}
            label="Copy source"
            showLabel
            className="flex items-center gap-1 rounded-md px-1.5 py-0.5 hover:bg-surface-sunken hover:text-text"
          />
        </div>
      </div>
      <div className="overflow-x-auto p-3 [&_svg]:mx-auto [&_svg]:max-w-full" dangerouslySetInnerHTML={{ __html: svg }} />
    </div>
  );
}
