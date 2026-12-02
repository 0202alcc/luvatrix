"""Cross-language IPC v3 conformance test suite (P1-PR10).

Executes BOTH:
  1. The Python process-lane adapter (``RemoteAppContext`` via ``luvatrix run-worker``)
  2. The non-Python Node.js ESM reference app (``examples/polyglot_demo``)

against identical wire-protocol, JSON Schema Draft 2020-12, headless ``UnifiedRuntime``,
and ``--mcp`` assertions.
"""
from __future__ import annotations

import base64
import http.client
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time
from typing import Any
from urllib.parse import urlparse

import pytest

from luvatrix.app import validate_app_install
from luvatrix_core.core.hdi_thread import HDIEvent, HDIEventSource, HDIThread
from luvatrix_core.core.mcp_runtime import discovery_file_path, read_discovery_file
from luvatrix_core.core.process_ipc import (
    IPC_PROTOCOL_V3,
    decode_message,
    encode_message,
    load_process_ipc_v3_schema,
    validate_envelope,
)
from luvatrix_core.core.rpc_registry import get_default_rpc_registry, reset_default_rpc_registry
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.unified_runtime import UnifiedRuntime
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.targets.base import DisplayFrame, RenderTarget
from luvatrix_core.targets.cpu_scene_target import CpuSceneTarget

REPO_ROOT = Path(__file__).resolve().parent.parent
POLYGLOT_DEMO_DIR = REPO_ROOT / "examples" / "polyglot_demo"

CLEAR_RGBA = [18, 22, 32, 255]
IDLE_RECT_RGBA = [40, 180, 255, 255]
ACTIVE_RECT_RGBA = [255, 140, 40, 255]
BADGE_RGBA = [70, 210, 140, 255]
CUSTOM_TOOL_NAMES = (
    "conformance_status",
    "conformance_ping",
    "conformance_scroll",
    "conformance_fail",
)


# ── Minimal JSON Schema Draft 2020-12 Validator (zero external deps) ─────────


def _resolve_ref(ref: str, root: dict[str, Any]) -> dict[str, Any]:
    if not ref.startswith("#/"):
        raise ValueError(f"unsupported external $ref: {ref!r}")
    node: Any = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        node = node[part]
    assert isinstance(node, dict)
    return node


def _matches_json_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
    raise ValueError(f"unsupported JSON Schema type: {expected!r}")


def _collect_declared_properties(schema: dict[str, Any], root: dict[str, Any]) -> set[str]:
    resolved = _resolve_ref(schema["$ref"], root) if "$ref" in schema else schema
    keys: set[str] = set()
    props = resolved.get("properties")
    if isinstance(props, dict):
        keys.update(props.keys())
    for sub in resolved.get("allOf", ()):
        if isinstance(sub, dict):
            keys.update(_collect_declared_properties(sub, root))
    return keys


