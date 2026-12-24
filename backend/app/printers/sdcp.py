"""Elegoo Centauri Carbon SDCP adapter (stock firmware).

Protocol summary (verified against OpenCentauri docs + pycentauri field notes):
- UDP discovery: broadcast ``M99999`` to port 3000; printer replies with JSON
  containing MainboardID, firmware version etc.
- Control: JSON over WebSocket ``ws://<ip>:3030/websocket`` (topics
  ``sdcp/request|response|status|attributes|error|notice/<mainboardID>``).
- Camera: MJPEG ``multipart/x-mixed-replace`` at ``http://<ip>:3031/video``.
- File transfer: HTTP port 80 (upload ``/uploadFile/upload`` multipart in 1 MiB
  chunks; download ``GET /downloadFile<path>``).

Firmware quirks handled here:
- Unknown Cmd codes can crash the printer ``app`` daemon (killing an active
  print), so we ONLY ever send the confirmed-working command set.
- Periodic status pushes (Cmd 512) can be dead in idle states; we therefore
  always poll with Cmd 0 as a fallback when no push arrives within one period.
- Some frames carry a numeric length prefix; some field names are misspelled
  (``CurrenCoord``, ``RelaseFilmState``, ``MaximumCloudSDCPSercicesAllowed``).
- Temperature fields exist as scalars (V1.1.x) or ``[target, actual]`` pairs
  (older schema).
- Max 5 concurrent WebSocket clients; 6th gets HTTP 500 "too many client".
- Camera server leaks connection slots; consumers should share one upstream
  connection (see app.camera.CameraFeed).
"""
from __future__ import annotations

import asyncio
import json
import socket
import time
import uuid
from typing import Any

import httpx
import websockets

from ..logging_setup import get_component_logger
from .base import (
    AdapterError,
    FileEntry,
    HistoryEntry,
    MachineState,
    PrinterAdapter,
    PrinterCapabilities,
    PrinterState,
    PrintInfo,
    PrintState,
    SDCP_PRINT_ERROR_REASONS,
    SDCP_PRINT_STATUS,
    Temps,
    Fans,
    Position,
)

log = get_component_logger("sdcp")

CMD_STATUS = 0
CMD_ATTRIBUTES = 1
CMD_START = 128
CMD_PAUSE = 129
CMD_STOP = 130
CMD_RESUME = 131
CMD_LIST_FILES = 258
CMD_DELETE_FILES = 259
CMD_HISTORY = 320
CMD_HISTORY_DETAIL = 321
CMD_VIDEO_STREAM = 386
CMD_TIMELAPSE = 387
CMD_CHANGE_PARAMS = 403
CMD_SUBSCRIBE = 512

MACHINE_STATUS = {0: MachineState.IDLE, 1: MachineState.PRINTING, 2: MachineState.TRANSFERRING,
                  3: MachineState.CALIBRATING, 4: MachineState.TESTING}

HISTORY_STATUS = {0: "other", 1: "completed", 2: "cancelled", 3: "cancelled"}

DISCOVERY_PORT = 3000
WS_PATH = "/websocket"
DEFAULT_UPLOAD_CHUNK = 1024 * 1024


def discover(timeout: float = 4.0, broadcast: str = "255.255.255.255") -> list[dict]:
    """Synchronous UDP discovery probe. Returns list of response dicts."""
    results: list[dict] = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(timeout)
    try:
        for _ in range(2):  # UDP can drop; retry once
            sock.sendto(b"M99999", (broadcast, DISCOVERY_PORT))
            try:
                while True:
                    data, addr = sock.recvfrom(2048)
                    try:
                        msg = json.loads(data.decode())
                        msg["_addr"] = addr[0]
                        results.append(msg)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        continue
            except socket.timeout:
                break
    finally:
        sock.close()
    return results


def _strip_length_prefix(text: str) -> str:
    """Some firmware versions prefix WS frames with a numeric length."""
    i = 0
    while i < len(text) and text[i].isdigit():
        i += 1
    return text[i:] if i else text


