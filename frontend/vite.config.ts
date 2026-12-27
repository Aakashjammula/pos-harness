import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";

// The backend's API paths. In `npm run dev` they are proxied to it, so the
// UI and the API share an origin as they do when pos serves the build --
// the API token cookie then just works. Sign in once at the backend's link
// (http://localhost:8000/?token=...); the cookie covers every port.
const API = ["/bubble", "/chat", "/diff", "/features", "/fs", "/mcp", "/models", "/providers", "/projects", "/commands", "/schedules", "/sessions", "/settings", "/system", "/system-prompt", "/tools", "/usage", "/voice", "/login"];
const backend = process.env.POS_BACKEND ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  // `npm run build:app` writes straight into the Python package, which is
  // what the backend serves. Commit the result.
  build: {
    outDir: "../src/pos/static",
    emptyOutDir: true,
    chunkSizeWarningLimit: 4000, // Mermaid is big; it loads only when a diagram is drawn
  },
  server: {
    port: 3000,
    proxy: Object.fromEntries(API.map((p) => [p, { target: backend }])),
  },
});
