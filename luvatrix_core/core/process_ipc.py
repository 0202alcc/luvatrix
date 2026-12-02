from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
import hashlib
import json
import logging
import math
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any, Callable, Literal, Mapping, Protocol

from .hdi_thread import HDIEvent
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
    SceneNode,
    ShaderRectNode,
    Sphere3DNode,
    SvgNode,
    Text3DNode,
    TextNode,
)
from .sensor_manager import SensorSample

if TYPE_CHECKING:
    from .app_runtime import AppContext
    from .native_controls import NativeControlBridge, NullNativeControlBridge
    from .rpc_registry import RpcHandlerRegistry

LOGGER = logging.getLogger(__name__)

IPC_PROTOCOL_V2 = 2
IPC_PROTOCOL_V3 = 3
SUPPORTED_IPC_VERSIONS: tuple[int, ...] = (IPC_PROTOCOL_V2, IPC_PROTOCOL_V3)

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schemas" / "process_ipc_v3.schema.json"

HOST_TO_APP_TYPES: frozenset[str] = frozenset(
    {
        "host.hello",
        "host.tick",
        "host.stop",
        "host.rpc_response",
        "host.mcp_call",
    }
)

CONTROL_KINDS: frozenset[str] = frozenset({"text_field", "button", "glass_surface", "web_view"})

CONTROL_OP_TYPES: frozenset[str] = frozenset(
    {
        "control.upsert",
        "control.remove",
        "control.focus",
        "control.blur",
        "control.set_value",
        "control.list",
        "control.create",
        "control.update",
        "control.destroy",
    }
)

APP_TO_HOST_TYPES: frozenset[str] = frozenset(
    {
        "app.ready",
        "app.init_ok",
        "app.stop_ok",
        "app.commands",
        "app.frame_response",
        "app.tick_done",
        "app.rpc_request",
        "app.invalidate",
        "app.set_continuous_render",
        "app.mcp_result",
        "app.mcp_state_update",
        "scene.submit",
        "scene.set_content_offset",
        "matrix.submit",
        "asset.upload",
        *CONTROL_OP_TYPES,
        "window.configure",
    }
)

ALL_V3_MESSAGE_TYPES: frozenset[str] = HOST_TO_APP_TYPES | APP_TO_HOST_TYPES

SCENE_NODE_TYPES: frozenset[str] = frozenset(
    {
        "ClearNode",
        "ShaderRectNode",
        "RectNode",
        "RoundedRectNode",
        "CircleNode",
        "TextNode",
        "ImageNode",
        "SvgNode",
        "CpuLayerNode",
        "Camera3DNode",
        "Cube3DNode",
        "Cuboid3DNode",
        "RoundedCuboid3DNode",
        "Sphere3DNode",
        "Model3DNode",
        "Image3DNode",
        "DotGrid3DNode",
        "DotPlane3DNode",
        "InfiniteGround3DNode",
        "InfiniteDotPlane3DNode",
        "InfiniteGrid3DNode",
        "Line3DNode",
        "GroundPlane3DNode",
        "Horizon3DNode",
        "Text3DNode",
    }
)

_HDI_DEVICES: frozenset[str] = frozenset({"keyboard", "mouse", "trackpad", "touch"})
_HDI_STATUSES: frozenset[str] = frozenset({"OK", "NOT_DETECTED", "UNAVAILABLE", "DENIED"})
_SENSOR_STATUSES: frozenset[str] = frozenset({"OK", "DISABLED", "UNAVAILABLE", "DENIED"})
_RPC_STATUSES: frozenset[str] = frozenset({"OK", "DENIED", "ERROR"})
_PRESENTATION_MODES: frozenset[str] = frozenset({"crop_fit", "preserve_aspect", "stretch"})
_TITLEBAR_STYLES: frozenset[str] = frozenset({"default", "hidden_inset", "frameless"})

ReqId = str | int


class ProcessIpcError(RuntimeError):
    """Base error for Luvatrix process IPC failures."""


class IpcProtocolError(ProcessIpcError):
    """Malformed framing, JSON encoding/decoding, or unexpected wire state."""


class IpcValidationError(ProcessIpcError):
    """Envelope or payload failed IPC schema validation."""


class IpcVersionError(ProcessIpcError):
    """Unsupported or incompatible IPC wire protocol version."""