def _extract(obj: dict, *names: str, default: Any = None) -> Any:
    """Fetch the first present key from an object (handles firmware typos)."""
    for n in names:
        if isinstance(obj, dict) and obj.get(n) is not None:
            return obj[n]
    return default


def _extract_temp(status: dict, actual_key: str, target_key: str) -> tuple[float | None, float | None]:
    """Handle both scalar and [target, actual] pair temperature schemas."""
    actual = _extract(status, actual_key)
    target = _extract(status, target_key)
    if isinstance(actual, list) and len(actual) >= 2:
        # older pair form: [target, actual]
        return _num(actual[1]), _num(actual[0])
    if isinstance(actual, list) and actual:
        return _num(actual[0]), None
    return _num(actual), _num(target)


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    # firmware reports 255.01 / -1 for disconnected sensors
    if f >= 254.99 or f < -50:
        return None
    return f


def parse_coord(s: Any) -> tuple[float | None, float | None, float | None]:
    if not isinstance(s, str):
        return None, None, None
    parts = s.split(",")
    vals = []
    for p in parts[:3]:
        try:
            vals.append(float(p.strip()))
        except ValueError:
            vals.append(None)
    while len(vals) < 3:
        vals.append(None)
    return vals[0], vals[1], vals[2]


class CentauriSDCPAdapter(PrinterAdapter):
    manufacturer = "Elegoo"
    model = "Centauri Carbon"

    def __init__(self, printer_id: str, name: str, ip: str, port: int = 3030,
                 subscribe_period_ms: int = 2000, poll_interval_s: float = 3.0) -> None:
        super().__init__(printer_id, name, ip, port)
        self._subscribe_period_ms = subscribe_period_ms
        self._poll_interval_s = poll_interval_s
        self._ws: Any = None
        self._state = PrinterState()
        self._attributes: dict[str, Any] = {}
        self._mainboard_id: str | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._tasks: list[asyncio.Task] = []
        self._stopping = False
        self._last_push_at = 0.0
        self._last_rx_at = 0.0
        self._video_url: str | None = None
        self._connected = False
        self._http = httpx.AsyncClient(timeout=30.0)
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ lifecycle
    @property
    def ws_url(self) -> str:
        return f"ws://{self.ip}:{self.port}{WS_PATH}"

    async def start(self) -> None:
        self._stopping = False
        self._tasks.append(asyncio.create_task(self._run(), name=f"sdcp-{self.printer_id}"))

    async def stop(self) -> None:
        self._stopping = True
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self._tasks.clear()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        self._connected = False
        await self._http.aclose()

    @property
    def connected(self) -> bool:
        return self._connected

    def latest_state(self) -> PrinterState | None:
        return self._state if self._state.received_at else None

    async def capabilities(self) -> PrinterCapabilities:
        caps = PrinterCapabilities()
        attr_caps = _extract(self._attributes, "Capabilities", default=[]) or []
        caps.raw = list(attr_caps)
        caps.file_transfer = "FILE_TRANSFER" in attr_caps
        caps.print_control = "PRINT_CONTROL" in attr_caps
        caps.video_stream = "VIDEO_STREAM" in attr_caps
        if self._attributes:
            # we implement these for CC1 regardless of advertisement
            caps.print_history = True
            caps.light_control = True
            caps.temperature_control = True
        return caps

    # ------------------------------------------------------------------ connection loop
    async def _run(self) -> None:
        backoff = 1.0
        while not self._stopping:
            try:
                await self._connect_and_listen()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected = False
                self._state.machine_state = MachineState.OFFLINE
                log.warning("SDCP %s connection error: %s (retry in %.0fs)",
                            self.ip, exc, backoff)
            if self._stopping:
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    async def _connect_and_listen(self) -> None:
        # Try to resolve MainboardID via discovery if we don't know it (paused
        # printers don't auto-push attributes).
        if self._mainboard_id is None:
            self._mainboard_id = await asyncio.to_thread(self._probe_discovery)
        async with websockets.connect(
            self.ws_url, max_size=None, open_timeout=10, ping_interval=20, ping_timeout=20
        ) as ws:
            self._ws = ws
            self._connected = True
            self._last_rx_at = time.time()
            log.info("SDCP %s connected", self.ip)
            # Do NOT wait for these acks inline: acks are routed to _send's
            # pending futures by the recv loop below, so awaiting here
            # deadlocks until the 8s send timeout (the loop cannot start
            # until these calls return). The results were never consumed.
            await self._send(CMD_SUBSCRIBE, {"TimePeriod": self._subscribe_period_ms},
                             wait_ack=False)
            await self._send(CMD_STATUS, {}, wait_ack=False)
            self._tasks.append(asyncio.create_task(self._poll_loop()))
            try:
                async for raw in ws:
                    self._last_rx_at = time.time()
                    await self._handle_frame(raw)
            finally:
                self._connected = False
                self._ws = None
                for t in self._tasks:
                    if t is not asyncio.current_task() and not t.done():
                        t.cancel()
                self._tasks = [t for t in self._tasks if not t.done()]

    def _probe_discovery(self) -> str | None:
        try:
            for resp in discover(timeout=2.0):
                data = resp.get("Data", {})
                if data.get("MainboardID"):
                    self._attributes.update({k: v for k, v in data.items() if k != "_addr"})
                    return data["MainboardID"]
        except OSError:
            pass
        return None

    async def _poll_loop(self) -> None:
        """Cmd 0 fallback: pushes can be permanently dead in idle states."""
        try:
            while not self._stopping:
                await asyncio.sleep(self._poll_interval_s)
                if not self._connected:
                    return
                if time.time() - self._last_push_at < self._subscribe_period_ms / 1000.0 * 3:
                    continue  # pushes are flowing
                await self._send(CMD_STATUS, {})
        except asyncio.CancelledError:
            return

    # ------------------------------------------------------------------ messaging
    async def _send(self, cmd: int, payload: dict, wait_ack: bool = True,
                    timeout: float = 8.0) -> dict | None:
        if self._ws is None:
            raise AdapterError("not connected")
        request_id = uuid.uuid4().hex[:16]
        msg = {
            "Id": self._mainboard_id or "printguard",
            "Topic": f"sdcp/request/{self._mainboard_id or 'unknown'}",
            "Data": {
                "Cmd": cmd,
                "Data": payload,
                "RequestID": request_id,
                "MainboardID": self._mainboard_id or "",
                "TimeStamp": int(time.time() * 1000),
                "From": 1,
            },
        }
        fut: asyncio.Future | None = None
        if wait_ack:
            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            self._pending[request_id] = fut
        try:
            await self._ws.send(json.dumps(msg))
        except websockets.ConnectionClosed as exc:
            if fut:
                self._pending.pop(request_id, None)
            raise AdapterError(f"send failed: {exc}") from exc
        if fut is None:
            return None
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(request_id, None)
            return None
        finally:
            self._pending.pop(request_id, None)

    async def _handle_frame(self, raw: Any) -> None:
        try:
            text = raw if isinstance(raw, str) else raw.decode("utf-8", "replace")
            msg = json.loads(_strip_length_prefix(text))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return
        if msg == "pong" or (isinstance(msg, dict) and msg.get("type") == "pong"):
            return
        topic: str = msg.get("Topic", "")
        data = msg.get("Data", msg)
        if topic.startswith("sdcp/response"):
            request_id = data.get("RequestID")
            fut = self._pending.get(request_id)
            if fut is not None and not fut.done():
                fut.set_result(data.get("Data", {}))
            return
        if topic.startswith("sdcp/status"):
            self._last_push_at = time.time()
            status = _extract(msg, "Status", default=None) or _extract(data, "Status", default=data)
            self._apply_status(status or {})
            return
        if topic.startswith("sdcp/attributes"):
            attrs = _extract(msg, "Attributes", default=None) or _extract(data, "Attributes", default={})
            if isinstance(attrs, dict) and attrs:
                self._attributes = attrs
                mb = attrs.get("MainboardID")
                if mb:
                    self._mainboard_id = mb
            return
        if topic.startswith("sdcp/error"):
            err = _extract(data, "Data", default={}) or {}
            log.warning("SDCP %s error frame: %s", self.ip, err.get("ErrorCode"))
            return
        if topic.startswith("sdcp/notice"):
            return

    # ------------------------------------------------------------------ status parsing
    def _apply_status(self, status: dict) -> None:
        st = PrinterState(received_at=time.time())
        cur = _extract(status, "CurrentStatus", "CurrenStatus", default=[0])
        try:
            code = cur[0] if isinstance(cur, list) and cur else int(cur)
        except (TypeError, ValueError):
            code = 0
        st.machine_state = MACHINE_STATUS.get(code, MachineState.UNKNOWN)

        st.temps.nozzle, st.temps.nozzle_target = _extract_temp(status, "TempOfNozzle", "TempTargetNozzle")
        st.temps.bed, st.temps.bed_target = _extract_temp(status, "TempOfHotbed", "TempTargetHotbed")
        st.temps.chamber, st.temps.chamber_target = _extract_temp(status, "TempOfBox", "TempTargetBox")

        x, y, z = parse_coord(_extract(status, "CurrenCoord", "CurrentCoord"))
        st.position = Position(x=x, y=y, z=z)

        fan = _extract(status, "CurrentFanSpeed", default={}) or {}
        st.fans = Fans(
            part=_num(_extract(fan, "ModelFan", "ModeFan")),
            aux=_num(_extract(fan, "AuxiliaryFan")),
            chamber=_num(_extract(fan, "BoxFan")),
        )

        light = _extract(status, "LightStatus", default={}) or {}
        sl = _extract(light, "SecondLight")
        st.light_on = bool(sl) if sl is not None else None

        pi = _extract(status, "PrintInfo", default={}) or {}
        pinfo = PrintInfo()
        raw_status = _extract(pi, "Status", default=0)
        try:
            pinfo.state = SDCP_PRINT_STATUS.get(int(raw_status), PrintState.UNKNOWN)
        except (TypeError, ValueError):
            pinfo.state = PrintState.UNKNOWN
        pinfo.filename = _extract(pi, "Filename")
        pinfo.task_id = _extract(pi, "TaskId", "Uuid")
        pinfo.current_layer = _int_or_none(_extract(pi, "CurrentLayer"))
        pinfo.total_layers = _int_or_none(_extract(pi, "TotalLayer"))
        elapsed = _num(_extract(pi, "CurrentTicks"))
        total = _num(_extract(pi, "TotalTicks"))
        pinfo.elapsed_s = elapsed
        pinfo.total_s_estimate = total
        progress = _num(_extract(pi, "Progress"))
        if progress is not None:
            pinfo.progress_pct = progress
        elif pinfo.current_layer and pinfo.total_layers:
            pinfo.progress_pct = round(100.0 * pinfo.current_layer / max(1, pinfo.total_layers), 1)
        pinfo.error_number = _int_or_none(_extract(pi, "ErrorNumber"))
        if pinfo.error_number:
            pinfo.error_reason = SDCP_PRINT_ERROR_REASONS.get(pinfo.error_number, "unknown_error")
        speed = _extract(pi, "PrintSpeedPct", "PrintSpeed")
        pinfo.speed_pct = _int_or_none(speed)
        st.print = pinfo
        st.raw = status
        self._state = st
        if self._state.machine_state == MachineState.UNKNOWN:
            self._state.machine_state = MachineState.PRINTING if pinfo.state == PrintState.PRINTING else MachineState.IDLE

    async def _await_ack(self, result: dict | None) -> dict:
        """Normalize an ack result into an API-friendly dict."""
        if result is None:
            return {"ok": False, "ack": None, "message": "no response (timeout)"}
        ack = result.get("Ack", result.get("ack"))
        ok = ack == 0
        return {"ok": ok, "ack": ack, "message": "ok" if ok else f"printer returned ack {ack}"}

    # ------------------------------------------------------------------ controls
    async def pause(self) -> dict:
        return await self._await_ack(await self._send(CMD_PAUSE, {}))

    async def resume(self) -> dict:
        return await self._await_ack(await self._send(CMD_RESUME, {}))

    async def stop_print(self) -> dict:
        return await self._await_ack(await self._send(CMD_STOP, {}))

    async def start_print(self, filename: str, start_layer: int = 0) -> dict:
        payload = {
            "Filename": filename,
            "StartLayer": start_layer,
            "Calibration_switch": 0,
            "PrintPlatformType": 0,
            "Tlp_Switch": 1 if _tlp else 0,
            "slot_map": [],
        }
        return await self._await_ack(await self._send(CMD_START, payload))

    async def set_speed_pct(self, pct: int) -> dict:
        pct = max(0, min(int(pct), 500))
        return await self._await_ack(await self._send(CMD_CHANGE_PARAMS, {"PrintSpeedPct": pct}))

    async def set_fans(self, part, aux, chamber) -> dict:
        fans: dict[str, int] = {}
        if part is not None:
            fans["ModelFan"] = max(0, min(int(part), 100))
        if aux is not None:
            fans["AuxiliaryFan"] = max(0, min(int(aux), 100))
        if chamber is not None:
            fans["BoxFan"] = max(0, min(int(chamber), 100))
        if not fans:
            raise AdapterError("no fan specified")
        return await self._await_ack(await self._send(CMD_CHANGE_PARAMS, {"TargetFanSpeed": fans}))

    async def set_temperatures(self, nozzle, bed, chamber) -> dict:
        payload: dict[str, float] = {}
        if nozzle is not None:
            payload["TempTargetNozzle"] = float(nozzle)
        if bed is not None:
            payload["TempTargetHotbed"] = float(bed)
        if chamber is not None:
            payload["TempTargetBox"] = float(chamber)
        if not payload:
            raise AdapterError("no temperature specified")
        return await self._await_ack(await self._send(CMD_CHANGE_PARAMS, payload))

    async def set_light(self, on: bool) -> dict:
        return await self._await_ack(
            await self._send(CMD_CHANGE_PARAMS, {"LightStatus": {"SecondLight": 1 if on else 0}})
        )

    async def enable_video_stream(self, enable: bool = True) -> str | None:
        result = await self._send(CMD_VIDEO_STREAM, {"Enable": 1 if enable else 0})
        if result is None:
            raise AdapterError("no response")
        ack = result.get("Ack")
        if ack != 0:
            msgs = {1: "stream limit reached", 2: "camera does not exist", 3: "unknown error"}
            raise AdapterError(msgs.get(ack, f"ack {ack}"))
        url = result.get("VideoUrl")
        self._video_url = url if enable else None
        return self._video_url

    @property
    def camera_url(self) -> str:
        return self._video_url or f"http://{self.ip}:3031/video"

    # ------------------------------------------------------------------ files
    async def list_files(self, dir_: str = "/local") -> list[FileEntry]:
        result = await self._send(CMD_LIST_FILES, {"Url": dir_})
        if result is None:
            raise AdapterError("no response")
        if result.get("Ack") != 0:
            raise AdapterError(f"ack {result.get('Ack')}")
        entries = []
        for f in result.get("FileList", []) or []:
            name = _extract(f, "name", "Name", default="")
            entries.append(FileEntry(
                name=name,
                size=int(_extract(f, "usedSize", "FileSize", "size", default=0) or 0),
                type=int(_extract(f, "type", default=1) or 1),
                layers=_int_or_none(_extract(f, "TotalLayers", "layers")),
            ))
        return entries

    async def delete_files(self, paths: list[str]) -> list[str]:
        result = await self._send(CMD_DELETE_FILES, {"FileList": list(paths)})
        if result is None:
            raise AdapterError("no response")
        if result.get("Ack") != 0:
            raise AdapterError(f"ack {result.get('Ack')}")
        return list(result.get("ErrData", []) or [])

    async def upload_file(self, filename: str, data: bytes) -> None:
        """Chunked multipart upload to the printer's HTTP interface (port 80)."""
        import hashlib

        md5 = hashlib.md5(data).hexdigest()  # noqa: S324 - protocol requires MD5
        transfer_uuid = uuid.uuid4().hex
        url = f"http://{self.ip}/uploadFile/upload"
        offset = 0
        async with httpx.AsyncClient(timeout=120.0) as client:
            while offset < len(data) or (offset == 0 and len(data) == 0):
                chunk = data[offset: offset + DEFAULT_UPLOAD_CHUNK]
                resp = await client.post(
                    url,
                    data={
                        "S-File-MD5": md5,
                        "Check": "1",
                        "Offset": str(offset),
                        "Uuid": transfer_uuid,
                        "TotalSize": str(len(data)),
                    },
                    files={"File": (filename, chunk, "application/octet-stream")},
                )
                if resp.status_code != 200:
                    raise AdapterError(f"upload HTTP {resp.status_code}")
                try:
                    body = resp.json()
                except json.JSONDecodeError:
                    body = {}
                if body.get("code") not in (None, "000000"):
                    raise AdapterError(f"upload rejected: {body.get('code')} {body.get('messages')}")
                if not chunk:
                    break
                offset += len(chunk)

    async def download_file(self, path: str) -> bytes:
        safe = path.lstrip("/")
        url = f"http://{self.ip}/downloadFile/{safe}"
        resp = await self._http.get(url)
        if resp.status_code != 200:
            raise AdapterError(f"download HTTP {resp.status_code}")
        return resp.content

    async def print_history(self, limit: int = 20) -> list[HistoryEntry]:
        result = await self._send(CMD_HISTORY, {})
        if result is None:
            raise AdapterError("no response")
        if result.get("Ack") != 0:
            raise AdapterError(f"ack {result.get('Ack')}")
        ids = (result.get("HistoryData") or [])[:limit]
        if not ids:
            return []
        detail = await self._send(CMD_HISTORY_DETAIL, {"Id": ids})
        entries: list[HistoryEntry] = []
        if detail and detail.get("Ack") == 0:
            for item in detail.get("HistoryDetailList", []) or []:
                task_status = int(_extract(item, "TaskStatus", default=0) or 0)
                slice_info = _extract(item, "SliceInformation", default={}) or {}
                entries.append(HistoryEntry(
                    task_id=str(_extract(item, "TaskId", "Id", default="")),
                    name=str(_extract(item, "TaskName", default="")),
                    status=HISTORY_STATUS.get(task_status, "other"),
                    begin_time=_timestamp(_extract(item, "BeginTime")),
                    end_time=_timestamp(_extract(item, "EndTime")),
                    layer=_int_or_none(_extract(item, "AlreadyPrintLayer")),
                    total_layers=_int_or_none(_extract(slice_info, "total_layer_numbers")),
                    timelapse_url=_extract(item, "TimeLapseVideoUrl"),
                    error_reason=SDCP_PRINT_ERROR_REASONS.get(
                        int(_extract(item, "ErrorStatusReason", default=0) or 0)
                    ),
                ))
        return entries

    async def test_connection(self) -> dict:
        started = time.time()
        out: dict[str, Any] = {"ok": False, "latencyMs": None}
        disc = await asyncio.to_thread(self._probe_discovery)
        out["discovery"] = {"ok": disc is not None, "mainboardId": disc}
        try:
            ack = await self._send(CMD_STATUS, {}, timeout=5.0)
            ok = ack is not None and ack.get("Ack") == 0
            out["status"] = {"ok": ok}
            out["ok"] = bool(ok or self._connected)
        except AdapterError as exc:
            out["error"] = str(exc)
            out["ok"] = out["ok"] or disc is not None
        out["latencyMs"] = round((time.time() - started) * 1000, 1)
        out["attributes"] = self._attributes or None
        return out


_tlp = True  # time-lapse requested on start by default (configurable later)


def _timestamp(v: Any) -> float | None:
    """Epoch seconds. NOT run through the _num() temperature-sentinel
    filter: real BeginTime/EndTime values are unix timestamps (~1.7e9),
    which _num() would map to None (>= 254.99 == disconnected sensor)."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _int_or_none(v: Any) -> int | None:
    if v is None:
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None