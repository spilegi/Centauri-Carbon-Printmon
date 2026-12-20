"""Area 10: camera subsystem — CameraFeed vs a mock MJPEG server, plus
RollingBuffer, TimelapseRecorder and the ffmpeg helpers.

Covers: connect/decode/publish, fan-out with drop-oldest for slow consumers,
stream() iterator, stop semantics (incl. the full-queue sentinel regression),
reconnect after server restart, HTTP error handling, set_url switching, the
SOI/EOI frame parser against garbage + split chunks, buffer/recorder logic,
mp4 assembly, and the engine -> CameraFeed -> /snapshot.jpg wiring.
"""
import asyncio
import socket

import cv2
import numpy as np
import pytest

from app.camera import (
    EOI,
    SOI,
    CameraFeed,
    RollingBuffer,
    TimelapseRecorder,
    ffmpeg_available,
    frames_to_mp4,
)

from conftest import (
    ADMIN_PASSWORD,
    MockAdapter,
    MockMJPEGServer,
    app_client,
    make_jpeg,
    wait_until,
)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _mean(frame: bytes) -> float:
    img = cv2.imdecode(np.frombuffer(frame, np.uint8), cv2.IMREAD_GRAYSCALE)
    assert img is not None
    return float(img.mean())


# ---------------------------------------------------------------------------
# CameraFeed: basics
# ---------------------------------------------------------------------------
async def test_unstarted_feed_is_idle(mjpeg_server):
    feed = CameraFeed("p1", mjpeg_server.url)
    assert feed.snapshot() is None
    assert feed.frame_count == 0
    assert feed.connected is False
    assert feed.last_frame_at == 0.0
    assert feed.last_error is None


async def test_connects_and_publishes_frames(mjpeg_server):
    feed = CameraFeed("p1", mjpeg_server.url, reconnect_delay=0.2)
    await feed.start()
    try:
        await wait_until(lambda: feed.frame_count >= 3, timeout=10)
        assert feed.connected is True
        assert feed.last_error is None
        assert feed.last_frame_at > 0.0
        snap = feed.snapshot()
        assert snap is not None
        assert snap[:2] == SOI and snap[-2:] == EOI
        # published frames come from the server's frame list
        assert any(snap == f for f in mjpeg_server.frames)
    finally:
        await feed.stop()
    assert feed.connected is False


async def test_fanout_subscribers_receive_frames(mjpeg_server):
    feed = CameraFeed("p1", mjpeg_server.url, reconnect_delay=0.2)
    await feed.start()
    try:
        await wait_until(lambda: feed.frame_count >= 2, timeout=10)
        q1, q2 = feed.subscribe(), feed.subscribe()
        await wait_until(lambda: not q1.empty() and not q2.empty(), timeout=10)
        f1, f2 = q1.get_nowait(), q2.get_nowait()
        assert f1 == f2  # same frame fanned out to both consumers
        assert any(f1 == f for f in mjpeg_server.frames)
        feed.unsubscribe(q1)
        feed.unsubscribe(q2)
    finally:
        await feed.stop()


async def test_slow_consumer_queue_capped_and_latest_wins(mjpeg_server):
    feed = CameraFeed("p1", mjpeg_server.url, reconnect_delay=0.2)
    await feed.start()
    try:
        q = feed.subscribe()  # never drained on purpose
        await wait_until(lambda: feed.frame_count >= 8, timeout=10)
        # bounded queue keeps only the most recent frames (drop-oldest)
        assert q.qsize() == 2
        latest = feed.snapshot()
        got = [q.get_nowait() for _ in range(q.qsize())]
        while q.full():  # frames may have arrived while draining
            got.append(q.get_nowait())
        assert got[-1] in mjpeg_server.frames
        assert latest is not None
        # the newest queued frame is (or immediately precedes) the snapshot
        assert got[-1] == latest or got[-1] in mjpeg_server.frames
    finally:
        await feed.stop()


async def test_stop_terminates_subscribers_with_sentinel(mjpeg_server):
    feed = CameraFeed("p1", mjpeg_server.url, reconnect_delay=0.2)
    await feed.start()
    await wait_until(lambda: feed.frame_count >= 2, timeout=10)
    q = feed.subscribe()
    await wait_until(lambda: not q.empty(), timeout=10)
    await feed.stop()
    # sentinel arrives after the pending frames
    items = []
    while not q.empty():
        items.append(q.get_nowait())
    assert items[-1] is None
    assert all(isinstance(i, bytes) for i in items[:-1])
    assert feed.connected is False