class IpcRpcError(ProcessIpcError):
    """Structured RPC error raised by a host handler or remote endpoint."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: Literal["ERROR", "DENIED"] = "ERROR",
        capability: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.status: Literal["ERROR", "DENIED"] = status
        self.capability = capability
        self.details = dict(details) if details is not None else None


def load_process_ipc_v3_schema() -> dict[str, Any]:
    """Load the published canonical IPC v3 JSON Schema."""
    with SCHEMA_PATH.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise IpcProtocolError(f"invalid schema document at {SCHEMA_PATH}")
    return data


def negotiate_ipc_version(manifest_protocol_version: str, requested_version: int | None = None) -> int:
    """Resolve the wire IPC version from manifest protocol_version and optional override."""
    if requested_version is not None:
        if isinstance(requested_version, bool) or not isinstance(requested_version, int):
            raise IpcVersionError(f"invalid requested IPC version: {requested_version!r}")
        if requested_version not in SUPPORTED_IPC_VERSIONS:
            raise IpcVersionError(
                f"unsupported IPC wire version {requested_version}; supported={SUPPORTED_IPC_VERSIONS}"
            )
        return requested_version
    raw = str(manifest_protocol_version).strip()
    if raw in {"1", "2"}:
        return IPC_PROTOCOL_V2
    if raw == "3":
        return IPC_PROTOCOL_V3
    raise IpcVersionError(f"unsupported app protocol_version for process IPC: {manifest_protocol_version!r}")


def encode_message(payload: Mapping[str, Any]) -> str:
    """Serialize one IPC message object into a single NDJSON line."""
    if not isinstance(payload, Mapping):
        raise IpcProtocolError("IPC message payload must be a mapping")
    try:
        serialized = json.dumps(
            dict(payload),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise IpcProtocolError(f"failed to encode IPC message: {exc}") from exc
    return serialized + "\n"


def decode_message(line: str | bytes) -> dict[str, Any]:
    """Decode one NDJSON line into an IPC message dict."""
    if isinstance(line, bytes):
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise IpcProtocolError(f"invalid UTF-8 in IPC message: {exc}") from exc
    elif isinstance(line, str):
        text = line
    else:
        raise IpcProtocolError(f"IPC line must be str or bytes, got {type(line)!r}")
    stripped = text.strip()
    if not stripped:
        raise IpcProtocolError("empty IPC message line")
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise IpcProtocolError(f"invalid JSON in IPC message: {line!r}") from exc
    if not isinstance(payload, dict):
        raise IpcProtocolError("IPC message must be a JSON object")
    return payload


def _require_int(value: Any, label: str, *, minimum: int | None = None, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise IpcValidationError(f"{label} must be an integer")
    if minimum is not None and value < minimum:
        raise IpcValidationError(f"{label} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise IpcValidationError(f"{label} must be <= {maximum}")
    return value


def _require_float(value: Any, label: str, *, minimum: float | None = None, exclusive_min: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IpcValidationError(f"{label} must be a finite number")
    out = float(value)
    if not math.isfinite(out):
        raise IpcValidationError(f"{label} must be finite")
    if minimum is not None and out < minimum:
        raise IpcValidationError(f"{label} must be >= {minimum}")
    if exclusive_min is not None and out <= exclusive_min:
        raise IpcValidationError(f"{label} must be > {exclusive_min}")
    return out


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise IpcValidationError(f"{label} must be a boolean")
    return value


def _require_str(value: Any, label: str, *, non_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise IpcValidationError(f"{label} must be a string")
    if non_empty and not value:
        raise IpcValidationError(f"{label} must be non-empty")
    return value


def _require_req_id(value: Any, label: str = "req_id") -> ReqId:
    if isinstance(value, str) and value:
        return value
    if not isinstance(value, bool) and isinstance(value, int) and value >= 0:
        return value
    raise IpcValidationError(f"{label} must be a non-empty string or non-negative integer")


def _require_rgba(value: Any, label: str = "rgba") -> tuple[int, int, int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise IpcValidationError(f"{label} must be a 4-element uint8 array")
    channels = tuple(_require_int(ch, f"{label}[{idx}]", minimum=0, maximum=255) for idx, ch in enumerate(value))
    return (channels[0], channels[1], channels[2], channels[3])


def _require_vec2(value: Any, label: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise IpcValidationError(f"{label} must have exactly 2 finite numbers")
    return (_require_float(value[0], f"{label}[0]"), _require_float(value[1], f"{label}[1]"))


def _require_vec3(value: Any, label: str) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise IpcValidationError(f"{label} must have exactly 3 finite numbers")
    return (
        _require_float(value[0], f"{label}[0]"),
        _require_float(value[1], f"{label}[1]"),
        _require_float(value[2], f"{label}[2]"),
    )


def validate_envelope(
    message: Mapping[str, Any],
    *,
    expected_version: int | None = None,
    direction: Literal["host_to_app", "app_to_host"] | None = None,
) -> dict[str, Any]:
    """Validate an IPC wire message envelope and required fields."""
    if not isinstance(message, Mapping):
        raise IpcValidationError("IPC message must be an object")
    msg = dict(message)
    msg_type = msg.get("type")
    if not isinstance(msg_type, str) or not msg_type:
        raise IpcValidationError("IPC message missing non-empty string `type`")

    raw_version = msg.get("v")
    if raw_version is not None:
        if isinstance(raw_version, bool) or not isinstance(raw_version, int):
            raise IpcVersionError(f"IPC message `v` must be an integer, got {raw_version!r}")
        if raw_version not in SUPPORTED_IPC_VERSIONS:
            raise IpcVersionError(f"unsupported IPC wire version: {raw_version}")
        if expected_version is not None and raw_version != expected_version:
            raise IpcVersionError(f"expected IPC wire version {expected_version}, got {raw_version}")
    elif expected_version == IPC_PROTOCOL_V3 and msg_type not in {"app.init_ok", "app.stop_ok"}:
        raise IpcVersionError(f"IPC v3 message `{msg_type}` missing required integer `v: 3`")

    if msg_type not in ALL_V3_MESSAGE_TYPES:
        raise IpcValidationError(f"unknown IPC message type: {msg_type!r}")
    if direction == "host_to_app" and msg_type not in HOST_TO_APP_TYPES:
        raise IpcValidationError(f"message type {msg_type!r} is not valid for host_to_app direction")
    if direction == "app_to_host" and msg_type not in APP_TO_HOST_TYPES:
        raise IpcValidationError(f"message type {msg_type!r} is not valid for app_to_host direction")

    if "req_id" in msg and msg["req_id"] is not None:
        _require_req_id(msg["req_id"])

    if msg_type == "app.ready":
        if "continuous_render" in msg:
            _require_bool(msg["continuous_render"], "app.ready.continuous_render")
        if "mcp_tools" in msg:
            tools = msg["mcp_tools"]
            if not isinstance(tools, list) or any(not isinstance(t, dict) or not isinstance(t.get("name"), str) or not t["name"] for t in tools):
                raise IpcValidationError("app.ready.mcp_tools must be a list of tool objects with non-empty `name`")
    elif msg_type == "app.rpc_request":
        _require_req_id(msg.get("req_id"), "app.rpc_request.req_id")
        _require_str(msg.get("method"), "app.rpc_request.method", non_empty=True)
        params = msg.get("params", {})
        if not isinstance(params, dict):
            raise IpcValidationError("app.rpc_request.params must be an object")
    elif msg_type == "host.rpc_response":
        _require_req_id(msg.get("req_id"), "host.rpc_response.req_id")
        _require_bool(msg.get("ok"), "host.rpc_response.ok")
        status = _require_str(msg.get("status"), "host.rpc_response.status", non_empty=True)
        if status not in _RPC_STATUSES:
            raise IpcValidationError(f"invalid host.rpc_response.status: {status!r}")
    elif msg_type == "host.mcp_call":
        _require_req_id(msg.get("req_id"), "host.mcp_call.req_id")
        _require_str(msg.get("name"), "host.mcp_call.name", non_empty=True)
        if not isinstance(msg.get("arguments"), dict):
            raise IpcValidationError("host.mcp_call.arguments must be an object")
    elif msg_type == "app.mcp_result":
        _require_req_id(msg.get("req_id"), "app.mcp_result.req_id")
        if "ok" in msg:
            _require_bool(msg["ok"], "app.mcp_result.ok")
    elif msg_type == "app.mcp_state_update":
        if not isinstance(msg.get("state"), dict):
            raise IpcValidationError("app.mcp_state_update.state must be an object")
    elif msg_type == "app.set_continuous_render":
        _require_bool(msg.get("enabled"), "app.set_continuous_render.enabled")
    elif msg_type == "app.invalidate":
        if "reason" in msg and msg["reason"] is not None:
            _require_str(msg["reason"], "app.invalidate.reason")
    elif msg_type == "scene.set_content_offset":
        _require_float(msg.get("x"), "scene.set_content_offset.x")
        _require_float(msg.get("y"), "scene.set_content_offset.y")
    elif msg_type == "scene.submit":
        if not isinstance(msg.get("nodes"), list):
            raise IpcValidationError("scene.submit.nodes must be a list")
    elif msg_type == "matrix.submit":
        if not isinstance(msg.get("ops"), list):
            raise IpcValidationError("matrix.submit.ops must be a list")
    elif msg_type == "asset.upload":
        _require_str(msg.get("image_id"), "asset.upload.image_id", non_empty=True)
        _require_int(msg.get("width"), "asset.upload.width", minimum=1)
        _require_int(msg.get("height"), "asset.upload.height", minimum=1)
        _require_str(msg.get("data_b64"), "asset.upload.data_b64")
    elif msg_type in CONTROL_OP_TYPES:
        if msg_type != "control.list":
            _require_str(msg.get("control_id"), f"{msg_type}.control_id", non_empty=True)
        if "kind" in msg and msg["kind"] is not None:
            kind = _require_str(msg["kind"], f"{msg_type}.kind", non_empty=True)
            if kind not in CONTROL_KINDS:
                raise IpcValidationError(f"unsupported control kind: {kind!r}")
        if "props" in msg and msg["props"] is not None and not isinstance(msg["props"], dict):
            raise IpcValidationError(f"{msg_type}.props must be an object")
    elif msg_type == "window.configure":
        if "titlebar_style" in msg and msg["titlebar_style"] is not None:
            style = _require_str(msg["titlebar_style"], "window.configure.titlebar_style")
            if style not in _TITLEBAR_STYLES:
                raise IpcValidationError(f"unsupported titlebar_style: {style!r}")
    elif msg_type == "host.tick":
        _require_float(msg.get("dt"), "host.tick.dt", minimum=0.0)
        if "hdi_events" in msg and not isinstance(msg["hdi_events"], list):
            raise IpcValidationError("host.tick.hdi_events must be a list")

    return msg


def _bytes_to_rgba_array(raw: bytes, *, width: int, height: int) -> object:
    """Materialize a uint8 (height, width, 4) array matching the active accel backend."""
    expected = width * height * 4
    if len(raw) != expected:
        raise IpcValidationError(f"RGBA buffer length mismatch: got {len(raw)}, expected {expected}")
    from luvatrix_core import accel

    np = getattr(accel, "_np", None)
    torch_mod = getattr(accel, "_torch", None)
    if np is not None:
        arr = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 4)).copy()
        if torch_mod is not None:
            return torch_mod.from_numpy(arr)
        return arr
    if torch_mod is not None:
        return accel.from_sequence(list(raw), (height, width, 4))
    return accel._PureArray(bytearray(raw), (height, width, 4), "uint8")


@dataclass(frozen=True)
class AssetUploadResult:
    image_id: str
    width: int
    height: int
    format: str
    complete: bool
    received_chunks: int
    total_chunks: int
    byte_length: int
    sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "image_id": self.image_id,
            "width": self.width,
            "height": self.height,
            "format": self.format,
            "complete": self.complete,
            "received_chunks": self.received_chunks,
            "total_chunks": self.total_chunks,
            "byte_length": self.byte_length,
            "sha256": self.sha256,
        }


@dataclass
class _PendingAssetUpload:
    width: int
    height: int
    format: str
    total_chunks: int
    sha256: str | None
    chunks: dict[int, bytes] = field(default_factory=dict)


@dataclass(frozen=True)
class _StoredAsset:
    image_id: str
    width: int
    height: int
    format: str
    sha256: str
    byte_length: int
    rgba: object


class AssetStore:
    """Chunked/indexed RGBA8 image asset store keyed by immutable image_id."""

    def __init__(self, *, max_asset_bytes: int = 64 * 1024 * 1024, max_assets: int = 1024) -> None:
        if max_asset_bytes <= 0:
            raise ValueError("max_asset_bytes must be > 0")
        if max_assets <= 0:
            raise ValueError("max_assets must be > 0")
        self._max_asset_bytes = int(max_asset_bytes)
        self._max_assets = int(max_assets)
        self._lock = threading.Lock()
        self._pending: dict[str, _PendingAssetUpload] = {}
        self._assets: dict[str, _StoredAsset] = {}

    def ingest_chunk(
        self,
        *,
        image_id: str,
        width: int,
        height: int,
        data_b64: str,
        format: str = "rgba8",
        chunk_index: int = 0,
        total_chunks: int = 1,
        sha256: str | None = None,
    ) -> AssetUploadResult:
        img_id = _require_str(image_id, "asset.upload.image_id", non_empty=True)
        w = _require_int(width, "asset.upload.width", minimum=1)
        h = _require_int(height, "asset.upload.height", minimum=1)
        fmt = _require_str(format, "asset.upload.format", non_empty=True)
        if fmt != "rgba8":
            raise IpcValidationError(f"unsupported asset format: {fmt!r}")
        total = _require_int(total_chunks, "asset.upload.total_chunks", minimum=1)
        idx = _require_int(chunk_index, "asset.upload.chunk_index", minimum=0, maximum=total - 1)
        b64_str = _require_str(data_b64, "asset.upload.data_b64")
        norm_sha: str | None = None
        if sha256 is not None:
            norm_sha = _require_str(sha256, "asset.upload.sha256", non_empty=True).lower()
            if len(norm_sha) != 64 or any(c not in "0123456789abcdef" for c in norm_sha):
                raise IpcValidationError("asset.upload.sha256 must be a 64-char hex digest")

        expected_total_bytes = w * h * 4
        if expected_total_bytes > self._max_asset_bytes:
            raise IpcValidationError(
                f"asset {img_id!r} exceeds max_asset_bytes ({expected_total_bytes} > {self._max_asset_bytes})"
            )

        try:
            chunk_bytes = base64.b64decode(b64_str.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
            raise IpcValidationError(f"invalid base64 in asset.upload: {exc}") from exc

        with self._lock:
            if img_id not in self._assets and img_id not in self._pending and len(self._assets) + len(self._pending) >= self._max_assets:
                raise IpcValidationError(f"asset store capacity reached ({self._max_assets})")

            pending = self._pending.get(img_id)
            if pending is None:
                pending = _PendingAssetUpload(
                    width=w,
                    height=h,
                    format=fmt,
                    total_chunks=total,
                    sha256=norm_sha,
                )
                self._pending[img_id] = pending
            else:
                if (pending.width, pending.height, pending.format, pending.total_chunks) != (w, h, fmt, total):
                    raise IpcValidationError(f"conflicting asset.upload metadata for image_id={img_id!r}")
                if norm_sha is not None:
                    if pending.sha256 is not None and pending.sha256 != norm_sha:
                        raise IpcValidationError(f"conflicting asset.upload sha256 for image_id={img_id!r}")
                    pending.sha256 = norm_sha

            pending.chunks[idx] = chunk_bytes
            received_bytes = sum(len(part) for part in pending.chunks.values())
            if received_bytes > expected_total_bytes:
                self._pending.pop(img_id, None)
                raise IpcValidationError(
                    f"asset {img_id!r} chunk bytes exceed expected RGBA size ({received_bytes} > {expected_total_bytes})"
                )

            if len(pending.chunks) < pending.total_chunks:
                return AssetUploadResult(
                    image_id=img_id,
                    width=w,
                    height=h,
                    format=fmt,
                    complete=False,
                    received_chunks=len(pending.chunks),
                    total_chunks=pending.total_chunks,
                    byte_length=received_bytes,
                    sha256=pending.sha256,
                )

            self._pending.pop(img_id, None)
            assembled = b"".join(pending.chunks[i] for i in range(pending.total_chunks))
            if len(assembled) != expected_total_bytes:
                raise IpcValidationError(
                    f"asset {img_id!r} assembled byte length {len(assembled)} != expected {expected_total_bytes}"
                )
            actual_sha = hashlib.sha256(assembled).hexdigest()
            if pending.sha256 is not None and actual_sha != pending.sha256:
                raise IpcValidationError(
                    f"asset {img_id!r} sha256 mismatch: expected {pending.sha256}, got {actual_sha}"
                )
            rgba = _bytes_to_rgba_array(assembled, width=w, height=h)
            self._assets[img_id] = _StoredAsset(
                image_id=img_id,
                width=w,
                height=h,
                format=fmt,
                sha256=actual_sha,
                byte_length=len(assembled),
                rgba=rgba,
            )
            return AssetUploadResult(
                image_id=img_id,
                width=w,
                height=h,
                format=fmt,
                complete=True,
                received_chunks=pending.total_chunks,
                total_chunks=pending.total_chunks,
                byte_length=len(assembled),
                sha256=actual_sha,
            )

    def ingest_payload(self, payload: Mapping[str, Any]) -> AssetUploadResult:
        return self.ingest_chunk(
            image_id=payload.get("image_id"),  # type: ignore[arg-type]
            width=payload.get("width"),  # type: ignore[arg-type]
            height=payload.get("height"),  # type: ignore[arg-type]
            data_b64=payload.get("data_b64"),  # type: ignore[arg-type]
            format=payload.get("format", "rgba8"),  # type: ignore[arg-type]
            chunk_index=payload.get("chunk_index", 0),  # type: ignore[arg-type]
            total_chunks=payload.get("total_chunks", 1),  # type: ignore[arg-type]
            sha256=payload.get("sha256"),  # type: ignore[arg-type]
        )

    def get(self, image_id: str) -> object | None:
        with self._lock:
            entry = self._assets.get(image_id)
            return entry.rgba if entry is not None else None

    def has(self, image_id: str) -> bool:
        with self._lock:
            return image_id in self._assets

    def metadata(self, image_id: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._assets.get(image_id)
            if entry is None:
                return None
            return {
                "image_id": entry.image_id,
                "width": entry.width,
                "height": entry.height,
                "format": entry.format,
                "sha256": entry.sha256,
                "byte_length": entry.byte_length,
            }

    def remove(self, image_id: str) -> bool:
        with self._lock:
            removed_pending = self._pending.pop(image_id, None) is not None
            removed_asset = self._assets.pop(image_id, None) is not None
            return removed_pending or removed_asset

    def list_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._assets.keys()))

    def clear(self) -> None:
        with self._lock:
            self._pending.clear()
            self._assets.clear()


def serialize_hdi_event(event: HDIEvent) -> dict[str, Any]:
    payload = dict(event.payload) if isinstance(event.payload, Mapping) else event.payload
    return {
        "event_id": int(event.event_id),
        "ts_ns": int(event.ts_ns),
        "window_id": str(event.window_id),
        "device": str(event.device),
        "event_type": str(event.event_type),
        "status": str(event.status),
        "payload": payload if event.status != "DENIED" else None,
    }


def deserialize_hdi_event(data: Mapping[str, Any]) -> HDIEvent:
    if not isinstance(data, Mapping):
        raise IpcValidationError("HDI event must be an object")
    device = _require_str(data.get("device"), "hdi_event.device", non_empty=True)
    if device not in _HDI_DEVICES:
        raise IpcValidationError(f"invalid hdi_event.device: {device!r}")
    status = _require_str(data.get("status"), "hdi_event.status", non_empty=True)
    if status not in _HDI_STATUSES:
        raise IpcValidationError(f"invalid hdi_event.status: {status!r}")
    payload = data.get("payload")
    if payload is not None and not isinstance(payload, dict):
        raise IpcValidationError("hdi_event.payload must be an object or null")
    return HDIEvent(
        event_id=_require_int(data.get("event_id"), "hdi_event.event_id"),
        ts_ns=_require_int(data.get("ts_ns"), "hdi_event.ts_ns", minimum=0),
        window_id=_require_str(data.get("window_id"), "hdi_event.window_id"),
        device=device,  # type: ignore[arg-type]
        event_type=_require_str(data.get("event_type"), "hdi_event.event_type", non_empty=True),
        status=status,  # type: ignore[arg-type]
        payload=None if status == "DENIED" else (dict(payload) if payload is not None else None),
    )


def serialize_sensor_sample(sample: SensorSample) -> dict[str, Any]:
    return {
        "sample_id": int(sample.sample_id),
        "ts_ns": int(sample.ts_ns),
        "sensor_type": str(sample.sensor_type),
        "status": str(sample.status),
        "value": sample.value,
        "unit": sample.unit,
    }


def deserialize_sensor_sample(data: Mapping[str, Any]) -> SensorSample:
    if not isinstance(data, Mapping):
        raise IpcValidationError("sensor sample must be an object")
    status = _require_str(data.get("status"), "sensor_sample.status", non_empty=True)
    if status not in _SENSOR_STATUSES:
        raise IpcValidationError(f"invalid sensor_sample.status: {status!r}")
    unit = data.get("unit")
    if unit is not None:
        unit = _require_str(unit, "sensor_sample.unit")
    return SensorSample(
        sample_id=_require_int(data.get("sample_id"), "sensor_sample.sample_id", minimum=0),
        ts_ns=_require_int(data.get("ts_ns"), "sensor_sample.ts_ns", minimum=0),
        sensor_type=_require_str(data.get("sensor_type"), "sensor_sample.sensor_type", non_empty=True),
        status=status,  # type: ignore[arg-type]
        value=data.get("value"),
        unit=unit,
    )


def serialize_scene_node(node: SceneNode) -> dict[str, Any]:
    """Serialize any 2D or 3D SceneNode into its IPC v3 JSON dict representation."""
    if isinstance(node, ClearNode):
        return {"type": "ClearNode", "color_rgba": list(node.color_rgba)}
    if isinstance(node, ShaderRectNode):
        return {
            "type": "ShaderRectNode",
            "x": float(node.x),
            "y": float(node.y),
            "width": float(node.width),
            "height": float(node.height),
            "shader": str(node.shader),
            "color_rgba": list(node.color_rgba),
            "uniforms": [float(v) for v in node.uniforms],
            "z_index": int(node.z_index),
        }
    if isinstance(node, RectNode):
        return {
            "type": "RectNode",
            "x": float(node.x),
            "y": float(node.y),
            "width": float(node.width),
            "height": float(node.height),
            "color_rgba": list(node.color_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, RoundedRectNode):
        return {
            "type": "RoundedRectNode",
            "x": float(node.x),
            "y": float(node.y),
            "width": float(node.width),
            "height": float(node.height),
            "radius": float(node.radius),
            "color_rgba": list(node.color_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, CircleNode):
        return {
            "type": "CircleNode",
            "cx": float(node.cx),
            "cy": float(node.cy),
            "radius": float(node.radius),
            "fill_rgba": list(node.fill_rgba),
            "stroke_rgba": list(node.stroke_rgba),
            "stroke_width": float(node.stroke_width),
            "z_index": int(node.z_index),
        }
    if isinstance(node, TextNode):
        return {
            "type": "TextNode",
            "text": str(node.text),
            "x": float(node.x),
            "y": float(node.y),
            "font_family": str(node.font_family),
            "font_size_px": float(node.font_size_px),
            "color_rgba": list(node.color_rgba),
            "z_index": int(node.z_index),
            "max_width_px": float(node.max_width_px) if node.max_width_px is not None else None,
            "rotation_deg": float(node.rotation_deg),
            "cache_key": node.cache_key,
        }
    if isinstance(node, ImageNode):
        return {
            "type": "ImageNode",
            "image_id": str(node.image_id),
            "x": float(node.x),
            "y": float(node.y),
            "width": float(node.width),
            "height": float(node.height),
            "z_index": int(node.z_index),
        }
    if isinstance(node, SvgNode):
        return {
            "type": "SvgNode",
            "svg_markup": str(node.svg_markup),
            "x": float(node.x),
            "y": float(node.y),
            "width": float(node.width),
            "height": float(node.height),
            "opacity": float(node.opacity),
            "z_index": int(node.z_index),
        }
    if isinstance(node, CpuLayerNode):
        raise IpcValidationError(
            "CpuLayerNode cannot be serialized directly without an uploaded image_id; upload via asset.upload first"
        )
    if isinstance(node, Camera3DNode):
        return {
            "type": "Camera3DNode",
            "position": list(node.position),
            "target": list(node.target),
            "up": list(node.up),
            "fov_deg": float(node.fov_deg),
            "near": float(node.near),
            "far": float(node.far),
            "z_index": int(node.z_index),
        }
    if isinstance(node, Cube3DNode):
        return {
            "type": "Cube3DNode",
            "center": list(node.center),
            "size": float(node.size),
            "rotation": list(node.rotation),
            "color_rgba": list(node.color_rgba),
            "edge_rgba": list(node.edge_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, Cuboid3DNode):
        return {
            "type": "Cuboid3DNode",
            "center": list(node.center),
            "size": list(node.size),
            "rotation": list(node.rotation),
            "color_rgba": list(node.color_rgba),
            "edge_rgba": list(node.edge_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, RoundedCuboid3DNode):
        return {
            "type": "RoundedCuboid3DNode",
            "center": list(node.center),
            "size": list(node.size),
            "rotation": list(node.rotation),
            "radius": float(node.radius),
            "color_rgba": list(node.color_rgba),
            "edge_rgba": list(node.edge_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, Sphere3DNode):
        return {
            "type": "Sphere3DNode",
            "center": list(node.center),
            "radius": float(node.radius),
            "color_rgba": list(node.color_rgba),
            "edge_rgba": list(node.edge_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, Model3DNode):
        return {
            "type": "Model3DNode",
            "asset": str(node.asset),
            "center": list(node.center),
            "scale": list(node.scale),
            "rotation": list(node.rotation),
            "color_rgba": list(node.color_rgba),
            "edge_rgba": list(node.edge_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, Image3DNode):
        return {
            "type": "Image3DNode",
            "asset": str(node.asset),
            "center": list(node.center),
            "size": list(node.size),
            "rotation": list(node.rotation),
            "opacity": float(node.opacity),
            "z_index": int(node.z_index),
        }
    if isinstance(node, DotGrid3DNode):
        return {
            "type": "DotGrid3DNode",
            "center": list(node.center),
            "extent": float(node.extent),
            "spacing": float(node.spacing),
            "point_size": float(node.point_size),
            "color_rgba": list(node.color_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, DotPlane3DNode):
        return {
            "type": "DotPlane3DNode",
            "center": list(node.center),
            "width": float(node.width),
            "depth": float(node.depth),
            "spacing": float(node.spacing),
            "point_size": float(node.point_size),
            "color_rgba": list(node.color_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, InfiniteGround3DNode):
        return {
            "type": "InfiniteGround3DNode",
            "y": float(node.y),
            "z_max": float(node.z_max),
            "render_distance": float(node.render_distance),
            "color_rgba": list(node.color_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, InfiniteDotPlane3DNode):
        return {
            "type": "InfiniteDotPlane3DNode",
            "y": float(node.y),
            "z_max": float(node.z_max),
            "spacing": float(node.spacing),
            "point_size": float(node.point_size),
            "render_distance": float(node.render_distance),
            "color_rgba": list(node.color_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, InfiniteGrid3DNode):
        return {
            "type": "InfiniteGrid3DNode",
            "y": float(node.y),
            "minor_spacing": float(node.minor_spacing),
            "major_spacing": float(node.major_spacing),
            "render_distance": float(node.render_distance),
            "minor_rgba": list(node.minor_rgba),
            "major_rgba": list(node.major_rgba),
            "minor_width": float(node.minor_width),
            "major_width": float(node.major_width),
            "z_index": int(node.z_index),
        }
    if isinstance(node, Line3DNode):
        return {
            "type": "Line3DNode",
            "start": list(node.start),
            "end": list(node.end),
            "color_rgba": list(node.color_rgba),
            "width": float(node.width),
            "z_index": int(node.z_index),
        }
    if isinstance(node, GroundPlane3DNode):
        return {
            "type": "GroundPlane3DNode",
            "center": list(node.center),
            "width": float(node.width),
            "depth": float(node.depth),
            "color_rgba": list(node.color_rgba),
            "z_index": int(node.z_index),
        }
    if isinstance(node, Horizon3DNode):
        return {
            "type": "Horizon3DNode",
            "sky_rgba": list(node.sky_rgba),
            "ground_rgba": list(node.ground_rgba),
            "horizon_rgba": list(node.horizon_rgba),
            "sky_horizon_rgba": list(node.sky_horizon_rgba) if node.sky_horizon_rgba is not None else None,
            "horizon_width": float(node.horizon_width),
            "z_index": int(node.z_index),
        }
    if isinstance(node, Text3DNode):
        return {
            "type": "Text3DNode",
            "text": str(node.text),
            "position": list(node.position),
            "height": float(node.height),
            "depth": float(node.depth),
            "color_rgba": list(node.color_rgba),
            "side_rgba": list(node.side_rgba),
            "font_family": str(node.font_family),
            "z_index": int(node.z_index),
        }
    raise IpcValidationError(f"unsupported scene node type: {type(node)!r}")


def deserialize_scene_node(
    data: Mapping[str, Any],
    *,
    asset_store: AssetStore | None = None,
) -> SceneNode:
    """Deserialize and validate one IPC v3 scene node object into a SceneNode."""
    if not isinstance(data, Mapping):
        raise IpcValidationError("scene node must be an object")
    node_type = _require_str(data.get("type"), "scene_node.type", non_empty=True)
    if node_type not in SCENE_NODE_TYPES:
        raise IpcValidationError(f"unsupported scene node type: {node_type!r}")

    z_index = _require_int(data.get("z_index", 0), f"{node_type}.z_index")
    try:
        if node_type == "ClearNode":
            color = _require_rgba(data.get("color_rgba", [0, 0, 0, 255]), "ClearNode.color_rgba")
            return ClearNode(color_rgba=color)
        if node_type == "ShaderRectNode":
            shader = _require_str(data.get("shader", "solid"), "ShaderRectNode.shader")
            if shader not in {"solid", "full_suite_background"}:
                raise IpcValidationError(f"unsupported shader: {shader!r}")
            raw_uniforms = data.get("uniforms", [])
            if not isinstance(raw_uniforms, (list, tuple)):
                raise IpcValidationError("ShaderRectNode.uniforms must be a list")
            uniforms = tuple(_require_float(u, f"ShaderRectNode.uniforms[{i}]") for i, u in enumerate(raw_uniforms))
            return ShaderRectNode(
                x=_require_float(data.get("x"), "ShaderRectNode.x"),
                y=_require_float(data.get("y"), "ShaderRectNode.y"),
                width=_require_float(data.get("width"), "ShaderRectNode.width", exclusive_min=0.0),
                height=_require_float(data.get("height"), "ShaderRectNode.height", exclusive_min=0.0),
                shader=shader,  # type: ignore[arg-type]
                color_rgba=_require_rgba(data.get("color_rgba", [0, 0, 0, 255]), "ShaderRectNode.color_rgba"),
                uniforms=uniforms,
                z_index=z_index,
            )
        if node_type == "RectNode":
            return RectNode(
                x=_require_float(data.get("x"), "RectNode.x"),
                y=_require_float(data.get("y"), "RectNode.y"),
                width=_require_float(data.get("width"), "RectNode.width", exclusive_min=0.0),
                height=_require_float(data.get("height"), "RectNode.height", exclusive_min=0.0),
                color_rgba=_require_rgba(data.get("color_rgba"), "RectNode.color_rgba"),
                z_index=z_index,
            )
        if node_type == "RoundedRectNode":
            return RoundedRectNode(
                x=_require_float(data.get("x"), "RoundedRectNode.x"),
                y=_require_float(data.get("y"), "RoundedRectNode.y"),
                width=_require_float(data.get("width"), "RoundedRectNode.width", exclusive_min=0.0),
                height=_require_float(data.get("height"), "RoundedRectNode.height", exclusive_min=0.0),
                radius=_require_float(data.get("radius"), "RoundedRectNode.radius", minimum=0.0),
                color_rgba=_require_rgba(data.get("color_rgba"), "RoundedRectNode.color_rgba"),
                z_index=z_index,
            )
        if node_type == "CircleNode":
            return CircleNode(
                cx=_require_float(data.get("cx"), "CircleNode.cx"),
                cy=_require_float(data.get("cy"), "CircleNode.cy"),
                radius=_require_float(data.get("radius"), "CircleNode.radius", minimum=0.0),
                fill_rgba=_require_rgba(data.get("fill_rgba"), "CircleNode.fill_rgba"),
                stroke_rgba=_require_rgba(data.get("stroke_rgba", [0, 0, 0, 0]), "CircleNode.stroke_rgba"),
                stroke_width=_require_float(data.get("stroke_width", 0.0), "CircleNode.stroke_width", minimum=0.0),
                z_index=z_index,
            )
        if node_type == "TextNode":
            max_width_raw = data.get("max_width_px")
            max_width = None if max_width_raw is None else _require_float(max_width_raw, "TextNode.max_width_px", exclusive_min=0.0)
            cache_key_raw = data.get("cache_key")
            cache_key = None if cache_key_raw is None else _require_str(cache_key_raw, "TextNode.cache_key")
            return TextNode(
                text=_require_str(data.get("text"), "TextNode.text"),
                x=_require_float(data.get("x"), "TextNode.x"),
                y=_require_float(data.get("y"), "TextNode.y"),
                font_family=_require_str(data.get("font_family", "Comic Mono"), "TextNode.font_family"),
                font_size_px=_require_float(data.get("font_size_px", 14.0), "TextNode.font_size_px", exclusive_min=0.0),
                color_rgba=_require_rgba(data.get("color_rgba", [255, 255, 255, 255]), "TextNode.color_rgba"),
                z_index=z_index,
                max_width_px=max_width,
                rotation_deg=_require_float(data.get("rotation_deg", 0.0), "TextNode.rotation_deg"),
                cache_key=cache_key,
            )
        if node_type == "ImageNode":
            image_id = _require_str(data.get("image_id"), "ImageNode.image_id", non_empty=True)
            rgba = asset_store.get(image_id) if asset_store is not None else None
            return ImageNode(
                image_id=image_id,
                x=_require_float(data.get("x"), "ImageNode.x"),
                y=_require_float(data.get("y"), "ImageNode.y"),
                width=_require_float(data.get("width"), "ImageNode.width", exclusive_min=0.0),
                height=_require_float(data.get("height"), "ImageNode.height", exclusive_min=0.0),
                rgba=rgba,
                z_index=z_index,
            )
        if node_type == "SvgNode":
            return SvgNode(
                svg_markup=_require_str(data.get("svg_markup"), "SvgNode.svg_markup", non_empty=True),
                x=_require_float(data.get("x"), "SvgNode.x"),
                y=_require_float(data.get("y"), "SvgNode.y"),
                width=_require_float(data.get("width"), "SvgNode.width", exclusive_min=0.0),
                height=_require_float(data.get("height"), "SvgNode.height", exclusive_min=0.0),
                opacity=_require_float(data.get("opacity", 1.0), "SvgNode.opacity", minimum=0.0),
                z_index=z_index,
            )
        if node_type == "CpuLayerNode":
            image_id = _require_str(data.get("image_id"), "CpuLayerNode.image_id", non_empty=True)
            rgba = asset_store.get(image_id) if asset_store is not None else None
            if rgba is None:
                raise IpcValidationError(f"CpuLayerNode references unknown asset image_id: {image_id!r}")
            return CpuLayerNode(
                x=_require_float(data.get("x"), "CpuLayerNode.x"),
                y=_require_float(data.get("y"), "CpuLayerNode.y"),
                width=_require_float(data.get("width"), "CpuLayerNode.width", exclusive_min=0.0),
                height=_require_float(data.get("height"), "CpuLayerNode.height", exclusive_min=0.0),
                rgba=rgba,
                z_index=z_index,
            )
        if node_type == "Camera3DNode":
            return Camera3DNode(
                position=_require_vec3(data.get("position", [0.0, 0.0, 5.0]), "Camera3DNode.position"),
                target=_require_vec3(data.get("target", [0.0, 0.0, 0.0]), "Camera3DNode.target"),
                up=_require_vec3(data.get("up", [0.0, 1.0, 0.0]), "Camera3DNode.up"),
                fov_deg=_require_float(data.get("fov_deg", 60.0), "Camera3DNode.fov_deg", exclusive_min=0.0),
                near=_require_float(data.get("near", 0.1), "Camera3DNode.near", exclusive_min=0.0),
                far=_require_float(data.get("far", 100.0), "Camera3DNode.far", exclusive_min=0.0),
                z_index=z_index,
            )
        if node_type == "Cube3DNode":
            return Cube3DNode(
                center=_require_vec3(data.get("center", [0.0, 0.0, 0.0]), "Cube3DNode.center"),
                size=_require_float(data.get("size", 1.0), "Cube3DNode.size", exclusive_min=0.0),
                rotation=_require_vec3(data.get("rotation", [0.0, 0.0, 0.0]), "Cube3DNode.rotation"),
                color_rgba=_require_rgba(data.get("color_rgba", [80, 180, 255, 255]), "Cube3DNode.color_rgba"),
                edge_rgba=_require_rgba(data.get("edge_rgba", [255, 255, 255, 255]), "Cube3DNode.edge_rgba"),
                z_index=z_index,
            )
        if node_type == "Cuboid3DNode":
            return Cuboid3DNode(
                center=_require_vec3(data.get("center", [0.0, 0.0, 0.0]), "Cuboid3DNode.center"),
                size=_require_vec3(data.get("size", [1.0, 1.0, 1.0]), "Cuboid3DNode.size"),
                rotation=_require_vec3(data.get("rotation", [0.0, 0.0, 0.0]), "Cuboid3DNode.rotation"),
                color_rgba=_require_rgba(data.get("color_rgba", [80, 180, 255, 255]), "Cuboid3DNode.color_rgba"),
                edge_rgba=_require_rgba(data.get("edge_rgba", [255, 255, 255, 255]), "Cuboid3DNode.edge_rgba"),
                z_index=z_index,
            )
        if node_type == "RoundedCuboid3DNode":
            return RoundedCuboid3DNode(
                center=_require_vec3(data.get("center", [0.0, 0.0, 0.0]), "RoundedCuboid3DNode.center"),
                size=_require_vec3(data.get("size", [1.0, 1.0, 1.0]), "RoundedCuboid3DNode.size"),
                rotation=_require_vec3(data.get("rotation", [0.0, 0.0, 0.0]), "RoundedCuboid3DNode.rotation"),
                radius=_require_float(data.get("radius", 0.25), "RoundedCuboid3DNode.radius", exclusive_min=0.0),
                color_rgba=_require_rgba(data.get("color_rgba", [80, 180, 255, 255]), "RoundedCuboid3DNode.color_rgba"),
                edge_rgba=_require_rgba(data.get("edge_rgba", [255, 255, 255, 255]), "RoundedCuboid3DNode.edge_rgba"),
                z_index=z_index,
            )
        if node_type == "Sphere3DNode":
            return Sphere3DNode(
                center=_require_vec3(data.get("center", [0.0, 0.0, 0.0]), "Sphere3DNode.center"),
                radius=_require_float(data.get("radius", 1.0), "Sphere3DNode.radius", exclusive_min=0.0),
                color_rgba=_require_rgba(data.get("color_rgba", [246, 208, 146, 255]), "Sphere3DNode.color_rgba"),
                edge_rgba=_require_rgba(data.get("edge_rgba", [0, 0, 0, 0]), "Sphere3DNode.edge_rgba"),
                z_index=z_index,
            )
        if node_type == "Model3DNode":
            return Model3DNode(
                asset=_require_str(data.get("asset"), "Model3DNode.asset", non_empty=True),
                center=_require_vec3(data.get("center", [0.0, 0.0, 0.0]), "Model3DNode.center"),
                scale=_require_vec3(data.get("scale", [1.0, 1.0, 1.0]), "Model3DNode.scale"),
                rotation=_require_vec3(data.get("rotation", [0.0, 0.0, 0.0]), "Model3DNode.rotation"),
                color_rgba=_require_rgba(data.get("color_rgba", [198, 145, 255, 255]), "Model3DNode.color_rgba"),
                edge_rgba=_require_rgba(data.get("edge_rgba", [0, 0, 0, 0]), "Model3DNode.edge_rgba"),
                z_index=z_index,
            )
        if node_type == "Image3DNode":
            return Image3DNode(
                asset=_require_str(data.get("asset"), "Image3DNode.asset", non_empty=True),
                center=_require_vec3(data.get("center", [0.0, 0.0, 0.0]), "Image3DNode.center"),
                size=_require_vec2(data.get("size", [1.0, 1.0]), "Image3DNode.size"),
                rotation=_require_vec3(data.get("rotation", [0.0, 0.0, 0.0]), "Image3DNode.rotation"),
                opacity=_require_float(data.get("opacity", 1.0), "Image3DNode.opacity", minimum=0.0),
                z_index=z_index,
            )
        if node_type == "DotGrid3DNode":
            return DotGrid3DNode(
                center=_require_vec3(data.get("center", [0.0, 0.0, 0.0]), "DotGrid3DNode.center"),
                extent=_require_float(data.get("extent", 8.0), "DotGrid3DNode.extent", exclusive_min=0.0),
                spacing=_require_float(data.get("spacing", 0.5), "DotGrid3DNode.spacing", exclusive_min=0.0),
                point_size=_require_float(data.get("point_size", 2.0), "DotGrid3DNode.point_size", exclusive_min=0.0),
                color_rgba=_require_rgba(data.get("color_rgba", [120, 170, 220, 120]), "DotGrid3DNode.color_rgba"),
                z_index=z_index,
            )
        if node_type == "DotPlane3DNode":
            return DotPlane3DNode(
                center=_require_vec3(data.get("center", [0.0, 0.0, 0.0]), "DotPlane3DNode.center"),
                width=_require_float(data.get("width", 8.0), "DotPlane3DNode.width", exclusive_min=0.0),
                depth=_require_float(data.get("depth", 8.0), "DotPlane3DNode.depth", exclusive_min=0.0),
                spacing=_require_float(data.get("spacing", 0.5), "DotPlane3DNode.spacing", exclusive_min=0.0),
                point_size=_require_float(data.get("point_size", 2.0), "DotPlane3DNode.point_size", exclusive_min=0.0),
                color_rgba=_require_rgba(data.get("color_rgba", [140, 190, 225, 170]), "DotPlane3DNode.color_rgba"),
                z_index=z_index,
            )
        if node_type == "InfiniteGround3DNode":
            return InfiniteGround3DNode(
                y=_require_float(data.get("y", 0.0), "InfiniteGround3DNode.y"),
                z_max=_require_float(data.get("z_max", 0.0), "InfiniteGround3DNode.z_max"),
                render_distance=_require_float(data.get("render_distance", 120.0), "InfiniteGround3DNode.render_distance", exclusive_min=0.0),
                color_rgba=_require_rgba(data.get("color_rgba", [26, 46, 34, 255]), "InfiniteGround3DNode.color_rgba"),
                z_index=_require_int(data.get("z_index", -20), "InfiniteGround3DNode.z_index"),
            )
        if node_type == "InfiniteDotPlane3DNode":
            return InfiniteDotPlane3DNode(
                y=_require_float(data.get("y", 0.0), "InfiniteDotPlane3DNode.y"),
                z_max=_require_float(data.get("z_max", 0.0), "InfiniteDotPlane3DNode.z_max"),
                spacing=_require_float(data.get("spacing", 0.5), "InfiniteDotPlane3DNode.spacing", exclusive_min=0.0),
                point_size=_require_float(data.get("point_size", 2.0), "InfiniteDotPlane3DNode.point_size", exclusive_min=0.0),
                render_distance=_require_float(data.get("render_distance", 80.0), "InfiniteDotPlane3DNode.render_distance", exclusive_min=0.0),
                color_rgba=_require_rgba(data.get("color_rgba", [140, 190, 225, 170]), "InfiniteDotPlane3DNode.color_rgba"),
                z_index=z_index,
            )
        if node_type == "InfiniteGrid3DNode":
            return InfiniteGrid3DNode(
                y=_require_float(data.get("y", 0.0), "InfiniteGrid3DNode.y"),
                minor_spacing=_require_float(data.get("minor_spacing", 1.0), "InfiniteGrid3DNode.minor_spacing", exclusive_min=0.0),
                major_spacing=_require_float(data.get("major_spacing", 5.0), "InfiniteGrid3DNode.major_spacing", exclusive_min=0.0),
                render_distance=_require_float(data.get("render_distance", 180.0), "InfiniteGrid3DNode.render_distance", exclusive_min=0.0),
                minor_rgba=_require_rgba(data.get("minor_rgba", [204, 212, 218, 95]), "InfiniteGrid3DNode.minor_rgba"),
                major_rgba=_require_rgba(data.get("major_rgba", [58, 118, 190, 145]), "InfiniteGrid3DNode.major_rgba"),
                minor_width=_require_float(data.get("minor_width", 1.0), "InfiniteGrid3DNode.minor_width", exclusive_min=0.0),
                major_width=_require_float(data.get("major_width", 1.35), "InfiniteGrid3DNode.major_width", exclusive_min=0.0),
                z_index=_require_int(data.get("z_index", -10), "InfiniteGrid3DNode.z_index"),
            )
        if node_type == "Line3DNode":
            return Line3DNode(
                start=_require_vec3(data.get("start"), "Line3DNode.start"),
                end=_require_vec3(data.get("end"), "Line3DNode.end"),
                color_rgba=_require_rgba(data.get("color_rgba", [255, 255, 255, 255]), "Line3DNode.color_rgba"),
                width=_require_float(data.get("width", 1.0), "Line3DNode.width", exclusive_min=0.0),
                z_index=z_index,
            )
        if node_type == "GroundPlane3DNode":
            return GroundPlane3DNode(
                center=_require_vec3(data.get("center", [0.0, 0.0, -20.0]), "GroundPlane3DNode.center"),
                width=_require_float(data.get("width", 40.0), "GroundPlane3DNode.width", exclusive_min=0.0),
                depth=_require_float(data.get("depth", 40.0), "GroundPlane3DNode.depth", exclusive_min=0.0),
                color_rgba=_require_rgba(data.get("color_rgba", [26, 46, 34, 255]), "GroundPlane3DNode.color_rgba"),
                z_index=_require_int(data.get("z_index", -20), "GroundPlane3DNode.z_index"),
            )
        if node_type == "Horizon3DNode":
            sky_horizon_raw = data.get("sky_horizon_rgba")
            sky_horizon = None if sky_horizon_raw is None else _require_rgba(sky_horizon_raw, "Horizon3DNode.sky_horizon_rgba")
            return Horizon3DNode(
                sky_rgba=_require_rgba(data.get("sky_rgba", [228, 238, 246, 255]), "Horizon3DNode.sky_rgba"),
                ground_rgba=_require_rgba(data.get("ground_rgba", [236, 232, 220, 255]), "Horizon3DNode.ground_rgba"),
                horizon_rgba=_require_rgba(data.get("horizon_rgba", [150, 160, 168, 255]), "Horizon3DNode.horizon_rgba"),
                sky_horizon_rgba=sky_horizon,
                horizon_width=_require_float(data.get("horizon_width", 0.012), "Horizon3DNode.horizon_width", exclusive_min=0.0),
                z_index=_require_int(data.get("z_index", -100), "Horizon3DNode.z_index"),
            )
        if node_type == "Text3DNode":
            return Text3DNode(
                text=_require_str(data.get("text"), "Text3DNode.text", non_empty=True),
                position=_require_vec3(data.get("position", [0.0, 0.0, 0.0]), "Text3DNode.position"),
                height=_require_float(data.get("height", 0.4), "Text3DNode.height", exclusive_min=0.0),
                depth=_require_float(data.get("depth", 0.12), "Text3DNode.depth", minimum=0.0),
                color_rgba=_require_rgba(data.get("color_rgba", [235, 246, 255, 255]), "Text3DNode.color_rgba"),
                side_rgba=_require_rgba(data.get("side_rgba", [48, 76, 98, 255]), "Text3DNode.side_rgba"),
                font_family=_require_str(data.get("font_family", "Inter"), "Text3DNode.font_family"),
                z_index=z_index,
            )
    except ValueError as exc:
        raise IpcValidationError(f"invalid {node_type}: {exc}") from exc
    raise IpcValidationError(f"unsupported scene node type: {node_type!r}")


def parse_scene_submit_payload(
    payload: Mapping[str, Any],
    *,
    asset_store: AssetStore | None = None,
) -> tuple[tuple[int, int, int, int] | None, bool, tuple[float, float], str | None, int, tuple[SceneNode, ...]]:
    """Validate and parse a `scene.submit` payload into strongly typed components."""
    if not isinstance(payload, Mapping):
        raise IpcValidationError("scene.submit payload must be an object")
    clear_raw = payload.get("clear_rgba")
    clear_rgba = None if clear_raw is None else _require_rgba(clear_raw, "scene.submit.clear_rgba")
    retained = _require_bool(payload.get("retained", False), "scene.submit.retained")
    offset_raw = payload.get("content_offset", [0.0, 0.0])
    if isinstance(offset_raw, Mapping):
        content_offset = (
            _require_float(offset_raw.get("x", 0.0), "scene.submit.content_offset.x"),
            _require_float(offset_raw.get("y", 0.0), "scene.submit.content_offset.y"),
        )
    else:
        content_offset = _require_vec2(offset_raw, "scene.submit.content_offset")
    presentation_mode_raw = payload.get("presentation_mode")
    presentation_mode: str | None = None
    if presentation_mode_raw is not None:
        presentation_mode = _require_str(presentation_mode_raw, "scene.submit.presentation_mode")
        if presentation_mode not in _PRESENTATION_MODES:
            raise IpcValidationError(f"unsupported presentation_mode: {presentation_mode!r}")
    adaptive_quality_tier = _require_int(
        payload.get("adaptive_quality_tier", 0), "scene.submit.adaptive_quality_tier", minimum=0
    )
    raw_nodes = payload.get("nodes")
    if not isinstance(raw_nodes, list):
        raise IpcValidationError("scene.submit.nodes must be a list")
    nodes = tuple(deserialize_scene_node(item, asset_store=asset_store) for item in raw_nodes)
    return (clear_rgba, retained, content_offset, presentation_mode, adaptive_quality_tier, nodes)


@dataclass(frozen=True)
class RpcRequest:
    req_id: ReqId
    method: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RpcResponse:
    req_id: ReqId
    ok: bool
    status: Literal["OK", "DENIED", "ERROR"]
    result: Any = None
    error: dict[str, Any] | None = None

    def to_wire(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "v": IPC_PROTOCOL_V3,
            "type": "host.rpc_response",
            "req_id": self.req_id,
            "ok": bool(self.ok),
            "status": self.status,
        }
        if self.result is not None or self.ok:
            payload["result"] = self.result
        if self.error is not None:
            payload["error"] = dict(self.error)
        return payload


@dataclass
class RpcContext:
    ctx: AppContext
    req_id: ReqId
    method: str
    asset_store: AssetStore
    app_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


RpcHandler = Callable[[RpcContext, dict[str, Any]], Any]


class RpcDispatcherProtocol(Protocol):
    def dispatch(self, request: RpcRequest, rpc_ctx: RpcContext) -> RpcResponse:
        ...


@dataclass(frozen=True)
class _RegisteredHandler:
    handler: RpcHandler
    required_capability: str | None = None


class RpcDispatcher:
    """Pluggable RPC dispatcher with exact-method, prefix, and fallback registry hooks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._exact: dict[str, _RegisteredHandler] = {}
        self._prefixes: dict[str, _RegisteredHandler] = {}
        self._fallback: RpcHandler | None = None

    def register(
        self,
        method: str,
        handler: RpcHandler,
        *,
        required_capability: str | None = None,
        overwrite: bool = False,
    ) -> None:
        name = _require_str(method, "rpc method", non_empty=True)
        if not callable(handler):
            raise TypeError("handler must be callable")
        with self._lock:
            if not overwrite and name in self._exact:
                raise ValueError(f"rpc method already registered: {name}")
            self._exact[name] = _RegisteredHandler(handler=handler, required_capability=required_capability)

    def register_prefix(
        self,
        prefix: str,
        handler: RpcHandler,
        *,
        required_capability: str | None = None,
        overwrite: bool = False,
    ) -> None:
        norm = _require_str(prefix, "rpc prefix", non_empty=True)
        if not callable(handler):
            raise TypeError("handler must be callable")
        with self._lock:
            if not overwrite and norm in self._prefixes:
                raise ValueError(f"rpc prefix already registered: {norm}")
            self._prefixes[norm] = _RegisteredHandler(handler=handler, required_capability=required_capability)

    def set_fallback(self, handler: RpcHandler | None) -> None:
        """Install an optional fallback dispatcher hook (e.g. P1-PR0 capability/RPC registry)."""
        if handler is not None and not callable(handler):
            raise TypeError("fallback handler must be callable or None")
        with self._lock:
            self._fallback = handler

    def has_handler(self, method: str) -> bool:
        with self._lock:
            if method in self._exact:
                return True
            if any(method.startswith(prefix) for prefix in self._prefixes):
                return True
            return self._fallback is not None

    def registered_methods(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._exact.keys()))

    def dispatch(self, request: RpcRequest, rpc_ctx: RpcContext) -> RpcResponse:
        with self._lock:
            entry = self._exact.get(request.method)
            if entry is None:
                matching_prefixes = [p for p in self._prefixes if request.method.startswith(p)]
                if matching_prefixes:
                    best = max(matching_prefixes, key=len)
                    entry = self._prefixes[best]
            fallback = self._fallback

        if entry is None and fallback is None:
            return RpcResponse(
                req_id=request.req_id,
                ok=False,
                status="ERROR",
                error={"code": "METHOD_NOT_FOUND", "message": f"unsupported rpc method: {request.method}"},
            )

        if entry is not None and entry.required_capability is not None:
            if not rpc_ctx.ctx.has_capability(entry.required_capability):
                return RpcResponse(
                    req_id=request.req_id,
                    ok=False,
                    status="DENIED",
                    error={
                        "code": "CAPABILITY_DENIED",
                        "message": f"missing capability: {entry.required_capability}",
                        "capability": entry.required_capability,
                    },
                )

        target_handler = entry.handler if entry is not None else fallback
        assert target_handler is not None
        try:
            raw_result = target_handler(rpc_ctx, dict(request.params))
        except KeyError:
            if entry is None:
                return RpcResponse(
                    req_id=request.req_id,
                    ok=False,
                    status="ERROR",
                    error={"code": "METHOD_NOT_FOUND", "message": f"unsupported rpc method: {request.method}"},
                )
            return RpcResponse(
                req_id=request.req_id,
                ok=False,
                status="ERROR",
                error={"code": "INVALID_PARAMS", "message": f"missing required parameter for {request.method}"},
            )
        except PermissionError as exc:
            return RpcResponse(
                req_id=request.req_id,
                ok=False,
                status="DENIED",
                error={"code": "CAPABILITY_DENIED", "message": str(exc)},
            )
        except IpcRpcError as exc:
            err: dict[str, Any] = {"code": exc.code, "message": exc.message}
            if exc.capability is not None:
                err["capability"] = exc.capability
            if exc.details is not None:
                err["details"] = exc.details
            return RpcResponse(req_id=request.req_id, ok=False, status=exc.status, error=err)
        except (IpcValidationError, ValueError, TypeError) as exc:
            return RpcResponse(
                req_id=request.req_id,
                ok=False,
                status="ERROR",
                error={"code": "INVALID_PARAMS", "message": str(exc)},
            )
        except Exception as exc:  # noqa: BLE001
            return RpcResponse(
                req_id=request.req_id,
                ok=False,
                status="ERROR",
                error={"code": "INTERNAL_ERROR", "message": str(exc)},
            )

        if isinstance(raw_result, RpcResponse):
            return RpcResponse(
                req_id=request.req_id,
                ok=raw_result.ok,
                status=raw_result.status,
                result=raw_result.result,
                error=raw_result.error,
            )
        return RpcResponse(req_id=request.req_id, ok=True, status="OK", result=raw_result)


