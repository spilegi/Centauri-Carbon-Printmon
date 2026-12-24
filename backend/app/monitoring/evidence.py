"""Failure evidence: images, annotated frames, pre/post video capture."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from ..camera import CameraFeed, RollingBuffer, frames_to_mp4
from ..logging_setup import get_component_logger
from ..monitoring.cv import CVAnalyzer
from ..printers.base import PrinterState

log = get_component_logger("evidence")

POST_CAPTURE_S = 20.0
PRE_CAPTURE_S = 60.0


class EvidenceStore:
    def __init__(self, media_dir: Path) -> None:
        self._media = media_dir

    def failure_dir(self, printer_id: str, failure_id: str) -> Path:
        d = self._media / printer_id / "failures" / failure_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def job_dir(self, printer_id: str, job_id: str) -> Path:
        d = self._media / printer_id / "jobs" / job_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def rel_url(self, printer_id: str, path: Path) -> str:
        try:
            rel = path.relative_to(self._media)
        except ValueError:
            rel = Path(printer_id) / path.name
        return f"/media/{rel}"

    # ------------------------------------------------------------------ capture
    async def capture_failure(
        self,
        printer_id: str,
        failure_id: str,
        category: str,
        feed: CameraFeed | None,
        analyzer: CVAnalyzer | None,
        state: PrinterState | None,
        rolling: RollingBuffer | None,
        detected_at: float,
    ) -> dict:
        """Save before/after images and a pre-failure clip. Returns evidence dict."""
        out: dict = {"images": [], "video": None, "telemetry": None}
        fdir = self.failure_dir(printer_id, failure_id)

        frame = feed.snapshot() if feed else None
        if frame:
            before = fdir / "before.jpg"
            before.write_bytes(frame)
            out["images"].append(self.rel_url(printer_id, before))
            # annotated version
            if analyzer is not None:
                try:
                    import cv2
                    import numpy as np

                    img = cv2.imdecode(np.frombuffer(frame, np.uint8), cv2.IMREAD_COLOR)
                    if img is not None:
                        annotated = analyzer.snapshot_debug_image(img)
                        ann_path = fdir / "before_annotated.jpg"
                        cv2.imwrite(str(ann_path), annotated)
                        out["images"].append(self.rel_url(printer_id, ann_path))
                except Exception as exc:  # pragma: no cover
                    log.warning("annotation failed: %s", exc)

        # pre-failure clip from the rolling buffer
        if rolling is not None:
            clip = rolling.clip(end_ts=detected_at, max_duration_s=PRE_CAPTURE_S)
            if clip and frames_to_mp4(clip, fdir / "pre.mp4"):
                out["video"] = self.rel_url(printer_id, fdir / "pre.mp4")

        if state is not None:
            out["telemetry"] = {
                "printState": state.print.state,
                "layer": state.print.current_layer,
                "nozzle": state.temps.nozzle,
                "bed": state.temps.bed,
                "position": [state.position.x, state.position.y, state.position.z],
            }
        out["category"] = category
        out["capturedAt"] = time.time()
        return out

    async def capture_post_clip(
        self,
        printer_id: str,
        failure_id: str,
        feed: CameraFeed,
        duration_s: float = POST_CAPTURE_S,
    ) -> str | None:
        """Capture frames for a window after detection; returns video URL or None."""
        frames: list[tuple[float, bytes]] = []
        end = time.time() + duration_s
        q = feed.subscribe()
        try:
            while time.time() < end:
                try:
                    frame = await asyncio.wait_for(q.get(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue
                if frame is None:
                    break
                frames.append((time.time(), frame))
        finally:
            feed.unsubscribe(q)
        if not frames:
            return None
        fdir = self.failure_dir(printer_id, failure_id)
        path = fdir / "post.mp4"
        if frames_to_mp4(frames, path):
            return self.rel_url(printer_id, path)
        return None