# PrintGuard Frontend

Self-hosted web UI for PrintGuard — AI-powered 3D-printer failure monitoring.
React 18 + TypeScript (strict) + Vite. No UI framework; all styling is hand-rolled
CSS custom properties with light/dark themes.

## Requirements

- Node.js 18+ (developed on Node 20+)
- A running PrintGuard backend on `http://127.0.0.1:8099` (see `../docs/API.md`)

## Commands

```bash
npm install          # install dependencies
npm run dev          # dev server with /api, /ws, /media proxied to :8099
npm run build        # type-check (tsc --noEmit) + production build to dist/
npm run test         # Vitest watch mode
npm run test -- --run # Vitest single run (CI)
npm run preview      # serve the production build
```

## Architecture

- `src/api.ts` — single typed API client for every endpoint in `../docs/API.md`.
  Throws `ApiError` (with HTTP status) and dispatches a global `pg:unauthorized`
  event on 401 so the auth layer can bounce to the login page.
- `src/ws.ts` — WebSocket client for `/ws?token=...` with auto-reconnect and
  exponential backoff. `src/live.tsx` falls back to polling `GET /api/printers`
  + status every 5 s when the socket is down, and surfaces a live/polling indicator.
- `src/auth.tsx` — session-cookie auth: `GET /api/auth/me` on boot, `RequireAuth`
  route guard, logout on global 401.
- `src/theme.ts` / `src/theme.css` — theme state (`localStorage` key `pg-theme`,
  defaults to `prefers-color-scheme`) and all styling via CSS custom properties.
- `src/components/` — shared primitives (Button, Card, Table, Modal, Toasts,
  Skeletons, ProgressBar, Badge, EmptyState, StatCard, ROI editor, …).
- `src/pages/` — Dashboard, PrinterDetail, History, Failures, Assistant, Stats,
  Health, Maintenance, Settings (printer / AI / monitoring / system), Login.
- Pure logic lives in `format.ts`, `categories.ts`, `roi.ts`, `validators.ts`,
  `health.ts` and is unit-tested.

## Tests

Vitest + @testing-library/react + jsdom. Coverage focuses on API error handling,
auth redirects, progress/duration formatting, failure-category labels, ROI
normalization math, and settings validation.

## Contract ambiguities resolved (see ../docs/FRONTEND_NOTES.md)

1. WS auth: token in `/api/auth/me` response is optional; cookie auth alone works.
2. AI API keys: PUT accepts optional `apiKey` / `apiKeyClear` / `fallbackApiKey` /
   `fallbackApiKeyClear` since the contract only exposes an `apiKeySet` boolean.
3. `DEFAULT_SYSTEM_PROMPT` is a frontend constant (`src/defaults.ts`) the backend
   should expose or match.
4. `successRate` is interpreted as a 0..1 ratio.