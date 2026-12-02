"""Tests for P1-PR9: RemoteAppContext Python process-lane adapter & `luvatrix run-worker` CLI plugin."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from luvatrix.app import App
from luvatrix_core.cli.registry import (
    CliCommandRegistry,
    get_default_cli_registry,
    reset_default_cli_registry,
)
from luvatrix_core.core.hdi_thread import HDIEvent, HDIEventSource, HDIThread
from luvatrix_core.core.mcp_runtime import discovery_file_path, read_discovery_file
from luvatrix_core.core.process_ipc import (
    IPC_PROTOCOL_V3,
    IpcRpcError,
    decode_message,
    encode_message,
    validate_envelope,
)
from luvatrix_core.core.rpc_registry import get_default_rpc_registry, reset_default_rpc_registry
from luvatrix_core.core.scene_graph import (
    ClearNode,
    CpuLayerNode,
    ImageNode,
    RectNode,
    SceneFrame,
    TextNode,
)
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.unified_runtime import UnifiedRuntime
from luvatrix_core.core.window_matrix import (
    FullRewrite,
    ReplaceRect,
    ShiftFrame,
    WindowMatrix,
    WriteBatch,
)
from luvatrix_core.targets.base import DisplayFrame, RenderTarget
from luvatrix_core.targets.cpu_scene_target import CpuSceneTarget

REPO_ROOT = Path(__file__).resolve().parent.parent
HELLO_WORLD_DIR = REPO_ROOT / "examples" / "hello_world"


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


def _post_json(url: str, payload: object, *, token: str | None = None) -> tuple[int, dict]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10.0) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}


def _make_host_hello(
    *,
    app_id: str = "tests.remote_adapter",
    logical_width: float = 160.0,
    logical_height: float = 120.0,
    matrix_width: int = 160,
    matrix_height: int = 120,
    backing_scale: float = 2.0,
    default_coordinate_frame: str = "screen_tl",
    supports_scene_graph: bool = True,
    preferred: str = "scene",
    capabilities: list[str] | None = None,
    mcp_enabled: bool = True,
) -> dict:
    return {
        "v": IPC_PROTOCOL_V3,
        "type": "host.hello",
        "app_id": app_id,
        "protocol_version": "3",
        "supported_versions": [2, 3],
        "matrix": {"width": matrix_width, "height": matrix_height},
        "display": {
            "logical_width": logical_width,
            "logical_height": logical_height,
            "matrix_width": matrix_width,
            "matrix_height": matrix_height,
            "backing_scale": backing_scale,
            "default_coordinate_frame": default_coordinate_frame,
        },
        "render": {
            "supports_scene_graph": supports_scene_graph,
            "preferred": preferred,
        },
        "native_controls": {
            "available": False,
            "capabilities": [],
        },
        "capabilities": list(capabilities if capabilities is not None else ["window.write", "hdi.mouse", "hdi.keyboard", "window.chrome"]),
        "mcp": {
            "enabled": mcp_enabled,
            "allow": ["inspect", "input", "control", "app"],
        },
    }


def _encode_lines(messages: list[dict]) -> io.StringIO:
    return io.StringIO("".join(encode_message(m) for m in messages))


def _decode_lines(buf: io.StringIO) -> list[dict]:
    out: list[dict] = []
    for line in buf.getvalue().splitlines():
        if line.strip():
            msg = decode_message(line)
            validate_envelope(msg, expected_version=IPC_PROTOCOL_V3, direction="app_to_host")
            out.append(msg)
    return out


class RemoteAppContextUnitTests(unittest.TestCase):
    def test_handshake_scene_submit_content_offset_and_assets(self) -> None:
        from luvatrix_core.core.python_process_adapter import RemoteAppContext, run_python_worker

        events_seen: list[str] = []

        class _SceneLifecycle:
            def init(self, ctx: RemoteAppContext) -> None:
                events_seen.append("init")
                assert ctx.display_width_px == 200.0
                assert ctx.display_height_px == 100.0
                assert ctx.backing_scale == 2.0
                assert ctx.supports_scene_graph is True
                assert ctx.has_capability("window.write")
                assert not ctx.has_capability("secrets.app")

            def loop(self, ctx: RemoteAppContext, dt: float) -> None:
                events_seen.append(f"loop:{dt:.3f}")
                # 1. Retained scene frame via begin/draw/finalize
                ctx.begin_scene_frame(content_offset=(10.0, -5.0), retained=True)
                ctx.clear_scene((12, 14, 18, 255))
                ctx.draw_rect(x=4.0, y=6.0, width=20.0, height=10.0, color_rgba=(255, 0, 0, 255), z_index=1)
                ctx.draw_text("Hi", x=8.0, y=12.0, font_size_px=14.0, color_rgba=(255, 255, 255, 255), z_index=2)
                # ImageNode with inline RGBA should trigger asset.upload automatically
                img_bytes = bytes([0, 255, 0, 255] * 4)
                ctx.add_scene_node(ImageNode(image_id="tile-1", x=0.0, y=0.0, width=2.0, height=2.0, rgba=img_bytes, z_index=3))
                # CpuLayerNode should also auto-upload and serialize with image_id
                cpu_bytes = bytes([0, 0, 255, 255] * 4)
                ctx.add_scene_node(CpuLayerNode(x=2.0, y=2.0, width=2.0, height=2.0, rgba=cpu_bytes, z_index=4))
                ctx.finalize_scene_frame()

                # 2. Direct SceneFrame submit helper
                direct_frame = SceneFrame(
                    revision=1,
                    logical_width=200,
                    logical_height=100,
                    display_width=200,
                    display_height=100,
                    ts_ns=123,
                    nodes=(
                        ClearNode(color_rgba=(1, 2, 3, 255)),
                        RectNode(x=1.0, y=2.0, width=3.0, height=4.0, color_rgba=(9, 8, 7, 255)),
                    ),
                    content_offset_x=2.5,
                    content_offset_y=-3.5,
                    retained=True,
                )
                ctx.submit_scene(direct_frame)

                # 3. Transform-only content offset update
                ctx.set_scene_content_offset(42.0, -16.5)

            def stop(self, ctx: RemoteAppContext) -> None:
                _ = ctx
                events_seen.append("stop")

        stdin = _encode_lines(
            [
                _make_host_hello(logical_width=200.0, logical_height=100.0, matrix_width=200, matrix_height=100),
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "host.tick",
                    "dt": 0.016,
                    "ts_ns": 1000,
                    "render_permitted": True,
                    "display": {"logical_width": 200.0, "logical_height": 100.0, "backing_scale": 2.0},
                    "hdi_events": [],
                    "control_events": [],
                    "desktop_events": [],
                },
                {"v": IPC_PROTOCOL_V3, "type": "host.stop"},
            ]
        )
        stdout = io.StringIO()

        rc = run_python_worker(HELLO_WORLD_DIR, stdin=stdin, stdout=stdout, lifecycle=_SceneLifecycle())
        self.assertEqual(rc, 0)
        self.assertEqual(events_seen, ["init", "loop:0.016", "stop"])

        out_msgs = _decode_lines(stdout)
        types = [m["type"] for m in out_msgs]
        self.assertEqual(types[0], "app.ready")
        self.assertEqual(types[-1], "app.stop_ok")
        self.assertIn("asset.upload", types)
        self.assertIn("scene.submit", types)
        self.assertIn("scene.set_content_offset", types)
        self.assertIn("app.tick_done", types)

        uploads = [m for m in out_msgs if m["type"] == "asset.upload"]
        self.assertEqual(len(uploads), 2)
        self.assertEqual(uploads[0]["image_id"], "tile-1")
        self.assertEqual((uploads[0]["width"], uploads[0]["height"]), (2, 2))
        self.assertTrue(uploads[1]["image_id"].startswith("cpu_layer_"))

        scenes = [m for m in out_msgs if m["type"] == "scene.submit"]
        self.assertEqual(len(scenes), 2)
        first_scene = scenes[0]
        self.assertEqual(first_scene["clear_rgba"], [12, 14, 18, 255])
        self.assertTrue(first_scene["retained"])
        self.assertEqual(first_scene["content_offset"], [10.0, -5.0])
        self.assertEqual(
            [n["type"] for n in first_scene["nodes"]],
            ["RectNode", "TextNode", "ImageNode", "CpuLayerNode"],
        )

        second_scene = scenes[1]
        self.assertEqual(second_scene["clear_rgba"], [1, 2, 3, 255])
        self.assertEqual(second_scene["content_offset"], [2.5, -3.5])
        self.assertEqual([n["type"] for n in second_scene["nodes"]], ["RectNode"])

        offset_msgs = [m for m in out_msgs if m["type"] == "scene.set_content_offset"]
        self.assertEqual(len(offset_msgs), 1)
        self.assertEqual((offset_msgs[0]["x"], offset_msgs[0]["y"]), (42.0, -16.5))

    def test_matrix_writes_solid_fill_write_batch_rgba_and_viewport(self) -> None:
        from luvatrix_core import accel
        from luvatrix_core.core.python_process_adapter import RemoteAppContext, run_python_worker

        class _MatrixLifecycle:
            def init(self, ctx: RemoteAppContext) -> None:
                self.snap_shape = tuple(ctx.read_matrix_snapshot().shape)

            def loop(self, ctx: RemoteAppContext, dt: float) -> None:
                _ = dt
                # 1. solid_fill helper
                ctx.solid_fill((10, 20, 30, 255))

                # 2. WriteBatch with uniform FullRewrite, ReplaceRect, ShiftFrame
                uniform = accel.filled_rgba(2, 3, (40, 50, 60, 255))
                patch = accel.filled_rgba(1, 2, (200, 100, 50, 255))
                fill_shift = accel.from_sequence([1, 2, 3, 255], (4,))
                ctx.submit_write_batch(
                    WriteBatch(
                        [
                            FullRewrite(uniform, take_ownership=True),
                            ReplaceRect(x=1, y=0, width=2, height=1, rect_h_w_4=patch),
                            ShiftFrame(dx=1, dy=-1, fill_rgba_4=fill_shift),
                        ]
                    )
                )

                # 3. Raw RGBA bytes submit_rgba (non-uniform)
                raw = bytes([1, 2, 3, 255, 4, 5, 6, 255])
                ctx.submit_rgba(raw, x=0, y=1, width=2, height=1)

                # 4. Viewport update
                ctx.set_matrix_viewport(x=0, y=0, width=2, height=2, wrap_x=True, wrap_y=False)

            def stop(self, ctx: RemoteAppContext) -> None:
                _ = ctx

        lifecycle = _MatrixLifecycle()
        stdin = _encode_lines(
            [
                _make_host_hello(
                    logical_width=3.0,
                    logical_height=2.0,
                    matrix_width=3,
                    matrix_height=2,
                    supports_scene_graph=False,
                    preferred="matrix",
                ),
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "host.tick",
                    "dt": 0.016,
                    "ts_ns": 2000,
                    "render_permitted": True,
                    "display": {"logical_width": 3.0, "logical_height": 2.0, "backing_scale": 1.0},
                    "hdi_events": [],
                    "control_events": [],
                    "desktop_events": [],
                },
                {"v": IPC_PROTOCOL_V3, "type": "host.stop"},
            ]
        )
        stdout = io.StringIO()

        rc = run_python_worker(HELLO_WORLD_DIR, stdin=stdin, stdout=stdout, lifecycle=lifecycle)
        self.assertEqual(rc, 0)
        self.assertEqual(lifecycle.snap_shape, (2, 3, 4))

        out_msgs = _decode_lines(stdout)
        matrix_msgs = [m for m in out_msgs if m["type"] == "matrix.submit"]
        self.assertEqual(len(matrix_msgs), 4)

        self.assertEqual(matrix_msgs[0]["ops"], [{"op": "solid_fill", "rgba": [10, 20, 30, 255]}])
        batch_ops = matrix_msgs[1]["ops"]
        self.assertEqual([op["op"] for op in batch_ops], ["solid_fill", "replace_rect", "shift_frame"])
        self.assertEqual(batch_ops[0]["rgba"], [40, 50, 60, 255])
        self.assertEqual((batch_ops[1]["x"], batch_ops[1]["y"], batch_ops[1]["width"], batch_ops[1]["height"]), (1, 0, 2, 1))
        self.assertEqual(base64.b64decode(batch_ops[1]["rgba_b64"]), bytes([200, 100, 50, 255] * 2))
        self.assertEqual(batch_ops[2], {"op": "shift_frame", "dx": 1, "dy": -1, "fill_rgba": [1, 2, 3, 255]})

        raw_op = matrix_msgs[2]["ops"][0]
        self.assertEqual(raw_op["op"], "replace_rect")
        self.assertEqual(base64.b64decode(raw_op["rgba_b64"]), bytes([1, 2, 3, 255, 4, 5, 6, 255]))

        vp_op = matrix_msgs[3]["ops"][0]
        self.assertEqual(vp_op, {"op": "set_viewport", "x": 0, "y": 0, "width": 2, "height": 2, "wrap_x": True, "wrap_y": False})

    def test_hdi_polling_sensor_rpc_host_rpc_and_interleaved_messages(self) -> None:
        from luvatrix_core.core.python_process_adapter import RemoteAppContext, run_python_worker

        observed: dict[str, object] = {}

        class _InteractiveLifecycle:
            def init(self, ctx: RemoteAppContext) -> None:
                _ = ctx

            def loop(self, ctx: RemoteAppContext, dt: float) -> None:
                _ = dt
                # Drain HDI events delivered on host.tick
                first = ctx.poll_hdi_events(max_events=1)
                rest = ctx.poll_hdi_events(max_events=10)
                observed["hdi_first"] = first
                observed["hdi_rest"] = rest

                # Sensor read RPC (OK)
                observed["thermal"] = ctx.read_sensor("thermal.temperature")
                # Sensor read RPC (DENIED -> returns SensorSample with status='DENIED')
                observed["camera"] = ctx.read_sensor("camera.device")
                # Generic host RPC (OK)
                observed["storage"] = ctx.rpc("storage.get", {"key": "theme"})
                # Generic host RPC (DENIED -> raises IpcRpcError)
                try:
                    ctx.rpc("secrets.get", {"key": "api_key"})
                except IpcRpcError as exc:
                    observed["secret_error"] = (exc.code, exc.status, exc.capability)

            def stop(self, ctx: RemoteAppContext) -> None:
                _ = ctx

            def mcp_tools(self) -> list[dict]:
                return [{"name": "ping", "description": "Ping test", "inputSchema": {"type": "object"}}]

            def mcp_call(self, name: str, arguments: dict) -> dict:
                observed["mcp_called"] = (name, arguments)
                return {"pong": arguments.get("v", 1)}

            def mcp_state(self) -> dict:
                return {"ready": True}

        # Note: host sends an interleaved host.mcp_call BEFORE replying to the storage.get RPC!
        stdin = _encode_lines(
            [
                _make_host_hello(),
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "host.tick",
                    "dt": 0.016,
                    "ts_ns": 5000,
                    "render_permitted": True,
                    "display": {"logical_width": 160.0, "logical_height": 120.0, "backing_scale": 2.0},
                    "hdi_events": [
                        {
                            "event_id": 1,
                            "ts_ns": 5001,
                            "window_id": "win-1",
                            "device": "mouse",
                            "event_type": "click",
                            "status": "OK",
                            "payload": {"x": 25.0, "y": 40.0, "button": 0},
                        },
                        {
                            "event_id": 2,
                            "ts_ns": 5002,
                            "window_id": "win-1",
                            "device": "keyboard",
                            "event_type": "key_down",
                            "status": "DENIED",
                            "payload": None,
                        },
                    ],
                    "control_events": [],
                    "desktop_events": [],
                },
                # Response to req_id="py-1" (sensor.read thermal.temperature)
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "host.rpc_response",
                    "req_id": "py-1",
                    "ok": True,
                    "status": "OK",
                    "result": {
                        "sample_id": 7,
                        "ts_ns": 5010,
                        "sensor_type": "thermal.temperature",
                        "status": "OK",
                        "value": 42.5,
                        "unit": "C",
                    },
                },
                # Response to req_id="py-2" (sensor.read camera.device -> DENIED)
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "host.rpc_response",
                    "req_id": "py-2",
                    "ok": False,
                    "status": "DENIED",
                    "result": {
                        "sample_id": 0,
                        "ts_ns": 5020,
                        "sensor_type": "camera.device",
                        "status": "DENIED",
                        "value": None,
                        "unit": None,
                    },
                    "error": {"code": "SENSOR_DENIED", "message": "sensor read denied"},
                },
                # Interleaved host.mcp_call arriving before py-3 RPC response!
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "host.mcp_call",
                    "req_id": "mcp-99",
                    "name": "ping",
                    "arguments": {"v": 77},
                },
                # Response to req_id="py-3" (storage.get)
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "host.rpc_response",
                    "req_id": "py-3",
                    "ok": True,
                    "status": "OK",
                    "result": {"value": "dark"},
                },
                # Response to req_id="py-4" (secrets.get -> DENIED)
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "host.rpc_response",
                    "req_id": "py-4",
                    "ok": False,
                    "status": "DENIED",
                    "error": {
                        "code": "CAPABILITY_DENIED",
                        "message": "missing capability: secrets.app",
                        "capability": "secrets.app",
                    },
                },
                {"v": IPC_PROTOCOL_V3, "type": "host.stop"},
            ]
        )
        stdout = io.StringIO()

        rc = run_python_worker(HELLO_WORLD_DIR, stdin=stdin, stdout=stdout, lifecycle=_InteractiveLifecycle())
        self.assertEqual(rc, 0)

        first = observed["hdi_first"]
        rest = observed["hdi_rest"]
        assert isinstance(first, list) and len(first) == 1
        assert isinstance(rest, list) and len(rest) == 1
        self.assertEqual(first[0].device, "mouse")
        self.assertEqual(first[0].payload, {"x": 25.0, "y": 40.0, "button": 0})
        self.assertEqual(rest[0].device, "keyboard")
        self.assertEqual(rest[0].status, "DENIED")
        self.assertIsNone(rest[0].payload)

        thermal = observed["thermal"]
        self.assertEqual((thermal.status, thermal.value, thermal.unit), ("OK", 42.5, "C"))
        camera = observed["camera"]
        self.assertEqual((camera.status, camera.value), ("DENIED", None))
        self.assertEqual(observed["storage"], {"value": "dark"})
        self.assertEqual(observed["secret_error"], ("CAPABILITY_DENIED", "DENIED", "secrets.app"))
        self.assertEqual(observed["mcp_called"], ("ping", {"v": 77}))

        out_msgs = _decode_lines(stdout)
        ready = out_msgs[0]
        self.assertEqual(ready["type"], "app.ready")
        self.assertEqual([t["name"] for t in ready["mcp_tools"]], ["ping"])

        rpc_reqs = [m for m in out_msgs if m["type"] == "app.rpc_request"]
        self.assertEqual(
            [(r["req_id"], r["method"]) for r in rpc_reqs],
            [
                ("py-1", "sensor.read"),
                ("py-2", "sensor.read"),
                ("py-3", "storage.get"),
                ("py-4", "secrets.get"),
            ],
        )

        mcp_results = [m for m in out_msgs if m["type"] == "app.mcp_result"]
        self.assertEqual(len(mcp_results), 1)
        self.assertEqual(mcp_results[0]["req_id"], "mcp-99")
        self.assertTrue(mcp_results[0]["ok"])
        self.assertEqual(mcp_results[0]["result"], {"pong": 77})

        state_updates = [m for m in out_msgs if m["type"] == "app.mcp_state_update"]
        self.assertGreaterEqual(len(state_updates), 1)
        self.assertEqual(state_updates[-1]["state"], {"ready": True})

    def test_invalidation_continuous_render_window_configure_and_mcp_error(self) -> None:
        from luvatrix_core.core.python_process_adapter import RemoteAppContext, run_python_worker

        class _IdleApp(App):
            def setup(self) -> None:
                self.set_continuous_render(False)
                self.ctx.configure_window(title="Idle App", titlebar_style="hidden_inset", dock_badge="2")

            def update(self, dt: float) -> None:
                _ = dt
                self.ctx.invalidate(reason="manual_refresh")

            def render(self) -> None:
                with self.frame(clear=(5, 10, 15, 255)) as frame:
                    frame.rect(x=0, y=0, width=10, height=10, color=(255, 255, 0, 255))

            def mcp_tools(self) -> list[dict]:
                return [{"name": "boom", "description": "Raises", "inputSchema": {"type": "object"}}]

            def mcp_call(self, name: str, arguments: dict) -> dict:
                _ = (name, arguments)
                raise ValueError("intentional app error")

        stdin = _encode_lines(
            [
                _make_host_hello(),
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "host.tick",
                    "dt": 0.016,
                    "ts_ns": 9000,
                    "render_permitted": True,
                    "display": {"logical_width": 160.0, "logical_height": 120.0, "backing_scale": 2.0},
                    "hdi_events": [],
                    "control_events": [],
                    "desktop_events": [],
                },
                {
                    "v": IPC_PROTOCOL_V3,
                    "type": "host.mcp_call",
                    "req_id": "mcp-err",
                    "name": "boom",
                    "arguments": {},
                },
                {"v": IPC_PROTOCOL_V3, "type": "host.stop"},
            ]
        )
        stdout = io.StringIO()

        rc = run_python_worker(HELLO_WORLD_DIR, stdin=stdin, stdout=stdout, lifecycle=_IdleApp())
        self.assertEqual(rc, 0)

        out_msgs = _decode_lines(stdout)
        ready = next(m for m in out_msgs if m["type"] == "app.ready")
        self.assertFalse(ready["continuous_render"])

        win_cfgs = [m for m in out_msgs if m["type"] == "window.configure"]
        self.assertEqual(len(win_cfgs), 1)
        self.assertEqual(win_cfgs[0]["title"], "Idle App")
        self.assertEqual(win_cfgs[0]["titlebar_style"], "hidden_inset")
        self.assertEqual(win_cfgs[0]["dock_badge"], "2")

        inv_msgs = [m for m in out_msgs if m["type"] == "app.invalidate"]
        self.assertEqual(len(inv_msgs), 1)
        self.assertEqual(inv_msgs[0]["reason"], "manual_refresh")

        mcp_res = next(m for m in out_msgs if m["type"] == "app.mcp_result")
        self.assertEqual(mcp_res["req_id"], "mcp-err")
        self.assertFalse(mcp_res["ok"])
        self.assertEqual(mcp_res["error"]["code"], "ValueError")
        self.assertIn("intentional app error", mcp_res["error"]["message"])

    def test_boundary_errors_and_capability_checks(self) -> None:
        from luvatrix_core.core.process_ipc import IpcProtocolError
        from luvatrix_core.core.python_process_adapter import RemoteAppContext, _StdioTransport, run_python_worker

        transport = _StdioTransport(io.StringIO(""), io.StringIO())
        ctx_no_write = RemoteAppContext.from_host_hello(
            _make_host_hello(capabilities=[], supports_scene_graph=True),
            transport=transport,
        )
        with self.assertRaises(PermissionError):
            ctx_no_write.solid_fill((1, 2, 3, 255))
        with self.assertRaises(PermissionError):
            ctx_no_write.begin_scene_frame()
        with self.assertRaises(PermissionError):
            ctx_no_write.set_scene_content_offset(1.0, 2.0)
        with self.assertRaises(ValueError):
            ctx_no_write.poll_hdi_events(0)

        ctx_no_scene = RemoteAppContext.from_host_hello(
            _make_host_hello(capabilities=["window.write"], supports_scene_graph=False),
            transport=transport,
        )
        with self.assertRaises(RuntimeError):
            ctx_no_scene.begin_scene_frame()
        with self.assertRaises(RuntimeError):
            ctx_no_scene.set_scene_content_offset(0.0, 0.0)

        with self.assertRaises(IpcProtocolError):
            run_python_worker(
                HELLO_WORLD_DIR,
                stdin=_encode_lines([{"v": IPC_PROTOCOL_V3, "type": "host.stop"}]),
                stdout=io.StringIO(),
            )


class WorkerCliPluginTests(unittest.TestCase):
    def tearDown(self) -> None:
        reset_default_cli_registry()

    def test_worker_plugin_is_discovered_and_registered_lazily(self) -> None:
        registry = CliCommandRegistry()
        loaded = registry.discover_package("luvatrix_core.cli.commands")
        self.assertIn("luvatrix_core.cli.commands.worker", loaded)
        self.assertTrue(registry.has("run-worker"))
        spec = registry.get("run-worker")
        assert spec is not None
        self.assertIsInstance(spec.handler, str)
        self.assertEqual(spec.handler, "luvatrix_core.cli.commands.worker:handle_run_worker_command")

    def test_main_cli_run_worker_help_and_dispatch(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "main.py"), "run-worker", "--help"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("app_dir", proc.stdout)
        self.assertIn("--entrypoint", proc.stdout)

        import main as luvatrix_main

        called: list[tuple[Path, str | None]] = []

        def _fake_run_python_worker(app_dir: Path, *, entrypoint: str | None = None, **kwargs) -> int:
            _ = kwargs
            called.append((Path(app_dir), entrypoint))
            return 0

        with patch("luvatrix_core.core.python_process_adapter.run_python_worker", side_effect=_fake_run_python_worker):
            luvatrix_main.main(
                ["run-worker", str(HELLO_WORLD_DIR), "--entrypoint", "app_main:create"],
                cli_registry=get_default_cli_registry(),
            )
        self.assertEqual(called, [(HELLO_WORLD_DIR, "app_main:create")])

        missing = subprocess.run(
            [sys.executable, str(REPO_ROOT / "main.py"), "run-worker", str(REPO_ROOT / "does_not_exist_dir")],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(missing.returncode, 2)
        self.assertIn("error:", missing.stderr)


class HelloWorldProcessLaneEndToEndTests(unittest.TestCase):
    def tearDown(self) -> None:
        reset_default_rpc_registry()

    def _write_process_wrapper_for_hello_world(
        self,
        wrapper_dir: Path,
        *,
        preferred: str = "scene",
        mcp_enabled: bool = True,
    ) -> None:
        cmd = [
            sys.executable,
            "-u",
            str(REPO_ROOT / "main.py"),
            "run-worker",
            str(HELLO_WORLD_DIR),
        ]
        mcp_block = "\n[mcp]\nenabled = true\n" if mcp_enabled else ""
        (wrapper_dir / "app.toml").write_text(
            'app_id = "examples.hello_world.process"\n'
            'protocol_version = "3"\n'
            'required_capabilities = ["window.write"]\n'
            'optional_capabilities = ["hdi.mouse", "hdi.keyboard"]\n'
            "\n[display]\n"
            "native_width = 80\n"
            "native_height = 60\n"
            'title = "Hello World Process"\n'
            "\n[render]\n"
            f'preferred = "{preferred}"\n'
            'fallbacks = ["scene", "matrix"]\n'
            "\n[runtime]\n"
            'kind = "process"\n'
            'transport = "stdio_jsonl"\n'
            f"command = {json.dumps(cmd)}\n"
            + mcp_block,
            encoding="utf-8",
        )

    def test_hello_world_runs_unchanged_in_process_lane_headless_scene_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wrapper_dir = Path(td)
            self._write_process_wrapper_for_hello_world(wrapper_dir, preferred="scene", mcp_enabled=False)
            target = _RecordingTarget()
            scene_target = CpuSceneTarget(target)
            matrix = WindowMatrix(width=80, height=60)
            runtime = UnifiedRuntime(
                matrix=matrix,
                target=target,
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
                scene_target=scene_target,
                render_mode="scene",
            )
            result = runtime.run_app(wrapper_dir, max_ticks=3, target_fps=120)
            self.assertEqual(result.ticks_run, 3)
            self.assertGreaterEqual(result.frames_presented, 1)
            self.assertFalse(result.stopped_by_target_close)

            # Verify HelloWorldApp rendered its exact centered white square on (30,30,46,255) background
            shot = runtime._mcp_screenshot()
            self.assertEqual((shot.width, shot.height), (80, 60))
            self.assertEqual(shot.source, "scene_retained")
            # Corner pixel (0, 0)
            self.assertEqual(shot.rgba[0:4], bytes([30, 30, 46, 255]))
            # Center pixel (40, 30)
            center_idx = (30 * 80 + 40) * 4
            self.assertEqual(shot.rgba[center_idx : center_idx + 4], bytes([255, 255, 255, 255]))

    def test_hello_world_runs_unchanged_in_process_lane_headless_matrix_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wrapper_dir = Path(td)
            self._write_process_wrapper_for_hello_world(wrapper_dir, preferred="matrix", mcp_enabled=False)
            target = _RecordingTarget()
            matrix = WindowMatrix(width=40, height=30)
            runtime = UnifiedRuntime(
                matrix=matrix,
                target=target,
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
                render_mode="matrix",
            )
            result = runtime.run_app(wrapper_dir, max_ticks=2, target_fps=120)
            self.assertEqual(result.ticks_run, 2)
            self.assertGreaterEqual(result.frames_presented, 1)

            snap = matrix.read_snapshot()
            self.assertEqual([int(snap[0, 0, c]) for c in range(4)], [30, 30, 46, 255])
            self.assertEqual([int(snap[15, 20, c]) for c in range(4)], [255, 255, 255, 255])

    def test_hello_world_runs_unchanged_in_process_lane_with_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wrapper_dir = Path(td)
            self._write_process_wrapper_for_hello_world(wrapper_dir, preferred="scene", mcp_enabled=True)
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
                capability_decider=lambda _cap: True,
                scene_target=scene_target,
                render_mode="scene",
                mcp_enabled=True,
            )

            outcome: dict[str, object] = {}
            thread = threading.Thread(
                target=lambda: outcome.setdefault(
                    "result", runtime.run_app(wrapper_dir, max_ticks=None, target_fps=120)
                ),
                daemon=True,
            )
            thread.start()
            discovery = discovery_file_path(wrapper_dir)
            deadline = time.monotonic() + 10.0
            while not discovery.exists():
                if time.monotonic() > deadline:
                    self.fail("MCP discovery file was not created for hello_world process-lane run")
                time.sleep(0.01)
            info = read_discovery_file(wrapper_dir)

            def call(req_id: int, name: str, arguments: dict | None = None) -> tuple[bool, object]:
                status, body = _post_json(
                    info["url"],
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments or {}},
                    },
                    token=info["token"],
                )
                self.assertEqual(status, 200, body)
                is_err = bool(body["result"]["isError"])
                text = body["result"]["content"][0]["text"]
                return is_err, (text if is_err else json.loads(text))

            try:
                # 1. app_state (wait for at least 1 tick)
                state = {}
                wait_deadline = time.monotonic() + 5.0
                while time.monotonic() < wait_deadline:
                    is_err, state = call(1, "app_state")
                    self.assertFalse(is_err, state)
                    assert isinstance(state, dict)
                    if state.get("runtime", {}).get("app_loop_ticks", 0) >= 1:
                        break
                    time.sleep(0.02)
                self.assertEqual(state["app_id"], "examples.hello_world.process")
                self.assertGreaterEqual(state["runtime"]["app_loop_ticks"], 1)

                # 2. app_scene_tree
                is_err, tree = call(2, "app_scene_tree")
                self.assertFalse(is_err, tree)
                assert isinstance(tree, dict)
                self.assertTrue(tree["available"])
                self.assertEqual([n["type"] for n in tree["nodes"]], ["ClearNode", "RectNode"])

                # 3. app_screenshot
                is_err, shot = call(3, "app_screenshot")
                self.assertFalse(is_err, shot)
                assert isinstance(shot, dict)
                self.assertEqual((shot["width"], shot["height"]), (80, 60))
                self.assertEqual(shot["source"], "scene_retained")
                rgba = base64.b64decode(shot["data_base64"])
                self.assertEqual(rgba[0:4], bytes([30, 30, 46, 255]))
                center_idx = (30 * 80 + 40) * 4
                self.assertEqual(rgba[center_idx : center_idx + 4], bytes([255, 255, 255, 255]))

                # 4. app_input
                is_err, inp = call(
                    4,
                    "app_input",
                    {"event": {"device": "mouse", "event_type": "click", "payload": {"x": 40.0, "y": 30.0, "button": 0}}},
                )
                self.assertFalse(is_err, inp)
                assert isinstance(inp, dict)
                self.assertEqual(inp["accepted"], 1)
            finally:
                # 5. app_stop
                _post_json(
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
                self.assertFalse(thread.is_alive())
                self.assertFalse(discovery.exists())

    def test_custom_python_app_with_mcp_tools_and_host_rpc_over_process_lane(self) -> None:
        reset_default_rpc_registry()
        registry = get_default_rpc_registry()
        registry.register_method(
            "storage.get",
            lambda req, _ctx: {"key": req.params["key"], "value": "persisted-v3"},
            capability="storage.app",
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            py_app_dir = root / "py_app"
            py_app_dir.mkdir()
            (py_app_dir / "app.toml").write_text(
                'app_id = "tests.custom_py_app"\n'
                'protocol_version = "3"\n'
                'entrypoint = "app_main:create"\n'
                'required_capabilities = ["window.write", "storage.app"]\n',
                encoding="utf-8",
            )
            (py_app_dir / "app_main.py").write_text(
                textwrap.dedent(
                    """
                    from luvatrix.app import App

                    class CustomRpcApp(App):
                        def setup(self) -> None:
                            self.ticks = 0
                            self.clicks = []
                            self.stored = None

                        def update(self, dt: float) -> None:
                            _ = dt
                            self.ticks += 1
                            if self.ticks == 1:
                                self.stored = self.ctx.rpc("storage.get", {"key": "greeting"})
                            for ev in self.ctx.poll_hdi_events(max_events=16):
                                if ev.device == "mouse" and ev.event_type == "click" and ev.status == "OK":
                                    self.clicks.append(ev.payload)

                        def render(self) -> None:
                            with self.frame(clear=(10, 20, 30, 255)) as frame:
                                frame.rect(x=2, y=2, width=10, height=10, color=(0, 255, 128, 255))

                        def mcp_tools(self) -> list[dict]:
                            return [
                                {
                                    "name": "app_custom_echo",
                                    "description": "Echo via RemoteAppContext",
                                    "inputSchema": {"type": "object", "properties": {"msg": {"type": "string"}}},
                                },
                                {
                                    "name": "custom_echo",
                                    "description": "Echo via RemoteAppContext",
                                    "inputSchema": {"type": "object", "properties": {"msg": {"type": "string"}}},
                                },
                            ]

                        def mcp_call(self, name: str, arguments: dict) -> dict:
                            if name == "custom_echo":
                                return {
                                    "msg": arguments.get("msg", ""),
                                    "ticks": self.ticks,
                                    "stored": self.stored,
                                    "clicks": list(self.clicks),
                                }
                            raise KeyError(f"unknown tool: {name}")

                        def mcp_state(self) -> dict:
                            return {"ticks": self.ticks, "stored": self.stored}

                    def create() -> CustomRpcApp:
                        return CustomRpcApp()
                    """
                ),
                encoding="utf-8",
            )

            wrapper_dir = root / "wrapper"
            wrapper_dir.mkdir()
            cmd = [sys.executable, "-u", str(REPO_ROOT / "main.py"), "run-worker", str(py_app_dir)]
            (wrapper_dir / "app.toml").write_text(
                'app_id = "tests.custom_py_app.process"\n'
                'protocol_version = "3"\n'
                'required_capabilities = ["window.write", "hdi.mouse", "storage.app"]\n'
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

            target = _RecordingTarget()
            scene_target = CpuSceneTarget(target)
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(width=32, height=32),
                target=target,
                hdi=HDIThread(
                    source=_NoopHDISource(),
                    window_geometry_provider=lambda: (0.0, 0.0, 32.0, 32.0),
                    target_extent_provider=lambda: (32.0, 32.0),
                ),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
                scene_target=scene_target,
                render_mode="scene",
                mcp_enabled=True,
            )

            thread = threading.Thread(
                target=lambda: runtime.run_app(wrapper_dir, max_ticks=None, target_fps=120),
                daemon=True,
            )
            thread.start()
            discovery = discovery_file_path(wrapper_dir)
            deadline = time.monotonic() + 10.0
            while not discovery.exists():
                if time.monotonic() > deadline:
                    self.fail("MCP discovery file was not created")
                time.sleep(0.01)
            info = read_discovery_file(wrapper_dir)

            def call(req_id: int, name: str, arguments: dict | None = None) -> tuple[bool, object]:
                status, body = _post_json(
                    info["url"],
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments or {}},
                    },
                    token=info["token"],
                )
                self.assertEqual(status, 200, body)
                is_err = bool(body["result"]["isError"])
                text = body["result"]["content"][0]["text"]
                return is_err, (text if is_err else json.loads(text))

            try:
                # Inject synthetic mouse click
                is_err, inp = call(
                    1,
                    "app_input",
                    {"event": {"device": "mouse", "event_type": "click", "payload": {"x": 5.0, "y": 6.0, "button": 0}}},
                )
                self.assertFalse(is_err, inp)

                # Call app-defined MCP tool until click + RPC storage result are observed
                res = {}
                wait_deadline = time.monotonic() + 5.0
                while time.monotonic() < wait_deadline:
                    is_err, res = call(2, "custom_echo", {"msg": "kumusta"})
                    self.assertFalse(is_err, res)
                    assert isinstance(res, dict)
                    if res.get("clicks") and res.get("stored"):
                        break
                    time.sleep(0.02)
                self.assertEqual(res["msg"], "kumusta")
                self.assertEqual(res["stored"], {"key": "greeting", "value": "persisted-v3"})
                self.assertGreaterEqual(len(res["clicks"]), 1)
            finally:
                _post_json(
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
                self.assertFalse(thread.is_alive())


class TorchFreeAdapterIsolationTests(unittest.TestCase):
    def test_worker_plugin_and_adapter_remain_torch_free_and_run_hello_world_without_torch(self) -> None:
        probe = textwrap.dedent(
            f"""
            import builtins
            import io
            import json
            import sys
            from pathlib import Path

            sys.modules["torch"] = None
            real_import = builtins.__import__

            def blocked_import(name, globals=None, locals=None, fromlist=(), level=0):
                if name == "torch" or name.startswith("torch."):
                    raise ModuleNotFoundError("torch blocked for torch-free adapter test")
                return real_import(name, globals, locals, fromlist, level)

            builtins.__import__ = blocked_import

            import main
            from luvatrix_core.cli.registry import get_default_cli_registry

            registry = get_default_cli_registry()
            assert registry.has("run-worker"), "run-worker plugin not discovered"
            parser = main.build_parser(cli_registry=registry)
            parser.parse_args(["run-worker", {str(HELLO_WORLD_DIR)!r}])

            # Importing main + discovering worker plugin must NOT import python_process_adapter yet
            assert "luvatrix_core.core.python_process_adapter" not in sys.modules, "adapter eagerly imported!"
            assert "luvatrix_core.accel" not in sys.modules, "accel eagerly imported!"

            from luvatrix_core.core.python_process_adapter import run_python_worker

            hello = {{
                "v": 3,
                "type": "host.hello",
                "app_id": "examples.hello_world",
                "protocol_version": "3",
                "matrix": {{"width": 80, "height": 60}},
                "display": {{
                    "logical_width": 80.0,
                    "logical_height": 60.0,
                    "matrix_width": 80,
                    "matrix_height": 60,
                    "backing_scale": 1.0,
                    "default_coordinate_frame": "screen_tl",
                }},
                "render": {{"supports_scene_graph": True, "preferred": "scene"}},
                "native_controls": {{"available": False, "capabilities": []}},
                "capabilities": ["window.write"],
                "mcp": {{"enabled": True, "allow": ["inspect", "input", "control", "app"]}},
            }}
            tick = {{
                "v": 3,
                "type": "host.tick",
                "dt": 0.016,
                "ts_ns": 100,
                "render_permitted": True,
                "display": {{"logical_width": 80.0, "logical_height": 60.0, "backing_scale": 1.0}},
                "hdi_events": [],
                "control_events": [],
                "desktop_events": [],
            }}
            stop = {{"v": 3, "type": "host.stop"}}
            stdin = io.StringIO("\\n".join(json.dumps(m) for m in (hello, tick, stop)) + "\\n")
            stdout = io.StringIO()

            rc = run_python_worker(Path({str(HELLO_WORLD_DIR)!r}), stdin=stdin, stdout=stdout)
            assert rc == 0, f"unexpected rc={{rc}}"
            lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
            types = [m["type"] for m in lines]
            assert types == ["app.ready", "scene.submit", "app.tick_done", "app.stop_ok"], types
            assert sys.modules.get("torch") is None
            assert "luvatrix_core.accel" not in sys.modules
            """
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}")


if __name__ == "__main__":
    unittest.main()
