"""Area 9: SDCP adapter (CentauriSDCPAdapter) against an in-process mock
printer (WebSocket control channel + HTTP file server).

Covers: connect/subscribe handshake, request envelope shape, ack semantics,
status parsing incl. firmware quirks (typos, [target, actual] temp pairs,
255.x sentinels, length prefixes), control commands + clamping, file
list/delete/upload(chunking)/download, history, video stream, the Cmd 0 poll
fallback, reconnect, UDP discovery wiring and capabilities.
"""
import contextlib
import hashlib
import json
import re
import time

import pytest

from app.printers import sdcp as sdcp_mod
from app.printers.base import AdapterError, MachineState, PrintState
from app.printers.sdcp import (
    CentauriSDCPAdapter,
    _extract_temp,
    _num,
    _strip_length_prefix,
    parse_coord,
)

from conftest import MockSDCPPrinter, wait_until


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def new_adapter(ip: str = "127.0.0.1", **kw) -> CentauriSDCPAdapter:
    return CentauriSDCPAdapter("p-test", "Test", ip, **kw)


def multipart_fields(upload: dict) -> dict:
    """Parse a recorded mock upload into {form field: value} (+_filename/_data)."""
    from email.parser import BytesParser
    from email.policy import default as _email_policy

    ct = upload["headers"]["Content-Type"]
    raw = (f"Content-Type: {ct}\r\nMIME-Version: 1.0\r\n\r\n").encode() \
        + upload["body"]
    msg = BytesParser(policy=_email_policy).parsebytes(raw)
    out: dict = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True)
        if isinstance(payload, str):
            payload = payload.encode()
        if name == "File":
            out["_filename"] = part.get_filename()
            out["_data"] = payload
        else:
            out[name] = payload.decode()
    return out


@pytest.fixture
def no_discovery(monkeypatch):
    """Kill the 2s UDP probe so connection tests stay fast."""
    monkeypatch.setattr(sdcp_mod, "discover", lambda *a, **k: [])


@pytest.fixture
async def printer_factory():
    """Builds MockSDCPPrinter variants; tears all of them down afterwards."""
    made = []

    async def make(**kw):
        m = MockSDCPPrinter(**kw)
        await m.start()
        made.append(m)
        return m

    yield make
    for m in made:
        await m.stop()


@contextlib.asynccontextmanager
async def running(adapter, no_discovery):
    await adapter.start()
    try:
        await wait_until(lambda: adapter.connected, timeout=5.0)
        yield adapter
    finally:
        await adapter.stop()


def cmds_of(mock, cmd):
    return [r for r in mock.requests if r.get("Cmd") == cmd]


# ---------------------------------------------------------------------------
# pure helper functions (no I/O)
# ---------------------------------------------------------------------------
class TestHelpers:
    def test_strip_length_prefix(self):
        body = '{"Topic":"sdcp/status"}'
        assert _strip_length_prefix(f"42{body}") == body
        assert _strip_length_prefix("7" * 6 + body) == body
        assert _strip_length_prefix(body) == body  # untouched
        assert _strip_length_prefix("") == ""

    def test_num_sentinels(self):
        # firmware reports 255.01 / -1 for disconnected sensors
        assert _num(205.0) == 205.0
        assert _num(254.98) == 254.98
        assert _num(254.99) is None
        assert _num(255.01) is None
        assert _num(-49.9) == -49.9
        assert _num(-50.0) == -50.0  # boundary: only < -50 maps to None
        assert _num(-60.0) is None
        assert _num(None) is None
        assert _num("abc") is None

    def test_parse_coord(self):
        assert parse_coord("10.5,20.5,0.4") == (10.5, 20.5, 0.4)
        assert parse_coord("1,2") == (1.0, 2.0, None)
        assert parse_coord("abc,def,ghi") == (None, None, None)
        assert parse_coord(None) == (None, None, None)
        assert parse_coord(123) == (None, None, None)

    def test_extract_temp_pair_schema(self):
        # older firmware: [target, actual] pair
        assert _extract_temp({"T": [210, 205]}, "T", "TT") == (205.0, 210.0)
        # single-element list -> actual only
        assert _extract_temp({"T": [205]}, "T", "TT") == (205.0, None)
        # scalar schema
        assert _extract_temp({"T": 205, "TT": 210}, "T", "TT") == (205.0, 210.0)
        # sentinel temps map to None
        assert _extract_temp({"T": 255.01}, "T", "TT") == (None, None)