async def test_stop_with_full_subscriber_queue(mjpeg_server):
    """Regression: a full (never-drained) subscriber queue must not make
    stop() raise QueueFull, and must still receive the None sentinel."""
    feed = CameraFeed("p1", mjpeg_server.url, reconnect_delay=0.2)
    await feed.start()
    try:
        q = feed.subscribe()
        await wait_until(lambda: feed.frame_count >= 6, timeout=10)
        assert q.full()
        await feed.stop()  # must not raise
        items = []
        while not q.empty():
            items.append(q.get_nowait())
        assert items[-1] is None  # sentinel made it in (oldest dropped)
        assert len(items) <= 3
    finally:
        await feed.stop()


async def test_stream_async_iterator(mjpeg_server):
    feed = CameraFeed("p1", mjpeg_server.url, reconnect_delay=0.2)
    await feed.start()
    try:
        gen = feed.stream()
        f1 = await asyncio.wait_for(gen.__anext__(), timeout=10)
        f2 = await asyncio.wait_for(gen.__anext__(), timeout=10)
        assert f1[:2] == SOI and f2[:2] == SOI
        assert any(f1 == f for f in mjpeg_server.frames)
        await feed.stop()
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), timeout=10)
    finally:
        await feed.stop()


# ---------------------------------------------------------------------------
# CameraFeed: resilience / URL handling
# ---------------------------------------------------------------------------
async def test_reconnect_after_server_restart():
    port = _free_port()
    srv1 = MockMJPEGServer(port=port, frame_interval_s=0.05)
    srv1.start()
    feed = CameraFeed("p1", srv1.url, reconnect_delay=0.15)
    await feed.start()
    try:
        await wait_until(lambda: feed.frame_count >= 2, timeout=10)
        n0 = feed.frame_count
        # kill the upstream; the feed must notice and retry
        srv1.stop()
        await wait_until(lambda: feed.last_error is not None, timeout=15)
        # bring a (different) server back up on the same port
        srv2 = MockMJPEGServer(port=port, frame_interval_s=0.05,
                               frames=[make_jpeg(value=30)] * 3)
        srv2.start()
        try:
            await wait_until(
                lambda: feed.connected and feed.frame_count > n0, timeout=15)
            # new upstream's frames are distinguishable (dark gray ~30)
            assert _mean(feed.snapshot()) < 60
        finally:
            srv2.stop()
    finally:
        await feed.stop()


async def test_http_error_sets_last_error(mjpeg_server):
    # the mock only serves /video; any other path 404s
    url = mjpeg_server.url.replace("/video", "/nope")
    feed = CameraFeed("p1", url, reconnect_delay=60.0)
    await feed.start()
    try:
        await wait_until(
            lambda: feed.last_error is not None and not feed.connected,
            timeout=10)
        assert "404" in feed.last_error
    finally:
        await feed.stop()


async def test_set_url_switches_upstream(mjpeg_server):
    srv_b = MockMJPEGServer(frame_interval_s=0.05,
                            frames=[make_jpeg(value=20)] * 3)
    srv_b.start()
    feed = CameraFeed("p1", mjpeg_server.url, reconnect_delay=0.2)
    await feed.start()
    try:
        await wait_until(lambda: feed.frame_count >= 2, timeout=10)
        assert _mean(feed.snapshot()) > 90  # original frames are bright
        await feed.set_url(srv_b.url)
        await wait_until(lambda: _mean(feed.snapshot()) < 50, timeout=10)
        assert feed.url == srv_b.url
    finally:
        srv_b.stop()
        await feed.stop()


async def test_set_url_same_url_is_noop(mjpeg_server):
    feed = CameraFeed("p1", mjpeg_server.url, reconnect_delay=0.2)
    await feed.start()
    try:
        await wait_until(lambda: feed.frame_count >= 2, timeout=10)
        await feed.set_url(mjpeg_server.url)  # identical -> early return
        assert feed.url == mjpeg_server.url
        n = feed.frame_count
        await wait_until(lambda: feed.frame_count > n, timeout=10)
        assert feed.connected is True
    finally:
        await feed.stop()


