import { useRef, useState } from "react";
import { useClickOutside } from "@/hooks/useClickOutside";

interface PlusMenuProps {
  onAddFile: () => void;
  /** Opens the file chooser: images for the model, documents into uploads/. */
  onUpload: () => void;
  disabled?: boolean;
  canMentionFiles?: boolean;
}

/** The composer's "+" button: a menu of things to add to the message, not a
 * direct action -- room for more than just files (tools now, more later). */
export function PlusMenu({ onAddFile, onUpload, disabled, canMentionFiles = true }: PlusMenuProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useClickOutside(rootRef, () => setOpen(false), open);

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        disabled={disabled}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="Add to message"
        className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-lg leading-none text-text-muted transition-colors hover:bg-border hover:text-text disabled:cursor-not-allowed disabled:opacity-40"
      >
        +
      </button>
      {open && (
        <div
          role="menu"
          className="absolute bottom-full left-0 z-10 mb-1.5 min-w-[230px] overflow-hidden rounded-lg border border-border bg-bg py-1 shadow-[var(--shadow)]"
        >
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              onUpload();
              setOpen(false);
            }}
            className="flex w-full items-center justify-between gap-4 px-3 py-1.5 text-left text-[13px] text-text-muted transition-colors hover:bg-surface-sunken hover:text-text"
          >
            Upload or add files <span className="text-[11.5px] text-text-faint">Ctrl+U</span>
          </button>
          {canMentionFiles && (
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                onAddFile();
                setOpen(false);
              }}
              className="block w-full px-3 py-1.5 text-left text-[13px] text-text-muted transition-colors hover:bg-surface-sunken hover:text-text"
            >
              Mention a file (@)
            </button>
          )}
        </div>
      )}
    </div>
  );
}
