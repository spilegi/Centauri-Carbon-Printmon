"""Shared test infrastructure for the PrintGuard backend test suite.

Provides:
- per-test temporary data dir + AppConfig (admin_password="testpass123")
- MockAdapter (full PrinterAdapter implementation, controllable state)
- app + httpx.AsyncClient helper that runs the real lifespan
  (httpx ASGITransport does NOT run lifespan, so we wrap with
  ``async with app.router.lifespan_context(app)``)
- raw ASGI WebSocket client helper (same event loop, no TestClient portal)
- Mock SDCP WebSocket printer server (websockets.asyncio.server.serve)
- Mock MJPEG camera server (multipart/x-mixed-replace)
- Mock OpenAI-compatible HTTP endpoint (/v1/chat/completions + /v1/models)
- fake clock helpers (monkeypatch time instead of sleeping)
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import struct
import tempfile
import threading
import time as _time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
import pytest_asyncio

from app.config import AppConfig
from app.db import Database
from app.main import create_app
from app.printers.base import (
    AdapterError,
    Fans,
    FileEntry,
    HistoryEntry,
    MachineState,
    Position,
    PrintInfo,
    PrintState,
    PrinterAdapter,
    PrinterCapabilities,
    PrinterState,
    Temps,
)

ADMIN_PASSWORD = "testpass123"


# ---------------------------------------------------------------------------
# config / db fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def tmp_config():
    """Per-test temporary data dir + AppConfig with a known admin password."""
    with tempfile.TemporaryDirectory(prefix="pg-test-") as d:
        cfg = AppConfig(data_dir=d, admin_password=ADMIN_PASSWORD)
        cfg.ensure_dirs()
        yield cfg


@pytest_asyncio.fixture
async def db(tmp_path):
    d = Database(tmp_path / "test.db")
    await d.open()
    try:
        yield d
    finally:
        await d.close()


# ---------------------------------------------------------------------------
# MockAdapter
# ---------------------------------------------------------------------------
class MockAdapter(PrinterAdapter):
    """Fully controllable in-process printer adapter.

    Knobs (settable per instance before/after start):
    - state: PrinterState to report (default: actively printing)
    - video_stream / camera_url: camera capability wiring
    - download_error / upload_error / list_error / history_error: force failures
    - pause_effect: whether pause() actually flips the telemetry state
    - control_results: per-action dict overrides for {ok, ack, message}
    - files / history: canned responses
    """

    manufacturer = "Mock"
    model = "MockPrinter"

    def __init__(self, printer_id: str, name: str, ip: str, port: int = 3030, *,
                 state: PrinterState | None = None,
                 video_stream: bool = False,
                 camera_url: str | None = None) -> None:
        super().__init__(printer_id, name, ip, port)
        self._connected = False
        self._state = state
        self._video_stream = video_stream
        self._camera_url = camera_url
        self.pause_effect = True
        self.start_effect = True
        self.download_error: Exception | None = None
        self.download_data: bytes | None = None
        self.upload_error: Exception | None = None
        self.list_error: Exception | None = None
        self.history_error: Exception | None = None
        self.test_result: dict | None = None
        self.control_results: dict[str, dict] = {}
        self.files: list[FileEntry] = [
            FileEntry(name="box.gcode", size=4096, type=1, layers=120),
            FileEntry(name="benchy.gcode", size=2048, type=1, layers=80),
        ]
        self.history: list[HistoryEntry] = [
            HistoryEntry(task_id="t-old", name="old.gcode", status="completed",
                         begin_time=1000.0, end_time=2000.0, layer=10, total_layers=10),
        ]
        self.calls: list[tuple[str, tuple]] = []
        self.started = False
        self.stopped = False
        self._http = httpx.AsyncClient()

    # -- lifecycle -----------------------------------------------------------
    async def start(self) -> None:
        self.started = True
        self._connected = True
        if self._state is None:
            self._state = PrinterState(
                machine_state=MachineState.IDLE,
                print=PrintInfo(state=PrintState.IDLE),
                temps=Temps(nozzle=25.0, bed=24.0),
                received_at=_time.time(),
            )

    async def stop(self) -> None:
        self._connected = False
        self.stopped = True
        await self._http.aclose()

    @property
    def connected(self) -> bool:
        return self._connected

    def latest_state(self) -> PrinterState | None:
        return self._state

    async def capabilities(self) -> PrinterCapabilities:
        return PrinterCapabilities(
            file_transfer=True,
            print_control=True,
            video_stream=self._video_stream,
            print_history=True,
            light_control=True,
            temperature_control=True,
            raw=["FILE_TRANSFER", "PRINT_CONTROL", "VIDEO_STREAM"] if self._video_stream
            else ["FILE_TRANSFER", "PRINT_CONTROL"],
        )

    @property
    def camera_url(self) -> str | None:
        return self._camera_url

    # -- controls ------------------------------------------------------------
    def _record(self, name: str, *args) -> None:
        self.calls.append((name, args))

    def _result(self, action: str) -> dict:
        return self.control_results.get(action, {"ok": True, "ack": 0, "message": "ok"})

    async def pause(self) -> dict:
        self._record("pause")
        result = self._result("pause")
        if result.get("ok") and self.pause_effect and self._state is not None:
            self._state.print.state = PrintState.PAUSED
            self._state.machine_state = MachineState.IDLE
        return result

    async def resume(self) -> dict:
        self._record("resume")
        result = self._result("resume")
        if result.get("ok") and self._state is not None:
            self._state.print.state = PrintState.PRINTING
            self._state.machine_state = MachineState.PRINTING
        return result

    async def stop_print(self) -> dict:
        self._record("stop_print")
        result = self._result("stop")
        if result.get("ok") and self._state is not None:
            self._state.print.state = PrintState.STOPPED
        return result

    async def start_print(self, filename: str, start_layer: int = 0) -> dict:
        self._record("start_print", filename, start_layer)
        result = self._result("start")
        if result.get("ok") and self._state is not None:
            self._state.print.state = PrintState.PRINTING
            self._state.print.filename = filename
            self._state.machine_state = MachineState.PRINTING
        return result

    async def set_speed_pct(self, pct: int) -> dict:
        self._record("speed", pct)
        return self._result("speed")

    async def set_fans(self, part, aux, chamber) -> dict:
        self._record("fans", part, aux, chamber)
        if part is None and aux is None and chamber is None:
            raise AdapterError("no fan specified")
        return self._result("fans")

    async def set_temperatures(self, nozzle, bed, chamber) -> dict:
        self._record("temps", nozzle, bed, chamber)
        if nozzle is None and bed is None and chamber is None:
            raise AdapterError("no temperature specified")
        return self._result("temps")

    async def set_light(self, on: bool) -> dict:
        self._record("light", on)
        return self._result("light")

    # -- files / history -------------------------------------------------------
    async def list_files(self, dir_: str = "/local") -> list[FileEntry]:
        self._record("list_files", dir_)
        if self.list_error:
            raise self.list_error
        return list(self.files)

    async def delete_files(self, paths: list[str]) -> list[str]:
        self._record("delete_files", tuple(paths))
        return []

    async def upload_file(self, filename: str, data: bytes) -> None:
        self._record("upload", filename, len(data))
        if self.upload_error:
            raise self.upload_error

    async def download_file(self, path: str) -> bytes:
        self._record("download", path)
        if self.download_error:
            raise self.download_error
        if self.download_data is not None:
            return self.download_data
        raise AdapterError(f"download failed: {path}")

    async def print_history(self, limit: int = 20) -> list[HistoryEntry]:
        self._record("print_history", limit)
        if self.history_error:
            raise self.history_error
        return list(self.history)[:limit]

    async def enable_video_stream(self, enable: bool = True) -> str | None:
        self._record("enable_video_stream", enable)
        return self._camera_url if (enable and self._camera_url) else None

    async def test_connection(self) -> dict:
        self._record("test_connection")
        if self.test_result is not None:
            return dict(self.test_result)
        return {"ok": self._connected, "latencyMs": 1.0,
                "discovery": {"ok": True, "mainboardId": "MB-MOCK"}}


def printing_state(task_id: str = "task-1", filename: str = "box.gcode", *,
                   layer: int = 3, total_layers: int = 100,
                   progress: float = 12.5) -> PrinterState:
    st = PrinterState(
        machine_state=MachineState.PRINTING,
        print=PrintInfo(state=PrintState.PRINTING, filename=filename, task_id=task_id,
                        current_layer=layer, total_layers=total_layers,
                        progress_pct=progress, elapsed_s=600.0, total_s_estimate=4800.0),
        temps=Temps(nozzle=205.0, nozzle_target=210.0, bed=60.0, bed_target=60.0),
        fans=Fans(part=100),
        position=Position(x=10.0, y=20.0, z=0.6),
        received_at=_time.time(),
    )
    return st


# ---------------------------------------------------------------------------
# app + client helper (lifespan-aware)
# ---------------------------------------------------------------------------
@contextlib.asynccontextmanager
async def app_client(config: AppConfig | None = None,
                     adapter_factory: Callable | None = None):
    """Yield (app, httpx.AsyncClient) with the real FastAPI lifespan running.

    httpx ASGITransport does not run lifespan events, so the app is entered
    through ``app.router.lifespan_context(app)`` explicitly.
    """
    app = create_app(config, adapter_factory=adapter_factory)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport,
                                     base_url="http://testserver") as client:
            yield app, client


@pytest_asyncio.fixture
async def client(tmp_config):
    """Full app against MockAdapters; yields (app, client, adapters_by_pid)."""
    adapters: dict[str, MockAdapter] = {}

    def factory(rec):
        a = MockAdapter(rec.id, rec.name, rec.ip, rec.port)
        adapters[rec.id] = a
        return a

    async with app_client(tmp_config, adapter_factory=factory) as (app, c):
        yield app, c, adapters


@pytest_asyncio.fixture
async def auth_client(client):
    """Client already logged in as admin."""
    app, c, adapters = client
    r = await c.post("/api/auth/login",
                     json={"username": "admin", "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return app, c, adapters


# ---------------------------------------------------------------------------
# raw ASGI WebSocket helper (runs on the pytest event loop, no portal)
# ---------------------------------------------------------------------------
class WsClosed(Exception):
    def __init__(self, code: int):
        self.code = code
        super().__init__(f"websocket closed: {code}")


class RawWebSocket:
    def __init__(self, app, path: str, token: str | None = None,
                 cookie: str | None = None):
        self._app = app
        self._path = path
        self._token = token
        self._cookie = cookie
        self._inbox: asyncio.Queue = asyncio.Queue()
        self._outbox: asyncio.Queue = asyncio.Queue()
        self._task: asyncio.Task | None = None

    async def open(self) -> "RawWebSocket":
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.1"},
            "http_version": "1.1",
            "scheme": "ws",
            "path": self._path,
            "raw_path": self._path.encode(),
            "query_string": f"token={self._token}".encode() if self._token else b"",
            "root_path": "",
            "headers": [(b"cookie", self._cookie.encode())] if self._cookie else [],
            "client": ("127.0.0.1", 55555),
            "server": ("127.0.0.1", 80),
            "subprotocols": [],
        }

        async def receive():
            return await self._inbox.get()

        async def send(message):
            await self._outbox.put(message)

        self._task = asyncio.create_task(self._app(scope, receive, send))
        await self._inbox.put({"type": "websocket.connect"})
        first = await asyncio.wait_for(self._outbox.get(), timeout=5)
        if first["type"] == "websocket.close":
            raise WsClosed(first.get("code", 1000))
        assert first["type"] == "websocket.accept", first
        return self

    async def send_text(self, text: str) -> None:
        # ASGI spec: client -> server frames use type "websocket.receive"
        await self._inbox.put({"type": "websocket.receive", "text": text})

    async def recv(self, timeout: float = 5.0) -> dict:
        msg = await asyncio.wait_for(self._outbox.get(), timeout=timeout)
        if msg["type"] == "websocket.close":
            raise WsClosed(msg.get("code", 1000))
        if msg["type"] == "websocket.send":
            return json.loads(msg.get("text", "{}"))
        return msg

    async def close(self) -> None:
        await self._inbox.put({"type": "websocket.disconnect", "code": 1000})
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except (asyncio.TimeoutError, Exception):
                self._task.cancel()


async def ws_open(app, path: str = "/ws", token: str | None = None,
                  cookie: str | None = None) -> RawWebSocket:
    ws = RawWebSocket(app, path, token=token, cookie=cookie)
    return await ws.open()


# ---------------------------------------------------------------------------
# fake clocks (monkeypatch time instead of sleeping)
# ---------------------------------------------------------------------------
class FakeClock:
    """Drop-in replacement for a module's ``time`` module reference."""

    def __init__(self, start: float | None = None):
        self.t = start if start is not None else _time.time()

    def time(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class AsyncioShim:
    """Proxy for the ``asyncio`` module whose sleep() advances a FakeClock
    instantly instead of really sleeping."""

    def __init__(self, clock: FakeClock):
        self._clock = clock

    @property
    def CancelledError(self):
        return asyncio.CancelledError

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, seconds: float) -> None:  # noqa: ARG002 - instant
        self._clock.advance(seconds)
        # yield to the real event loop once: without this, a worker loop
        # driving only cached settings + fake-clock sleeps would spin hot
        # and starve the test task (deadlock).
        await asyncio.sleep(0)


