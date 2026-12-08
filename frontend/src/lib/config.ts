// Where the API lives.
//
// The backend serves this page too, so the API is same-origin and the base
// URL is empty. In development `vite` serves the UI and proxies API paths to
// the backend on :8000 (vite.config.ts), so it is same-origin there too.
//
// VITE_API_URL overrides that, for pointing the UI at a backend elsewhere.
export const API_URL = import.meta.env.VITE_API_URL?.replace(/\/$/, "") ?? "";
