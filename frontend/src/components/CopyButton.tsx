import { useEffect, useState } from "react";
import { CheckIcon, CopyIcon } from "./icons";

/** Writes text to the clipboard, falling back to a hidden textarea where the
 * async API is missing (plain http on a LAN address). */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  }
}

/** A copy button that shows a check for a moment once it has copied. */
export function CopyButton({
  text,
  label = "Copy",
  showLabel = false,
  className = "",
}: {
  text: string;
  label?: string;
  showLabel?: boolean;
  className?: string;
}) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(t);
  }, [copied]);
  return (
    <button
      type="button"
      onClick={async () => setCopied(await copyText(text))}
      aria-label={copied ? "Copied" : label}
      title={copied ? "Copied" : label}
      className={className}
    >
      {copied ? <CheckIcon className="h-3.5 w-3.5" /> : <CopyIcon className="h-3.5 w-3.5" />}
      {showLabel && <span>{copied ? "Copied" : label}</span>}
    </button>
  );
}
