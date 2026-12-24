# PrintGuard Troubleshooting

## Service level

### Service won't start / port already in use
```bash
journalctl -u printguard -n 50 --no-pager
ss -tlnp | grep 8099          # who holds the port?
```
Change the port with a systemd drop-in:
```bash
sudo mkdir -p /etc/systemd/system/printguard.service.d
printf '[Service]\nEnvironment=PRINTGUARD_PORT=9000\n' \
  | sudo tee /etc/systemd/system/printguard.service.d/port.conf
sudo systemctl daemon-reload && sudo systemctl restart printguard
```

### I forgot the admin password
The password is applied only when the user row is absent. Reset it:
```bash
sudo systemctl stop printguard
sqlite3 /var/lib/printguard/printguard.db "DELETE FROM users; DELETE FROM sessions;"
sudo systemctl start printguard
# log in as admin with the generated password from the logs:
journalctl -u printguard -n 60 | grep -i "generated admin password"
```
Or set `PRINTGUARD_ADMIN_PASSWORD` in a drop-in *before* deleting the user row.

### Full reset (wipe everything)
```bash
sudo systemctl stop printguard
sudo rm -rf /var/lib/printguard/{printguard.db,media,uploads,gcode}
sudo systemctl start printguard
```

## Printer connectivity

### Printer shows "offline"
1. **Ping it**: `ping <printer-ip>`. If it fails, the printer changed IP —
   update it in Printer settings (the adapter restarts automatically).
2. **WebSocket limit**: the firmware allows ~5 concurrent WS clients. If you
   have other SDCP clients (Elegoo app, OctoPrint plugins) open, close them.
   PrintGuard itself uses exactly one WS connection per printer.
3. **Firewall on the PrintGuard host**: outbound 3030 (WS), 3031 (camera),
   3000/udp (discovery), 80 (file transfer) must be allowed.
4. Check the audit/events: Printer page → Events, or
   `GET /api/printers/{id}/events`.

### Camera never connects
- The camera URL is `http://<printer-ip>:3031/video`. Verify directly:
  `curl -s http://<printer-ip>:3031/video | head -c 200` should show MJPEG
  multipart data.
- **Slot leak**: the printer releases camera slots slowly. If a previous
  PrintGuard run died uncleanly, wait a minute or power-cycle the printer.
  PrintGuard shares a single upstream connection per printer, so browser
  viewers cannot exhaust slots.
- Snapshot endpoint for a quick test:
  `curl -b pg_session=<token> http://<host>:8099/api/printers/<id>/snapshot.jpg -o /tmp/s.jpg`

### File upload fails
Uploads go over HTTP port 80 (`/uploadFile/upload`, 1 MiB chunks). Some
firmware versions reject uploads while printing — pause first if it fails.

## Detection & auto-pause

### A failure was detected but no auto-pause happened
The policy engine requires **all** gates to pass. Check, in order:

1. Is the category's mode `auto_pause`? (Settings → Monitoring; new printers
   default to `monitor`.)
2. Was the printer actually `printing` at decision time?
3. Is evidence current (frames/telemetry recent)?
4. Were `pause.confirmObservations` (default 3) consecutive observations met?
5. Did combined confidence clear `pause.minConfidence` (default 0.75)?
6. Is the cooldown (`pause.cooldownS`, default 180 s) expired?
7. Did the job change or a pending action block it?

The printer detail page shows the live monitoring state and degraded reasons;
`GET /api/printers/{id}` includes `status.degraded[]` and `status.monitoring`.

### Too many false positives
- Raise the category's sensitivity *down* (Settings → Monitoring).
- Mark detections with feedback (👍/👎 on the Failures page) — precision per
  category becomes visible over time.
- Run the printer through one successful print so a visual baseline exists,
  then use the calibration UI to set the ROI/head mask for your camera angle.

### Too many false negatives
- Raise sensitivity for that category.
- Lower `pause.minConfidence` or `confirmObservations` — but keep
  `confirmObservations ≥ 2`; single-observation pauses are noisy by design.
- Enable AI corroboration (it adds up to `0.2 × confidence`).

### `layer_shift` / `warping` never fire
Expected in V1: both are marked **UNOBSERVABLE** without calibrated printer
geometry. They can still be raised by AI/telemetry hints but cannot auto-pause
on CV alone. See `docs/LIMITATIONS.md`.

## AI

### AI stays "degraded" or assessments never arrive
1. Settings → AI → **Test**: checks connectivity, model discovery, and a real
   image round-trip. Read the error — it is verbatim from the endpoint.
2. The model **must accept images** (vision). Text-only models fail the vision
   test; pick a vision model (llava, qwen2.5-vl, gpt-4o-mini, …).
3. `enabled` must be true. With AI disabled, PrintGuard runs fully without it.
4. AI is advisory and bounded: under load, requests are dropped rather than
   queued forever — that is by design, not a bug.

### AI is slow / hammering the endpoint
- Increase `analysisIntervalS` (scheduled assessments) and `timeoutS`.
- `maxConcurrent` (default 2) caps in-flight requests.

## Storage & performance

### Disk filling up
- Settings → System: lower `storage.maxStorageMb` (eviction is automatic and
  oldest-first) and `storage.videoRetentionS`.
- Current usage: System health page, or `GET /api/system/health` → `storage.usedMb`.
- Timelapse frames are the biggest consumer; disable `timelapseEnabled` if
  you don't need them.

### High CPU
- Raise `monitorIntervalS` / `cvIntervalS`.
- CV runs on CPU by design (no GPU). On a Pi-class device, expect CV intervals
  of 5–10 s to be the comfortable range.

## Logs

- Live service logs: `journalctl -u printguard -f`
- In-app ring buffer (last N entries, includes audit-style component logs):
  Settings/Health page, or `GET /api/system/logs?limit=500`
- Audit trail (control actions, printer changes): `GET /api/printers/{id}/events`
- Raise verbosity: Settings → System → logging.level = `DEBUG` (applies
  immediately, no restart needed).

## Getting help

When reporting an issue, attach: `GET /api/system/health` output, the last
200 log lines, the printer's Events list, and (for detection issues) the
failure record's evidence JSON from `GET /api/failures`.