# ---------------------------------------------------------------------------
# status parsing (unit level, no server)
# ---------------------------------------------------------------------------
class TestStatusParsing:
    async def _with_adapter(self, coro):
        a = new_adapter()
        try:
            return await coro(a)
        finally:
            await a.stop()

    async def test_full_status(self):
        async def run(a):
            a._apply_status({
                "CurrentStatus": [1],
                "TempOfNozzle": 205.0, "TempTargetNozzle": 210.0,
                "TempOfHotbed": 60.0, "TempTargetHotbed": 60.0,
                "CurrenCoord": "10.5,20.5,0.4",  # firmware typo
                "CurrentFanSpeed": {"ModelFan": 100, "AuxiliaryFan": 0},
                "PrintInfo": {"Status": 13, "Filename": "box.gcode",
                              "TaskId": "tk-1", "CurrentLayer": 3,
                              "TotalLayer": 100, "Progress": 12.5},
            })
            st = a.latest_state()
            assert st is not None  # received_at set by _apply_status
            assert st.machine_state == MachineState.PRINTING
            assert st.temps.nozzle == 205.0 and st.temps.nozzle_target == 210.0
            assert st.temps.bed == 60.0
            assert st.position.x == 10.5 and st.position.y == 20.5 \
                and st.position.z == 0.4
            assert st.fans.part == 100 and st.fans.aux == 0
            assert st.print.state == PrintState.PRINTING
            assert st.print.filename == "box.gcode"
            assert st.print.task_id == "tk-1"
            assert st.print.current_layer == 3
            assert st.print.total_layers == 100
            assert st.print.progress_pct == 12.5
        await self._with_adapter(run)

    async def test_latest_state_none_before_any_status(self):
        a = new_adapter()
        try:
            assert a.latest_state() is None  # received_at == 0.0 is falsy
        finally:
            await a.stop()

    async def test_machine_status_codes(self):
        async def run(a):
            a._apply_status({"CurrentStatus": [0], "PrintInfo": {"Status": 0}})
            assert a.latest_state().machine_state == MachineState.IDLE
            a._apply_status({"CurrentStatus": [2]})  # transferring
            assert a.latest_state().machine_state == MachineState.TRANSFERRING
            # unknown code -> fallback derived from print info
            a._apply_status({"CurrentStatus": [99],
                             "PrintInfo": {"Status": 13}})
            assert a.latest_state().machine_state == MachineState.PRINTING
            a._apply_status({"CurrentStatus": [99], "PrintInfo": {}})
            assert a.latest_state().machine_state == MachineState.IDLE
            # garbage CurrentStatus does not crash
            a._apply_status({"CurrentStatus": "not-a-list"})
            assert a.latest_state().machine_state == MachineState.IDLE
        await self._with_adapter(run)

    async def test_currenstatus_typo_fallback(self):
        async def run(a):
            a._apply_status({"CurrenStatus": [1], "PrintInfo": {"Status": 13}})
            assert a.latest_state().machine_state == MachineState.PRINTING
        await self._with_adapter(run)

    async def test_temp_pair_and_sentinels(self):
        async def run(a):
            a._apply_status({
                "CurrentStatus": [1],
                "TempOfNozzle": [210, 205],      # pair schema
                "TempTargetNozzle": 999,          # must be ignored
                "TempOfHotbed": 255.01,           # disconnected sensor
            })
            st = a.latest_state()
            assert st.temps.nozzle == 205.0
            assert st.temps.nozzle_target == 210.0
            assert st.temps.bed is None
        await self._with_adapter(run)

    async def test_currentcoord_spelling_fallback(self):
        async def run(a):
            a._apply_status({"CurrentStatus": [0], "CurrentCoord": "1,2,3"})
            assert a.latest_state().position.x == 1.0
        await self._with_adapter(run)

    async def test_modfan_typo_fallback(self):
        async def run(a):
            a._apply_status({"CurrentStatus": [0],
                             "CurrentFanSpeed": {"ModeFan": 42,
                                                 "BoxFan": 7}})
            st = a.latest_state()
            assert st.fans.part == 42
            assert st.fans.chamber == 7
        await self._with_adapter(run)

    async def test_light_status(self):
        async def run(a):
            a._apply_status({"CurrentStatus": [0],
                             "LightStatus": {"SecondLight": 1}})
            assert a.latest_state().light_on is True
            a._apply_status({"CurrentStatus": [0],
                             "LightStatus": {"SecondLight": 0}})
            assert a.latest_state().light_on is False
            a._apply_status({"CurrentStatus": [0]})  # absent -> None
            assert a.latest_state().light_on is None
        await self._with_adapter(run)

    async def test_print_states_and_error_reasons(self):
        async def run(a):
            for code, expected in ((6, PrintState.PAUSED),
                                   (9, PrintState.COMPLETE),
                                   (14, PrintState.ERROR)):
                a._apply_status({"CurrentStatus": [1],
                                 "PrintInfo": {"Status": code}})
                assert a.latest_state().print.state == expected
            a._apply_status({"CurrentStatus": [1], "PrintInfo": {
                "Status": 14, "ErrorNumber": 3}})
            assert a.latest_state().print.error_reason == "filament_runout"
            a._apply_status({"CurrentStatus": [1], "PrintInfo": {
                "Status": 14, "ErrorNumber": 999}})
            assert a.latest_state().print.error_reason == "unknown_error"
            a._apply_status({"CurrentStatus": [1], "PrintInfo": {
                "Status": 77}})  # unknown code
            assert a.latest_state().print.state == PrintState.UNKNOWN
        await self._with_adapter(run)

    async def test_progress_falls_back_to_layer_ratio(self):
        async def run(a):
            a._apply_status({"CurrentStatus": [1], "PrintInfo": {
                "Status": 13, "CurrentLayer": 25, "TotalLayer": 100}})
            assert a.latest_state().print.progress_pct == 25.0
        await self._with_adapter(run)


