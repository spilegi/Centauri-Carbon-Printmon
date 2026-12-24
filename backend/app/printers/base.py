"""Printer adapter base classes and normalized state types.

The monitoring engine only ever talks to printers through ``PrinterAdapter``,
so future manufacturers can be supported by adding an adapter without
touching monitoring, CV, AI or API code. Capabilities are declared per
adapter instance; consumers must check before use.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any


class PrintState:
    """Normalized print lifecycle states (adapter-specific codes map to these)."""

    IDLE = "idle"
    HOMING = "homing"
    PREHEATING = "preheating"
    PRINTING = "printing"
    PAUSING = "pausing"
    PAUSED = "paused"
    RESUMING = "resuming"
    STOPPING = "stopping"
    STOPPED = "stopped"
    COMPLETE = "complete"
    ERROR = "error"
    CHECKING = "checking"
    UNKNOWN = "unknown"


class MachineState:
    IDLE = "idle"
    PRINTING = "printing"
    TRANSFERRING = "transferring"
    CALIBRATING = "calibrating"
    TESTING = "testing"
    OFFLINE = "offline"
    UNKNOWN = "unknown"


# SDCP PrintInfo.Status codes (Elegoo Centauri Carbon firmware)
SDCP_PRINT_STATUS = {
    0: PrintState.IDLE,
    1: PrintState.HOMING,
    5: PrintState.PAUSING,
    6: PrintState.PAUSED,
    7: PrintState.STOPPING,
    8: PrintState.STOPPED,
    9: PrintState.COMPLETE,
    10: PrintState.CHECKING,
    11: PrintState.CHECKING,
    12: PrintState.RESUMING,
    13: PrintState.PRINTING,
    14: PrintState.ERROR,
    15: PrintState.CHECKING,
    16: PrintState.PREHEATING,
    17: PrintState.CHECKING,
    18: PrintState.PRINTING,
    19: PrintState.CHECKING,
    20: PrintState.PREHEATING,
    21: PrintState.HOMING,
    22: PrintState.CHECKING,
}

SDCP_PRINT_ERROR_REASONS = {
    0: None,
    1: "temperature_error",
    3: "filament_runout",
    6: "filament_jam",
    7: "leveling_failed",
    13: "home_failed_x",
    14: "home_failed_z",
    17: "home_failed",
    18: "bed_adhesion_failed",
    19: "print_error",
    20: "move_abnormal",
    23: "home_failed_y",
    24: "file_error",
    25: "camera_error",
    26: "network_error",
    27: "server_connect_failed",
    28: "app_disconnected",
    12: "udisk_removed",
    33: "nozzle_sensor_offline",
    34: "bed_sensor_offline",
}


@dataclass
class PrintInfo:
    state: str = PrintState.UNKNOWN
    filename: str | None = None
    task_id: str | None = None
    current_layer: int | None = None
    total_layers: int | None = None
    progress_pct: float | None = None
    elapsed_s: float | None = None
    total_s_estimate: float | None = None
    error_number: int | None = None
    error_reason: str | None = None
    speed_pct: int | None = None


@dataclass
class Temps:
    nozzle: float | None = None
    nozzle_target: float | None = None
    bed: float | None = None
    bed_target: float | None = None
    chamber: float | None = None
    chamber_target: float | None = None


@dataclass
class Fans:
    part: float | None = None
    aux: float | None = None
    chamber: float | None = None


@dataclass
class Position:
    x: float | None = None
    y: float | None = None
    z: float | None = None


@dataclass
class PrinterState:
    """Normalized snapshot of everything a printer exposes."""

    machine_state: str = MachineState.UNKNOWN
    print: PrintInfo = field(default_factory=PrintInfo)
    temps: Temps = field(default_factory=Temps)
    fans: Fans = field(default_factory=Fans)
    position: Position = field(default_factory=Position)
    light_on: bool | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    received_at: float = 0.0


@dataclass
class PrinterCapabilities:
    file_transfer: bool = False
    print_control: bool = False
    video_stream: bool = False
    print_history: bool = False
    light_control: bool = False
    temperature_control: bool = False
    raw: list[str] = field(default_factory=list)


@dataclass
class FileEntry:
    name: str
    size: int = 0
    type: int = 1  # 0 folder, 1 file
    layers: int | None = None


@dataclass
class HistoryEntry:
    task_id: str
    name: str
    status: str  # completed|cancelled|failed|other
    begin_time: float | None = None
    end_time: float | None = None
    layer: int | None = None
    total_layers: int | None = None
    timelapse_url: str | None = None
    error_reason: str | None = None


class PrinterAdapter(abc.ABC):
    """Interface every printer adapter implements."""

    manufacturer: str = "generic"
    model: str = "unknown"

    def __init__(self, printer_id: str, name: str, ip: str, port: int = 3030) -> None:
        self.printer_id = printer_id
        self.name = name
        self.ip = ip
        self.port = port

    @abc.abstractmethod
    async def start(self) -> None:
        """Begin connecting / background work. Must not raise on network failure."""

    @abc.abstractmethod
    async def stop(self) -> None:
        """Disconnect cleanly and cancel background tasks."""

    @property
    @abc.abstractmethod
    def connected(self) -> bool: ...

    @abc.abstractmethod
    def latest_state(self) -> PrinterState | None: ...

    @abc.abstractmethod
    async def capabilities(self) -> PrinterCapabilities: ...

    # -- controls (raise AdapterError when unavailable) ----------------------
    async def pause(self) -> dict: ...
    async def resume(self) -> dict: ...
    async def stop_print(self) -> dict: ...
    async def start_print(self, filename: str, start_layer: int = 0) -> dict: ...

    # -- optional capabilities ------------------------------------------------
    async def list_files(self, dir_: str = "/local") -> list[FileEntry]:
        raise NotImplementedError("file_transfer not supported")

    async def delete_files(self, paths: list[str]) -> list[str]:
        """Returns list of paths that failed to delete."""
        raise NotImplementedError("file_transfer not supported")

    async def upload_file(self, filename: str, data: bytes) -> None:
        raise NotImplementedError("file_transfer not supported")

    async def download_file(self, path: str) -> bytes:
        raise NotImplementedError("file_transfer not supported")

    async def print_history(self, limit: int = 20) -> list[HistoryEntry]:
        raise NotImplementedError("print_history not supported")

    async def set_speed_pct(self, pct: int) -> dict:
        raise NotImplementedError("temperature/speed control not supported")

    async def set_fans(self, part: int | None, aux: int | None, chamber: int | None) -> dict:
        raise NotImplementedError("fan control not supported")

    async def set_temperatures(
        self, nozzle: float | None, bed: float | None, chamber: float | None
    ) -> dict:
        raise NotImplementedError("temperature control not supported")

    async def set_light(self, on: bool) -> dict:
        raise NotImplementedError("light control not supported")

    async def enable_video_stream(self, enable: bool = True) -> str | None:
        """Returns MJPEG URL when enabled."""
        raise NotImplementedError("video_stream not supported")

    async def test_connection(self) -> dict:
        """Connection test used by the settings UI. Never raises."""
        return {"ok": self.connected}


class AdapterError(RuntimeError):
    pass