def patch_engine_clock(monkeypatch, start: float | None = None) -> FakeClock:
    """Freeze/advance time inside app.monitoring.engine (and detection)."""
    from app.monitoring import detection, engine

    clock = FakeClock(start)
    monkeypatch.setattr(engine, "time", clock)
    monkeypatch.setattr(engine, "asyncio", AsyncioShim(clock))
    monkeypatch.setattr(detection, "time", clock)
    monkeypatch.setattr(engine, "BROADCAST", None, raising=False)
    return clock


def patch_cv_clock(monkeypatch, start: float | None = None) -> FakeClock:
    from app.monitoring import cv

    clock = FakeClock(start)
    monkeypatch.setattr(cv, "time", clock)
    return clock


@pytest.fixture
def fast_sleep(monkeypatch):
    """Cap every asyncio.sleep at 10ms for the duration of a test."""
    real_sleep = asyncio.sleep

    async def _fast(seconds: float) -> None:
        await real_sleep(min(seconds, 0.01))

    monkeypatch.setattr(asyncio, "sleep", _fast)


# ---------------------------------------------------------------------------
# Mock SDCP printer: WebSocket server + HTTP file server
# ---------------------------------------------------------------------------
def _sdcp_response(request_id: str, payload: dict) -> str:
    return json.dumps({
        "Id": "printer",
        "Topic": "sdcp/response",
        "Data": {"RequestID": request_id, "MainboardID": "MB-TEST", "Data": payload},
    })


