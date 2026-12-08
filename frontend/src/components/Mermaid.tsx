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
  const [svg, setSvg] = useState<string | null>(() => drawn.get(key) ?? null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    if (drawn.has(key)) {
      setSvg(drawn.get(key)!);
      return;
    }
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
        if (live) {
          setSvg(out.svg);
          setError(null);
        }
      } catch (e) {
        if (live) setError(e instanceof Error ? e.message.split("\n")[0] : "Diagram error");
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
        <CopyButton
          text={code}
          label="Copy source"
          showLabel
          className="flex items-center gap-1 rounded-md px-1.5 py-0.5 hover:bg-surface-sunken hover:text-text"
        />
      </div>
      <div className="overflow-x-auto p-3 [&_svg]:mx-auto [&_svg]:max-w-full" dangerouslySetInnerHTML={{ __html: svg }} />
    </div>
  );
}
