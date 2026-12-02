"""Python process-lane adapter (``RemoteAppContext`` & ``run_python_worker``).

Allows existing Python ``AppLifecycle`` / ``luvatrix.app.App`` applications to
execute unchanged inside an out-of-process IPC v3 worker launched by
``ProcessLifecycleClient`` (e.g. via ``luvatrix run-worker <app_dir>``).

This module intentionally avoids eager imports of ``torch``, ``numpy``,
``luvatrix_core.accel``, and ``window_matrix`` so worker startup stays fast and
torch-free when rendering through the scene graph or lightweight matrix ops.
"""
from __future__ import annotations

import base64
from collections import deque
from dataclasses import dataclass, replace
import hashlib
import io
import logging
from pathlib import Path
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Mapping

from .coordinates import CoordinateFrameRegistry, PRESET_SCREEN_TL
from .hdi_thread import HDIEvent
from .process_ipc import (
    IPC_PROTOCOL_V2,
    IPC_PROTOCOL_V3,
    IpcProtocolError,
    IpcRpcError,
    IpcValidationError,
    decode_message,
    deserialize_hdi_event,
    deserialize_sensor_sample,
    encode_message,
    serialize_scene_node,
    validate_envelope,
)
from .scene_graph import (
    Camera3DNode,
    CircleNode,
    ClearNode,
    CpuLayerNode,
    Cube3DNode,
    Cuboid3DNode,
    DotGrid3DNode,
    DotPlane3DNode,
    GroundPlane3DNode,
    Horizon3DNode,
    Image3DNode,
    ImageNode,
    InfiniteDotPlane3DNode,
    InfiniteGrid3DNode,
    InfiniteGround3DNode,
    Line3DNode,
    Model3DNode,
    RectNode,
    RoundedCuboid3DNode,
    RoundedRectNode,
    SceneBlitEvent,
    SceneFrame,
    SceneNode,
    ShaderKind,
    ShaderRectNode,
    Sphere3DNode,
    Text3DNode,
    TextNode,
)
from .sensor_manager import SensorSample

if TYPE_CHECKING:
    from .app_runtime import AppManifest, AppUIRenderer

LOGGER = logging.getLogger(__name__)

_ASSET_CHUNK_BYTES = 256 * 1024


@dataclass(frozen=True)
class RemoteBlitEvent:
    """Lightweight blit-event return value compatible with ``CallBlitEvent``."""

    event_id: int
    revision: int
    ts_ns: int
    dirty_rect: tuple[int, int, int, int] | None = None
    transform_only: bool = False
    viewport: Any | None = None


class _RemoteRgbaBuffer:
    """Pure-Python uint8 (H, W, 4) RGBA buffer so matrix snapshots stay torch-free."""

    __slots__ = ("_data", "shape", "ndim", "dtype")

    def __init__(self, height: int, width: int, data: bytearray | None = None) -> None:
        h = max(1, int(height))
        w = max(1, int(width))
        expected = h * w * 4
        if data is None:
            buf = bytearray(expected)
        else:
            if len(data) != expected:
                raise ValueError(f"RGBA buffer length mismatch: got {len(data)}, expected {expected}")
            buf = bytearray(data)
        self._data = buf
        self.shape = (h, w, 4)
        self.ndim = 3
        self.dtype = "uint8"

    def tobytes(self) -> bytes:
        return bytes(self._data)

    def copy(self) -> "_RemoteRgbaBuffer":
        return _RemoteRgbaBuffer(self.shape[0], self.shape[1], bytearray(self._data))

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, tuple) and len(key) == 3 and all(isinstance(k, int) for k in key):
            y, x, c = key
            h, w, _ = self.shape
            if y < 0:
                y += h
            if x < 0:
                x += w
            if c < 0:
                c += 4
            return self._data[(y * w + x) * 4 + c]
        raise TypeError(f"unsupported index for _RemoteRgbaBuffer: {key!r}")


class _StdioTransport:
    """Thread-safe NDJSON transport over text or binary stdin/stdout streams."""

    def __init__(self, stdin: Any, stdout: Any) -> None:
        self._stdin = stdin
        self._stdout = stdout
        self._write_lock = threading.Lock()
        self._text_out = isinstance(stdout, io.TextIOBase) or hasattr(stdout, "encoding")

    def send(self, payload: Mapping[str, Any]) -> None:
        encoded = encode_message(payload)
        with self._write_lock:
            if self._text_out:
                self._stdout.write(encoded)
            else:
                self._stdout.write(encoded.encode("utf-8"))
            self._stdout.flush()

    def recv(self) -> dict[str, Any] | None:
        line = self._stdin.readline()
        if not line:
            return None
        return decode_message(line)


def _normalize_rgba_4(value: Any, label: str = "rgba") -> list[int]:
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        if len(raw) != 4:
            raise ValueError(f"{label} must have 4 channels, got {len(raw)}")
        return [int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3])]
    if hasattr(value, "_data") and hasattr(value, "shape"):
        raw = bytes(value._data)
        if len(raw) != 4:
            raise ValueError(f"{label} must have 4 channels, got {len(raw)}")
        return [int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3])]
    if hasattr(value, "detach"):
        flat = value.detach().cpu().reshape(-1).tolist()
    elif hasattr(value, "tolist"):
        nested = value.tolist()
        flat = _flatten_numbers(nested)
    elif isinstance(value, (list, tuple)):
        flat = _flatten_numbers(value)
    else:
        raise TypeError(f"unsupported RGBA value for {label}: {type(value)!r}")
    if len(flat) != 4:
        raise ValueError(f"{label} must have 4 elements, got {len(flat)}")
    out: list[int] = []
    for ch in flat:
        iv = int(ch)
        if iv < 0 or iv > 255:
            iv = max(0, min(255, iv))
        out.append(iv)
    return out


def _flatten_numbers(value: Any) -> list[int | float]:
    if isinstance(value, (list, tuple)):
        out: list[int | float] = []
        for item in value:
            out.extend(_flatten_numbers(item))
        return out
    return [value]


def _extract_rgba_bytes(
    buf: Any,
    *,
    expected_width: int | None = None,
    expected_height: int | None = None,
) -> tuple[bytes, int, int]:
    """Convert any RGBA array-like or bytes object into raw uint8 bytes + (w, h)."""
    if isinstance(buf, (bytes, bytearray, memoryview)):
        raw = bytes(buf)
        if expected_width is None or expected_height is None:
            raise ValueError("width and height are required when passing raw RGBA bytes")
        w = int(expected_width)
        h = int(expected_height)
        if len(raw) != w * h * 4:
            raise ValueError(f"RGBA byte length mismatch: got {len(raw)}, expected {w * h * 4}")
        return raw, w, h

    shape = getattr(buf, "shape", None)
    if shape is not None:
        dims = tuple(int(d) for d in shape)
        if len(dims) == 3 and dims[2] == 4:
            h, w = dims[0], dims[1]
        elif len(dims) == 2 and dims[1] == 4:
            if expected_width is not None and expected_height is not None and expected_width * expected_height == dims[0]:
                w, h = int(expected_width), int(expected_height)
            else:
                w, h = dims[0], 1
        else:
            raise ValueError(f"unsupported RGBA buffer shape: {dims!r}")

        if hasattr(buf, "_data") and getattr(buf, "dtype", "uint8") == "uint8":
            raw = bytes(buf._data)
        elif hasattr(buf, "detach"):
            tensor = buf.detach().cpu().contiguous()
            try:
                raw = tensor.numpy().astype("uint8", copy=False).tobytes()
            except Exception:  # noqa: BLE001
                raw = bytes(max(0, min(255, int(v))) for v in tensor.reshape(-1).tolist())
        elif hasattr(buf, "tobytes"):
            arr = buf
            dtype_name = getattr(getattr(arr, "dtype", None), "name", "")
            if dtype_name and dtype_name != "uint8" and hasattr(arr, "astype"):
                arr = arr.astype("uint8", copy=False)
            raw = bytes(arr.tobytes())
        elif hasattr(buf, "tolist"):
            flat = _flatten_numbers(buf.tolist())
            raw = bytes(max(0, min(255, int(v))) for v in flat)
        else:
            raise TypeError(f"cannot extract bytes from RGBA object of type {type(buf)!r}")

        if len(raw) != w * h * 4:
            raise ValueError(f"RGBA byte length mismatch: got {len(raw)}, expected {w * h * 4}")
        return raw, w, h

    if isinstance(buf, (list, tuple)):
        flat = _flatten_numbers(buf)
        if expected_width is None or expected_height is None:
            raise ValueError("width and height are required when passing nested RGBA sequences")
        w = int(expected_width)
        h = int(expected_height)
        if len(flat) != w * h * 4:
            raise ValueError(f"RGBA sequence length mismatch: got {len(flat)}, expected {w * h * 4}")
        return bytes(max(0, min(255, int(v))) for v in flat), w, h

    raise TypeError(f"unsupported RGBA buffer type: {type(buf)!r}")