def _sdcp_status(status: dict) -> str:
    return json.dumps({"Topic": "sdcp/status", "Data": {"Status": status}})


class MockSDCPPrinter:
    """In-process mock of an Elegoo Centauri Carbon printer.

    - WebSocket control channel on ws://127.0.0.1:<port>/websocket
    - Cmd 512 subscribe -> periodic status pushes (configurable period)
    - Cmd 0 poll -> ack + one status snapshot
    - Cmd 129/130/131 pause/stop/resume acks
    - Cmd 258 file list (lowercase keys), 259 delete, 320/321 history
    - HTTP port for upload/download (multipart, S-File-* headers)

    ``status`` is the dict merged into every pushed/returned status frame.
    ``push_period_s = 0`` disables pushes (exercises the Cmd 0 poll fallback).
    """

    def __init__(self, *, push_period_s: float = 0.05, status: dict | None = None,
                 length_prefix: bool = False, ack_code: int = 0):
        self.push_period_s = push_period_s
        self.status = status if status is not None else {
            "CurrentStatus": [1],
            "TempOfNozzle": 205.0,
            "TempTargetNozzle": 210.0,
            "TempOfHotbed": 60.0,
            "TempTargetHotbed": 60.0,
            "CurrenCoord": "10.5,20.5,0.4",   # firmware typo on purpose
            "CurrentFanSpeed": {"ModelFan": 100, "AuxiliaryFan": 0},
            "PrintInfo": {"Status": 13, "Filename": "box.gcode", "TaskId": "tk-1",
                          "CurrentLayer": 3, "TotalLayer": 100, "Progress": 12.5,
                          "CurrentTicks": 600, "TotalTicks": 4800},
        }
        self.length_prefix = length_prefix
        self.ack_code = ack_code
        self.requests: list[dict] = []       # every received request Data
        self.msgs: list[dict] = []           # full parsed client envelopes
        self.uploads: list[dict] = []        # {name, size, chunks, headers, body}
        self.downloads: list[str] = []
        self.download_body = b"G1 X1 Y1\nM84\n"
        self.upload_status = 200        # HTTP status for /uploadFile/upload
        self.upload_body_code = "000000"  # body "code" field ("000000" = ok)
        self.download_status = 200      # HTTP status for /downloadFile/*
        self._ws_server = None
        self._http_server: ThreadingHTTPServer | None = None
        self._ws_port = 0
        self._http_port = 0
        self._push_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.connections = 0
        self.push_count = 0             # status pushes sent so far

    # -- lifecycle -------------------------------------------------------------
    async def start(self) -> None:
        import websockets.asyncio.server as ws_server

        self._loop = asyncio.get_running_loop()
        self._ws_server = await ws_server.serve(self._handle_ws, "127.0.0.1", 0)
        self._ws_port = self._ws_server.sockets[0].getsockname()[1]

        http_self = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence
                pass

            def do_POST(self):
                if self.path == "/uploadFile/upload":
                    http_self._handle_upload(self)
                else:
                    self.send_error(404)

            def do_GET(self):
                if self.path.startswith("/downloadFile/"):
                    http_self._handle_download(self)
                else:
                    self.send_error(404)

        self._http_server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._http_port = self._http_server.server_address[1]
        threading.Thread(target=self._http_server.serve_forever,
                         daemon=True).start()

    async def stop(self) -> None:
        if self._push_task and not self._push_task.done():
            self._push_task.cancel()
            with contextlib.suppress(Exception):
                await self._push_task
        if self._ws_server is not None:
            self._ws_server.close()
            await self._ws_server.wait_closed()
        if self._http_server is not None:
            self._http_server.shutdown()

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self._ws_port}/websocket"

    @property
    def http_base(self) -> str:
        return f"http://127.0.0.1:{self._http_port}"

    # -- websocket ---------------------------------------------------------------
    async def _handle_ws(self, ws) -> None:
        self.connections += 1
        pushing = False
        try:
            async for raw in ws:
                text = raw if isinstance(raw, str) else raw.decode()
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    continue
                data = msg.get("Data", {})
                cmd = data.get("Cmd")
                request_id = data.get("RequestID")
                self.requests.append(data)
                self.msgs.append(msg)
                if cmd == 512:  # subscribe
                    await ws.send(self._frame(_sdcp_response(request_id, {"Ack": self.ack_code})))
                    if self.push_period_s > 0 and not pushing:
                        pushing = True
                        self._push_task = asyncio.create_task(self._push_loop(ws))
                elif cmd == 0:  # poll status
                    await ws.send(self._frame(_sdcp_response(request_id, {"Ack": self.ack_code})))
                    await ws.send(self._frame(_sdcp_status(self.status)))
                elif cmd in (128, 129, 130, 131):  # start/pause/stop/resume
                    await ws.send(self._frame(_sdcp_response(request_id, {"Ack": self.ack_code})))
                elif cmd == 258:  # list files (lowercase keys like real firmware)
                    payload = {"Ack": self.ack_code, "FileList": [
                        {"name": "box.gcode", "usedSize": 4096, "type": 1,
                         "TotalLayers": 120},
                        {"name": "benchy.gcode", "usedSize": 2048, "type": 1},
                    ]}
                    await ws.send(self._frame(_sdcp_response(request_id, payload)))
                elif cmd == 259:  # delete files
                    payload = {"Ack": self.ack_code, "ErrData": []}
                    await ws.send(self._frame(_sdcp_response(request_id, payload)))
                elif cmd == 320:  # history ids
                    payload = {"Ack": self.ack_code, "HistoryData": ["h1", "h2"]}
                    await ws.send(self._frame(_sdcp_response(request_id, payload)))
                elif cmd == 321:  # history detail
                    payload = {"Ack": self.ack_code, "HistoryDetailList": [
                        {"TaskId": "h1", "TaskName": "old.gcode", "TaskStatus": 1,
                         "BeginTime": 1000, "EndTime": 2000, "AlreadyPrintLayer": 10,
                         "SliceInformation": {"total_layer_numbers": 10},
                         "TimeLapseVideoUrl": "/timelapse/h1.mp4",
                         "ErrorStatusReason": 0},
                    ]}
                    await ws.send(self._frame(_sdcp_response(request_id, payload)))
                elif cmd == 386:  # video stream toggle
                    payload = {"Ack": self.ack_code,
                               "VideoUrl": f"http://127.0.0.1:{self._http_port}/video"}
                    await ws.send(self._frame(_sdcp_response(request_id, payload)))
                elif cmd == 403:  # change params
                    await ws.send(self._frame(_sdcp_response(request_id, {"Ack": self.ack_code})))
                # unknown cmds: ignored (simulates firmware that drops them)
        except Exception:
            pass

    def _frame(self, text: str) -> str:
        if self.length_prefix:
            return f"{len(text)}{text}"
        return text

    async def _push_loop(self, ws) -> None:
        try:
            while True:
                await asyncio.sleep(self.push_period_s)
                await ws.send(self._frame(_sdcp_status(self.status)))
                self.push_count += 1
        except (asyncio.CancelledError, ConnectionError, Exception):
            pass

    # -- http ---------------------------------------------------------------------
    def _handle_upload(self, handler: BaseHTTPRequestHandler) -> None:
        length = int(handler.headers.get("Content-Length", "0"))
        body = handler.rfile.read(length)
        # crude multipart parse: just record size + headers + raw body
        self.uploads.append({
            "size": length,
            "md5": handler.headers.get("S-File-MD5"),
            "headers": dict(handler.headers),
            "body": body,
        })
        handler.send_response(self.upload_status)
        handler.send_header("Content-Type", "application/json")
        handler.end_headers()
        handler.wfile.write(json.dumps(
            {"code": self.upload_body_code, "messages": []}).encode())

    def _handle_download(self, handler: BaseHTTPRequestHandler) -> None:
        self.downloads.append(handler.path)
        handler.send_response(self.download_status)
        handler.send_header("Content-Type", "application/octet-stream")
        handler.end_headers()
        handler.wfile.write(self.download_body)


