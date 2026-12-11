import { useEffect } from "react";

interface ImageViewerProps {
  src: string;
  alt?: string;
  onClose: () => void;
}

/** A full-size image over the page. Attached images are `data:` URLs: opened
 * as a link they become a new tab showing the whole base64 string as its
 * address, with no way back to the chat. Closes on Esc or a click. */
export function ImageViewer({ src, alt = "", onClose }: ImageViewerProps) {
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
      <img src={src} alt={alt} className="max-h-full max-w-full rounded-lg object-contain shadow-2xl" />
      <button
        type="button"
        aria-label="Close"
        onClick={onClose}
        className="absolute top-4 right-4 flex h-9 w-9 items-center justify-center rounded-full bg-white/10 text-xl text-white hover:bg-white/20"
      >
        ×
      </button>
    </div>
  );
}