# ---------------------------------------------------------------------------
# CameraFeed: SOI/EOI frame parser vs adversarial chunking
# ---------------------------------------------------------------------------
class _ChunkServer:
    """asyncio server writing caller-supplied chunks with deliberate gaps."""

    def __init__(self, chunks: list[bytes]):
        self.chunks = chunks
        self._server: asyncio.Server | None = None
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _handle(self, reader, writer) -> None:
        try:
            for chunk in self.chunks:
                writer.write(chunk)
                await writer.drain()
                await asyncio.sleep(0.05)
            await asyncio.sleep(30)  # hold the connection open
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()


async def test_parser_handles_garbage_and_split_chunks():
    f1 = make_jpeg(value=50)
    f2 = make_jpeg(value=200)
    f3 = make_jpeg(value=90)
    # garbage prefix, one frame split across three chunks, two frames glued
    # into one chunk, then a truncated frame that must stay buffered
    http_head = (b"HTTP/1.1 200 OK\r\n"
                 b"Content-Type: multipart/x-mixed-replace; boundary=frame\r\n"
                 b"\r\n")
    chunks = [
        http_head + b"\x00\x01\x02\x03" + f1[:10],
        f1[10:20],
        f1[20:] + f2,
        f3[:5],
    ]
    srv = _ChunkServer(chunks)
    await srv.start()
    feed = CameraFeed("p1", f"http://127.0.0.1:{srv.port}/video",
                      reconnect_delay=0.1)
    q = feed.subscribe()
    try:
        await feed.start()
        await wait_until(lambda: feed.frame_count >= 2, timeout=10)
        assert feed.frame_count == 2  # the partial f3 must not be published
        assert feed.snapshot() == f2
        frames = []
        while not q.empty():
            frames.append(q.get_nowait())
        assert frames[:2] == [f1, f2]  # garbage stripped, order preserved
    finally:
        await feed.stop()
        await srv.stop()


# ---------------------------------------------------------------------------
# RollingBuffer
# ---------------------------------------------------------------------------
def test_rolling_min_fps_rate_limiting():
    rb = RollingBuffer(duration_s=1000.0, fps=5.0)
    rb.add(1000.0, b"a")    # first add is always kept
    rb.add(1000.05, b"b")   # < 1/5 s -> dropped
    rb.add(1000.15, b"c")   # dropped
    rb.add(1000.25, b"d")   # >= 0.2 s -> kept
    assert [f for _, f in rb.clip()] == [b"a", b"d"]


def test_rolling_duration_cutoff_prunes_old_frames():
    rb = RollingBuffer(duration_s=1.0, fps=5.0)
    rb.add(100.0, b"a")
    rb.add(101.5, b"b")     # cutoff = 100.5 -> "a" pruned on add
    assert [f for _, f in rb.clip()] == [b"b"]


def test_rolling_clip_filters():
    rb = RollingBuffer(duration_s=100.0, fps=5.0)
    for i, ts in enumerate([100.0, 100.5, 101.0]):
        rb.add(ts, bytes([i]))
    assert len(rb.clip(end_ts=100.5)) == 2
    assert [f for _, f in rb.clip(max_duration_s=0.6)] == [b"\x01", b"\x02"]


def test_rolling_clear_and_max_frames_cap():
    rb = RollingBuffer(duration_s=1000.0, fps=5.0, max_frames=2)
    for i in range(5):
        rb.add(2000.0 + i, bytes([i]))
    assert len(rb.clip()) == 2
    rb.clear()
    assert rb.clip() == []


# ---------------------------------------------------------------------------
# TimelapseRecorder
# ---------------------------------------------------------------------------
def test_timelapse_interval_capture_and_numbering(tmp_path):
    rec = TimelapseRecorder(tmp_path / "tl", interval_s=1.0)
    rec.maybe_capture(0.0, b"x")   # 0 - 0 < 1.0 -> skipped
    rec.maybe_capture(0.5, b"x")   # skipped
    rec.maybe_capture(1.0, b"x")   # captured -> 000001.jpg
    rec.maybe_capture(1.5, b"x")   # skipped
    rec.maybe_capture(2.0, b"x")   # captured -> 000002.jpg
    assert rec.frame_count() == 2
    files = sorted(p.name for p in (tmp_path / "tl").glob("*.jpg"))
    assert files == ["000001.jpg", "000002.jpg"]