@pytest_asyncio.fixture
async def mock_printer():
    p = MockSDCPPrinter()
    await p.start()
    try:
        yield p
    finally:
        await p.stop()


# ---------------------------------------------------------------------------
# Mock MJPEG camera server
# ---------------------------------------------------------------------------
def make_jpeg(width: int = 160, height: int = 120, value: int = 128,
              dots: bool = False) -> bytes:
    import cv2
    import numpy as np

    img = np.full((height, width, 3), value, np.uint8)
    if dots:
        for y in range(0, height, 16):
            for x in range(0, width, 16):
                img[y:y + 4, x:x + 4] = (255, 255, 255)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


class MockMJPEGServer:
    """multipart/x-mixed-replace MJPEG server on an ephemeral 127.0.0.1 port."""

    def __init__(self, frame_interval_s: float = 0.05, frames: list[bytes] | None = None,
                 port: int = 0):
        self.frame_interval_s = frame_interval_s
        self.frames = frames or [make_jpeg(value=v) for v in (100, 140, 180)]
        self._fixed_port = port
        self.stopped = False
        self._server: ThreadingHTTPServer | None = None
        self._port = 0
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def start(self) -> None:
        srv_self = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path != "/video":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type",
                                 "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()
                try:
                    i = 0
                    while not srv_self._stop_event.is_set():
                        frame = srv_self.frames[i % len(srv_self.frames)]
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n"
                                         b"Content-Length: %d\r\n\r\n" % len(frame))
                        self.wfile.write(frame)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                        i += 1
                        srv_self._stop_event.wait(srv_self.frame_interval_s)
                except (ConnectionError, BrokenPipeError, OSError):
                    pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self._fixed_port), Handler)
        self._port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._port}/video"