# ---------------------------------------------------------------------------
# connection lifecycle + wire protocol
# ---------------------------------------------------------------------------
class TestConnection:
    async def test_connect_subscribe_and_state(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            assert a.connected is True
            await wait_until(lambda: a.latest_state() is not None)
            st = a.latest_state()
            assert st.machine_state == MachineState.PRINTING
            assert st.temps.nozzle == 205.0
            assert st.print.filename == "box.gcode"
            # handshake: subscribe with the configured period, then a poll
            subs = cmds_of(mock_printer, 512)
            assert len(subs) >= 1
            assert subs[0]["Data"] == {"TimePeriod": 2000}
            assert cmds_of(mock_printer, 0)

    async def test_request_envelope_shape(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            before = time.time()
            await a.pause()
            msg = mock_printer.msgs[-1]
            # discovery never ran -> no mainboard id on the wire
            assert msg["Id"] == "printguard"
            assert msg["Topic"] == "sdcp/request/unknown"
            data = msg["Data"]
            assert set(data) == {"Cmd", "Data", "RequestID", "MainboardID",
                                 "TimeStamp", "From"}
            assert data["Cmd"] == 129  # pause
            assert data["MainboardID"] == ""
            assert data["From"] == 1
            assert re.fullmatch(r"[0-9a-f]{16}", data["RequestID"])
            # TimeStamp is integer milliseconds (truncated)
            assert int(before * 1000) <= data["TimeStamp"] \
                <= int(time.time() * 1000) + 1000

    async def test_ack_success(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            out = await a.pause()
            assert out == {"ok": True, "ack": 0, "message": "ok"}

    async def test_ack_nonzero(self, printer_factory, no_discovery):
        mock = await printer_factory(ack_code=5)
        async with running(new_adapter(port=mock._ws_port), no_discovery) as a:
            out = await a.pause()
            assert out["ok"] is False
            assert out["ack"] == 5
            assert "5" in out["message"]

    async def test_ack_timeout(self, mock_printer, no_discovery):
        # the mock ignores unknown cmds -> the future times out
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            result = await a._send(999, {}, timeout=0.2)
            assert result is None
            out = await a._await_ack(result)
            assert out == {"ok": False, "ack": None,
                           "message": "no response (timeout)"}

    async def test_send_without_connection_raises(self, no_discovery):
        a = new_adapter()
        try:
            with pytest.raises(AdapterError, match="not connected"):
                await a._send(0, {})
        finally:
            await a.stop()

    async def test_stop_cleans_up(self, mock_printer, no_discovery):
        a = new_adapter(port=mock_printer._ws_port)
        await a.start()
        await wait_until(lambda: a.connected)
        await a.stop()
        assert a.connected is False
        assert a._ws is None
        assert a._tasks == []
        with pytest.raises(AdapterError):
            await a._send(0, {})

    async def test_reconnect_after_drop(self, mock_printer, no_discovery,
                                         fast_sleep):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            assert mock_printer.connections == 1
            # simulate a network drop from the client side
            await a._ws.close()
            await wait_until(lambda: mock_printer.connections >= 2,
                             timeout=5.0)
            await wait_until(lambda: a.connected)
            # after reconnect the handshake runs again
            await wait_until(lambda: len(cmds_of(mock_printer, 512)) >= 2)

    async def test_length_prefixed_frames(self, printer_factory, no_discovery):
        mock = await printer_factory(length_prefix=True)
        async with running(new_adapter(port=mock._ws_port), no_discovery) as a:
            await wait_until(lambda: a.latest_state() is not None)
            assert a.latest_state().print.filename == "box.gcode"

    async def test_garbage_frames_ignored(self, no_discovery):
        a = new_adapter()
        try:
            await a._handle_frame("this is not json")
            await a._handle_frame("pong")
            await a._handle_frame(json.dumps({"type": "pong"}))
            await a._handle_frame(json.dumps({"Topic": "sdcp/notice/x",
                                              "Data": {}}))
            await a._handle_frame(json.dumps({
                "Topic": "sdcp/error/x",
                "Data": {"Data": {"ErrorCode": 42}}}))
            await a._handle_frame(b'{"Topic":"sdcp/notice/x","Data":{}}')
            assert a.latest_state() is None  # nothing applied
        finally:
            await a.stop()


# ---------------------------------------------------------------------------
# control commands
# ---------------------------------------------------------------------------
class TestControls:
    async def test_print_control_payloads(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            out = await a.start_print("box.gcode", start_layer=5)
            assert out["ok"] is True
            req = cmds_of(mock_printer, 128)[-1]
            payload = req["Data"]
            assert payload["Filename"] == "box.gcode"
            assert payload["StartLayer"] == 5
            assert payload["Calibration_switch"] == 0
            assert payload["Tlp_Switch"] == 1
            assert payload["slot_map"] == []

            assert (await a.pause())["ok"] is True
            assert cmds_of(mock_printer, 129)[-1]["Cmd"] == 129
            assert (await a.resume())["ok"] is True
            assert cmds_of(mock_printer, 131)
            assert (await a.stop_print())["ok"] is True
            assert cmds_of(mock_printer, 130)

    async def test_speed_clamped(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            assert (await a.set_speed_pct(999))["ok"] is True
            assert cmds_of(mock_printer, 403)[-1]["Data"]["PrintSpeedPct"] == 500
            await a.set_speed_pct(-3)
            assert cmds_of(mock_printer, 403)[-1]["Data"]["PrintSpeedPct"] == 0
            await a.set_speed_pct(50)
            assert cmds_of(mock_printer, 403)[-1]["Data"]["PrintSpeedPct"] == 50

    async def test_fans(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            assert (await a.set_fans(50, None, None))["ok"] is True
            fans = cmds_of(mock_printer, 403)[-1]["Data"]["TargetFanSpeed"]
            assert fans == {"ModelFan": 50}
            await a.set_fans(150, -20, 80)  # clamped both ways
            fans = cmds_of(mock_printer, 403)[-1]["Data"]["TargetFanSpeed"]
            assert fans == {"ModelFan": 100, "AuxiliaryFan": 0, "BoxFan": 80}
            with pytest.raises(AdapterError, match="no fan specified"):
                await a.set_fans(None, None, None)

    async def test_temperatures(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            assert (await a.set_temperatures(210, 60, None))["ok"] is True
            payload = cmds_of(mock_printer, 403)[-1]["Data"]
            assert payload["TempTargetNozzle"] == 210.0
            assert payload["TempTargetHotbed"] == 60.0
            assert "TempTargetBox" not in payload
            with pytest.raises(AdapterError, match="no temperature"):
                await a.set_temperatures(None, None, None)

    async def test_light(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            assert (await a.set_light(True))["ok"] is True
            payload = cmds_of(mock_printer, 403)[-1]["Data"]
            assert payload["LightStatus"] == {"SecondLight": 1}
            await a.set_light(False)
            payload = cmds_of(mock_printer, 403)[-1]["Data"]
            assert payload["LightStatus"] == {"SecondLight": 0}

    async def test_video_stream(self, mock_printer, no_discovery):
        # NB: ws_url derives from self.ip, so connect via 127.0.0.1 and
        # check the camera-url fallback on that same address.
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            # default camera url before the stream is enabled
            assert a.camera_url == "http://127.0.0.1:3031/video"
            url = await a.enable_video_stream(True)
            assert url.startswith("http://127.0.0.1:")
            assert url.endswith("/video")
            assert a.camera_url == url
            assert cmds_of(mock_printer, 386)[-1]["Data"] == {"Enable": 1}
            await a.enable_video_stream(False)
            assert cmds_of(mock_printer, 386)[-1]["Data"] == {"Enable": 0}
            assert a.camera_url == "http://127.0.0.1:3031/video"

    async def test_video_stream_ack_error(self, printer_factory, no_discovery):
        # ack 1 == "stream limit reached" on real firmware
        mock = await printer_factory(ack_code=1)
        async with running(new_adapter(port=mock._ws_port), no_discovery) as a:
            with pytest.raises(AdapterError, match="stream limit reached"):
                await a.enable_video_stream(True)


# ---------------------------------------------------------------------------
# files / history (HTTP side of the protocol)
# ---------------------------------------------------------------------------
class TestFiles:
    async def test_list_files(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            entries = await a.list_files()
            req = cmds_of(mock_printer, 258)[-1]
            assert req["Data"] == {"Url": "/local"}
            assert [(e.name, e.size, e.type, e.layers) for e in entries] == [
                ("box.gcode", 4096, 1, 120),
                ("benchy.gcode", 2048, 1, None),
            ]

    async def test_list_files_ack_error(self, printer_factory, no_discovery):
        mock = await printer_factory(ack_code=3)
        async with running(new_adapter(port=mock._ws_port), no_discovery) as a:
            with pytest.raises(AdapterError, match="ack 3"):
                await a.list_files()

    async def test_delete_files(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            errors = await a.delete_files(["box.gcode"])
            assert errors == []  # ErrData empty == everything deleted
            req = cmds_of(mock_printer, 259)[-1]
            assert req["Data"] == {"FileList": ["box.gcode"]}

    async def test_upload_single_chunk(self, mock_printer, no_discovery):
        # upload/download hardcode port 80; redirect via ip:port to the mock.
        # Metadata travels as multipart form fields next to the File part
        # (httpx data= + files=), matching the OpenCentauri wire format.
        data = b"G1 X1\n" * 100
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            a.ip = f"127.0.0.1:{mock_printer._http_port}"
            await a.upload_file("box.gcode", data)
            assert len(mock_printer.uploads) == 1
            f = multipart_fields(mock_printer.uploads[0])
            assert f["S-File-MD5"] == hashlib.md5(data).hexdigest()
            assert f["Check"] == "1"
            assert f["Offset"] == "0"
            assert f["TotalSize"] == str(len(data))
            assert re.fullmatch(r"[0-9a-f]{32}", f["Uuid"])
            assert f["_filename"] == "box.gcode"
            assert f["_data"] == data

    async def test_upload_chunks_at_1mib(self, mock_printer, no_discovery):
        data = bytes(1024 * 1024 + 512 * 1024)  # 1.5 MiB -> 2 chunks
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            a.ip = f"127.0.0.1:{mock_printer._http_port}"
            await a.upload_file("big.gcode", data)
            assert len(mock_printer.uploads) == 2
            fields = [multipart_fields(u) for u in mock_printer.uploads]
            assert [f["Offset"] for f in fields] == ["0", str(1024 * 1024)]
            uuids = {f["Uuid"] for f in fields}
            assert len(uuids) == 1  # one transfer, chunked
            for f in fields:
                assert f["TotalSize"] == str(len(data))
                assert f["S-File-MD5"] == hashlib.md5(data).hexdigest()
            assert fields[0]["_data"] + fields[1]["_data"] == data

    async def test_upload_empty_file_still_sends_one_request(
            self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            a.ip = f"127.0.0.1:{mock_printer._http_port}"
            await a.upload_file("empty.gcode", b"")
            assert len(mock_printer.uploads) == 1
            f = multipart_fields(mock_printer.uploads[0])
            assert f["TotalSize"] == "0"
            assert f["_data"] == b""

    async def test_upload_http_error(self, printer_factory, no_discovery):
        mock = await printer_factory()
        mock.upload_status = 500
        async with running(new_adapter(port=mock._ws_port), no_discovery) as a:
            a.ip = f"127.0.0.1:{mock._http_port}"
            with pytest.raises(AdapterError, match="upload HTTP 500"):
                await a.upload_file("x.gcode", b"data")

    async def test_upload_rejected_body_code(self, printer_factory,
                                             no_discovery):
        mock = await printer_factory()
        mock.upload_body_code = "A0001"
        async with running(new_adapter(port=mock._ws_port), no_discovery) as a:
            a.ip = f"127.0.0.1:{mock._http_port}"
            with pytest.raises(AdapterError, match="A0001"):
                await a.upload_file("x.gcode", b"data")

    async def test_download_strips_leading_slash(self, mock_printer,
                                                 no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            a.ip = f"127.0.0.1:{mock_printer._http_port}"
            body = await a.download_file("/box.gcode")
            assert body == mock_printer.download_body
            assert mock_printer.downloads[-1] == "/downloadFile/box.gcode"

    async def test_download_http_error(self, printer_factory, no_discovery):
        mock = await printer_factory()
        mock.download_status = 404
        async with running(new_adapter(port=mock._ws_port), no_discovery) as a:
            a.ip = f"127.0.0.1:{mock._http_port}"
            with pytest.raises(AdapterError, match="download HTTP 404"):
                await a.download_file("gone.gcode")

    async def test_history_two_step_and_mapping(self, mock_printer,
                                                no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            entries = await a.print_history(limit=20)
            ids_req = cmds_of(mock_printer, 320)[-1]
            detail_req = cmds_of(mock_printer, 321)[-1]
            assert ids_req["Cmd"] == 320
            assert detail_req["Data"] == {"Id": ["h1", "h2"]}
            assert len(entries) == 1
            e = entries[0]
            assert e.task_id == "h1"
            assert e.name == "old.gcode"
            assert e.status == "completed"  # TaskStatus 1
            assert e.begin_time == 1000.0
            assert e.end_time == 2000.0
            assert e.layer == 10
            assert e.total_layers == 10
            assert e.timelapse_url == "/timelapse/h1.mp4"
            assert e.error_reason is None  # ErrorStatusReason 0

    async def test_history_limit_slices_ids(self, mock_printer, no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            entries = await a.print_history(limit=1)
            assert len(entries) == 1
            assert cmds_of(mock_printer, 321)[-1]["Data"] == {"Id": ["h1"]}

    async def test_history_ack_error(self, printer_factory, no_discovery):
        mock = await printer_factory(ack_code=7)
        async with running(new_adapter(port=mock._ws_port), no_discovery) as a:
            with pytest.raises(AdapterError, match="ack 7"):
                await a.print_history()


# ---------------------------------------------------------------------------
# poll fallback (pushes can be dead in idle states)
# ---------------------------------------------------------------------------
class TestPollFallback:
    async def test_polls_when_no_pushes(self, printer_factory, no_discovery):
        mock = await printer_factory(push_period_s=0)  # pushes disabled
        a = new_adapter(port=mock._ws_port, subscribe_period_ms=50,
                        poll_interval_s=0.05)
        async with running(a, no_discovery):
            await wait_until(lambda: len(cmds_of(mock, 0)) >= 3, timeout=5.0)

    async def test_no_poll_while_pushes_flow(self, mock_printer, no_discovery):
        # pushes every 50ms, window = 3 * 2000ms -> polling must stay silent
        a = new_adapter(port=mock_printer._ws_port, subscribe_period_ms=2000,
                        poll_interval_s=0.05)
        async with running(a, no_discovery):
            await wait_until(lambda: mock_printer.push_count > 5)
            assert len(cmds_of(mock_printer, 0)) == 1  # only the initial one


# ---------------------------------------------------------------------------
# discovery + capabilities + test_connection
# ---------------------------------------------------------------------------
class TestDiscovery:
    async def test_probe_returns_mainboard_and_merges_attrs(self, monkeypatch):
        monkeypatch.setattr(
            sdcp_mod, "discover",
            lambda *a, **k: [{"Data": {"MainboardID": "MB-42",
                                       "FirmwareVersion": "1.1.0"},
                              "_addr": "10.0.0.9"}])
        a = new_adapter()
        try:
            mb = a._probe_discovery()
            assert mb == "MB-42"
            assert a._attributes["MainboardID"] == "MB-42"
            assert "_addr" not in a._attributes  # internal field stripped
        finally:
            await a.stop()

    async def test_probe_failure_returns_none(self, monkeypatch):
        monkeypatch.setattr(sdcp_mod, "discover", lambda *a, **k: [])
        a = new_adapter()
        try:
            assert a._probe_discovery() is None
        finally:
            await a.stop()

    async def test_discovery_id_used_on_the_wire(self, printer_factory,
                                                 monkeypatch):
        monkeypatch.setattr(
            sdcp_mod, "discover",
            lambda *a, **k: [{"Data": {"MainboardID": "MB-42"}}])
        mock = await printer_factory()
        async with running(new_adapter(port=mock._ws_port), monkeypatch) as a:
            await a.pause()
            msg = mock.msgs[-1]
            assert msg["Id"] == "MB-42"
            assert msg["Topic"] == "sdcp/request/MB-42"
            assert msg["Data"]["MainboardID"] == "MB-42"

    async def test_test_connection_shape(self, mock_printer, monkeypatch):
        monkeypatch.setattr(
            sdcp_mod, "discover",
            lambda *a, **k: [{"Data": {"MainboardID": "MB-42"}}])
        async with running(new_adapter(port=mock_printer._ws_port),
                           monkeypatch) as a:
            out = await a.test_connection()
            assert out["ok"] is True
            assert out["discovery"] == {"ok": True, "mainboardId": "MB-42"}
            assert out["status"] == {"ok": True}
            assert isinstance(out["latencyMs"], float)
            assert out["attributes"]["MainboardID"] == "MB-42"

    async def test_test_connection_without_discovery(self, mock_printer,
                                                     no_discovery):
        async with running(new_adapter(port=mock_printer._ws_port),
                           no_discovery) as a:
            out = await a.test_connection()
            # status poll works even without discovery
            assert out["status"] == {"ok": True}
            assert out["discovery"]["ok"] is False

    async def test_capabilities_defaults_empty(self, no_discovery):
        a = new_adapter()
        try:
            caps = await a.capabilities()
            assert caps.file_transfer is False
            assert caps.print_history is False  # needs attributes first
        finally:
            await a.stop()

    async def test_capabilities_from_attributes_frame(self, no_discovery):
        a = new_adapter()
        try:
            await a._handle_frame(json.dumps({
                "Topic": "sdcp/attributes/MB-9",
                "Data": {"Attributes": {
                    "MainboardID": "MB-9",
                    "Capabilities": ["FILE_TRANSFER", "PRINT_CONTROL",
                                     "VIDEO_STREAM"]},
                },
            }))
            assert a._mainboard_id == "MB-9"
            caps = await a.capabilities()
            assert caps.file_transfer is True
            assert caps.print_control is True
            assert caps.video_stream is True
            # implemented for CC1 regardless of advertisement, once we have
            # any attribute data
            assert caps.print_history is True
            assert caps.light_control is True
            assert caps.temperature_control is True
            assert set(caps.raw) == {"FILE_TRANSFER", "PRINT_CONTROL",
                                     "VIDEO_STREAM"}
        finally:
            await a.stop()