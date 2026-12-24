# Frontend Notes

Notes from building the React frontend in `../frontend/` against `docs/API.md`.
These document contract ambiguities the frontend had to resolve, plus backend
requirements the frontend relies on.

## Contract ambiguities resolved

1. **WebSocket auth token is optional.**
   The WS contract (`/ws?token=...`) implies a token, but the auth contract only
   defines cookie-based sessions. The frontend treats a `token` field returned by
   `GET /api/auth/me` as an *optional extension*: if present it is used for the WS
   URL (`/ws?token=...`); otherwise the socket connects without a token and relies
   on the session cookie (same-origin). **Backend requirement:** either accept
   cookie-authenticated WS upgrades, or return `token` from `GET /api/auth/me`
   (e.g. `{ "username": "...", "token": "..." }`).

2. **AI provider API keys.**
   The AI settings contract exposes only `apiKeySet: boolean`, but the settings UI
   needs to set and clear keys. The frontend sends optional extra fields on
   `PUT /api/settings/ai`:
   - `apiKey` — plaintext primary key to set (omit to leave unchanged)
   - `apiKeyClear` — `true` to delete the primary key
   - `fallbackApiKey` / `fallbackApiKeyClear` — same for the fallback key
   Keys are never returned to the client. **Backend requirement:** accept (and
   ignore-if-absent) these fields, or document an alternative key-management flow.

3. **Default system prompt.**
   The assistant page pre-fills a default system prompt. The contract has no
   endpoint exposing the backend's default. The frontend keeps a copy in
   `src/defaults.ts` (`DEFAULT_SYSTEM_PROMPT`). **Backend requirement:** expose
   the default prompt (e.g. via `GET /api/settings/ai` or a constants endpoint)
   so the two cannot drift, or accept the frontend constant as authoritative.

4. **`successRate` semantics.**
   Interpreted as a 0..1 ratio (rendered as a percentage). If the backend sends
   0..100, the Stats/Dashboard display must change accordingly.

5. **Failure category list.**
   The frontend ships the canonical 15 categories (`src/categories.ts`):
   `extrusion_failure`, `partial_extrusion`, `clog`, `midair_printing`,
   `spaghetti`, `detachment`, `warping`, `layer_shift`, `first_layer`,
   `no_progress`, `temperature`, `camera_frozen`, `camera_unavailable`,
   `connectivity`, `unknown`. Unknown categories from the backend fall back to a
   humanized name. **Backend requirement:** keep category ids stable; add new ones
   without renaming.

## Backend requirements the frontend relies on

- Session cookie auth with `GET /api/auth/me`, `POST /api/auth/login`,
  `POST /api/auth/logout`; any 401 triggers a redirect to `/login`.
- CORS not required in dev: Vite proxies `/api`, `/ws`, `/media` to
  `http://127.0.0.1:8099`. In production the frontend is expected to be served
  from the same origin (or behind the same reverse proxy).
- Snapshot endpoints: `GET /api/printers/{id}/snapshot.jpg` and stream
  `GET /api/printers/{id}/stream`; media files under `/media/{printerId}/{path}`.
- WS messages must be JSON with a `type` discriminator; the frontend tolerates
  unknown message types (ignores them) and falls back to polling
  (`GET /api/printers` + per-printer status every 5 s) whenever the socket is down.
- `DELETE /api/printers/{id}` and other destructive actions are confirmed in the
  UI before firing; the backend need not provide a dry-run mode.

## Testing

`npm run test -- --run` (Vitest + jsdom) covers: API error handling (401 event,
`ApiError` parsing, network failures), auth redirect flows, duration/progress
formatting, failure category labels, ROI normalization math, and settings
validation. Component-level tests are intentionally limited to auth flows; the
pure logic modules carry the unit tests.