def register_core_rpc_handlers(
    dispatcher: RpcDispatcher,
    *,
    on_invalidate: Callable[[str | None], None] | None = None,
    on_set_continuous_render: Callable[[bool], None] | None = None,
    overwrite: bool = True,
) -> None:
    """Register core IPC v3 RPC methods (`sensor.read`, `asset.upload`, scene offset, pacing)."""

    def _handle_sensor_read(rpc_ctx: RpcContext, params: dict[str, Any]) -> RpcResponse:
        sensor_type = _require_str(params.get("sensor_type"), "sensor.read.sensor_type", non_empty=True)
        sample = rpc_ctx.ctx.read_sensor(sensor_type)
        serialized = serialize_sensor_sample(sample)
        if sample.status == "DENIED":
            return RpcResponse(
                req_id=rpc_ctx.req_id,
                ok=False,
                status="DENIED",
                result=serialized,
                error={
                    "code": "SENSOR_DENIED",
                    "message": f"sensor read denied: {sensor_type}",
                    "sensor_type": sensor_type,
                },
            )
        return RpcResponse(req_id=rpc_ctx.req_id, ok=True, status="OK", result=serialized)

    def _handle_asset_upload(rpc_ctx: RpcContext, params: dict[str, Any]) -> dict[str, Any]:
        return rpc_ctx.asset_store.ingest_payload(params).to_dict()

    def _handle_scene_set_content_offset(rpc_ctx: RpcContext, params: dict[str, Any]) -> dict[str, Any]:
        if not rpc_ctx.ctx.has_capability("window.write"):
            raise PermissionError("missing capability: window.write")
        x = _require_float(params.get("x"), "scene.set_content_offset.x")
        y = _require_float(params.get("y"), "scene.set_content_offset.y")
        event = rpc_ctx.ctx.set_scene_content_offset(x, y)
        return {
            "x": x,
            "y": y,
            "revision": event.revision if event is not None else None,
        }

    dispatcher.register("sensor.read", _handle_sensor_read, overwrite=overwrite)
    dispatcher.register("asset.upload", _handle_asset_upload, overwrite=overwrite)
    dispatcher.register("scene.set_content_offset", _handle_scene_set_content_offset, overwrite=overwrite)

    if on_invalidate is not None:
        def _handle_invalidate(rpc_ctx: RpcContext, params: dict[str, Any]) -> dict[str, Any]:
            _ = rpc_ctx
            reason = params.get("reason")
            if reason is not None:
                reason = _require_str(reason, "pacing.invalidate.reason")
            on_invalidate(reason)
            return {"invalidated": True}

        dispatcher.register("pacing.invalidate", _handle_invalidate, overwrite=overwrite)

    if on_set_continuous_render is not None:
        def _handle_set_continuous_render(rpc_ctx: RpcContext, params: dict[str, Any]) -> dict[str, Any]:
            _ = rpc_ctx
            enabled = _require_bool(params.get("enabled"), "pacing.set_continuous_render.enabled")
            on_set_continuous_render(enabled)
            return {"continuous_render": enabled}

        dispatcher.register("pacing.set_continuous_render", _handle_set_continuous_render, overwrite=overwrite)


