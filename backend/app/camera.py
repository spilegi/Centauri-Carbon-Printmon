"""Webcam handling: shared MJPEG upstream, fan-out, snapshots, recording.

The Centauri Carbon camera server has very few connection slots and leaks
them, so every consumer (CV, AI, browser stream, recorder) shares ONE
upstream connection through :class:`CameraFeed` and subscribes to frames.
"""
from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import AsyncIterator

import httpx

from .logging_setup import get_component_logger

log = get_component_logger("camera")

SOI = b"\xff\xd8"
EOI = b"\xff\xd9"


class CameraFeed:
    """Single-upstream MJPEG consumer with fan-out and reconnect."""

    def __init__(self, printer_id: str, url: str, reconnect_delay: float = 5.0) -> None:
        self.printer_id = printer_id
        self.url = url
        self._reconnect_delay = reconnect_delay
        self._subscribers: list[asyncio.Queue] = []
        self._latest: bytes | None = None
        self._latest_at: float = 0.0
        self._frame_count = 0
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._connected = False
        self.last_error: str | None = None
        self._lock = asyncio.Lock()

    # -- lifecycle -------------------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name=f"cam-{self.printer_id}")

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        for q in self._subscribers:
            # drop-oldest to make room for the sentinel: a slow consumer may
            # have filled the bounded queue, and put_nowait would raise
            # QueueFull (leaving later subscribers without the sentinel).
            while q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    break
            q.put_nowait(None)
        self._subscribers.clear()
        self._connected = False

    async def set_url(self, url: str) -> None:
        async with self._lock:
            if url == self.url:
                return
            self.url = url
        # restart upstream
        await self.stop()
        await self.start()

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def last_frame_at(self) -> float:
        return self._latest_at

    @property
    def frame_count(self) -> int:
        return self._frame_count

    def snapshot(self) -> bytes | None:
        return self._latest

    # -- fan-out ------------------------------------------------------------------
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        try:
            self._subscribers.remove(q)
        except ValueError:
            pass

    async def stream(self) -> AsyncIterator[bytes]:
        q = self.subscribe()
        try:
            while True:
                frame = await q.get()
                if frame is None:
                    break
                yield frame
        finally:
            self.unsubscribe(q)

    # -- upstream ------------------------------------------------------------------
    async def _run(self) -> None:
        backoff = self._reconnect_delay
        while not self._stopping:
            try:
                await self._read_stream()
                backoff = self._reconnect_delay
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected = False
                self.last_error = str(exc)
                log.warning("camera %s stream error: %s", self.printer_id, exc)
            if self._stopping:
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)

    async def _read_stream(self) -> None:
        buffer = bytearray()
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=60.0)) as client:
            async with client.stream("GET", self.url) as resp:
                if resp.status_code != 200:
                    raise RuntimeError(f"camera HTTP {resp.status_code}")
                self._connected = True
                self.last_error = None
                log.info("camera %s connected: %s", self.printer_id, self.url)
                # NOTE: aiter_bytes(chunk_size=N) buffers until N bytes
                # accumulate (httpx ByteChunker returns [] until then), so
                # frames would arrive in multi-second bursts instead of as
                # they are produced. With chunk_size=None each network read
                # is yielded as-is.
                async for chunk in resp.aiter_bytes():
                    if self._stopping:
                        return
                    buffer.extend(chunk)
                    # extract complete JPEG frames (SOI..EOI)
                    while True:
                        start = buffer.find(SOI)
                        if start < 0:
                            del buffer[:]
                            break
                        if start > 0:
                            del buffer[:start]
                        end = buffer.find(EOI, 2)
                        if end < 0:
                            if len(buffer) > 4 * 1024 * 1024:  # runaway guard
                                del buffer[:]
                            break
                        frame = bytes(buffer[: end + 2])
                        del buffer[: end + 2]
                        self._publish(frame)

    def _publish(self, frame: bytes) -> None:
        self._latest = frame
        self._latest_at = time.time()
        self._frame_count += 1
        for q in list(self._subscribers):
            try:
                if q.full():
                    q.get_nowait()  # drop oldest for slow consumers
                q.put_nowait(frame)
            except asyncio.QueueEmpty:
                pass


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def frames_to_mp4(frames: list[tuple[float, bytes]], out_path: Path, fps: float = 10.0) -> bool:
    """Write JPEG frames to an mp4 via an ffmpeg image2pipe. Returns success."""
    if not frames or not ffmpeg_available():
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # ffmpeg image2pipe requires constant frame rate; re-time by duplicating
    # frames to hit fps between timestamps.
    proc = subprocess.Popen(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-r", str(fps), "-i", "pipe:0",
            "-vcodec", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
            str(out_path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None
    try:
        prev_ts: float | None = None
        for ts, frame in frames:
            if prev_ts is not None:
                gap = max(0.0, ts - prev_ts)
                dupes = int(gap * fps)
                for _ in range(min(dupes, int(fps * 10))):  # cap duplicate spam
                    proc.stdin.write(frame)
            proc.stdin.write(frame)
            prev_ts = ts
        # NOTE: do NOT close stdin manually — Python 3.13's
        # Popen.communicate() re-flushes stdin and raises
        # ValueError("flush of closed file") on an already-closed pipe
        # (it only swallows BrokenPipeError). With input=None,
        # communicate() flushes and closes stdin for us.
        _, stderr = proc.communicate(timeout=120)
        if proc.returncode != 0:
            log.error("ffmpeg failed (%s): %s", out_path.name, stderr.decode()[-500:])
            return False
        return True
    except Exception as exc:  # pragma: no cover
        log.error("ffmpeg encode error: %s", exc)
        try:
            proc.kill()
        except Exception:
            pass
        return False


class RollingBuffer:
    """Bounded in-memory ring of recent frames for pre-failure video capture."""

    def __init__(self, duration_s: float = 300.0, fps: float = 5.0, max_frames: int = 4000) -> None:
        self.duration_s = duration_s
        self.min_fps = fps
        self._frames: deque[tuple[float, bytes]] = deque(maxlen=max_frames)
        self._last_added = 0.0

    def add(self, ts: float, frame: bytes) -> None:
        if ts - self._last_added < 1.0 / self.min_fps:
            return
        self._frames.append((ts, frame))
        self._last_added = ts
        cutoff = ts - self.duration_s
        while self._frames and self._frames[0][0] < cutoff:
            self._frames.popleft()

    def clip(self, end_ts: float | None = None, max_duration_s: float | None = None) -> list[tuple[float, bytes]]:
        frames = list(self._frames)
        if end_ts is not None:
            frames = [f for f in frames if f[0] <= end_ts]
        if max_duration_s is not None and frames:
            cutoff = frames[-1][0] - max_duration_s
            frames = [f for f in frames if f[0] >= cutoff]
        return frames

    def clear(self) -> None:
        self._frames.clear()


class TimelapseRecorder:
    """Captures one frame every interval during a job; assembles at job end."""

    def __init__(self, dir_: Path, interval_s: float = 10.0) -> None:
        self.dir = dir_
        self.interval_s = interval_s
        self._last = 0.0
        self._count = 0
        # create eagerly: maybe_capture() must not depend on reset() having
        # been called first (FileNotFoundError would kill the frame pump).
        dir_.mkdir(parents=True, exist_ok=True)

    def reset(self) -> None:
        self._last = 0.0
        self._count = 0
        if self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True, exist_ok=True)

    def maybe_capture(self, ts: float, frame: bytes) -> None:
        if ts - self._last < self.interval_s:
            return
        self._last = ts
        self._count += 1
        (self.dir / f"{self._count:06d}.jpg").write_bytes(frame)

    def frame_count(self) -> int:
        return self._count

    def assemble(self, out_path: Path, fps: float = 25.0) -> bool:
        if not self.dir.exists():
            return False
        files = sorted(self.dir.glob("*.jpg"))
        if not files:
            return False
        if not ffmpeg_available():
            return False
        out_path.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-framerate", str(fps), "-i", str(self.dir / "%06d.jpg"),
                "-vcodec", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
                str(out_path),
            ],
            capture_output=True, timeout=600,
        )
        return proc.returncode == 0