# SDCP Protocol Notes (Elegoo Centauri Carbon)

Field notes gathered from OpenCentauri documentation, pycentauri protocol
notes, and the Elegoo SDCP SDK references, plus verification against the
stock firmware. These are the quirks `backend/app/printers/sdcp.py` is built
around — read this before modifying the adapter.

## Transport layout

| Purpose | Endpoint |
|---|---|
| Discovery | UDP broadcast `M99999` → port **3000**; printers reply with JSON containing their address |
| Control + telemetry | WebSocket `ws://<ip>:3030/websocket` (JSON frames) |
| Camera | MJPEG `multipart/x-mixed-replace` at `http://<ip>:3031/video` |
| File upload | HTTP port **80**: `POST /uploadFile/upload`, multipart, **1 MiB chunks** |
| File download | HTTP port **80**: `GET /downloadFile<path>` |

## Confirmed commands only

The firmware's command dispatcher is not defensive: **sending an unconfirmed
Cmd can crash the printer's `app` daemon** (recoverable only by rebooting the
printer). PrintGuard therefore sends *only* these commands, all verified:

| Cmd | Purpose |
|---|---|
| 0 | Full status poll (request/response) |
| 1 | Attributes (capabilities, firmware version, cloud settings) |
| 128 / 129 / 130 / 131 | Start / pause / stop / resume print |
| 258 / 259 | List files / delete files |
| 320 / 321 | Print history / history detail |
| 386 / 387 | Video stream on/off / timelapse control |
| 403 | Change parameters (speed, fans, temps, light) |
| 512 | Subscribe to push updates |

## Push updates can die when idle (Cmd 512)

Cmd 512 subscriptions push status updates, but field reports show the push
stream **can stop arriving while the printer is idle**. PrintGuard does not
trust pushes alone:

- Cmd 512 is subscribed for live updates during prints.
- A **Cmd 0 poll fallback** keeps telemetry fresh regardless of push state.
- Stale-push detection feeds the `connectivity` failure category.

## Firmware field typos (match them or default them)

The stock firmware misspells several attribute/telemetry fields. The parser
accepts both spellings and defaults safely:

- `CurrenCoord` (position — note: *not* `CurrentCoord`)
- `RelaseFilmState` (filament runout sensor state)
- `MaximumCloudSDCPSercicesAllowed` (attributes)

## Temperature fields: two shapes

Temps arrive either as a **scalar** or as a **`[target, actual]` pair**
depending on firmware path. The parser normalizes both; never assume one shape.

## PrintInfo.Status codes

| Code | Meaning |
|---|---|
| 6 | paused |
| 9 | complete |
| 13 | printing |
| 14 | error |

Other values observed: idle/homing/preheating/checking transitions. Unknown
codes map to `unknown` and never crash parsing.

## Error numbers (PrintInfo.Error)

Selected mappings used by PrintGuard (`SDCP_PRINT_ERROR_REASONS` in
`app/printers/base.py`): 1 temperature error, 3 filament runout, 6 filament
jam, 7 leveling failed, 13/14/23 home failed (X/Z/Y), 18 bed adhesion, 19
print error, 20 move abnormal, 24 file error, 25 camera error, 26 network
error, 27 server connect failed, 28 app disconnected, 12 u-disk removed,
33/34 nozzle/bed sensor offline.

## WebSocket client limit and camera slots

- The printer tolerates a **maximum of ~5 concurrent WS clients**. Exceeding
  this is a common cause of "printer went offline" reports. PrintGuard keeps
  exactly **one** WS connection per printer (the adapter); the dashboard fans
  out over its own server-side WebSocket hub instead.
- The camera leaks **stream slots**: every direct connection to `:3031/video`
  consumes a slot that may not be released promptly. PrintGuard opens **one
  shared upstream** connection per printer (`CameraFeed`) and fans frames out
  to all subscribers/browsers internally.

## Practical implications for adapters of other printers

1. Never send a command you have not observed in the wild or in the SDK.
2. Always keep a poll fallback; pushes are a convenience, not a guarantee.
3. Normalize field-name typos defensively; firmware updates may "fix" them.
4. Share upstream camera connections; do not let the UI open its own.
5. Treat status codes as an open enum — default unknown values gracefully.