def attach_rpc_registry(
    dispatcher: RpcDispatcher,
    registry: RpcHandlerRegistry | None = None,
) -> RpcHandlerRegistry:
    """Connect P1-PR0's ``RpcHandlerRegistry`` into ``RpcDispatcher.set_fallback``."""
    from .rpc_registry import (
        RPC_ERROR_CAPABILITY_DENIED,
        RPC_ERROR_INTERNAL,
        RPC_ERROR_INVALID_PARAMS,
        RpcCapabilityDeniedError,
        RpcInvalidParamsError,
        UnknownRpcMethodError,
        get_default_rpc_registry,
    )

    target = registry if registry is not None else get_default_rpc_registry()

    def _fallback(rpc_ctx: RpcContext, params: dict[str, Any]) -> Any:
        checker = getattr(rpc_ctx.ctx, "has_capability", None)
        granted = None if callable(checker) else getattr(rpc_ctx.ctx, "granted_capabilities", None)
        try:
            return target.dispatch(
                rpc_ctx.method,
                params,
                context=rpc_ctx,
                req_id=rpc_ctx.req_id,
                app_id=rpc_ctx.app_id,
                protocol_version=str(IPC_PROTOCOL_V3),
                granted_capabilities=granted,
                capability_checker=checker if callable(checker) else None,
            )
        except UnknownRpcMethodError:
            raise
        except RpcCapabilityDeniedError as exc:
            raise IpcRpcError(
                RPC_ERROR_CAPABILITY_DENIED,
                str(exc),
                status="DENIED",
                capability=exc.capability,
            ) from exc
        except RpcInvalidParamsError as exc:
            raise IpcRpcError(
                RPC_ERROR_INVALID_PARAMS,
                str(exc),
                status="ERROR",
            ) from exc
        except KeyError as exc:
            raise IpcRpcError(
                RPC_ERROR_INTERNAL,
                str(exc),
                status="ERROR",
            ) from exc

    dispatcher.set_fallback(_fallback)
    return target