def _validate_schema(
    instance: Any,
    schema: dict[str, Any],
    root: dict[str, Any],
    path: str = "$",
    *,
    allowed_sibling_keys: set[str] | None = None,
) -> list[str]:
    errors: list[str] = []

    if "$ref" in schema:
        errors.extend(
            _validate_schema(
                instance,
                _resolve_ref(schema["$ref"], root),
                root,
                path,
                allowed_sibling_keys=allowed_sibling_keys,
            )
        )

    if "allOf" in schema:
        sibling_keys = set(allowed_sibling_keys or set())
        for sub in schema["allOf"]:
            if isinstance(sub, dict):
                sibling_keys.update(_collect_declared_properties(sub, root))
        for idx, sub in enumerate(schema["allOf"]):
            errors.extend(
                _validate_schema(
                    instance,
                    sub,
                    root,
                    f"{path}.allOf[{idx}]",
                    allowed_sibling_keys=sibling_keys,
                )
            )

    if "anyOf" in schema:
        if not any(len(_validate_schema(instance, sub, root, path)) == 0 for sub in schema["anyOf"]):
            errors.append(f"{path}: failed anyOf constraint")

    if "oneOf" in schema:
        matches = sum(1 for sub in schema["oneOf"] if len(_validate_schema(instance, sub, root, path)) == 0)
        if matches != 1:
            errors.append(f"{path}: expected exactly 1 oneOf match, got {matches}")

    if "if" in schema:
        cond_ok = len(_validate_schema(instance, schema["if"], root, path)) == 0
        if cond_ok and "then" in schema:
            errors.extend(_validate_schema(instance, schema["then"], root, path))
        elif not cond_ok and "else" in schema:
            errors.extend(_validate_schema(instance, schema["else"], root, path))

    if "const" in schema:
        expected_const = schema["const"]
        if type(instance) is not type(expected_const) or instance != expected_const:
            errors.append(f"{path}: expected const {expected_const!r}, got {instance!r}")

    if "enum" in schema:
        if not any(type(instance) is type(opt) and instance == opt for opt in schema["enum"]):
            errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    if "type" in schema:
        type_spec = schema["type"]
        allowed = [type_spec] if isinstance(type_spec, str) else list(type_spec)
        if not any(_matches_json_type(instance, t) for t in allowed):
            errors.append(f"{path}: expected type {allowed!r}, got {type(instance).__name__}")
            return errors

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: string length {len(instance)} < minLength {schema['minLength']}")
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            errors.append(f"{path}: string {instance!r} does not match pattern {schema['pattern']!r}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        num = float(instance)
        if "minimum" in schema and num < float(schema["minimum"]):
            errors.append(f"{path}: {num} < minimum {schema['minimum']}")
        if "maximum" in schema and num > float(schema["maximum"]):
            errors.append(f"{path}: {num} > maximum {schema['maximum']}")
        if "exclusiveMinimum" in schema and num <= float(schema["exclusiveMinimum"]):
            errors.append(f"{path}: {num} <= exclusiveMinimum {schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and num >= float(schema["exclusiveMaximum"]):
            errors.append(f"{path}: {num} >= exclusiveMaximum {schema['exclusiveMaximum']}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: array length {len(instance)} < minItems {schema['minItems']}")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: array length {len(instance)} > maxItems {schema['maxItems']}")
        prefix = schema.get("prefixItems")
        if isinstance(prefix, list):
            for idx, sub in enumerate(prefix):
                if idx < len(instance):
                    errors.extend(_validate_schema(instance[idx], sub, root, f"{path}[{idx}]"))
        if "items" in schema and isinstance(schema["items"], dict):
            start = len(prefix) if isinstance(prefix, list) else 0
            for idx in range(start, len(instance)):
                errors.extend(_validate_schema(instance[idx], schema["items"], root, f"{path}[{idx}]"))

    if isinstance(instance, dict):
        for req_key in schema.get("required", ()):
            if req_key not in instance:
                errors.append(f"{path}: missing required key {req_key!r}")
        props = schema.get("properties", {})
        if isinstance(props, dict):
            for key, sub in props.items():
                if key in instance:
                    errors.extend(_validate_schema(instance[key], sub, root, f"{path}.{key}"))
        addl = schema.get("additionalProperties", True)
        if addl is False:
            known = set(props.keys()) | set(allowed_sibling_keys or set())
            unknown = set(instance.keys()) - known
            for key in sorted(unknown):
                errors.append(f"{path}: unexpected additional property {key!r}")
        elif isinstance(addl, dict):
            for key, val in instance.items():
                if key not in props:
                    errors.extend(_validate_schema(val, addl, root, f"{path}.{key}"))

    return errors


def assert_ipc_v3_schema_valid(message: dict[str, Any], schema: dict[str, Any]) -> None:
    errors = _validate_schema(message, schema, schema)
    assert not errors, f"IPC v3 schema validation failed for {message!r}:\n" + "\n".join(errors)


# ── Headless UnifiedRuntime & MCP Helpers ────────────────────────────────────


class _NoopHDISource(HDIEventSource):
    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        _ = (window_active, ts_ns)
        return []


class _FakeSensorManager(SensorManagerThread):
    def __init__(self) -> None:
        super().__init__(providers={})


class _RecordingTarget(RenderTarget):
    def __init__(self) -> None:
        self.presented: list[DisplayFrame] = []

    def start(self) -> None:
        pass

    def present_frame(self, frame: DisplayFrame) -> None:
        self.presented.append(frame)

    def stop(self) -> None:
        pass

    def pump_events(self) -> None:
        pass

    def should_close(self) -> bool:
        return False


def _post_json_loopback(url: str, payload: object, *, token: str | None = None) -> tuple[int, dict[str, Any]]:
    parsed = urlparse(url)
    assert parsed.scheme == "http"
    assert parsed.hostname in {"127.0.0.1", "localhost"}
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(payload).encode("utf-8")
    conn = http.client.HTTPConnection(parsed.hostname, port, timeout=10.0)
    try:
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, (json.loads(raw) if raw else {})
    finally:
        conn.close()


def _build_python_conformance_app(tmp_path: Path) -> tuple[Path, list[str], Path]:
    """Create a Python ``luvatrix.app.App`` matching the exact polyglot conformance contract."""
    py_app_dir = tmp_path / "py_conformance_app"
    py_app_dir.mkdir(parents=True, exist_ok=True)
    (py_app_dir / "app.toml").write_text(
        'app_id = "tests.conformance.python"\n'
        'protocol_version = "3"\n'
        'entrypoint = "app_main:create"\n'
        'required_capabilities = ["window.write", "hdi.mouse", "hdi.keyboard", "storage.app"]\n'
        'optional_capabilities = ["secrets.app"]\n'
        "\n[display]\n"
        "native_width = 80\n"
        "native_height = 60\n"
        'title = "Python Conformance App"\n'
        "\n[render]\n"
        'preferred = "scene"\n'
        'fallbacks = ["scene", "matrix"]\n'
        "\n[mcp]\n"
        "enabled = true\n",
        encoding="utf-8",
    )
    (py_app_dir / "app_main.py").write_text(
        textwrap.dedent(
            """
            from __future__ import annotations

            from luvatrix.app import App
            from luvatrix_core.core.process_ipc import IpcRpcError


            class PythonConformanceApp(App):
                def setup(self) -> None:
                    self.ticks = 0
                    self.clicks = 0
                    self.keys = 0
                    self.scroll_offset = [0.0, 0.0]
                    self.rpc_ok = None
                    self.rpc_denied = None
                    self.control_id = "status-input"
                    self._bootstrapped = False

                def update(self, dt: float) -> None:
                    _ = dt
                    self.ticks += 1
                    if not self._bootstrapped:
                        self._bootstrapped = True
                        self.ctx.rpc(
                            "control.upsert",
                            {
                                "control_id": self.control_id,
                                "kind": "text_field",
                                "props": {
                                    "x": 4.0,
                                    "y": 4.0,
                                    "width": 48.0,
                                    "height": 14.0,
                                    "placeholder": "Polyglot",
                                    "value": "ready",
                                },
                            },
                        )
                        try:
                            self.rpc_ok = self.ctx.rpc("storage.get", {"key": "greeting"})
                        except IpcRpcError as exc:
                            self.rpc_ok = {
                                "ok": False,
                                "status": exc.status,
                                "code": exc.code,
                                "capability": exc.capability,
                            }
                        try:
                            self.ctx.rpc("secrets.get", {"key": "restricted_token"})
                        except IpcRpcError as exc:
                            self.rpc_denied = {
                                "ok": False,
                                "status": exc.status,
                                "code": exc.code,
                                "capability": exc.capability,
                            }

                    for ev in self.ctx.poll_hdi_events(max_events=32):
                        if ev.status != "OK":
                            continue
                        if ev.device == "mouse" and ev.event_type == "click":
                            self.clicks += 1
                        elif ev.device == "keyboard" and (
                            ev.event_type == "key_down"
                            or (ev.event_type == "press" and (ev.payload or {}).get("phase") == "down")
                        ):
                            self.keys += 1

                def render(self) -> None:
                    rect_color = (255, 140, 40, 255) if (self.clicks > 0 or self.keys > 0) else (40, 180, 255, 255)
                    with self.frame(
                        clear=(18, 22, 32, 255),
                        retained=True,
                        content_offset=(self.scroll_offset[0], self.scroll_offset[1]),
                    ) as frame:
                        frame.rect(x=10.0, y=10.0, width=24.0, height=24.0, color=rect_color, z_index=1)
                        frame.rounded_rect(
                            x=40.0,
                            y=10.0,
                            width=24.0,
                            height=24.0,
                            radius=4.0,
                            color=(70, 210, 140, 255),
                            z_index=2,
                        )
                        frame.text(
                            f"clicks={self.clicks} keys={self.keys}",
                            x=10.0,
                            y=40.0,
                            font_size_px=10.0,
                            color=(240, 244, 248, 255),
                            z_index=3,
                        )

                def mcp_tools(self) -> list[dict]:
                    return [
                        {
                            "name": "conformance_status",
                            "description": "Return current conformance state.",
                            "inputSchema": {"type": "object", "properties": {}},
                        },
                        {
                            "name": "conformance_ping",
                            "description": "Echo a message back from the app.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"message": {"type": "string"}},
                            },
                        },
                        {
                            "name": "conformance_scroll",
                            "description": "Update retained scene content offset.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "x": {"type": "number"},
                                    "y": {"type": "number"},
                                },
                            },
                        },
                        {
                            "name": "conformance_fail",
                            "description": "Raise an intentional error for MCP error propagation testing.",
                            "inputSchema": {"type": "object", "properties": {}},
                        },
                    ]

                def mcp_call(self, name: str, arguments: dict) -> dict:
                    if name == "conformance_status":
                        return {
                            "language": "python",
                            "ticks": self.ticks,
                            "clicks": self.clicks,
                            "keys": self.keys,
                            "scroll_offset": list(self.scroll_offset),
                            "rpc_ok": self.rpc_ok,
                            "rpc_denied": self.rpc_denied,
                            "control_id": self.control_id,
                        }
                    if name == "conformance_ping":
                        return {
                            "pong": str(arguments.get("message", "")),
                            "language": "python",
                            "ticks": self.ticks,
                            "clicks": self.clicks,
                            "keys": self.keys,
                        }
                    if name == "conformance_scroll":
                        x = float(arguments.get("x", 0.0))
                        y = float(arguments.get("y", 0.0))
                        self.scroll_offset = [x, y]
                        self.set_scene_content_offset(x, y)
                        return {"scroll_offset": list(self.scroll_offset)}
                    if name == "conformance_fail":
                        raise RuntimeError("intentional conformance tool failure")
                    raise KeyError(f"unknown tool: {name}")

                def mcp_state(self) -> dict:
                    return {
                        "language": "python",
                        "ticks": self.ticks,
                        "clicks": self.clicks,
                        "keys": self.keys,
                        "scroll_offset": list(self.scroll_offset),
                        "rpc_ok": self.rpc_ok,
                        "rpc_denied": self.rpc_denied,
                    }


            def create() -> PythonConformanceApp:
                return PythonConformanceApp()
            """
        ),
        encoding="utf-8",
    )

    wrapper_dir = tmp_path / "py_conformance_wrapper"
    wrapper_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-u", str(REPO_ROOT / "main.py"), "run-worker", str(py_app_dir)]
    (wrapper_dir / "app.toml").write_text(
        'app_id = "tests.conformance.python"\n'
        'protocol_version = "3"\n'
        'required_capabilities = ["window.write", "hdi.mouse", "hdi.keyboard", "storage.app"]\n'
        'optional_capabilities = ["secrets.app"]\n'
        "\n[display]\n"
        "native_width = 80\n"
        "native_height = 60\n"
        'title = "Python Conformance Wrapper"\n'
        "\n[render]\n"
        'preferred = "scene"\n'
        'fallbacks = ["scene", "matrix"]\n'
        "\n[runtime]\n"
        'kind = "process"\n'
        'transport = "stdio_jsonl"\n'
        f"command = {json.dumps(cmd)}\n"
        "\n[mcp]\n"
        "enabled = true\n",
        encoding="utf-8",
    )
    return wrapper_dir, cmd, wrapper_dir


def _prepare_lane(lane: str, tmp_path: Path) -> tuple[Path, list[str], Path, str]:
    """Return ``(app_dir, command, cwd, expected_language)`` for the requested lane."""
    if lane == "python_adapter":
        wrapper_dir, cmd, cwd = _build_python_conformance_app(tmp_path)
        return wrapper_dir, cmd, cwd, "python"
    if lane == "polyglot_node":
        node_bin = shutil.which("node")
        assert node_bin is not None, "node executable must be available on PATH"
        assert (POLYGLOT_DEMO_DIR / "app.mjs").is_file(), f"missing {POLYGLOT_DEMO_DIR / 'app.mjs'}"
        assert (POLYGLOT_DEMO_DIR / "luvatrix_ipc.mjs").is_file(), f"missing {POLYGLOT_DEMO_DIR / 'luvatrix_ipc.mjs'}"
        assert (POLYGLOT_DEMO_DIR / "app.toml").is_file(), f"missing {POLYGLOT_DEMO_DIR / 'app.toml'}"
        return POLYGLOT_DEMO_DIR, [node_bin, "app.mjs"], POLYGLOT_DEMO_DIR, "javascript"
    raise ValueError(f"unknown conformance lane: {lane!r}")


def _make_host_hello() -> dict[str, Any]:
    return {
        "v": IPC_PROTOCOL_V3,
        "type": "host.hello",
        "app_id": "tests.conformance.wire",
        "protocol_version": "3",
        "supported_versions": [2, 3],
        "matrix": {"width": 80, "height": 60},
        "display": {
            "logical_width": 80.0,
            "logical_height": 60.0,
            "matrix_width": 80,
            "matrix_height": 60,
            "backing_scale": 1.0,
            "default_coordinate_frame": "screen_tl",
        },
        "render": {"supports_scene_graph": True, "preferred": "scene"},
        "native_controls": {"available": True, "capabilities": ["text_field", "button"]},
        "capabilities": ["window.write", "hdi.mouse", "hdi.keyboard", "storage.app"],
        "mcp": {"enabled": True, "allow": ["inspect", "input", "control", "app"]},
    }


def _read_wire_msg(proc: subprocess.Popen[bytes], schema: dict[str, Any]) -> dict[str, Any]:
    assert proc.stdout is not None
    raw = proc.stdout.readline()
    assert raw, f"worker closed stdout unexpectedly; stderr={proc.stderr.read().decode('utf-8', errors='replace') if proc.stderr else ''}"
    msg = decode_message(raw)
    validate_envelope(msg, expected_version=IPC_PROTOCOL_V3, direction="app_to_host")
    assert_ipc_v3_schema_valid(msg, schema)
    return msg


def _send_wire_msg(proc: subprocess.Popen[bytes], payload: dict[str, Any], schema: dict[str, Any]) -> None:
    assert proc.stdin is not None
    validate_envelope(payload, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
    assert_ipc_v3_schema_valid(payload, schema)
    proc.stdin.write(encode_message(payload).encode("utf-8"))
    proc.stdin.flush()


# ── Tests ────────────────────────────────────────────────────────────────────


def test_schema_validator_rejects_malformed_messages() -> None:
    schema = load_process_ipc_v3_schema()
    valid_ready = {"v": 3, "type": "app.ready", "continuous_render": True}
    assert_ipc_v3_schema_valid(valid_ready, schema)

    # Missing v: 3 on app.ready must fail
    assert _validate_schema({"type": "app.ready"}, schema, schema)
    # Invalid RGBA channel (>255) on scene.submit must fail
    bad_scene = {
        "v": 3,
        "type": "scene.submit",
        "nodes": [
            {
                "type": "RectNode",
                "x": 0,
                "y": 0,
                "width": 10,
                "height": 10,
                "color_rgba": [300, 0, 0, 255],
            }
        ],
    }
    assert _validate_schema(bad_scene, schema, schema)
    # Unknown additional property on app.tick_done must fail
    assert _validate_schema({"v": 3, "type": "app.tick_done", "unexpected": True}, schema, schema)


def test_validate_app_polyglot_demo_headless() -> None:
    validation = validate_app_install(POLYGLOT_DEMO_DIR, render="headless")
    assert validation.ok
    assert validation.manifest.app_id == "examples.polyglot_demo"
    assert validation.manifest.protocol_version == "3"
    assert validation.manifest.runtime_kind == "process"
    assert validation.manifest.runtime_transport == "stdio_jsonl"
    assert validation.manifest.process_command == ["node", "app.mjs"]
    assert validation.manifest.entrypoint is None
    assert validation.manifest.mcp.enabled is True

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "main.py"), "validate-app", str(POLYGLOT_DEMO_DIR), "--render", "headless"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"
    assert "examples.polyglot_demo" in proc.stdout


@pytest.mark.parametrize("lane", ["python_adapter", "polyglot_node"])
def test_wire_protocol_and_schema_compliance(lane: str, tmp_path: Path) -> None:
    schema = load_process_ipc_v3_schema()
    _app_dir, cmd, cwd, expected_lang = _prepare_lane(lane, tmp_path)

    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # 1. Handshake: host.hello -> app.ready with custom mcp_tools
        _send_wire_msg(proc, _make_host_hello(), schema)
        ready = _read_wire_msg(proc, schema)
        assert ready["type"] == "app.ready"
        tool_names = [t["name"] for t in ready.get("mcp_tools", [])]
        for required_tool in CUSTOM_TOOL_NAMES:
            assert required_tool in tool_names

        # 2. Tick 1: handle host RPCs (storage OK, secrets CAPABILITY_DENIED, control.upsert) + scene.submit
        _send_wire_msg(
            proc,
            {
                "v": IPC_PROTOCOL_V3,
                "type": "host.tick",
                "dt": 0.016,
                "ts_ns": 1000,
                "render_permitted": True,
                "display": {"logical_width": 80.0, "logical_height": 60.0, "backing_scale": 1.0},
                "hdi_events": [],
                "control_events": [],
                "desktop_events": [],
            },
            schema,
        )

        tick1_msgs: list[dict[str, Any]] = []
        seen_control_upsert = False
        seen_storage_rpc = False
        seen_secrets_rpc = False
        while True:
            msg = _read_wire_msg(proc, schema)
            tick1_msgs.append(msg)
            if msg["type"] == "control.upsert" and msg.get("control_id") == "status-input":
                seen_control_upsert = True
                if "req_id" in msg:
                    _send_wire_msg(
                        proc,
                        {
                            "v": IPC_PROTOCOL_V3,
                            "type": "host.rpc_response",
                            "req_id": msg["req_id"],
                            "ok": True,
                            "status": "OK",
                            "result": {"control_id": "status-input", "kind": "text_field"},
                        },
                        schema,
                    )
                continue
            if msg["type"] == "app.rpc_request":
                method = msg["method"]
                req_id = msg["req_id"]
                if method == "control.upsert":
                    seen_control_upsert = True
                    _send_wire_msg(
                        proc,
                        {
                            "v": IPC_PROTOCOL_V3,
                            "type": "host.rpc_response",
                            "req_id": req_id,
                            "ok": True,
                            "status": "OK",
                            "result": {"control_id": msg.get("params", {}).get("control_id", "status-input")},
                        },
                        schema,
                    )
                elif method == "storage.get":
                    seen_storage_rpc = True
                    _send_wire_msg(
                        proc,
                        {
                            "v": IPC_PROTOCOL_V3,
                            "type": "host.rpc_response",
                            "req_id": req_id,
                            "ok": True,
                            "status": "OK",
                            "result": {"key": msg.get("params", {}).get("key"), "value": "wire-ok"},
                        },
                        schema,
                    )
                elif method == "secrets.get":
                    seen_secrets_rpc = True
                    _send_wire_msg(
                        proc,
                        {
                            "v": IPC_PROTOCOL_V3,
                            "type": "host.rpc_response",
                            "req_id": req_id,
                            "ok": False,
                            "status": "DENIED",
                            "error": {
                                "code": "CAPABILITY_DENIED",
                                "message": "missing capability: secrets.app",
                                "capability": "secrets.app",
                            },
                        },
                        schema,
                    )
                else:
                    pytest.fail(f"unexpected app.rpc_request method: {method!r}")
                continue
            if msg["type"] in {"app.tick_done", "app.frame_response"}:
                break

        assert seen_control_upsert, "expected control.upsert for status-input on tick 1"
        assert seen_storage_rpc, "expected storage.get RPC on tick 1"
        assert seen_secrets_rpc, "expected secrets.get RPC on tick 1"

        scene_msgs = [m for m in tick1_msgs if m["type"] == "scene.submit"]
        assert len(scene_msgs) >= 1
        first_scene = scene_msgs[-1]
        assert first_scene["retained"] is True
        assert first_scene["clear_rgba"] == CLEAR_RGBA
        assert [n["type"] for n in first_scene["nodes"]] == ["RectNode", "RoundedRectNode", "TextNode"]
        assert first_scene["nodes"][0]["color_rgba"] == IDLE_RECT_RGBA

        # 3. Tick 2: deliver mouse click + keyboard key_down -> state mutates & redraws active rect color
        _send_wire_msg(
            proc,
            {
                "v": IPC_PROTOCOL_V3,
                "type": "host.tick",
                "dt": 0.016,
                "ts_ns": 2000,
                "render_permitted": True,
                "display": {"logical_width": 80.0, "logical_height": 60.0, "backing_scale": 1.0},
                "hdi_events": [
                    {
                        "event_id": 1,
                        "ts_ns": 2001,
                        "window_id": "win-1",
                        "device": "mouse",
                        "event_type": "click",
                        "status": "OK",
                        "payload": {"x": 16.0, "y": 16.0, "button": 0},
                    },
                    {
                        "event_id": 2,
                        "ts_ns": 2002,
                        "window_id": "win-1",
                        "device": "keyboard",
                        "event_type": "key_down",
                        "status": "OK",
                        "payload": {"key": "Space"},
                    },
                ],
                "control_events": [],
                "desktop_events": [],
            },
            schema,
        )
        tick2_scenes: list[dict[str, Any]] = []
        while True:
            msg = _read_wire_msg(proc, schema)
            if msg["type"] == "scene.submit":
                tick2_scenes.append(msg)
            if msg["type"] in {"app.tick_done", "app.frame_response"}:
                break
        assert len(tick2_scenes) >= 1
        assert tick2_scenes[-1]["nodes"][0]["color_rgba"] == ACTIVE_RECT_RGBA

        # 4. Custom MCP tool: conformance_status
        _send_wire_msg(
            proc,
            {
                "v": IPC_PROTOCOL_V3,
                "type": "host.mcp_call",
                "req_id": "mcp-1",
                "name": "conformance_status",
                "arguments": {},
            },
            schema,
        )
        status_resp: dict[str, Any] | None = None
        while status_resp is None:
            msg = _read_wire_msg(proc, schema)
            if msg["type"] == "app.mcp_result":
                status_resp = msg
        assert status_resp["req_id"] == "mcp-1"
        assert status_resp["ok"] is True
        res = status_resp["result"]
        assert res["language"] == expected_lang
        assert res["ticks"] == 2
        assert res["clicks"] == 1
        assert res["keys"] == 1
        assert res["rpc_ok"] == {"key": "greeting", "value": "wire-ok"}
        assert res["rpc_denied"]["status"] == "DENIED"
        assert res["rpc_denied"]["code"] == "CAPABILITY_DENIED"
        assert res["rpc_denied"]["capability"] == "secrets.app"

        # 5. Custom MCP tool: conformance_scroll -> emits scene.set_content_offset + app.mcp_result
        _send_wire_msg(
            proc,
            {
                "v": IPC_PROTOCOL_V3,
                "type": "host.mcp_call",
                "req_id": "mcp-2",
                "name": "conformance_scroll",
                "arguments": {"x": 12.5, "y": -8.0},
            },
            schema,
        )
        saw_offset = False
        scroll_resp: dict[str, Any] | None = None
        while scroll_resp is None:
            msg = _read_wire_msg(proc, schema)
            if msg["type"] == "scene.set_content_offset":
                assert (msg["x"], msg["y"]) == (12.5, -8.0)
                saw_offset = True
            elif msg["type"] == "app.mcp_result":
                scroll_resp = msg
        assert saw_offset
        assert scroll_resp["ok"] is True
        assert scroll_resp["result"]["scroll_offset"] == [12.5, -8.0]

        # 6. Custom MCP tool error propagation: conformance_fail
        _send_wire_msg(
            proc,
            {
                "v": IPC_PROTOCOL_V3,
                "type": "host.mcp_call",
                "req_id": "mcp-3",
                "name": "conformance_fail",
                "arguments": {},
            },
            schema,
        )
        fail_resp: dict[str, Any] | None = None
        while fail_resp is None:
            msg = _read_wire_msg(proc, schema)
            if msg["type"] == "app.mcp_result":
                fail_resp = msg
        assert fail_resp["req_id"] == "mcp-3"
        assert fail_resp["ok"] is False
        assert "intentional conformance tool failure" in fail_resp["error"]["message"]

        # 7. Clean shutdown on host.stop -> app.stop_ok
        _send_wire_msg(proc, {"v": IPC_PROTOCOL_V3, "type": "host.stop", "reason": "conformance_done"}, schema)
        stop_ok = _read_wire_msg(proc, schema)
        assert stop_ok["type"] == "app.stop_ok"
        rc = proc.wait(timeout=5.0)
        assert rc == 0, f"expected clean exit code 0, got {rc}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2.0)


@pytest.mark.parametrize("lane", ["python_adapter", "polyglot_node"])
def test_clean_shutdown_on_stdin_eof(lane: str, tmp_path: Path) -> None:
    schema = load_process_ipc_v3_schema()
    _app_dir, cmd, cwd, _lang = _prepare_lane(lane, tmp_path)

    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _send_wire_msg(proc, _make_host_hello(), schema)
        ready = _read_wire_msg(proc, schema)
        assert ready["type"] == "app.ready"
        assert proc.stdin is not None
        proc.stdin.close()
        rc = proc.wait(timeout=5.0)
        stderr_out = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        assert rc == 0, f"worker did not exit cleanly on EOF: rc={rc} stderr={stderr_out!r}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2.0)


@pytest.mark.parametrize("lane", ["python_adapter", "polyglot_node"])
def test_unified_runtime_headless_mcp_conformance(lane: str, tmp_path: Path) -> None:
    reset_default_rpc_registry()
    registry = get_default_rpc_registry()
    registry.register_method(
        "storage.get",
        lambda req, _ctx: {"key": req.params["key"], "value": "hello-conformance"},
        capability="storage.app",
    )
    registry.register_method(
        "secrets.get",
        lambda req, _ctx: {"secret": "never-disclosed"},
        capability="secrets.app",
    )

    app_dir, _cmd, _cwd, expected_lang = _prepare_lane(lane, tmp_path)
    target = _RecordingTarget()
    scene_target = CpuSceneTarget(target)
    runtime = UnifiedRuntime(
        matrix=WindowMatrix(width=80, height=60),
        target=target,
        hdi=HDIThread(
            source=_NoopHDISource(),
            window_geometry_provider=lambda: (0.0, 0.0, 80.0, 60.0),
            target_extent_provider=lambda: (80.0, 60.0),
        ),
        sensor_manager=_FakeSensorManager(),
        # Grant all required caps (including storage.app) while denying optional secrets.app
        capability_decider=lambda cap: cap != "secrets.app",
        scene_target=scene_target,
        render_mode="scene",
        mcp_enabled=True,
    )

    outcome: dict[str, Any] = {}
    errors: list[BaseException] = []

    def _runner() -> None:
        try:
            outcome["result"] = runtime.run_app(app_dir, max_ticks=None, target_fps=120)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()

    discovery = discovery_file_path(app_dir)
    try:
        deadline = time.monotonic() + 10.0
        while not discovery.exists():
            assert not errors, f"runtime raised before MCP startup: {errors[0]!r}"
            assert time.monotonic() <= deadline, f"MCP discovery file not created for lane={lane}"
            time.sleep(0.01)
        info = read_discovery_file(app_dir)

        def call(req_id: int, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, Any]:
            status, body = _post_json_loopback(
                info["url"],
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments or {}},
                },
                token=info["token"],
            )
            assert status == 200, body
            is_err = bool(body["result"]["isError"])
            text = body["result"]["content"][0]["text"]
            return is_err, (text if is_err else json.loads(text))

        # 1. tools/list exposes built-ins + custom app tools
        status, list_body = _post_json_loopback(
            info["url"],
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            token=info["token"],
        )
        assert status == 200
        names = [t["name"] for t in list_body["result"]["tools"]]
        for expected_tool in (
            "app_state",
            "app_scene_tree",
            "app_screenshot",
            "app_input",
            "app_stop",
            *CUSTOM_TOOL_NAMES,
        ):
            assert expected_tool in names

        # 2. app_state (wait for first tick + RPC + native control registration)
        state: dict[str, Any] = {}
        wait_deadline = time.monotonic() + 5.0
        while time.monotonic() < wait_deadline:
            is_err, state = call(2, "app_state")
            assert not is_err, state
            if state.get("app", {}).get("ticks", 0) >= 1 and state.get("runtime", {}).get("native_controls"):
                break
            time.sleep(0.02)
        assert state["runtime"]["app_loop_ticks"] >= 1
        assert state["app"]["language"] == expected_lang
        assert state["app"]["rpc_ok"] == {"key": "greeting", "value": "hello-conformance"}
        assert state["app"]["rpc_denied"]["code"] == "CAPABILITY_DENIED"
        assert state["app"]["rpc_denied"]["status"] == "DENIED"
        assert state["app"]["rpc_denied"]["capability"] == "secrets.app"
        control_ids = [c["control_id"] for c in state["runtime"]["native_controls"]]
        assert "status-input" in control_ids

        # 3. app_scene_tree
        is_err, tree = call(3, "app_scene_tree")
        assert not is_err, tree
        assert tree["available"] is True
        assert [n["type"] for n in tree["nodes"]] == ["ClearNode", "RectNode", "RoundedRectNode", "TextNode"]

        # 4. app_screenshot BEFORE input: verify idle clear + sky-blue rect pixels
        is_err, shot_before = call(4, "app_screenshot")
        assert not is_err, shot_before
        assert (shot_before["width"], shot_before["height"]) == (80, 60)
        assert shot_before["source"] == "scene_retained"
        rgba_before = base64.b64decode(shot_before["data_base64"])
        assert list(rgba_before[0:4]) == CLEAR_RGBA
        rect_px_offset = (16 * 80 + 16) * 4
        assert list(rgba_before[rect_px_offset : rect_px_offset + 4]) == IDLE_RECT_RGBA

        # 5. app_input: inject mouse click AND keyboard key_down
        is_err, inp = call(
            5,
            "app_input",
            {
                "events": [
                    {"device": "mouse", "event_type": "click", "payload": {"x": 16.0, "y": 16.0, "button": 0}},
                    {"device": "keyboard", "event_type": "key_down", "payload": {"key": "Enter"}},
                ]
            },
        )
        assert not is_err, inp
        assert inp["accepted"] == 2

        # 6. Custom app MCP tool conformance_status + updated screenshot after input
        status_res: dict[str, Any] = {}
        input_deadline = time.monotonic() + 5.0
        while time.monotonic() < input_deadline:
            is_err, status_res = call(6, "conformance_status")
            assert not is_err, status_res
            if status_res.get("clicks", 0) >= 1 and status_res.get("keys", 0) >= 1:
                break
            time.sleep(0.02)
        assert status_res["language"] == expected_lang
        assert status_res["clicks"] >= 1
        assert status_res["keys"] >= 1
        assert status_res["rpc_ok"] == {"key": "greeting", "value": "hello-conformance"}
        assert status_res["rpc_denied"]["code"] == "CAPABILITY_DENIED"
        assert status_res["rpc_denied"]["capability"] == "secrets.app"

        # Screenshot AFTER input must reflect the amber active rect color
        shot_after_rgba = b""
        redraw_deadline = time.monotonic() + 5.0
        while time.monotonic() < redraw_deadline:
            is_err, shot_after = call(7, "app_screenshot")
            assert not is_err, shot_after
            shot_after_rgba = base64.b64decode(shot_after["data_base64"])
            if list(shot_after_rgba[rect_px_offset : rect_px_offset + 4]) == ACTIVE_RECT_RGBA:
                break
            time.sleep(0.02)
        assert list(shot_after_rgba[rect_px_offset : rect_px_offset + 4]) == ACTIVE_RECT_RGBA

        # 7. Custom app MCP tools: ping, scroll, and structured error
        is_err, ping_res = call(8, "conformance_ping", {"message": "mabuhay"})
        assert not is_err, ping_res
        assert ping_res["pong"] == "mabuhay"
        assert ping_res["language"] == expected_lang

        is_err, scroll_res = call(9, "conformance_scroll", {"x": 15.0, "y": -10.0})
        assert not is_err, scroll_res
        assert scroll_res["scroll_offset"] == [15.0, -10.0]

        is_err, fail_text = call(10, "conformance_fail")
        assert is_err is True
        assert "intentional conformance tool failure" in str(fail_text)
    finally:
        if discovery.exists():
            info = read_discovery_file(app_dir)
            _post_json_loopback(
                info["url"],
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": "app_stop", "arguments": {}},
                },
                token=info["token"],
            )
        thread.join(timeout=10.0)
        reset_default_rpc_registry()
        assert not thread.is_alive(), f"runtime thread did not exit cleanly for lane={lane}"
        assert not errors, f"runtime raised during lane={lane}: {errors[0]!r}"
        assert not discovery.exists(), f"MCP discovery file leaked for lane={lane}"