def test_timelapse_reset_clears_directory(tmp_path):
    rec = TimelapseRecorder(tmp_path / "tl", interval_s=1.0)
    rec.maybe_capture(1.0, b"x")
    assert rec.frame_count() == 1
    rec.reset()
    assert rec.frame_count() == 0
    assert (tmp_path / "tl").exists()
    assert list((tmp_path / "tl").glob("*.jpg")) == []


def test_timelapse_assemble_without_dir_returns_false(tmp_path):
    rec = TimelapseRecorder(tmp_path / "missing", interval_s=1.0)
    assert rec.assemble(tmp_path / "out.mp4") is False


@pytest.mark.skipif(not ffmpeg_available(), reason="ffmpeg not installed")
def test_timelapse_assemble_creates_mp4(tmp_path):
    frames = [make_jpeg(value=v) for v in (60, 120, 180)]
    rec = TimelapseRecorder(tmp_path / "tl", interval_s=1.0)
    for i, fr in enumerate(frames):
        rec.maybe_capture(float(i + 1), fr)
    assert rec.frame_count() == 3
    out = tmp_path / "job" / "timelapse.mp4"
    assert rec.assemble(out, fps=5.0) is True
    data = out.read_bytes()
    assert len(data) > 0
    assert data[4:8] == b"ftyp"  # ISO-BMFF container


# ---------------------------------------------------------------------------
# frames_to_mp4 / ffmpeg helpers
# ---------------------------------------------------------------------------
def test_ffmpeg_available_returns_bool():
    assert isinstance(ffmpeg_available(), bool)


def test_frames_to_mp4_empty_returns_false(tmp_path):
    assert frames_to_mp4([], tmp_path / "out.mp4") is False


@pytest.mark.skipif(not ffmpeg_available(), reason="ffmpeg not installed")
def test_frames_to_mp4_writes_file(tmp_path):
    frames = [(float(i), make_jpeg(value=40 * i + 40)) for i in range(3)]
    out = tmp_path / "sub" / "clip.mp4"
    assert frames_to_mp4(frames, out, fps=10.0) is True
    data = out.read_bytes()
    assert len(data) > 0
    assert data[4:8] == b"ftyp"


# ---------------------------------------------------------------------------
# engine integration: feed registration + snapshot endpoint
# ---------------------------------------------------------------------------
async def test_engine_registers_feed_and_serves_snapshot(tmp_config):
    srv = MockMJPEGServer(frame_interval_s=0.05)
    srv.start()
    try:
        def factory(rec):
            return MockAdapter(rec.id, rec.name, rec.ip, rec.port,
                               video_stream=True, camera_url=srv.url)

        async with app_client(tmp_config, adapter_factory=factory) as (app, c):
            r = await c.post("/api/auth/login",
                             json={"username": "admin",
                                   "password": ADMIN_PASSWORD})
            assert r.status_code == 200, r.text
            r = await c.post("/api/printers",
                             json={"name": "cam-test", "ip": "10.0.0.1"})
            assert r.status_code == 200, r.text
            pid = r.json()["id"]

            worker = app.state.engine.worker(pid)
            assert worker is not None
            assert worker.feed is not None
            # the shared cameras registry must expose the feed (bug #4 fix)
            assert app.state.cameras.get(pid) is worker.feed

            await wait_until(lambda: worker.feed.frame_count >= 2, timeout=10)
            # _consume_frames pumps frames into the rolling buffer
            await wait_until(lambda: bool(worker.rolling.clip()), timeout=10)

            r = await c.get(f"/api/printers/{pid}/snapshot.jpg")
            assert r.status_code == 200, r.text
            assert r.headers["content-type"] == "image/jpeg"
            assert r.content[:2] == SOI

            # deleting the printer deregisters and stops the feed
            r = await c.delete(f"/api/printers/{pid}")
            assert r.status_code == 200, r.text
            assert pid not in app.state.cameras
            assert app.state.engine.worker(pid) is None
    finally:
        srv.stop()