@dataclass
class _ControlRecord:
    control_id: str
    kind: str
    handle: Any
    x: float
    y: float
    width: float
    height: float
    visible: bool
    focused: bool = False
    props: dict[str, Any] = field(default_factory=dict)

    def to_snapshot(self) -> dict[str, Any]:
        props = dict(self.props)
        if self.kind == "text_field":
            val = getattr(self.handle, "value", None)
            if isinstance(val, str):
                props["value"] = val
        elif self.kind == "web_view":
            can_go_back = getattr(self.handle, "can_go_back", None)
            if callable(can_go_back):
                can_go_back = bool(can_go_back())
            if isinstance(can_go_back, bool):
                props["can_go_back"] = can_go_back
        return {
            "control_id": self.control_id,
            "kind": self.kind,
            "x": float(self.x),
            "y": float(self.y),
            "width": float(self.width),
            "height": float(self.height),
            "frame": [float(self.x), float(self.y), float(self.width), float(self.height)],
            "visible": bool(self.visible),
            "focused": bool(self.focused),
            "props": props,
        }


_CONTROL_ENVELOPE_KEYS: frozenset[str] = frozenset({"v", "type", "op", "req_id", "control_id", "kind", "props"})


class NativeControlProxy:
    """Declarative host-side proxy for native controls over Process-Lane IPC v3."""

    def __init__(
        self,
        *,
        bridge: NativeControlBridge | NullNativeControlBridge | None = None,
        bridge_provider: Callable[[], NativeControlBridge | NullNativeControlBridge | None] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._explicit_bridge = bridge
        self._bridge_provider = bridge_provider
        self._null_bridge: NullNativeControlBridge | None = None
        self._on_event = on_event
        self._lock = threading.RLock()
        self._controls: dict[str, _ControlRecord] = {}
        self._events: list[dict[str, Any]] = []
        self._suppress_echo_ids: set[str] = set()

    def _resolve_bridge(self) -> Any:
        if self._explicit_bridge is not None:
            return self._explicit_bridge
        if self._bridge_provider is not None:
            provided = self._bridge_provider()
            if provided is not None:
                return provided
        from .native_controls import NullNativeControlBridge, active_native_control_bridge

        active = active_native_control_bridge()
        if active is not None:
            return active
        if self._null_bridge is None:
            self._null_bridge = NullNativeControlBridge()
        return self._null_bridge

    @property
    def available(self) -> bool:
        try:
            return bool(getattr(self._resolve_bridge(), "available", False))
        except Exception:  # noqa: BLE001
            return False

    @property
    def capabilities(self) -> tuple[str, ...]:
        return tuple(sorted(CONTROL_KINDS))

    def _extract_props(self, op: Mapping[str, Any]) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        raw_props = op.get("props")
        if raw_props is not None:
            if not isinstance(raw_props, Mapping):
                raise IpcValidationError("control props must be an object")
            merged.update(dict(raw_props))
        for key, value in op.items():
            if key not in _CONTROL_ENVELOPE_KEYS and key not in merged:
                merged[key] = value
        return merged

    def _resolve_geometry(
        self,
        props: Mapping[str, Any],
        *,
        default: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
    ) -> tuple[float, float, float, float]:
        x, y, width, height = default
        if "frame" in props and props["frame"] is not None:
            raw_frame = props["frame"]
            if not isinstance(raw_frame, (list, tuple)) or len(raw_frame) != 4:
                raise IpcValidationError("control.frame must be a 4-number array [x, y, width, height]")
            x = _require_float(raw_frame[0], "control.frame[0]")
            y = _require_float(raw_frame[1], "control.frame[1]")
            width = _require_float(raw_frame[2], "control.frame[2]", minimum=0.0)
            height = _require_float(raw_frame[3], "control.frame[3]", minimum=0.0)
        if "x" in props and props["x"] is not None:
            x = _require_float(props["x"], "control.x")
        if "y" in props and props["y"] is not None:
            y = _require_float(props["y"], "control.y")
        if "width" in props and props["width"] is not None:
            width = _require_float(props["width"], "control.width", minimum=0.0)
        if "height" in props and props["height"] is not None:
            height = _require_float(props["height"], "control.height", minimum=0.0)
        return (x, y, width, height)

    def _resolve_within_handle(self, within_id: Any) -> Any | None:
        if within_id is None:
            return None
        parent_id = _require_str(within_id, "control.within", non_empty=True)
        parent = self._controls.get(parent_id)
        if parent is None:
            raise IpcValidationError(f"unknown parent glass_surface control_id: {parent_id!r}")
        if parent.kind != "glass_surface":
            raise IpcValidationError(f"control.within must reference a glass_surface, got {parent.kind!r}")
        return parent.handle

    def emit_event(
        self,
        control_id: str,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = _require_str(control_id, "control_event.control_id", non_empty=True)
        etype = _require_str(event_type, "control_event.event_type", non_empty=True)
        ev_payload = dict(payload) if payload is not None else {}
        event = {
            "control_id": cid,
            "event_type": etype,
            "payload": ev_payload,
        }
        with self._lock:
            record = self._controls.get(cid)
            if record is not None and record.kind == "text_field" and etype in {"text_field.change", "text_field.submit"}:
                if isinstance(ev_payload.get("value"), str):
                    record.props["value"] = ev_payload["value"]
            elif record is not None and record.kind == "web_view" and etype == "web_view.nav_state":
                if isinstance(ev_payload.get("can_go_back"), bool):
                    record.props["can_go_back"] = ev_payload["can_go_back"]
            self._events.append(event)
        if self._on_event is not None:
            self._on_event(dict(event))
        return event

    def drain_events(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self._events:
                return []
            out = list(self._events)
            self._events.clear()
            return out

    def upsert(
        self,
        control_id: str,
        kind: str | None = None,
        *,
        props: Mapping[str, Any] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        cid = _require_str(control_id, "control.upsert.control_id", non_empty=True)
        merged: dict[str, Any] = dict(props or {})
        for k, v in extra.items():
            if k not in merged:
                merged[k] = v

        with self._lock:
            existing = self._controls.get(cid)
            if existing is not None:
                if kind is not None:
                    norm_kind = _require_str(kind, "control.upsert.kind", non_empty=True)
                    if norm_kind != existing.kind:
                        raise IpcValidationError(
                            f"control {cid!r} already exists with kind {existing.kind!r}, cannot change to {norm_kind!r}"
                        )
                self._update_record_locked(existing, merged)
                return existing.to_snapshot()

            norm_kind = _require_str(kind, "control.upsert.kind", non_empty=True)
            if norm_kind not in CONTROL_KINDS:
                raise IpcValidationError(f"unsupported control kind: {norm_kind!r}")
            record = self._create_record_locked(cid, norm_kind, merged)
            self._controls[cid] = record
            return record.to_snapshot()

    def _create_record_locked(self, cid: str, kind: str, props: dict[str, Any]) -> _ControlRecord:
        bridge = self._resolve_bridge()
        x, y, width, height = self._resolve_geometry(props)
        visible = _require_bool(props.get("visible", True), "control.visible")
        stored_props: dict[str, Any] = {}

        if kind == "text_field":
            placeholder = _require_str(props.get("placeholder", ""), "text_field.placeholder")
            value = _require_str(props.get("value", ""), "text_field.value")
            secure = _require_bool(props.get("secure", False), "text_field.secure")
            bordered = _require_bool(props.get("bordered", True), "text_field.bordered")
            within_id = props.get("within")
            within_handle = self._resolve_within_handle(within_id)

            def _on_change(new_val: str) -> None:
                with self._lock:
                    if cid in self._suppress_echo_ids:
                        return
                self.emit_event(cid, "text_field.change", {"value": str(new_val)})

            def _on_submit(submitted_val: str) -> None:
                self.emit_event(cid, "text_field.submit", {"value": str(submitted_val)})

            handle = bridge.create_text_field(
                x=x,
                y=y,
                width=width,
                height=height,
                placeholder=placeholder,
                value=value,
                secure=secure,
                within=within_handle,
                bordered=bordered,
                on_change=_on_change,
                on_submit=_on_submit,
            )
            stored_props.update(
                {
                    "placeholder": placeholder,
                    "value": value,
                    "secure": secure,
                    "bordered": bordered,
                }
            )
            if within_id is not None:
                stored_props["within"] = str(within_id)

        elif kind == "button":
            title = _require_str(props.get("title", ""), "button.title")
            enabled = _require_bool(props.get("enabled", True), "button.enabled")
            within_id = props.get("within")
            within_handle = self._resolve_within_handle(within_id)

            def _on_press() -> None:
                self.emit_event(cid, "button.press", {})

            handle = bridge.create_button(
                x=x,
                y=y,
                width=width,
                height=height,
                title=title,
                within=within_handle,
                on_press=_on_press,
            )
            if not enabled:
                handle.set_enabled(False)
            stored_props.update({"title": title, "enabled": enabled})
            if within_id is not None:
                stored_props["within"] = str(within_id)

        elif kind == "glass_surface":
            corner_radius = _require_float(props.get("corner_radius", 0.0), "glass_surface.corner_radius", minimum=0.0)
            style = _require_str(props.get("style", "regular"), "glass_surface.style", non_empty=True)
            handle = bridge.create_glass_surface(
                x=x,
                y=y,
                width=width,
                height=height,
                corner_radius=corner_radius,
                style=style,
            )
            stored_props.update({"corner_radius": corner_radius, "style": style})

        elif kind == "web_view":
            redirect_prefix = _require_str(props.get("redirect_prefix", ""), "web_view.redirect_prefix")
            url_raw = props.get("url")
            url = None if url_raw is None else _require_str(url_raw, "web_view.url", non_empty=True)

            def _on_redirect(redirect_url: str) -> None:
                self.emit_event(cid, "web_view.redirect", {"url": str(redirect_url)})

            def _on_nav_state() -> None:
                can_back = False
                with self._lock:
                    rec = self._controls.get(cid)
                    if rec is not None:
                        can_back = bool(getattr(rec.handle, "can_go_back", False))
                self.emit_event(cid, "web_view.nav_state", {"can_go_back": can_back})

            handle = bridge.create_web_view(
                x=x,
                y=y,
                width=width,
                height=height,
                redirect_prefix=redirect_prefix,
                on_redirect=_on_redirect,
                on_navigation_state=_on_nav_state,
            )
            stored_props.update(
                {
                    "redirect_prefix": redirect_prefix,
                    "url": url,
                    "can_go_back": bool(getattr(handle, "can_go_back", False)),
                }
            )
            if url is not None:
                handle.load_url(url)
        else:
            raise IpcValidationError(f"unsupported control kind: {kind!r}")

        if not visible:
            handle.hide()

        return _ControlRecord(
            control_id=cid,
            kind=kind,
            handle=handle,
            x=x,
            y=y,
            width=width,
            height=height,
            visible=visible,
            focused=False,
            props=stored_props,
        )

    def _update_record_locked(self, record: _ControlRecord, props: dict[str, Any]) -> None:
        if any(k in props for k in ("frame", "x", "y", "width", "height")):
            x, y, width, height = self._resolve_geometry(
                props,
                default=(record.x, record.y, record.width, record.height),
            )
            record.handle.set_frame(x, y, width, height)
            record.x, record.y, record.width, record.height = x, y, width, height

        if "visible" in props and props["visible"] is not None:
            visible = _require_bool(props["visible"], "control.visible")
            if visible:
                record.handle.show()
            else:
                record.handle.hide()
            record.visible = visible

        if record.kind == "text_field":
            if "value" in props and props["value"] is not None:
                val = _require_str(props["value"], "text_field.value")
                self._set_text_field_value_locked(record, val)
            if "placeholder" in props and props["placeholder"] is not None:
                record.props["placeholder"] = _require_str(props["placeholder"], "text_field.placeholder")
        elif record.kind == "button":
            if "enabled" in props and props["enabled"] is not None:
                enabled = _require_bool(props["enabled"], "button.enabled")
                record.handle.set_enabled(enabled)
                record.props["enabled"] = enabled
            if "title" in props and props["title"] is not None:
                title = _require_str(props["title"], "button.title")
                record.props["title"] = title
                if hasattr(record.handle, "title"):
                    try:
                        record.handle.title = title
                    except AttributeError:
                        pass
        elif record.kind == "glass_surface":
            if "corner_radius" in props and props["corner_radius"] is not None:
                record.props["corner_radius"] = _require_float(
                    props["corner_radius"], "glass_surface.corner_radius", minimum=0.0
                )
            if "style" in props and props["style"] is not None:
                record.props["style"] = _require_str(props["style"], "glass_surface.style", non_empty=True)
        elif record.kind == "web_view":
            if "url" in props and props["url"] is not None:
                url = _require_str(props["url"], "web_view.url", non_empty=True)
                record.props["url"] = url
                record.handle.load_url(url)
            if props.get("go_back") is True:
                record.handle.go_back()

    def _set_text_field_value_locked(self, record: _ControlRecord, value: str) -> None:
        self._suppress_echo_ids.add(record.control_id)
        try:
            record.handle.set_value(value)
        finally:
            self._suppress_echo_ids.discard(record.control_id)
        record.props["value"] = value

    def remove(self, control_id: str) -> dict[str, Any]:
        cid = _require_str(control_id, "control.remove.control_id", non_empty=True)
        with self._lock:
            record = self._controls.pop(cid, None)
            if record is None:
                return {"control_id": cid, "removed": False}
            record.handle.destroy()
            return {"control_id": cid, "removed": True}

    def focus(self, control_id: str) -> dict[str, Any]:
        cid = _require_str(control_id, "control.focus.control_id", non_empty=True)
        with self._lock:
            record = self._controls.get(cid)
            if record is None:
                raise IpcValidationError(f"unknown control_id: {cid!r}")
            for other in self._controls.values():
                if other.control_id != cid and other.focused:
                    resign_fn = getattr(other.handle, "resign", None)
                    if callable(resign_fn):
                        resign_fn()
                    other.focused = False
            focus_fn = getattr(record.handle, "focus", None)
            if callable(focus_fn):
                focus_fn()
            record.focused = True
            return record.to_snapshot()

    def blur(self, control_id: str) -> dict[str, Any]:
        cid = _require_str(control_id, "control.blur.control_id", non_empty=True)
        with self._lock:
            record = self._controls.get(cid)
            if record is None:
                raise IpcValidationError(f"unknown control_id: {cid!r}")
            resign_fn = getattr(record.handle, "resign", None)
            if callable(resign_fn):
                resign_fn()
            record.focused = False
            return record.to_snapshot()

    def set_value(self, control_id: str, value: Any) -> dict[str, Any]:
        cid = _require_str(control_id, "control.set_value.control_id", non_empty=True)
        with self._lock:
            record = self._controls.get(cid)
            if record is None:
                raise IpcValidationError(f"unknown control_id: {cid!r}")
            if record.kind == "text_field":
                val = _require_str(value, "control.set_value.value")
                self._set_text_field_value_locked(record, val)
            elif record.kind == "web_view":
                url = _require_str(value, "control.set_value.value", non_empty=True)
                record.props["url"] = url
                record.handle.load_url(url)
            elif record.kind == "button":
                if isinstance(value, bool):
                    record.handle.set_enabled(value)
                    record.props["enabled"] = value
                elif isinstance(value, str):
                    record.props["title"] = value
                    if hasattr(record.handle, "title"):
                        try:
                            record.handle.title = value
                        except AttributeError:
                            pass
                else:
                    raise IpcValidationError("button control.set_value requires a string title or bool enabled")
            else:
                raise IpcValidationError(f"control.set_value is not supported for kind {record.kind!r}")
            return record.to_snapshot()

    def list_controls(self) -> list[dict[str, Any]]:
        with self._lock:
            return [record.to_snapshot() for record in self._controls.values()]

    def snapshot(self) -> list[dict[str, Any]]:
        return self.list_controls()

    def get(self, control_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._controls.get(control_id)
            return record.to_snapshot() if record is not None else None

    def get_handle(self, control_id: str) -> Any | None:
        with self._lock:
            record = self._controls.get(control_id)
            return record.handle if record is not None else None

    def apply_op(self, op: Mapping[str, Any]) -> Any:
        if not isinstance(op, Mapping):
            raise IpcValidationError("control op must be an object")
        op_name = op.get("type") or op.get("op")
        if not isinstance(op_name, str) or op_name not in CONTROL_OP_TYPES:
            raise IpcValidationError(f"unsupported control op: {op_name!r}")

        if op_name == "control.list":
            return {"controls": self.list_controls()}

        cid = _require_str(op.get("control_id"), f"{op_name}.control_id", non_empty=True)
        if op_name in {"control.upsert", "control.create", "control.update"}:
            props = self._extract_props(op)
            if op_name == "control.update":
                with self._lock:
                    if cid not in self._controls:
                        raise IpcValidationError(f"unknown control_id: {cid!r}")
            return self.upsert(cid, op.get("kind"), props=props)
        if op_name in {"control.remove", "control.destroy"}:
            return self.remove(cid)
        if op_name == "control.focus":
            return self.focus(cid)
        if op_name == "control.blur":
            return self.blur(cid)
        if op_name == "control.set_value":
            if "value" not in op:
                raw_props = op.get("props")
                if isinstance(raw_props, Mapping) and "value" in raw_props:
                    return self.set_value(cid, raw_props["value"])
                raise IpcValidationError("control.set_value requires `value`")
            return self.set_value(cid, op["value"])
        raise IpcValidationError(f"unsupported control op: {op_name!r}")

    def close(self) -> None:
        with self._lock:
            records = list(self._controls.values())
            self._controls.clear()
            self._events.clear()
        for record in records:
            try:
                record.handle.destroy()
            except Exception as exc:  # noqa: BLE001
                LOGGER.debug("failed to destroy native control %s during close: %s", record.control_id, exc)


def register_control_rpc_handlers(
    dispatcher: RpcDispatcher,
    proxy: NativeControlProxy,
    *,
    overwrite: bool = True,
) -> None:
    """Register declarative native-control IPC RPC handlers on ``dispatcher``."""
    for method_name in sorted(CONTROL_OP_TYPES):
        def _make_handler(op_name: str) -> RpcHandler:
            def _handle(rpc_ctx: RpcContext, params: dict[str, Any]) -> Any:
                _ = rpc_ctx
                payload = dict(params)
                payload["type"] = op_name
                return proxy.apply_op(payload)

            return _handle

        dispatcher.register(method_name, _make_handler(method_name), overwrite=overwrite)


class RpcMultiplexer:
    """Bidirectional req_id correlator over the process IPC stream."""

    def __init__(self, dispatcher: RpcDispatcherProtocol) -> None:
        self._dispatcher = dispatcher
        self._lock = threading.Lock()
        self._counter = 0
        self._pending: dict[ReqId, str] = {}
        self._resolved: dict[ReqId, dict[str, Any]] = {}

    @property
    def dispatcher(self) -> RpcDispatcherProtocol:
        return self._dispatcher

    def allocate_req_id(self, prefix: str = "host") -> str:
        with self._lock:
            self._counter += 1
            return f"{prefix}-{self._counter}"

    def register_pending(self, req_id: ReqId, method: str) -> None:
        key = _require_req_id(req_id)
        with self._lock:
            if key in self._pending or key in self._resolved:
                raise IpcProtocolError(f"duplicate in-flight req_id: {key!r}")
            self._pending[key] = str(method)

    def resolve_response(self, req_id: ReqId, payload: Mapping[str, Any]) -> bool:
        key = _require_req_id(req_id)
        with self._lock:
            if key not in self._pending:
                return False
            self._pending.pop(key, None)
            self._resolved[key] = dict(payload)
            return True

    def pop_response(self, req_id: ReqId) -> dict[str, Any] | None:
        with self._lock:
            return self._resolved.pop(req_id, None)

    def has_pending(self, req_id: ReqId) -> bool:
        with self._lock:
            return req_id in self._pending

    def pending_req_ids(self) -> tuple[ReqId, ...]:
        with self._lock:
            return tuple(self._pending.keys())

    def cancel_pending(self, req_id: ReqId) -> None:
        with self._lock:
            self._pending.pop(req_id, None)
            self._resolved.pop(req_id, None)

    def handle_app_rpc_request(self, message: Mapping[str, Any], rpc_ctx: RpcContext) -> dict[str, Any]:
        validated = validate_envelope(message, expected_version=IPC_PROTOCOL_V3, direction="app_to_host")
        if validated["type"] != "app.rpc_request":
            raise IpcValidationError(f"expected app.rpc_request, got {validated['type']!r}")
        req = RpcRequest(
            req_id=validated["req_id"],
            method=validated["method"],
            params=dict(validated.get("params") or {}),
        )
        response = self._dispatcher.dispatch(req, rpc_ctx)
        return response.to_wire()


def build_host_hello(
    *,
    ctx: AppContext,
    protocol_version: str,
    wire_version: int,
    native_controls_available: bool = False,
    native_control_capabilities: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Build a protocol v2 or v3 `host.hello` handshake message."""
    if wire_version == IPC_PROTOCOL_V2:
        return {
            "type": "host.hello",
            "protocol_version": str(protocol_version),
            "matrix": {"width": int(ctx.matrix.width), "height": int(ctx.matrix.height)},
            "capabilities": sorted(ctx.granted_capabilities),
        }

    manifest = ctx.app_manifest
    app_id = manifest.app_id if manifest is not None else ""
    preferred_render = manifest.render_preferred if manifest is not None else ("scene" if ctx.supports_scene_graph else "matrix")
    mcp_enabled = bool(manifest.mcp.enabled) if manifest is not None else False
    mcp_allow = list(manifest.mcp.allow) if manifest is not None else []
    return {
        "v": IPC_PROTOCOL_V3,
        "type": "host.hello",
        "app_id": app_id,
        "protocol_version": str(protocol_version),
        "supported_versions": list(SUPPORTED_IPC_VERSIONS),
        "matrix": {"width": int(ctx.matrix.width), "height": int(ctx.matrix.height)},
        "display": {
            "logical_width": float(ctx.display_width_px),
            "logical_height": float(ctx.display_height_px),
            "matrix_width": int(ctx.matrix.width),
            "matrix_height": int(ctx.matrix.height),
            "backing_scale": float(ctx.backing_scale),
            "default_coordinate_frame": str(ctx.default_coordinate_frame),
        },
        "render": {
            "supports_scene_graph": bool(ctx.supports_scene_graph),
            "preferred": str(preferred_render),
        },
        "native_controls": {
            "available": bool(native_controls_available),
            "capabilities": list(native_control_capabilities),
        },
        "capabilities": sorted(ctx.granted_capabilities),
        "mcp": {
            "enabled": mcp_enabled,
            "allow": mcp_allow,
        },
    }


def build_host_tick(
    *,
    ctx: AppContext,
    dt: float,
    ts_ns: int,
    render_permitted: bool,
    hdi_events: list[dict[str, Any]],
    control_events: list[dict[str, Any]],
    desktop_events: list[dict[str, Any]],
    wire_version: int,
) -> dict[str, Any]:
    if wire_version == IPC_PROTOCOL_V2:
        return {"type": "host.tick", "dt": float(dt)}
    return {
        "v": IPC_PROTOCOL_V3,
        "type": "host.tick",
        "dt": float(max(0.0, dt)),
        "ts_ns": int(ts_ns),
        "render_permitted": bool(render_permitted),
        "display": {
            "logical_width": float(ctx.display_width_px),
            "logical_height": float(ctx.display_height_px),
            "backing_scale": float(ctx.backing_scale),
        },
        "hdi_events": list(hdi_events),
        "control_events": list(control_events),
        "desktop_events": list(desktop_events),
    }


def build_host_stop(*, wire_version: int, reason: str | None = None) -> dict[str, Any]:
    if wire_version == IPC_PROTOCOL_V2:
        return {"type": "host.stop"}
    msg: dict[str, Any] = {"v": IPC_PROTOCOL_V3, "type": "host.stop"}
    if reason is not None:
        msg["reason"] = str(reason)
    return msg


def build_host_mcp_call(*, req_id: ReqId, name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {
        "v": IPC_PROTOCOL_V3,
        "type": "host.mcp_call",
        "req_id": _require_req_id(req_id),
        "name": _require_str(name, "host.mcp_call.name", non_empty=True),
        "arguments": dict(arguments or {}),
    }


def build_rpc_ok(req_id: ReqId, result: Any = None) -> dict[str, Any]:
    return RpcResponse(req_id=req_id, ok=True, status="OK", result=result).to_wire()


def build_rpc_denied(
    req_id: ReqId,
    *,
    message: str = "capability denied",
    capability: str | None = None,
    code: str = "CAPABILITY_DENIED",
    result: Any = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if capability is not None:
        error["capability"] = capability
    return RpcResponse(req_id=req_id, ok=False, status="DENIED", result=result, error=error).to_wire()


def build_rpc_error(
    req_id: ReqId,
    *,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = dict(details)
    return RpcResponse(req_id=req_id, ok=False, status="ERROR", error=error).to_wire()
