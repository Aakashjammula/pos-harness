# pos UI

React + TypeScript + Tailwind, built with [Vite](https://vite.dev). Users never
need this folder: the built UI is committed in `src/pos/static/` and served by
the Python backend.

## Developing

```bash
npm install
uv run pos --no-browser     # the backend, on :8000 (in another terminal)
npm run dev                 # the UI on http://localhost:3000, API proxied to :8000
```

Open the sign-in link the backend printed (`http://127.0.0.1:8000/?token=…`, or
`uv run pos link`) once, then use http://localhost:3000 — the cookie covers both.

## Shipping a change

```bash
npm run build:app           # type-checks, then builds into ../src/pos/static/
```

Commit `src/pos/static/` with your change: it is what the server serves.
