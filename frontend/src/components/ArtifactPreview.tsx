import { useEffect, useMemo, useState } from "react";
import { CopyButton } from "./CopyButton";
import { Mermaid } from "./Mermaid";

export type ArtifactLanguage = "html" | "svg" | "mermaid";

export interface ArtifactItem {
  language: ArtifactLanguage;
  code: string;
  title?: string;
}

export interface ArtifactPreviewProps {
  artifact: ArtifactItem;
  /** "panel" renders an inline/side card; "modal" renders a centered overlay dialog. */
  mode?: "panel" | "modal";
  onClose?: () => void;
  className?: string;
}

export function isArtifactLanguage(lang: string): lang is ArtifactLanguage {
  const normalized = lang.trim().toLowerCase();
  return normalized === "html" || normalized === "svg" || normalized === "mermaid";
}

function buildSvgDocument(svgCode: string): string {
  return `<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
  html, body {
    margin: 0;
    padding: 16px;
    min-height: 100%;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    justify-content: center;
    background: transparent;
  }
  svg {
    max-width: 100%;
    height: auto;
  }
</style>
</head>
<body>${svgCode}</body>
</html>`;
}

function downloadMetadata(artifact: ArtifactItem): { filename: string; mime: string } {
  const base = (artifact.title || "artifact")
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "") || "artifact";
  if (artifact.language === "html") return { filename: `${base}.html`, mime: "text/html;charset=utf-8" };
  if (artifact.language === "svg") return { filename: `${base}.svg`, mime: "image/svg+xml;charset=utf-8" };
  return { filename: `${base}.mmd`, mime: "text/plain;charset=utf-8" };
}

export function ArtifactPreview({
  artifact,
  mode = "panel",
  onClose,
  className = "",
}: ArtifactPreviewProps) {
  const [view, setView] = useState<"preview" | "code">("preview");

  useEffect(() => {
    if (mode !== "modal" || !onClose) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mode, onClose]);

  const svgDoc = useMemo(
    () => (artifact.language === "svg" ? buildSvgDocument(artifact.code) : ""),
    [artifact.language, artifact.code],
  );

  const handleDownload = () => {
    const { filename, mime } = downloadMetadata(artifact);
    const blob = new Blob([artifact.code], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const label = artifact.title || `${artifact.language.toUpperCase()} Artifact`;

  const card = (
    <div
      className={`flex flex-col overflow-hidden rounded-xl border border-border bg-surface ${
        mode === "modal" ? "h-[82vh] w-full max-w-[960px] shadow-[var(--shadow)]" : "h-full w-full"
      } ${className}`}
    >
      {/* Header toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-surface-sunken px-3 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="rounded bg-surface px-1.5 py-0.5 font-mono text-[11px] font-medium uppercase text-text-muted ring-1 ring-border">
            {artifact.language}
          </span>
          <span className="truncate text-[13px] font-medium text-text">{label}</span>
        </div>

        <div className="flex items-center gap-1.5">
          <div
            role="tablist"
            aria-label="Artifact view"
            className="inline-flex rounded-lg border border-border bg-surface p-0.5 text-[12px]"
          >
            <button
              type="button"
              role="tab"
              aria-selected={view === "preview"}
              onClick={() => setView("preview")}
              className={`rounded-md px-2.5 py-0.5 font-medium transition-colors ${
                view === "preview"
                  ? "bg-accent text-white"
                  : "text-text-muted hover:text-text"
              }`}
            >
              Preview
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={view === "code"}
              onClick={() => setView("code")}
              className={`rounded-md px-2.5 py-0.5 font-medium transition-colors ${
                view === "code"
                  ? "bg-accent text-white"
                  : "text-text-muted hover:text-text"
              }`}
            >
              Code
            </button>
          </div>

          <CopyButton
            text={artifact.code}
            label="Copy"
            showLabel
            className="inline-flex items-center gap-1 rounded-lg border border-border bg-surface px-2 py-1 text-[12px] text-text-muted hover:text-text"
          />

          <button
            type="button"
            onClick={handleDownload}
            className="rounded-lg border border-border bg-surface px-2 py-1 text-[12px] text-text-muted hover:text-text"
          >
            Download
          </button>

          {onClose && (
            <button
              type="button"
              onClick={onClose}
              aria-label="Close artifact preview"
              className="rounded-lg border border-border bg-surface px-2 py-1 text-[12px] text-text-muted hover:text-text"
            >
              Close
            </button>
          )}
        </div>
      </div>

      {/* Body */}
      <div className="min-h-0 flex-1 overflow-auto bg-surface">
        {view === "code" ? (
          <pre className="m-0 h-full overflow-auto bg-surface-sunken p-4 font-mono text-[13px] leading-relaxed text-text">
            <code>{artifact.code}</code>
          </pre>
        ) : artifact.language === "html" ? (
          <iframe
            title={label}
            sandbox="allow-scripts"
            srcDoc={artifact.code}
            className="h-full min-h-[360px] w-full border-0 bg-white"
          />
        ) : artifact.language === "svg" ? (
          <iframe
            title={label}
            sandbox=""
            srcDoc={svgDoc}
            className="h-full min-h-[360px] w-full border-0 bg-white"
          />
        ) : (
          <div className="p-4">
            <Mermaid code={artifact.code.trim()} />
          </div>
        )}
      </div>
    </div>
  );

  if (mode === "modal") {
    return (
      <div
        className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4"
        onMouseDown={(e) => {
          if (e.target === e.currentTarget) onClose?.();
        }}
      >
        {card}
      </div>
    );
  }

  return card;
}