@pytest.fixture
def mjpeg_server():
    s = MockMJPEGServer()
    s.start()
    try:
        yield s
    finally:
        s.stop()


# ---------------------------------------------------------------------------
# Mock OpenAI-compatible endpoint
# ---------------------------------------------------------------------------
def _send_json(handler, code, obj):
    data = json.dumps(obj).encode()
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


class MockOpenAIServer:
    """/v1/models + /v1/chat/completions with scripted responses.

    ``responses``: list of dicts consumed per request, e.g.
      {"status": 200, "content": "{...json...}"}  -> normal completion
      {"status": 500}                              -> transient failure
      {"delay": 0.3, ...}                          -> slow response
    When the list is exhausted the last entry repeats.
    ``models``: list returned by GET /v1/models.
    """

    def __init__(self, responses: list[dict] | None = None,
                 models: list[str] | None = None):
        self.responses = responses or []
        self.models = (models if models is not None
                       else ["test-model-1", "test-model-2"])
        self.requests: list[dict] = []
        self.post_headers: list[dict] = []
        self.get_headers: list[dict] = []
        self._server: ThreadingHTTPServer | None = None
        self._port = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        srv_self = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                srv_self.get_headers.append(dict(self.headers))
                if self.path.rstrip("/").endswith("/models"):
                    _send_json(self, 200,
                               {"data": [{"id": m} for m in srv_self.models]})
                else:
                    self.send_error(404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                with srv_self._lock:
                    srv_self.post_headers.append(dict(self.headers))
                    idx = len(srv_self.requests)
                    srv_self.requests.append(body)
                if idx < len(srv_self.responses):
                    spec = srv_self.responses[idx]
                elif srv_self.responses:
                    spec = srv_self.responses[-1]
                else:
                    spec = {"status": 200, "content": "{}"}
                delay = spec.get("delay", 0.0)
                if delay:
                    _time.sleep(delay)
                status = spec.get("status", 200)
                if status != 200:
                    _send_json(self, status, {"error": {
                        "message": spec.get("error_message", "boom")}})
                    return
                content = spec.get("content", "{}")
                if "raw" in spec:  # malformed completion shape
                    _send_json(self, 200, spec["raw"])
                    return
                _send_json(self, 200, {
                    "id": "chatcmpl-test",
                    "model": spec.get("model", srv_self.models[0]),
                    "choices": [{"message": {"role": "assistant", "content": content},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 20},
                })

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self._port}/v1"


@pytest.fixture
def ai_server():
    s = MockOpenAIServer()
    s.start()
    try:
        yield s
    finally:
        s.stop()


# ---------------------------------------------------------------------------
# misc helpers
# ---------------------------------------------------------------------------
class FakeFeed:
    """Minimal CameraFeed stand-in for worker/engine tests."""

    def __init__(self, frame: bytes | None = None, connected: bool = True):
        self._frame = frame if frame is not None else make_jpeg()
        self.connected = connected
        self.url = "fake://feed"
        self.last_frame_at = _time.time()
        self.frame_count = 1
        self._queues: list[asyncio.Queue] = []

    def snapshot(self) -> bytes | None:
        return self._frame if self.connected else None

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2)
        q.put_nowait(None)  # immediate termination for capture loops
        self._queues.append(q)
        return q

    def unsubscribe(self, q) -> None:
        with contextlib.suppress(ValueError):
            self._queues.remove(q)

    async def stream(self):
        for _ in range(3):
            yield self._frame

    async def stop(self) -> None:
        self.connected = False


async def wait_until(predicate, timeout: float = 5.0, interval: float = 0.05):
    """Poll ``predicate`` (sync or async callable) until true; raises on timeout."""
    deadline = _time.time() + timeout
    while _time.time() < deadline:
        ok = predicate()
        if asyncio.iscoroutine(ok):
            ok = await ok
        if ok:
            return True
        await asyncio.sleep(interval)
    raise AssertionError("condition not met within timeout")