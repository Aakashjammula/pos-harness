import { useEffect, useState } from "react";
import { Mermaid } from "./Mermaid";
import { CopyButton } from "./CopyButton";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

type Highlighter = typeof import("@/lib/highlight");
// One load for every block on the page; highlight.js is its own chunk.
let highlighter: Promise<Highlighter> | null = null;
const loadHighlighter = () => (highlighter ??= import("@/lib/highlight"));

/** A fenced block: a header with its language and a Copy button, the code
 * below, highlighted once highlight.js has loaded (plain until then). */
function CodeBlock({ code, language }: { code: string; language: string }) {
  const [html, setHtml] = useState<{ code: string; html: string | null } | null>(null);
  useEffect(() => {
    if (!language) return;
    let live = true;
    loadHighlighter()
      .then((h) => live && setHtml({ code, html: h.highlight(code, language) }))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [code, language]);
  // A result for older text (still streaming) is dropped, not shown stale.
  const highlighted = html?.code === code ? html.html : null;

  return (
    <div className="my-4 overflow-hidden rounded-xl border border-border bg-surface-sunken first:mt-0 last:mb-0">
      <div className="flex items-center justify-between border-b border-border px-3 py-1.5 text-[12px] text-text-muted">
        <span className="font-mono">{language || "text"}</span>
        <CopyButton
          text={code}
          showLabel
          className="flex items-center gap-1 rounded-md px-1.5 py-0.5 hover:bg-bg hover:text-text"
        />
      </div>
      <pre className="m-0 overflow-x-auto p-3.5 font-mono text-[13.5px] leading-[1.6]">
        {highlighted != null ? (
          <code className="hljs" dangerouslySetInnerHTML={{ __html: highlighted }} />
        ) : (
          <code>{code}</code>
        )}
      </pre>
    </div>
  );
}

/**
 * The assistant writes markdown -- bullets, tables, fenced code. Rendering
 * it as plain text showed the raw characters, so it goes through
 * react-markdown here.
 *
 * Only the elements the model actually emits are styled; everything else
 * falls back to the browser default. No raw HTML is enabled: react-markdown
 * escapes it by default, and we don't add `rehype-raw`, so a reply that
 * contains HTML is shown as text rather than run. (Highlighted code is HTML,
 * but highlight.js escapes the code it wraps.)
 *
 * Everything sits in one block (see `Markdown`), so vertical margins
 * collapse the way they do in a document; the first and last child's outer
 * margins are dropped so the block lines up with what is around it.
 */
const COMPONENTS: Components = {
  p: ({ children }) => <p className="my-3">{children}</p>,
  ul: ({ children }) => <ul className="my-3 list-disc pl-6 marker:text-text-faint">{children}</ul>,
  ol: ({ children }) => <ol className="my-3 list-decimal pl-6 marker:text-text-muted">{children}</ol>,
  // A tight list's items hold bare text; a loose one's hold <p>s, whose
  // margins would double the gap -- so those are trimmed inside an item.
  li: ({ children }) => <li className="my-1.5 pl-1 [&>p]:my-1.5">{children}</li>,
  h1: ({ children }) => <h1 className="mt-6 mb-2 text-[20px] leading-snug font-semibold">{children}</h1>,
  h2: ({ children }) => <h2 className="mt-6 mb-2 text-[18px] leading-snug font-semibold">{children}</h2>,
  h3: ({ children }) => <h3 className="mt-6 mb-2 text-[16px] font-semibold">{children}</h3>,
  h4: ({ children }) => <h4 className="mt-5 mb-1.5 text-[15px] font-semibold">{children}</h4>,
  a: ({ children, href }) => (
    <a href={href} target="_blank" rel="noreferrer noopener" className="text-accent underline underline-offset-2">
      {children}
    </a>
  ),
  blockquote: ({ children }) => (
    <blockquote className="my-3 border-l-2 border-border pl-4 text-text-muted">{children}</blockquote>
  ),
  hr: () => <hr className="my-6 border-border" />,

  // Tables need the wrapper: a wide one should scroll inside the message
  // rather than stretch the transcript.
  table: ({ children }) => (
    <div className="my-4 overflow-x-auto">
      <table className="w-full border-collapse text-[14px] leading-6">{children}</table>
    </div>
  ),
  thead: ({ children }) => <thead className="border-b border-border">{children}</thead>,
  tr: ({ children }) => <tr className="border-b border-border last:border-0">{children}</tr>,
  th: ({ children }) => <th className="px-2.5 py-1.5 text-left font-semibold whitespace-nowrap">{children}</th>,
  td: ({ children }) => <td className="px-2.5 py-1.5 align-top">{children}</td>,

  // react-markdown gives inline code a bare <code>, and fenced blocks a
  // <pre> wrapping a <code> -- so <pre> becomes the whole block, read from
  // the syntax tree, and <code> only styles itself when it is inline.
  pre: ({ node }) => {
    const code = node?.children?.[0];
    const classes = code && "properties" in code ? code.properties?.className : undefined;
    const language =
      (Array.isArray(classes) ? classes.map(String).find((c) => c.startsWith("language-")) : undefined)?.slice(9) ?? "";
    const text =
      code && "children" in code ? code.children.map((c) => ("value" in c ? String(c.value) : "")).join("") : "";
    // ```mermaid blocks become diagrams.
    if (language === "mermaid") return <Mermaid code={text.trim()} />;
    return <CodeBlock code={text.replace(/\n$/, "")} language={language.toLowerCase()} />;
  },
  code: ({ children }) => (
    <code className="rounded-md bg-surface-sunken px-[0.35em] py-[0.15em] font-mono text-[0.86em]">{children}</code>
  ),
};

export function Markdown({ children }: { children: string }) {
  return (
    <div className="markdown min-w-0">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
        {children}
      </ReactMarkdown>
    </div>
  );
}
