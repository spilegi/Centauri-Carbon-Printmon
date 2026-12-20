# PrintGuard

**Self-hosted, AI-powered monitoring and management for FDM 3D printers** — built
for the Elegoo Centauri Carbon on stock SDCP firmware, with a modular adapter
architecture so other printers can be added.

PrintGuard's top priority is **silent extrusion failure detection**: the printer
keeps moving normally while depositing little or no filament (clog, run-out,
heat creep, filament tangling). Most dashboards never notice; PrintGuard does,
using three cooperating tiers:

1. **Telemetry analysis** — G-code-aware expected-vs-actual progression.
2. **Computer vision** — CPU-only OpenCV analysis of the printer webcam.
3. **Advisory AI** — an OpenAI-compatible model that reviews frames + telemetry
   asynchronously. It can *never* block printer communication or CV, and it is
   never the sole authority for an automatic pause.

A deterministic **pause-policy engine** decides when a detected failure may
trigger an automatic pause, after passing every gate (printing state, evidence
currency, multi-observation confirmation, confidence, cooldown, job-change and
pending-action checks) and verifying the pause actually landed via telemetry.

## Features

- **Multi-printer support** via modular adapters (Centauri SDCP adapter shipped;
  capability-aware — no printer is assumed to expose everything).
- **15 failure categories**, each configurable as `disabled` / `monitor` /
  `auto_pause` with adjustable sensitivity. New printers default to monitor-only.
- **Never auto-resume, never auto-cancel.** PrintGuard can only pause, and only
  when it is confident; everything else is advisory.
- **G-code-aware monitoring**: absolute/relative extrusion, G92 resets,
  retractions, layer parsing; no assumption that progress % maps to line numbers;
  degrades gracefully when the file is unavailable.
- **Recording**: rolling ~5-minute buffer, failure video clips (before/after),
  time-lapse, retention and max-storage enforcement.
- **Historical learning**: visual baselines from successful prints, per-object
  recognition by G-code hash, false-positive/negative feedback on detections.
- **Web dashboard**: live status, camera streams, failure history with evidence,
  settings UI, AI assistant chat, statistics, maintenance reminders. Light/dark
  themes, responsive layout.
- **Security**: single admin user, PBKDF2-SHA256 password hashing, HttpOnly
  session cookies, auth on every API route except login/health, credential
  redaction in all API responses, audit log, path-traversal protection.
- **Reliability**: graceful shutdown, restart recovery (active jobs resume
  monitoring), bounded AI queues, reconnect loops for printer and camera.
- **No GPU required. No cloud required. No firmware modifications. No Docker.**

## Architecture (summary)

```
 printer (SDCP/WS :3030, MJPEG :3031)
    │                      │
    ▼                      ▼
 PrinterRegistry      CameraFeed (shared upstream, fan-out)
    │                      │
    ▼                      ▼
 MonitoringEngine ── per-printer workers:
    │  telemetry · OpenCV CV · G-code model
    ├── FailureTracker (hysteresis scoring)
    ├── AIClient (async, bounded, advisory)
    ├── EvidenceStore / HistoryStore (SQLite + media)
    └── PausePolicy (pure, deterministic gates)
                │
                ▼
 FastAPI + SQLite(WAL) + WebSocket hub ── React dashboard
```

Full details: `docs/API.md` (contract), `docs/PROTOCOL_NOTES.md` (SDCP field
notes), `docs/LIMITATIONS.md` (what V1 cannot do).

## Installation (Debian 13)

Requirements: a Debian 13 (or newer) box on the same network as the printer,
`root` access, and nothing else — Python 3.11+, ffmpeg and (optionally) node
are installed by the script.

```bash
git clone <your-copy>/printguard && cd printguard
sudo deploy/install.sh
```

Then open `http://<host>:8099/` and log in as `admin`:

- If you set `PRINTGUARD_ADMIN_PASSWORD` before first start, that is the password.
- Otherwise a password is generated and printed **once** in the logs:
  `journalctl -u printguard | grep -i "generated admin password"`.

The installer is idempotent; upgrades are `sudo deploy/upgrade.sh` (backs up
the database first, keeps the last 10 backups).

### Manual install (without the script)

```bash
# system packages
sudo apt install -y python3 python3-venv ffmpeg

# code + venv
sudo mkdir -p /opt/printguard
sudo cp -r backend frontend docs /opt/printguard/
cd /opt/printguard/frontend && sudo npm install && sudo npm run build && cd ..
cd /opt/printguard/backend
sudo python3 -m venv .venv
sudo .venv/bin/pip install -r requirements.txt

# data + service
sudo mkdir -p /var/lib/printguard
sudo useradd --system --home-dir /var/lib/printguard --shell /usr/sbin/nologin printguard
sudo chown -R printguard:printguard /var/lib/printguard /opt/printguard
sudo cp deploy/printguard.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now printguard
```

## Development

```bash
# backend (from backend/)
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.main                      # serves API on :8099

# frontend (from frontend/)
npm install
npm run dev                                       # vite on :5173, proxies to :8099

# tests
cd backend && .venv/bin/python -m pytest tests -q
cd frontend && npm run test -- --run
```

Configuration is managed in the web UI (Settings) and persisted in SQLite;
bootstrap knobs are environment variables (`PRINTGUARD_DATA_DIR`,
`PRINTGUARD_HOST`, `PRINTGUARD_PORT`, `PRINTGUARD_ADMIN_PASSWORD`,
`PRINTGUARD_STATIC_DIR`). See `docs/CONFIGURATION.md` for every key and a
recommended initial configuration.

## Recommended initial configuration

Out of the box PrintGuard is deliberately conservative: everything monitors,
nothing auto-pauses until you enable it. See `docs/CONFIGURATION.md` §7 for the
full recommended setup (including AI endpoint options for Ollama, llama.cpp,
vLLM, OpenAI and OpenRouter).

## Documentation

| File | Contents |
|---|---|
| `docs/API.md` | HTTP + WebSocket contract (authoritative) |
| `docs/CONFIGURATION.md` | All settings, env vars, recommended config |
| `docs/PROTOCOL_NOTES.md` | SDCP protocol field notes and quirks |
| `docs/TROUBLESHOOTING.md` | Common problems and fixes |
| `docs/LIMITATIONS.md` | Known limitations + hardware validation checklist |
| `docs/FRONTEND_NOTES.md` | Frontend/contract decision log |

## License

Private/internal use unless stated otherwise by whoever holds this repository.