def _is_uniform_rgba(raw: bytes) -> list[int] | None:
    if len(raw) < 4 or len(raw) % 4 != 0:
        return None
    pixel = raw[:4]
    if raw == pixel * (len(raw) // 4):
        return [pixel[0], pixel[1], pixel[2], pixel[3]]
    return None


class _RemoteMatrixProxy:
    """Matrix handle exposed as ``ctx.matrix`` on ``RemoteAppContext``."""

    def __init__(self, ctx: "RemoteAppContext", *, width: int, height: int) -> None:
        self._ctx = ctx
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.revision = 0

    def read_snapshot(self) -> _RemoteRgbaBuffer:
        return self._ctx.read_matrix_snapshot()

    def submit_write_batch(self, batch: Any) -> RemoteBlitEvent:
        return self._ctx.submit_write_batch(batch)

    def set_presentation_viewport(self, viewport: Any) -> RemoteBlitEvent:
        return self._ctx.set_matrix_viewport(
            x=int(viewport.x),
            y=int(viewport.y),
            width=int(viewport.width),
            height=int(viewport.height),
            wrap_x=bool(getattr(viewport, "wrap_x", False)),
            wrap_y=bool(getattr(viewport, "wrap_y", False)),
        )


class _RemoteHdiProxy:
    """HDI handle exposed as ``ctx.hdi`` on ``RemoteAppContext``."""

    def __init__(self, ctx: "RemoteAppContext") -> None:
        self._ctx = ctx

    def poll_events(self, max_events: int = 256) -> list[HDIEvent]:
        return self._ctx.poll_hdi_events(max_events=max_events)

    def consume_telemetry(self) -> dict[str, int]:
        return {}

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def collect_once(self) -> None:
        pass


class _RemoteSensorManagerProxy:
    """Sensor-manager handle exposed as ``ctx.sensor_manager`` on ``RemoteAppContext``."""

    def __init__(self, ctx: "RemoteAppContext") -> None:
        self._ctx = ctx

    def enabled_sensors(self) -> list[str]:
        mapping = {
            "sensor.thermal": ("thermal.temperature",),
            "sensor.power": ("power.voltage_current",),
            "sensor.motion": ("sensor.motion",),
            "sensor.camera": ("camera.permission", "camera.device"),
            "sensor.display": ("display.refresh",),
            "sensor.microphone": ("microphone.device",),
            "sensor.speaker": ("speaker.device",),
        }
        names: set[str] = set()
        for cap in self._ctx.granted_capabilities:
            if cap in mapping:
                names.update(mapping[cap])
            elif cap.startswith("sensor.") and cap not in {"sensor.*", "sensor.high_precision"}:
                suffix = cap.removeprefix("sensor.")
                if "." in suffix:
                    names.add(suffix)
        return sorted(names)

    def read_sensor(self, sensor_type: str) -> SensorSample:
        return self._ctx.read_sensor(sensor_type)

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


class RemoteAppContext:
    """``AppContext``-compatible IPC v3 client proxy for Python process-lane apps."""

    def __init__(
        self,
        *,
        transport: _StdioTransport,
        app_id: str = "",
        protocol_version: str = "3",
        wire_version: int = IPC_PROTOCOL_V3,
        matrix_width: int = 1,
        matrix_height: int = 1,
        logical_width_px: float | None = None,
        logical_height_px: float | None = None,
        backing_scale: float = 1.0,
        default_coordinate_frame: str = PRESET_SCREEN_TL,
        supports_scene_graph: bool = True,
        render_preferred: str = "auto",
        granted_capabilities: set[str] | list[str] | tuple[str, ...] = (),
        native_controls_available: bool = False,
        native_control_capabilities: tuple[str, ...] = (),
        mcp_enabled: bool = False,
        mcp_allow: tuple[str, ...] = (),
        app_manifest: AppManifest | None = None,
    ) -> None:
        self._transport = transport
        self.app_id = str(app_id)
        self.protocol_version = str(protocol_version)
        self.wire_version = int(wire_version)
        self.granted_capabilities: set[str] = set(str(c) for c in granted_capabilities)
        self.logical_width_px: float = float(matrix_width if logical_width_px is None else logical_width_px)
        self.logical_height_px: float = float(matrix_height if logical_height_px is None else logical_height_px)
        self._backing_scale: float = max(0.05, float(backing_scale))
        self._backing_scale_provider: Callable[[], float] | None = None
        self._text_measure_provider: Callable[[str, float, str | None], float] | None = None
        self._supports_scene_graph: bool = bool(supports_scene_graph)
        self._render_preferred: str = str(render_preferred)
        self._native_controls_available: bool = bool(native_controls_available)
        self._native_control_capabilities: tuple[str, ...] = tuple(native_control_capabilities)
        self._mcp_enabled: bool = bool(mcp_enabled)
        self._mcp_allow: tuple[str, ...] = tuple(mcp_allow)
        self._render_permitted: bool = True

        self._host_default_coordinate_frame: str = str(default_coordinate_frame or PRESET_SCREEN_TL)
        self._coord_width: int = max(1, int(round(self.logical_width_px)))
        self._coord_height: int = max(1, int(round(self.logical_height_px)))
        self.coordinate_frames = CoordinateFrameRegistry(
            width=self._coord_width,
            height=self._coord_height,
            default_frame=self._host_default_coordinate_frame,
        )

        if app_manifest is not None and self._render_preferred in {"scene", "matrix"}:
            self.app_manifest: AppManifest | None = replace(app_manifest, render_preferred=self._render_preferred)
        else:
            self.app_manifest = app_manifest

        self.matrix = _RemoteMatrixProxy(self, width=matrix_width, height=matrix_height)
        self.hdi = _RemoteHdiProxy(self)
        self.sensor_manager = _RemoteSensorManagerProxy(self)
        self.scene_buffer: Any = None
        self.security_audit_logger: Callable[[dict[str, object]], None] | None = None
        self.runtime_telemetry_provider: Callable[[], dict[str, object]] | None = None

        self._hdi_queue: deque[HDIEvent] = deque()
        self._control_events: deque[dict[str, Any]] = deque()
        self._desktop_events: deque[dict[str, Any]] = deque()
        self._pending_host_messages: deque[dict[str, Any]] = deque()

        self._scene_nodes: list[SceneNode] | None = None
        self._scene_started_ns: int = 0
        self._scene_quality_tier: int = 0
        self._scene_presentation_mode: str | None = None
        self._scene_content_offset: tuple[float, float] = (0.0, 0.0)
        self._scene_retained: bool = False
        self._scene_revision: int = 0

        self._ui_renderer: AppUIRenderer | None = None
        self._ui_display: Any = None
        self._ui_components: list[Any] = []
        self._ui_dirty_rects: list[tuple[int, int, int, int]] | None = None
        self._ui_scroll_shift: tuple[int, int] | None = None
        self._ui_clear_color: tuple[int, int, int, int] = (0, 0, 0, 255)
        self._last_ui_copy_telemetry: dict[str, int] = {}

        self._uploaded_assets: dict[str, str] = {}
        self._rpc_counter: int = 0
        self._blit_event_id: int = 0
        self._frames_submitted: int = 0
        self._ticks_received: int = 0
        self._continuous_render: bool = True
        self._continuous_render_explicit: bool = False
        self._pending_invalidate: bool = False

    @classmethod
    def from_host_hello(
        cls,
        hello: Mapping[str, Any],
        *,
        transport: _StdioTransport,
        app_manifest: AppManifest | None = None,
    ) -> "RemoteAppContext":
        matrix_info = hello.get("matrix") if isinstance(hello.get("matrix"), Mapping) else {}
        display_info = hello.get("display") if isinstance(hello.get("display"), Mapping) else {}
        render_info = hello.get("render") if isinstance(hello.get("render"), Mapping) else {}
        controls_info = hello.get("native_controls") if isinstance(hello.get("native_controls"), Mapping) else {}
        mcp_info = hello.get("mcp") if isinstance(hello.get("mcp"), Mapping) else {}

        matrix_w = int(display_info.get("matrix_width", matrix_info.get("width", 1)))
        matrix_h = int(display_info.get("matrix_height", matrix_info.get("height", 1)))
        logical_w = float(display_info.get("logical_width", matrix_w))
        logical_h = float(display_info.get("logical_height", matrix_h))
        backing_scale = float(display_info.get("backing_scale", 1.0))
        default_frame = str(display_info.get("default_coordinate_frame", PRESET_SCREEN_TL))
        supports_scene = bool(render_info.get("supports_scene_graph", False))
        preferred = str(render_info.get("preferred", "auto"))
        wire_v = int(hello.get("v", IPC_PROTOCOL_V3 if str(hello.get("protocol_version")) == "3" else IPC_PROTOCOL_V2))

        raw_caps = hello.get("capabilities", [])
        caps = set(str(c) for c in raw_caps) if isinstance(raw_caps, (list, tuple, set)) else set()
        raw_ctrl_caps = controls_info.get("capabilities", [])
        ctrl_caps = tuple(str(c) for c in raw_ctrl_caps) if isinstance(raw_ctrl_caps, (list, tuple)) else ()
        raw_mcp_allow = mcp_info.get("allow", [])
        mcp_allow = tuple(str(a) for a in raw_mcp_allow) if isinstance(raw_mcp_allow, (list, tuple)) else ()

        return cls(
            transport=transport,
            app_id=str(hello.get("app_id", "")),
            protocol_version=str(hello.get("protocol_version", "3")),
            wire_version=wire_v,
            matrix_width=matrix_w,
            matrix_height=matrix_h,
            logical_width_px=logical_w,
            logical_height_px=logical_h,
            backing_scale=backing_scale,
            default_coordinate_frame=default_frame,
            supports_scene_graph=supports_scene,
            render_preferred=preferred,
            granted_capabilities=caps,
            native_controls_available=bool(controls_info.get("available", False)),
            native_control_capabilities=ctrl_caps,
            mcp_enabled=bool(mcp_info.get("enabled", False)),
            mcp_allow=mcp_allow,
            app_manifest=app_manifest,
        )

    # ── Host tick ingestion & message queue ───────────────────────────────────

    def _apply_host_tick(self, tick: Mapping[str, Any]) -> float:
        self._ticks_received += 1
        dt = float(max(0.0, float(tick.get("dt", 0.0))))
        self._render_permitted = bool(tick.get("render_permitted", True))
        display = tick.get("display")
        if isinstance(display, Mapping):
            if "logical_width" in display and display["logical_width"] is not None:
                self.logical_width_px = float(display["logical_width"])
            if "logical_height" in display and display["logical_height"] is not None:
                self.logical_height_px = float(display["logical_height"])
            if "backing_scale" in display and display["backing_scale"] is not None:
                self._backing_scale = max(0.05, float(display["backing_scale"]))
            # Keep coordinate frame dimensions aligned on live window resize
            cur_w = max(1, int(round(self.logical_width_px)))
            cur_h = max(1, int(round(self.logical_height_px)))
            if self._coord_width != cur_w or self._coord_height != cur_h:
                default_frame = self.coordinate_frames.default_frame
                self._coord_width = cur_w
                self._coord_height = cur_h
                self.coordinate_frames = CoordinateFrameRegistry(
                    width=cur_w,
                    height=cur_h,
                    default_frame=default_frame,
                )

        for raw_ev in tick.get("hdi_events", ()):
            self._hdi_queue.append(deserialize_hdi_event(raw_ev))
        for raw_ctrl in tick.get("control_events", ()):
            if isinstance(raw_ctrl, Mapping):
                self._control_events.append(dict(raw_ctrl))
        for raw_desk in tick.get("desktop_events", ()):
            if isinstance(raw_desk, Mapping):
                self._desktop_events.append(dict(raw_desk))
        return dt

    def _next_host_message(self) -> dict[str, Any] | None:
        if self._pending_host_messages:
            return self._pending_host_messages.popleft()
        return self._transport.recv()

    def _send(self, payload: Mapping[str, Any]) -> None:
        self._transport.send(payload)

    # ── Display, capability & coordinate-frame properties ────────────────────

    @property
    def display_width_px(self) -> float:
        return float(self.logical_width_px)

    @property
    def display_height_px(self) -> float:
        return float(self.logical_height_px)

    @property
    def backing_scale(self) -> float:
        if self._backing_scale_provider is not None:
            try:
                return max(0.05, float(self._backing_scale_provider()))
            except Exception:  # noqa: BLE001
                return self._backing_scale
        return self._backing_scale

    def set_backing_scale_provider(self, provider: Callable[[], float] | None) -> None:
        self._backing_scale_provider = provider

    def measure_text(
        self,
        text: str,
        *,
        font_size_px: float,
        font_family: str | None = None,
    ) -> float:
        if not text:
            return 0.0
        if self._text_measure_provider is not None:
            try:
                return max(0.0, float(self._text_measure_provider(text, float(font_size_px), font_family)))
            except Exception:  # noqa: BLE001
                pass
        try:
            from luvatrix_core.core import font_fallback as ff

            chain = ff.get_font_chain(font_family or "Helvetica Neue", float(font_size_px))
            return max(0.0, float(ff.measure_runs(ff.split_runs(chain, text))[0]))
        except Exception:  # noqa: BLE001
            return max(0.0, float(len(text)) * float(font_size_px) * 0.5)

    def set_text_measure_provider(self, provider: Callable[[str, float, str | None], float] | None) -> None:
        self._text_measure_provider = provider

    @property
    def render_permitted(self) -> bool:
        return bool(self._render_permitted)

    def set_render_permitted(self, permitted: bool) -> None:
        self._render_permitted = bool(permitted)

    @property
    def supports_scene_graph(self) -> bool:
        return bool(self._supports_scene_graph)

    @property
    def continuous_render(self) -> bool:
        return bool(self._continuous_render)

    def has_capability(self, capability: str) -> bool:
        return capability in self.granted_capabilities

    def _require_capability(self, capability: str) -> None:
        if capability not in self.granted_capabilities:
            raise PermissionError(f"missing capability: {capability}")

    @property
    def default_coordinate_frame(self) -> str:
        return self.coordinate_frames.default_frame

    def set_default_coordinate_frame(self, frame_name: str) -> None:
        self.coordinate_frames.set_default_frame(frame_name)

    def define_coordinate_frame(
        self,
        name: str,
        origin: tuple[float, float],
        basis_x: tuple[float, float],
        basis_y: tuple[float, float],
    ) -> None:
        self.coordinate_frames.define_frame(name=name, origin=origin, basis_x=basis_x, basis_y=basis_y)

    def to_render_coords(self, x: float, y: float, frame: str | None = None) -> tuple[float, float]:
        return self.coordinate_frames.to_render_coords((float(x), float(y)), frame=frame)

    def from_render_coords(self, x: float, y: float, frame: str | None = None) -> tuple[float, float]:
        return self.coordinate_frames.from_render_coords((float(x), float(y)), frame=frame)

    def runtime_telemetry(self) -> dict[str, object]:
        if self.runtime_telemetry_provider is not None:
            payload = self.runtime_telemetry_provider()
            if isinstance(payload, dict):
                return payload
        return {
            "app_loop_ticks": int(self._ticks_received),
            "frames_presented": int(self._frames_submitted),
        }

    def has_presented_frame(self) -> bool:
        return self._frames_submitted > 0

    def consume_hdi_telemetry(self) -> dict[str, int]:
        return {}

    def consume_ui_copy_telemetry(self) -> dict[str, int]:
        payload = dict(self._last_ui_copy_telemetry)
        self._last_ui_copy_telemetry = {}
        return payload

    # ── Pacing, invalidation & window configuration ──────────────────────────

    def set_continuous_render(self, enabled: bool) -> None:
        self._continuous_render = bool(enabled)
        self._continuous_render_explicit = True
        self._send(
            {
                "v": IPC_PROTOCOL_V3,
                "type": "app.set_continuous_render",
                "enabled": self._continuous_render,
            }
        )

    def invalidate(self, reason: str | None = None) -> None:
        self._pending_invalidate = True
        msg: dict[str, Any] = {"v": IPC_PROTOCOL_V3, "type": "app.invalidate"}
        if reason is not None:
            msg["reason"] = str(reason)
        self._send(msg)

    def _consume_pending_invalidate(self) -> bool:
        val = self._pending_invalidate
        self._pending_invalidate = False
        return val

    def configure_window(
        self,
        *,
        title: str | None = None,
        min_size: tuple[float, float] | None = None,
        max_size: tuple[float, float] | None = None,
        cursor: str | None = None,
        dock_badge: str | None = None,
        titlebar_style: str | None = None,
        **extra: Any,
    ) -> None:
        msg: dict[str, Any] = {"v": IPC_PROTOCOL_V3, "type": "window.configure"}
        if title is not None:
            msg["title"] = str(title)
        if min_size is not None:
            msg["min_size"] = [float(min_size[0]), float(min_size[1])]
        if max_size is not None:
            msg["max_size"] = [float(max_size[0]), float(max_size[1])]
        if cursor is not None:
            msg["cursor"] = str(cursor)
        if dock_badge is not None:
            msg["dock_badge"] = str(dock_badge)
        if titlebar_style is not None:
            msg["titlebar_style"] = str(titlebar_style)
        for key, value in extra.items():
            if key not in {"v", "type"}:
                msg[key] = value
        self._send(msg)

    def publish_mcp_state(self, state: Mapping[str, Any]) -> None:
        self._send({"v": IPC_PROTOCOL_V3, "type": "app.mcp_state_update", "state": dict(state)})

    # ── HDI, control & desktop events ────────────────────────────────────────

    def poll_hdi_events(self, max_events: int = 256, frame: str | None = None) -> list[HDIEvent]:
        if max_events <= 0:
            raise ValueError("max_events must be > 0")
        drained: list[HDIEvent] = []
        while self._hdi_queue and len(drained) < max_events:
            drained.append(self._hdi_queue.popleft())
        return [self._transform_hdi_event(ev, frame=frame) for ev in drained]

    def poll_control_events(self, max_events: int | None = None) -> list[dict[str, Any]]:
        drained: list[dict[str, Any]] = []
        while self._control_events and (max_events is None or len(drained) < max_events):
            drained.append(self._control_events.popleft())
        return drained

    def poll_desktop_events(self, max_events: int | None = None) -> list[dict[str, Any]]:
        drained: list[dict[str, Any]] = []
        while self._desktop_events and (max_events is None or len(drained) < max_events):
            drained.append(self._desktop_events.popleft())
        return drained

    def _transform_hdi_event(self, event: HDIEvent, frame: str | None) -> HDIEvent:
        target_frame = self.coordinate_frames.default_frame if frame is None else frame
        if target_frame == self._host_default_coordinate_frame:
            return event
        if event.payload is None or not isinstance(event.payload, dict):
            return event
        payload = dict(event.payload)
        if "x" in payload and "y" in payload:
            try:
                rx, ry = self.coordinate_frames.to_render_coords(
                    (float(payload["x"]), float(payload["y"])),
                    frame=self._host_default_coordinate_frame,
                )
                tx, ty = self.coordinate_frames.from_render_coords((rx, ry), frame=target_frame)
                payload["x"] = tx
                payload["y"] = ty
            except (TypeError, ValueError):
                return event
        if "delta_x" in payload and "delta_y" in payload:
            try:
                tdx, tdy = self.coordinate_frames.transform_vector(
                    (float(payload["delta_x"]), float(payload["delta_y"])),
                    from_frame=self._host_default_coordinate_frame,
                    to_frame=target_frame,
                )
                payload["delta_x"] = tdx
                payload["delta_y"] = tdy
            except (TypeError, ValueError):
                return event
        if "centroid_x" in payload and "centroid_y" in payload:
            try:
                rx, ry = self.coordinate_frames.to_render_coords(
                    (float(payload["centroid_x"]), float(payload["centroid_y"])),
                    frame=self._host_default_coordinate_frame,
                )
                tx, ty = self.coordinate_frames.from_render_coords((rx, ry), frame=target_frame)
                payload["centroid_x"] = tx
                payload["centroid_y"] = ty
            except (TypeError, ValueError):
                return event
        if "translation_x" in payload and "translation_y" in payload:
            try:
                tdx, tdy = self.coordinate_frames.transform_vector(
                    (float(payload["translation_x"]), float(payload["translation_y"])),
                    from_frame=self._host_default_coordinate_frame,
                    to_frame=target_frame,
                )
                payload["translation_x"] = tdx
                payload["translation_y"] = tdy
            except (TypeError, ValueError):
                return event
        return HDIEvent(
            event_id=event.event_id,
            ts_ns=event.ts_ns,
            window_id=event.window_id,
            device=event.device,
            event_type=event.event_type,
            status=event.status,
            payload=payload,
        )

    # ── Host RPCs & Sensors ──────────────────────────────────────────────────

    def _allocate_req_id(self) -> str:
        self._rpc_counter += 1
        return f"py-{self._rpc_counter}"

    def rpc_raw(self, method: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Invoke a host RPC and return the validated ``host.rpc_response`` wire envelope."""
        if not isinstance(method, str) or not method.strip():
            raise ValueError("rpc method must be a non-empty string")
        req_id = self._allocate_req_id()
        self._send(
            {
                "v": IPC_PROTOCOL_V3,
                "type": "app.rpc_request",
                "req_id": req_id,
                "method": method,
                "params": dict(params or {}),
            }
        )
        while True:
            incoming = self._transport.recv()
            if incoming is None:
                raise IpcProtocolError(f"host stream closed while awaiting rpc response for {method!r} ({req_id})")
            validated = validate_envelope(incoming, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
            if validated["type"] == "host.rpc_response" and validated["req_id"] == req_id:
                return validated
            # Preserve any interleaved host messages (e.g. host.mcp_call, host.tick, host.stop)
            self._pending_host_messages.append(validated)
            if validated["type"] == "host.stop":
                raise IpcProtocolError(f"received host.stop while awaiting rpc response for {method!r} ({req_id})")

    def rpc(self, method: str, params: Mapping[str, Any] | None = None) -> Any:
        """Invoke a host RPC (storage, secrets, desktop, fs, net, mcp, ai, etc.) and return its result."""
        response = self.rpc_raw(method, params)
        if response.get("ok") is True and response.get("status") == "OK":
            return response.get("result")
        status = response.get("status", "ERROR")
        err = response.get("error") if isinstance(response.get("error"), Mapping) else {}
        raise IpcRpcError(
            code=str(err.get("code", "CAPABILITY_DENIED" if status == "DENIED" else "RPC_ERROR")),
            message=str(err.get("message", f"host rpc {method!r} failed with status {status}")),
            status="DENIED" if status == "DENIED" else "ERROR",
            capability=err.get("capability") if isinstance(err.get("capability"), str) else None,
            details=err.get("details") if isinstance(err.get("details"), dict) else None,
        )

    def read_sensor(self, sensor_type: str) -> SensorSample:
        response = self.rpc_raw("sensor.read", {"sensor_type": str(sensor_type)})
        result = response.get("result")
        if isinstance(result, Mapping):
            return deserialize_sensor_sample(result)
        status = response.get("status")
        if status == "DENIED":
            return SensorSample(
                sample_id=0,
                ts_ns=time.time_ns(),
                sensor_type=str(sensor_type),
                status="DENIED",
                value=None,
                unit=None,
            )
        err = response.get("error") if isinstance(response.get("error"), Mapping) else {}
        raise IpcRpcError(
            code=str(err.get("code", "SENSOR_ERROR")),
            message=str(err.get("message", f"sensor.read failed for {sensor_type!r}")),
            status="ERROR",
        )

    # ── Matrix writes ────────────────────────────────────────────────────────

    def read_matrix_snapshot(self) -> _RemoteRgbaBuffer:
        return _RemoteRgbaBuffer(self.matrix.height, self.matrix.width)

    def _next_blit_event(
        self,
        *,
        dirty_rect: tuple[int, int, int, int] | None = None,
        transform_only: bool = False,
        viewport: Any | None = None,
    ) -> RemoteBlitEvent:
        self._blit_event_id += 1
        if not transform_only:
            self.matrix.revision += 1
            self._frames_submitted += 1
        return RemoteBlitEvent(
            event_id=self._blit_event_id,
            revision=self.matrix.revision,
            ts_ns=time.time_ns(),
            dirty_rect=dirty_rect,
            transform_only=transform_only,
            viewport=viewport,
        )

    def solid_fill(self, rgba: tuple[int, int, int, int] | list[int]) -> RemoteBlitEvent:
        self._require_capability("window.write")
        channels = _normalize_rgba_4(rgba, "solid_fill.rgba")
        self._send(
            {
                "v": IPC_PROTOCOL_V3,
                "type": "matrix.submit",
                "ops": [{"op": "solid_fill", "rgba": channels}],
            }
        )
        return self._next_blit_event()

    def submit_rgba(
        self,
        rgba_buffer: Any,
        *,
        x: int = 0,
        y: int = 0,
        width: int | None = None,
        height: int | None = None,
    ) -> RemoteBlitEvent:
        self._require_capability("window.write")
        raw, w, h = _extract_rgba_bytes(
            rgba_buffer,
            expected_width=self.matrix.width if width is None else int(width),
            expected_height=self.matrix.height if height is None else int(height),
        )
        xi = int(x)
        yi = int(y)
        uniform = _is_uniform_rgba(raw) if (xi == 0 and yi == 0 and w == self.matrix.width and h == self.matrix.height) else None
        if uniform is not None:
            op: dict[str, Any] = {"op": "solid_fill", "rgba": uniform}
            dirty: tuple[int, int, int, int] | None = None
        else:
            op = {
                "op": "replace_rect",
                "x": xi,
                "y": yi,
                "width": w,
                "height": h,
                "rgba_b64": base64.b64encode(raw).decode("ascii"),
            }
            dirty = (xi, yi, w, h)
        self._send({"v": IPC_PROTOCOL_V3, "type": "matrix.submit", "ops": [op]})
        return self._next_blit_event(dirty_rect=dirty)

    def submit_write_batch(self, batch: Any) -> RemoteBlitEvent:
        self._require_capability("window.write")
        operations = getattr(batch, "operations", None)
        if not operations:
            raise ValueError("write batch must include at least one operation")
        wire_ops: list[dict[str, Any]] = []
        for op in operations:
            wire_ops.append(self._serialize_matrix_write_op(op))
        self._send({"v": IPC_PROTOCOL_V3, "type": "matrix.submit", "ops": wire_ops})
        return self._next_blit_event()

    def _serialize_matrix_write_op(self, op: Any) -> dict[str, Any]:
        op_type = type(op).__name__
        if op_type == "FullRewrite" or hasattr(op, "tensor_h_w_4"):
            raw, w, h = _extract_rgba_bytes(
                op.tensor_h_w_4,
                expected_width=self.matrix.width,
                expected_height=self.matrix.height,
            )
            uniform = _is_uniform_rgba(raw) if (w == self.matrix.width and h == self.matrix.height) else None
            if uniform is not None:
                return {"op": "solid_fill", "rgba": uniform}
            return {
                "op": "replace_rect",
                "x": 0,
                "y": 0,
                "width": w,
                "height": h,
                "rgba_b64": base64.b64encode(raw).decode("ascii"),
            }
        if op_type == "ReplaceRect" or hasattr(op, "rect_h_w_4"):
            w = int(op.width)
            h = int(op.height)
            raw, _, _ = _extract_rgba_bytes(op.rect_h_w_4, expected_width=w, expected_height=h)
            return {
                "op": "replace_rect",
                "x": int(op.x),
                "y": int(op.y),
                "width": w,
                "height": h,
                "rgba_b64": base64.b64encode(raw).decode("ascii"),
            }
        if op_type == "ReplaceRow" or (hasattr(op, "row_w_4") and op_type != "PushRow"):
            raw, w, _ = _extract_rgba_bytes(op.row_w_4, expected_width=self.matrix.width, expected_height=1)
            return {
                "op": "replace_rect",
                "x": 0,
                "y": int(op.index),
                "width": w,
                "height": 1,
                "rgba_b64": base64.b64encode(raw).decode("ascii"),
            }
        if op_type == "ReplaceColumn" or (hasattr(op, "column_h_4") and op_type != "PushColumn"):
            raw, _, h = _extract_rgba_bytes(op.column_h_4, expected_width=1, expected_height=self.matrix.height)
            return {
                "op": "replace_rect",
                "x": int(op.index),
                "y": 0,
                "width": 1,
                "height": h,
                "rgba_b64": base64.b64encode(raw).decode("ascii"),
            }
        if op_type == "ShiftFrame" or (hasattr(op, "dx") and hasattr(op, "dy") and hasattr(op, "fill_rgba_4")):
            return {
                "op": "shift_frame",
                "dx": int(op.dx),
                "dy": int(op.dy),
                "fill_rgba": _normalize_rgba_4(op.fill_rgba_4, "shift_frame.fill_rgba"),
            }
        raise IpcValidationError(f"unsupported matrix write op for IPC v3: {op_type!r}")

    def set_matrix_viewport(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        *,
        wrap_x: bool = False,
        wrap_y: bool = False,
    ) -> RemoteBlitEvent:
        self._require_capability("window.write")
        self._send(
            {
                "v": IPC_PROTOCOL_V3,
                "type": "matrix.submit",
                "ops": [
                    {
                        "op": "set_viewport",
                        "x": int(x),
                        "y": int(y),
                        "width": int(width),
                        "height": int(height),
                        "wrap_x": bool(wrap_x),
                        "wrap_y": bool(wrap_y),
                    }
                ],
            }
        )
        return self._next_blit_event(dirty_rect=(0, 0, 0, 0), transform_only=True)

    # ── UI Frame fallback (for App.frame() when scene graph is disabled) ─────

    def begin_ui_frame(
        self,
        renderer: AppUIRenderer,
        *,
        content_width_px: float | None = None,
        content_height_px: float | None = None,
        clear_color: tuple[int, int, int, int] = (0, 0, 0, 255),
        dirty_rects: list[tuple[int, int, int, int]] | None = None,
        scroll_shift: tuple[int, int] | None = None,
    ) -> None:
        from luvatrix_ui.component_schema import DisplayableArea

        if self._ui_renderer is not None:
            raise RuntimeError("ui frame is already active")
        width = float(self.display_width_px if content_width_px is None else content_width_px)
        height = float(self.display_height_px if content_height_px is None else content_height_px)
        self._ui_display = DisplayableArea(
            content_width_px=width,
            content_height_px=height,
            viewport_width_px=float(self.matrix.width),
            viewport_height_px=float(self.matrix.height),
        )
        self._ui_renderer = renderer
        self._ui_components = []
        self._ui_dirty_rects = dirty_rects
        self._ui_scroll_shift = scroll_shift
        self._ui_clear_color = (
            int(clear_color[0]),
            int(clear_color[1]),
            int(clear_color[2]),
            int(clear_color[3]),
        )
        renderer.begin_frame(self._ui_display, clear_color)

    def mount_component(self, component: Any) -> None:
        if self._ui_renderer is None or self._ui_display is None:
            raise RuntimeError("ui frame is not active; call begin_ui_frame first")
        self._ui_components.append(component)

    def finalize_ui_frame(self) -> RemoteBlitEvent:
        from luvatrix_ui.controls.stained_glass_button import (
            StainedGlassButtonComponent,
            StainedGlassButtonRenderBatch,
        )
        from luvatrix_ui.controls.svg_component import SVGComponent
        from luvatrix_ui.controls.svg_renderer import SVGRenderBatch
        from luvatrix_ui.text.component import TextComponent
        from luvatrix_ui.text.renderer import TextRenderBatch

        if self._ui_renderer is None or self._ui_display is None:
            raise RuntimeError("ui frame is not active; call begin_ui_frame first")
        renderer = self._ui_renderer
        display = self._ui_display
        components = list(self._ui_components)
        try:
            for component in components:
                if isinstance(component, TextComponent):
                    command, _ = component.layout(renderer, display, transformer=self.coordinate_frames)
                    renderer.draw_text_batch(TextRenderBatch(commands=(command,)))
                    continue
                if isinstance(component, SVGComponent):
                    command, _ = component.layout()
                    renderer.draw_svg_batch(SVGRenderBatch(commands=(command,)))
                    continue
                if isinstance(component, StainedGlassButtonComponent):
                    command, _ = component.layout()
                    renderer.draw_stained_glass_button_batch(StainedGlassButtonRenderBatch(commands=(command,)))
                    continue
                raise NotImplementedError(f"unsupported component type for ui frame: {type(component)!r}")
            frame = renderer.end_frame()
            return self.submit_rgba(frame, x=0, y=0, width=self.matrix.width, height=self.matrix.height)
        finally:
            self._ui_renderer = None
            self._ui_display = None
            self._ui_components = []
            self._ui_dirty_rects = None
            self._ui_scroll_shift = None

    # ── Assets & Scene Graph ─────────────────────────────────────────────────

    def upload_asset(
        self,
        image_id: str,
        rgba_bytes: bytes,
        *,
        width: int,
        height: int,
        chunk_size: int = _ASSET_CHUNK_BYTES,
    ) -> str:
        raw = bytes(rgba_bytes)
        w = int(width)
        h = int(height)
        if len(raw) != w * h * 4:
            raise ValueError(f"asset {image_id!r} RGBA byte length {len(raw)} != expected {w * h * 4}")
        digest = hashlib.sha256(raw).hexdigest()
        size = max(1, int(chunk_size))
        chunks = [raw[i : i + size] for i in range(0, len(raw), size)] or [b""]
        total = len(chunks)
        for idx, chunk in enumerate(chunks):
            self._send(
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "asset.upload",
                    "image_id": str(image_id),
                    "width": w,
                    "height": h,
                    "format": "rgba8",
                    "chunk_index": idx,
                    "total_chunks": total,
                    "data_b64": base64.b64encode(chunk).decode("ascii"),
                    "sha256": digest,
                }
            )
        self._uploaded_assets[str(image_id)] = digest
        return digest

    def _serialize_scene_nodes_with_assets(
        self,
        nodes: tuple[SceneNode, ...] | list[SceneNode],
    ) -> tuple[list[int] | None, list[dict[str, Any]]]:
        clear_rgba: list[int] | None = None
        start_idx = 0
        if nodes and isinstance(nodes[0], ClearNode):
            clear_rgba = list(nodes[0].color_rgba)
            start_idx = 1

        wire_nodes: list[dict[str, Any]] = []
        for node in nodes[start_idx:]:
            if isinstance(node, ImageNode):
                if node.rgba is not None:
                    raw, img_w, img_h = _extract_rgba_bytes(
                        node.rgba,
                        expected_width=max(1, int(round(node.width))),
                        expected_height=max(1, int(round(node.height))),
                    )
                    digest = hashlib.sha256(raw).hexdigest()
                    if self._uploaded_assets.get(node.image_id) != digest:
                        self.upload_asset(node.image_id, raw, width=img_w, height=img_h)
                wire_nodes.append(serialize_scene_node(node))
            elif isinstance(node, CpuLayerNode):
                raw, img_w, img_h = _extract_rgba_bytes(
                    node.rgba,
                    expected_width=max(1, int(round(node.width))),
                    expected_height=max(1, int(round(node.height))),
                )
                digest = hashlib.sha256(raw).hexdigest()
                image_id = f"cpu_layer_{digest[:16]}"
                if self._uploaded_assets.get(image_id) != digest:
                    self.upload_asset(image_id, raw, width=img_w, height=img_h)
                wire_nodes.append(
                    {
                        "type": "CpuLayerNode",
                        "image_id": image_id,
                        "x": float(node.x),
                        "y": float(node.y),
                        "width": float(node.width),
                        "height": float(node.height),
                        "z_index": int(node.z_index),
                    }
                )
            else:
                wire_nodes.append(serialize_scene_node(node))
        return clear_rgba, wire_nodes

    def _emit_scene_submit(
        self,
        *,
        nodes: tuple[SceneNode, ...] | list[SceneNode],
        retained: bool,
        content_offset: tuple[float, float],
        presentation_mode: str | None,
        adaptive_quality_tier: int,
    ) -> SceneBlitEvent:
        clear_rgba, wire_nodes = self._serialize_scene_nodes_with_assets(nodes)
        payload: dict[str, Any] = {
            "v": IPC_PROTOCOL_V3,
            "type": "scene.submit",
            "retained": bool(retained),
            "content_offset": [float(content_offset[0]), float(content_offset[1])],
            "adaptive_quality_tier": int(adaptive_quality_tier),
            "nodes": wire_nodes,
        }
        if clear_rgba is not None:
            payload["clear_rgba"] = clear_rgba
        if presentation_mode is not None:
            payload["presentation_mode"] = str(presentation_mode)
        self._send(payload)
        self._scene_revision += 1
        self._frames_submitted += 1
        self._blit_event_id += 1
        return SceneBlitEvent(
            event_id=self._blit_event_id,
            revision=self._scene_revision,
            ts_ns=time.time_ns(),
        )

    def submit_scene(self, frame: SceneFrame) -> SceneBlitEvent:
        """Directly submit a ``SceneFrame`` over IPC v3 ``scene.submit``."""
        self._require_capability("window.write")
        if not self._supports_scene_graph:
            raise RuntimeError("scene graph rendering is not enabled for this runtime")
        return self._emit_scene_submit(
            nodes=frame.nodes,
            retained=bool(frame.retained),
            content_offset=(float(frame.content_offset_x), float(frame.content_offset_y)),
            presentation_mode=frame.presentation_mode,
            adaptive_quality_tier=int(frame.adaptive_quality_tier),
        )

    def begin_scene_frame(
        self,
        *,
        adaptive_quality_tier: int = 0,
        presentation_mode: str | None = None,
        content_offset: tuple[float, float] = (0.0, 0.0),
        retained: bool = False,
    ) -> None:
        self._require_capability("window.write")
        if not self._supports_scene_graph:
            raise RuntimeError("scene graph rendering is not enabled for this runtime")
        if self._scene_nodes is not None:
            raise RuntimeError("scene frame is already active")
        self._scene_nodes = []
        self._scene_started_ns = time.perf_counter_ns()
        self._scene_quality_tier = int(adaptive_quality_tier)
        self._scene_presentation_mode = presentation_mode
        self._scene_content_offset = (float(content_offset[0]), float(content_offset[1]))
        self._scene_retained = bool(retained)

    def add_scene_node(self, node: SceneNode) -> None:
        if self._scene_nodes is None:
            raise RuntimeError("scene frame is not active; call begin_scene_frame first")
        self._scene_nodes.append(node)

    def clear_scene(self, color_rgba: tuple[int, int, int, int]) -> None:
        self.add_scene_node(ClearNode(color_rgba=color_rgba))

    def set_scene_content_offset(self, x: float, y: float) -> SceneBlitEvent:
        self._require_capability("window.write")
        if not self._supports_scene_graph:
            raise RuntimeError("scene graph rendering is not enabled for this runtime")
        self._send(
            {
                "v": IPC_PROTOCOL_V3,
                "type": "scene.set_content_offset",
                "x": float(x),
                "y": float(y),
            }
        )
        self._scene_revision += 1
        self._blit_event_id += 1
        return SceneBlitEvent(
            event_id=self._blit_event_id,
            revision=self._scene_revision,
            ts_ns=time.time_ns(),
        )

    def finalize_scene_frame(self) -> SceneBlitEvent:
        if not self._supports_scene_graph:
            raise RuntimeError("scene graph rendering is not enabled for this runtime")
        if self._scene_nodes is None:
            raise RuntimeError("scene frame is not active; call begin_scene_frame first")
        nodes = list(self._scene_nodes)
        retained = self._scene_retained
        offset = self._scene_content_offset
        presentation_mode = self._scene_presentation_mode
        quality_tier = self._scene_quality_tier
        try:
            return self._emit_scene_submit(
                nodes=nodes,
                retained=retained,
                content_offset=offset,
                presentation_mode=presentation_mode,
                adaptive_quality_tier=quality_tier,
            )
        finally:
            self._scene_nodes = None
            self._scene_started_ns = 0
            self._scene_quality_tier = 0
            self._scene_presentation_mode = None

    def draw_shader_rect(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        shader: ShaderKind = "solid",
        color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255),
        uniforms: tuple[float, ...] = (),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            ShaderRectNode(
                x=x,
                y=y,
                width=width,
                height=height,
                shader=shader,
                color_rgba=color_rgba,
                uniforms=uniforms,
                z_index=z_index,
            )
        )

    def draw_rect(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        color_rgba: tuple[int, int, int, int],
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(RectNode(x=x, y=y, width=width, height=height, color_rgba=color_rgba, z_index=z_index))

    def draw_rounded_rect(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        radius: float,
        color_rgba: tuple[int, int, int, int],
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            RoundedRectNode(
                x=x,
                y=y,
                width=width,
                height=height,
                radius=radius,
                color_rgba=color_rgba,
                z_index=z_index,
            )
        )

    def draw_circle(
        self,
        *,
        cx: float,
        cy: float,
        radius: float,
        fill_rgba: tuple[int, int, int, int],
        stroke_rgba: tuple[int, int, int, int] = (0, 0, 0, 0),
        stroke_width: float = 0.0,
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            CircleNode(
                cx=cx,
                cy=cy,
                radius=radius,
                fill_rgba=fill_rgba,
                stroke_rgba=stroke_rgba,
                stroke_width=stroke_width,
                z_index=z_index,
            )
        )

    def draw_text(
        self,
        text: str,
        *,
        x: float,
        y: float,
        font_family: str = "Comic Mono",
        font_size_px: float = 14.0,
        color_rgba: tuple[int, int, int, int] = (255, 255, 255, 255),
        max_width_px: float | None = None,
        rotation_deg: float = 0.0,
        z_index: int = 0,
        cache_key: str | None = None,
    ) -> None:
        self.add_scene_node(
            TextNode(
                text=text,
                x=x,
                y=y,
                font_family=font_family,
                font_size_px=font_size_px,
                color_rgba=color_rgba,
                max_width_px=max_width_px,
                rotation_deg=rotation_deg,
                z_index=z_index,
                cache_key=cache_key,
            )
        )

    def set_camera3d(
        self,
        *,
        position: tuple[float, float, float] = (0.0, 0.0, 5.0),
        target: tuple[float, float, float] = (0.0, 0.0, 0.0),
        up: tuple[float, float, float] = (0.0, 1.0, 0.0),
        fov_deg: float = 60.0,
        near: float = 0.1,
        far: float = 100.0,
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Camera3DNode(
                position=position,
                target=target,
                up=up,
                fov_deg=fov_deg,
                near=near,
                far=far,
                z_index=z_index,
            )
        )

    def draw_cube3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        size: float = 1.0,
        rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
        color_rgba: tuple[int, int, int, int] = (80, 180, 255, 255),
        edge_rgba: tuple[int, int, int, int] = (255, 255, 255, 255),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Cube3DNode(
                center=center,
                size=size,
                rotation=rotation,
                color_rgba=color_rgba,
                edge_rgba=edge_rgba,
                z_index=z_index,
            )
        )

    def draw_cuboid3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        size: tuple[float, float, float] = (1.0, 1.0, 1.0),
        rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
        color_rgba: tuple[int, int, int, int] = (80, 180, 255, 255),
        edge_rgba: tuple[int, int, int, int] = (255, 255, 255, 255),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Cuboid3DNode(
                center=center,
                size=size,
                rotation=rotation,
                color_rgba=color_rgba,
                edge_rgba=edge_rgba,
                z_index=z_index,
            )
        )

    def draw_rounded_cuboid3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        size: tuple[float, float, float] = (1.0, 1.0, 1.0),
        rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
        radius: float = 0.25,
        color_rgba: tuple[int, int, int, int] = (80, 180, 255, 255),
        edge_rgba: tuple[int, int, int, int] = (255, 255, 255, 255),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            RoundedCuboid3DNode(
                center=center,
                size=size,
                rotation=rotation,
                radius=radius,
                color_rgba=color_rgba,
                edge_rgba=edge_rgba,
                z_index=z_index,
            )
        )

    def draw_sphere3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        radius: float = 1.0,
        color_rgba: tuple[int, int, int, int] = (246, 208, 146, 255),
        edge_rgba: tuple[int, int, int, int] = (0, 0, 0, 0),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Sphere3DNode(
                center=center,
                radius=radius,
                color_rgba=color_rgba,
                edge_rgba=edge_rgba,
                z_index=z_index,
            )
        )

    def draw_model3d(
        self,
        *,
        asset: str,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        scale: tuple[float, float, float] = (1.0, 1.0, 1.0),
        rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
        color_rgba: tuple[int, int, int, int] = (198, 145, 255, 255),
        edge_rgba: tuple[int, int, int, int] = (0, 0, 0, 0),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Model3DNode(
                asset=asset,
                center=center,
                scale=scale,
                rotation=rotation,
                color_rgba=color_rgba,
                edge_rgba=edge_rgba,
                z_index=z_index,
            )
        )

    def draw_image3d(
        self,
        *,
        asset: str,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        size: tuple[float, float] = (1.0, 1.0),
        rotation: tuple[float, float, float] = (0.0, 0.0, 0.0),
        opacity: float = 1.0,
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Image3DNode(
                asset=asset,
                center=center,
                size=size,
                rotation=rotation,
                opacity=opacity,
                z_index=z_index,
            )
        )

    def draw_dot_grid3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        extent: float = 8.0,
        spacing: float = 0.5,
        point_size: float = 2.0,
        color_rgba: tuple[int, int, int, int] = (120, 170, 220, 120),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            DotGrid3DNode(
                center=center,
                extent=extent,
                spacing=spacing,
                point_size=point_size,
                color_rgba=color_rgba,
                z_index=z_index,
            )
        )

    def draw_line3d(
        self,
        *,
        start: tuple[float, float, float],
        end: tuple[float, float, float],
        color_rgba: tuple[int, int, int, int] = (255, 255, 255, 255),
        width: float = 1.0,
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(Line3DNode(start=start, end=end, color_rgba=color_rgba, width=width, z_index=z_index))

    def draw_dot_plane3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, 0.0),
        width: float = 8.0,
        depth: float = 8.0,
        spacing: float = 0.5,
        point_size: float = 2.0,
        color_rgba: tuple[int, int, int, int] = (140, 190, 225, 170),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            DotPlane3DNode(
                center=center,
                width=width,
                depth=depth,
                spacing=spacing,
                point_size=point_size,
                color_rgba=color_rgba,
                z_index=z_index,
            )
        )

    def draw_ground_plane3d(
        self,
        *,
        center: tuple[float, float, float] = (0.0, 0.0, -20.0),
        width: float = 40.0,
        depth: float = 40.0,
        color_rgba: tuple[int, int, int, int] = (26, 46, 34, 255),
        z_index: int = -20,
    ) -> None:
        self.add_scene_node(
            GroundPlane3DNode(center=center, width=width, depth=depth, color_rgba=color_rgba, z_index=z_index)
        )

    def draw_infinite_ground3d(
        self,
        *,
        y: float = 0.0,
        z_max: float = 0.0,
        render_distance: float = 120.0,
        color_rgba: tuple[int, int, int, int] = (26, 46, 34, 255),
        z_index: int = -20,
    ) -> None:
        self.add_scene_node(
            InfiniteGround3DNode(
                y=y,
                z_max=z_max,
                render_distance=render_distance,
                color_rgba=color_rgba,
                z_index=z_index,
            )
        )

    def draw_infinite_dot_plane3d(
        self,
        *,
        y: float = 0.0,
        z_max: float = 0.0,
        spacing: float = 0.5,
        point_size: float = 2.0,
        render_distance: float = 80.0,
        color_rgba: tuple[int, int, int, int] = (140, 190, 225, 170),
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            InfiniteDotPlane3DNode(
                y=y,
                z_max=z_max,
                spacing=spacing,
                point_size=point_size,
                render_distance=render_distance,
                color_rgba=color_rgba,
                z_index=z_index,
            )
        )

    def draw_infinite_grid3d(
        self,
        *,
        y: float = 0.0,
        minor_spacing: float = 1.0,
        major_spacing: float = 5.0,
        render_distance: float = 180.0,
        minor_rgba: tuple[int, int, int, int] = (204, 212, 218, 95),
        major_rgba: tuple[int, int, int, int] = (58, 118, 190, 145),
        minor_width: float = 1.0,
        major_width: float = 1.35,
        z_index: int = -10,
    ) -> None:
        self.add_scene_node(
            InfiniteGrid3DNode(
                y=y,
                minor_spacing=minor_spacing,
                major_spacing=major_spacing,
                render_distance=render_distance,
                minor_rgba=minor_rgba,
                major_rgba=major_rgba,
                minor_width=minor_width,
                major_width=major_width,
                z_index=z_index,
            )
        )

    def draw_horizon3d(
        self,
        *,
        sky_rgba: tuple[int, int, int, int] = (228, 238, 246, 255),
        ground_rgba: tuple[int, int, int, int] = (236, 232, 220, 255),
        horizon_rgba: tuple[int, int, int, int] = (150, 160, 168, 255),
        sky_horizon_rgba: tuple[int, int, int, int] | None = None,
        horizon_width: float = 0.012,
        z_index: int = -100,
    ) -> None:
        self.add_scene_node(
            Horizon3DNode(
                sky_rgba=sky_rgba,
                ground_rgba=ground_rgba,
                horizon_rgba=horizon_rgba,
                sky_horizon_rgba=sky_horizon_rgba,
                horizon_width=horizon_width,
                z_index=z_index,
            )
        )

    def draw_text3d(
        self,
        text: str,
        *,
        position: tuple[float, float, float] = (0.0, 0.0, 0.0),
        height: float = 0.4,
        depth: float = 0.12,
        color_rgba: tuple[int, int, int, int] = (235, 246, 255, 255),
        side_rgba: tuple[int, int, int, int] = (48, 76, 98, 255),
        font_family: str = "Inter",
        z_index: int = 0,
    ) -> None:
        self.add_scene_node(
            Text3DNode(
                text=text,
                position=position,
                height=height,
                depth=depth,
                color_rgba=color_rgba,
                side_rgba=side_rgba,
                font_family=font_family,
                z_index=z_index,
            )
        )


def _load_manifest_and_lifecycle(
    app_path: Path,
    *,
    entrypoint: str | None = None,
) -> tuple[AppManifest | None, Any]:
    from .app_runtime import AppRuntime
    from .hdi_thread import HDIThread
    from .sensor_manager import SensorManagerThread

    class _NoopHdi:
        def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
            _ = (window_active, ts_ns)
            return []

    class _StubMatrix:
        width = 1
        height = 1

    runtime = AppRuntime(
        matrix=_StubMatrix(),  # type: ignore[arg-type]
        hdi=HDIThread(source=_NoopHdi()),
        sensor_manager=SensorManagerThread(providers={}),
    )
    manifest: AppManifest | None = None
    module_dir = app_path
    resolved_entrypoint = entrypoint

    if (app_path / "app.toml").is_file():
        manifest = runtime.load_manifest(app_path)
        try:
            resolved = runtime.resolve_variant(app_path, manifest)
            module_dir = resolved.module_dir
            if resolved_entrypoint is None:
                resolved_entrypoint = resolved.entrypoint
        except RuntimeError:
            if resolved_entrypoint is None:
                resolved_entrypoint = manifest.entrypoint

    if resolved_entrypoint is None:
        if (module_dir / "app_main.py").is_file():
            resolved_entrypoint = "app_main:create"
        else:
            raise ValueError(
                f"app at {app_path} does not declare a Python entrypoint; pass --entrypoint <module:symbol>"
            )

    module_dir_str = str(module_dir)
    if module_dir_str not in sys.path:
        sys.path.insert(0, module_dir_str)
    lifecycle = runtime.load_lifecycle(module_dir, resolved_entrypoint)
    return manifest, lifecycle


def _collect_app_mcp_tools(lifecycle: Any) -> list[dict[str, Any]]:
    tools_fn = getattr(lifecycle, "mcp_tools", None)
    if not callable(tools_fn):
        return []
    try:
        raw_tools = tools_fn() or []
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("app mcp_tools() raised during worker init: %s", exc)
        return []
    if not isinstance(raw_tools, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in raw_tools:
        if not isinstance(item, Mapping):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        entry: dict[str, Any] = {"name": name}
        if "description" in item and item["description"] is not None:
            entry["description"] = str(item["description"])
        if "inputSchema" in item and isinstance(item["inputSchema"], Mapping):
            entry["inputSchema"] = dict(item["inputSchema"])
        normalized.append(entry)
    return normalized


def _publish_mcp_state_if_changed(
    ctx: RemoteAppContext,
    lifecycle: Any,
    last_state: list[dict[str, Any] | None],
) -> None:
    state_fn = getattr(lifecycle, "mcp_state", None)
    if not callable(state_fn):
        return
    try:
        state = state_fn()
    except Exception:  # noqa: BLE001
        return
    if isinstance(state, Mapping):
        snapshot = dict(state)
        if last_state[0] != snapshot:
            ctx.publish_mcp_state(snapshot)
            last_state[0] = snapshot


def _resolve_lifecycle_continuous_render(ctx: RemoteAppContext, lifecycle: Any) -> bool:
    if ctx._continuous_render_explicit:
        return ctx.continuous_render
    if hasattr(lifecycle, "_continuous_render"):
        return bool(getattr(lifecycle, "_continuous_render"))
    return ctx.continuous_render


def _handle_host_mcp_call(
    ctx: RemoteAppContext,
    lifecycle: Any,
    msg: Mapping[str, Any],
    last_state: list[dict[str, Any] | None],
) -> None:
    req_id = msg["req_id"]
    name = str(msg["name"])
    arguments = dict(msg.get("arguments") or {})
    call_fn = getattr(lifecycle, "mcp_call", None)
    if not callable(call_fn):
        ctx._send(
            {
                "v": IPC_PROTOCOL_V3,
                "type": "app.mcp_result",
                "req_id": req_id,
                "ok": False,
                "error": {
                    "code": "MCP_TOOL_NOT_FOUND",
                    "message": f"app does not implement mcp_call for tool {name!r}",
                },
            }
        )
        return
    try:
        result = call_fn(name, arguments)
    except Exception as exc:  # noqa: BLE001
        ctx._send(
            {
                "v": IPC_PROTOCOL_V3,
                "type": "app.mcp_result",
                "req_id": req_id,
                "ok": False,
                "error": {
                    "code": type(exc).__name__,
                    "message": str(exc),
                },
            }
        )
        return
    _publish_mcp_state_if_changed(ctx, lifecycle, last_state)
    ctx._send(
        {
            "v": IPC_PROTOCOL_V3,
            "type": "app.mcp_result",
            "req_id": req_id,
            "ok": True,
            "result": result,
        }
    )


def run_python_worker(
    app_dir: str | Path,
    *,
    entrypoint: str | None = None,
    stdin: Any = None,
    stdout: Any = None,
    lifecycle: Any | None = None,
) -> int:
    """Drive one Python ``AppLifecycle`` over Process IPC v3 stdio NDJSON.

    Protocol sequence:
    ``host.hello`` -> ``lifecycle.init(ctx)`` -> ``app.ready`` ->
    loop of ``host.tick`` (``lifecycle.loop(ctx, dt)`` -> ``app.tick_done``)
    and ``host.mcp_call`` (``lifecycle.mcp_call`` -> ``app.mcp_result``) ->
    ``host.stop`` (``lifecycle.stop(ctx)`` -> ``app.stop_ok``).
    """
    app_path = Path(app_dir).resolve()
    if not app_path.exists():
        raise FileNotFoundError(f"app directory not found: {app_path}")

    using_process_stdio = stdout is None
    real_stdout = sys.stdout
    ipc_in = sys.stdin if stdin is None else stdin
    ipc_out = real_stdout if stdout is None else stdout
    transport = _StdioTransport(ipc_in, ipc_out)

    # Guard the IPC NDJSON pipe against stray app print() calls when using real process stdio.
    if using_process_stdio:
        sys.stdout = sys.stderr

    manifest: AppManifest | None = None
    ctx: RemoteAppContext | None = None
    initialized = False
    stopped = False
    try:
        if lifecycle is None:
            manifest, lifecycle = _load_manifest_and_lifecycle(app_path, entrypoint=entrypoint)
        elif (app_path / "app.toml").is_file():
            try:
                from .app_runtime import AppRuntime
                from .hdi_thread import HDIThread
                from .sensor_manager import SensorManagerThread

                class _NoopHdi:
                    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
                        _ = (window_active, ts_ns)
                        return []

                class _StubMatrix:
                    width = 1
                    height = 1

                manifest = AppRuntime(
                    matrix=_StubMatrix(),  # type: ignore[arg-type]
                    hdi=HDIThread(source=_NoopHdi()),
                    sensor_manager=SensorManagerThread(providers={}),
                ).load_manifest(app_path)
            except Exception:  # noqa: BLE001
                manifest = None

        hello = transport.recv()
        if hello is None:
            raise IpcProtocolError("stdin closed before receiving host.hello")
        if hello.get("type") != "host.hello":
            raise IpcProtocolError(f"expected host.hello, got {hello!r}")

        ctx = RemoteAppContext.from_host_hello(hello, transport=transport, app_manifest=manifest)
        lifecycle.init(ctx)
        initialized = True

        continuous = _resolve_lifecycle_continuous_render(ctx, lifecycle)
        last_reported_continuous = continuous
        tools = _collect_app_mcp_tools(lifecycle)
        ready_msg: dict[str, Any] = {
            "v": IPC_PROTOCOL_V3,
            "type": "app.ready",
            "continuous_render": continuous,
            "protocol_version": "3",
        }
        if tools:
            ready_msg["mcp_tools"] = tools
        ctx._send(ready_msg)

        last_mcp_state: list[dict[str, Any] | None] = [None]

        while True:
            raw_msg = ctx._next_host_message()
            if raw_msg is None:
                break
            msg = validate_envelope(raw_msg, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
            msg_type = msg["type"]

            if msg_type == "host.tick":
                dt = ctx._apply_host_tick(msg)
                lifecycle.loop(ctx, dt)
                _publish_mcp_state_if_changed(ctx, lifecycle, last_mcp_state)

                tick_done: dict[str, Any] = {"v": IPC_PROTOCOL_V3, "type": "app.tick_done"}
                current_continuous = _resolve_lifecycle_continuous_render(ctx, lifecycle)
                if current_continuous != last_reported_continuous:
                    tick_done["continuous_render"] = current_continuous
                    last_reported_continuous = current_continuous
                pending_inv = ctx._consume_pending_invalidate()
                if pending_inv or (not current_continuous and bool(getattr(lifecycle, "_render_requested", False))):
                    tick_done["invalidate"] = True
                ctx._send(tick_done)
                continue

            if msg_type == "host.mcp_call":
                _handle_host_mcp_call(ctx, lifecycle, msg, last_mcp_state)
                continue

            if msg_type == "host.stop":
                lifecycle.stop(ctx)
                stopped = True
                ctx._send({"v": IPC_PROTOCOL_V3, "type": "app.stop_ok"})
                return 0

            raise IpcProtocolError(f"unexpected host message in python worker: {msg_type!r}")

        return 0
    finally:
        if initialized and not stopped and ctx is not None and lifecycle is not None:
            try:
                lifecycle.stop(ctx)
            except Exception:  # noqa: BLE001
                LOGGER.debug("error during worker stop cleanup", exc_info=True)
        if using_process_stdio:
            sys.stdout = real_stdout


__all__ = [
    "RemoteAppContext",
    "RemoteBlitEvent",
    "run_python_worker",
]