def test_polyglot_demo_standalone_headless_run() -> None:
    reset_default_rpc_registry()
    target = _RecordingTarget()
    scene_target = CpuSceneTarget(target)
    runtime = UnifiedRuntime(
        matrix=WindowMatrix(width=80, height=60),
        target=target,
        hdi=HDIThread(source=_NoopHDISource()),
        sensor_manager=_FakeSensorManager(),
        capability_decider=lambda _cap: True,
        scene_target=scene_target,
        render_mode="scene",
    )
    result = runtime.run_app(POLYGLOT_DEMO_DIR, max_ticks=2, target_fps=120)
    assert result.ticks_run == 2
    assert result.frames_presented >= 1
    assert not result.stopped_by_target_close


def test_zero_eager_torch_or_macos_imports_for_polyglot_validation() -> None:
    probe = textwrap.dedent(
        f"""
        import builtins
        import sys
        from pathlib import Path

        blocked = ("torch", "AppKit", "Foundation", "Quartz", "objc", "Metal")
        for mod in blocked:
            sys.modules[mod] = None
        real_import = builtins.__import__

        def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
            root = name.split(".", 1)[0]
            if root in blocked:
                raise ModuleNotFoundError(f"{{root}} blocked for lazy-import verification")
            return real_import(name, globals, locals, fromlist, level)

        builtins.__import__ = guarded_import

        from luvatrix.app import validate_app_install
        import luvatrix_core.core.process_ipc as process_ipc
        import luvatrix_core.core.process_runtime as process_runtime

        validation = validate_app_install(Path({str(POLYGLOT_DEMO_DIR)!r}), render="headless")
        assert validation.ok
        assert validation.manifest.app_id == "examples.polyglot_demo"
        assert process_ipc.IPC_PROTOCOL_V3 == 3
        assert process_runtime.ProcessLifecycleClient is not None
        for mod in blocked:
            assert sys.modules.get(mod) is None, f"unexpectedly imported {{mod}}"
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"
