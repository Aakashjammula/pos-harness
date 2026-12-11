import { useEffect } from "react";

interface ImageViewerProps {
  src: string;
  alt?: string;
  /** Shown under the image and used as the download's file name. */
  name?: string;
  onClose: () => void;
}

const EXT: Record<string, string> = { "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif" };

/** A file name for an image with none: its type from the data: URL. */
function fallbackName(src: string): string {
  const mime = /^data:([^;,]+)/.exec(src)?.[1] ?? "";
  return `image.${EXT[mime] ?? "png"}`;
}

/** A full-size image over the page. Attached images are `data:` URLs: opened
 * as a link they become a new tab showing the whole base64 string as its
 * address, with no way back to the chat. Closes on Esc, ×, or a click
 * beside the image; the download button saves it. */
export function ImageViewer({ src, alt = "", name, onClose }: ImageViewerProps) {
  const fileName = name || fallbackName(src);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Image preview"
      className="fixed inset-0 z-50 flex cursor-zoom-out items-center justify-center bg-black/80 p-6"
      onClick={onClose}
    >
      <figure className="flex max-h-full max-w-full flex-col items-center gap-3">
        <img
          src={src}
          alt={alt}
          onClick={(e) => e.stopPropagation()}
          className="max-h-[calc(100vh-7rem)] max-w-full cursor-default rounded-lg object-contain shadow-2xl"
        />
        <figcaption className="text-[13px] text-white/80">{fileName}</figcaption>
      </figure>
      <div className="absolute top-4 right-4 flex gap-2">
        <a
          href={src}
          download={fileName}
          aria-label="Download"
          title="Download"
          onClick={(e) => e.stopPropagation()}
          className="flex h-9 w-9 items-center justify-center rounded-full bg-white/10 text-white hover:bg-white/20"
        >
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M8 2.5v8M4.5 7 8 10.5 11.5 7M3 13.5h10" />
          </svg>
        </a>
        <button
          type="button"
          aria-label="Close"
          title="Close (Esc)"
          onClick={onClose}
          className="flex h-9 w-9 items-center justify-center rounded-full bg-white/10 text-xl text-white hover:bg-white/20"
        >
          ×
        </button>
      </div>
    </div>
  );
}
