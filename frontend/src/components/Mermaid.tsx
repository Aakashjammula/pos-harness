"use client";

import { useEffect, useId, useState } from "react";

/** A Mermaid diagram from fenced ```mermaid text. Rendered in the browser
 * with strict security (no HTML labels, no scripts in the diagram); a
 * diagram that doesn't parse shows its code and the error instead. */
export function Mermaid({ code }: { code: string }) {
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  const [svg, setSvg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const mermaid = (await import("mermaid")).default;
        const dark = window.matchMedia?.("(prefers-color-scheme: dark)").matches;
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          htmlLabels: false,
          suppressErrorRendering: true,
          theme: dark ? "dark" : "default",
        });
        const out = await mermaid.render(`m${id}`, code);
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
  }, [code, id]);

  if (error)
    return (
      <div className="my-2">
        <pre className="overflow-x-auto rounded-lg border border-border bg-surface-sunken p-3 text-[12px]">{code}</pre>
        <p className="mt-1 text-[11.5px] text-danger">Diagram error: {error}</p>
      </div>
    );
  if (!svg) return <div className="my-2 text-[12px] text-text-faint">Drawing diagram…</div>;
  // Mermaid's own output, sanitized by it (securityLevel "strict").
  return <div className="my-2 overflow-x-auto [&_svg]:max-w-full" dangerouslySetInnerHTML={{ __html: svg }} />;
}
