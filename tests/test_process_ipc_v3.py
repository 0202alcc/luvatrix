from __future__ import annotations

import ast
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from luvatrix_core.core.app_runtime import AppContext
from luvatrix_core.core.hdi_thread import HDIEvent, HDIEventSource, HDIThread
from luvatrix_core.core.process_runtime import ProcessLifecycleClient
from luvatrix_core.core.scene_graph import (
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
    SceneGraphBuffer,
    ShaderRectNode,
    Sphere3DNode,
    SvgNode,
    Text3DNode,
    TextNode,
)
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.window_matrix import WindowMatrix


class _QueueHDISource(HDIEventSource):
    def __init__(self, batches: list[list[HDIEvent]] | None = None) -> None:
        self._batches = list(batches or [])

    def push_batch(self, events: list[HDIEvent]) -> None:
        self._batches.append(list(events))

    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        _ = (window_active, ts_ns)
        if not self._batches:
            return []
        return self._batches.pop(0)


class _StaticSensorProvider:
    def __init__(self, value: object, unit: str) -> None:
        self._value = value
        self._unit = unit

    def read(self) -> tuple[object, str]:
        return (self._value, self._unit)


def _make_context(
    *,
    width: int = 8,
    height: int = 6,
    granted: set[str] | None = None,
    with_scene: bool = True,
    hdi_source: HDIEventSource | None = None,
    sensors: dict[str, object] | None = None,
    sensor_read_min_interval_s: float = 0.0,
    audit_events: list[dict[str, object]] | None = None,
) -> tuple[AppContext, WindowMatrix, SceneGraphBuffer | None, HDIThread, SensorManagerThread]:
    matrix = WindowMatrix(height=height, width=width)
    scene_buffer = SceneGraphBuffer() if with_scene else None
    hdi = HDIThread(
        source=hdi_source or _QueueHDISource(),
        window_geometry_provider=lambda: (0.0, 0.0, float(width), float(height)),
        background_poll=False,
    )
    hdi.start()
    sensor_manager = SensorManagerThread(
        providers=sensors or {"thermal.temperature": _StaticSensorProvider(42.37, "C")},
        poll_interval_s=0.02,
    )
    ctx = AppContext(
        matrix=matrix,
        hdi=hdi,
        sensor_manager=sensor_manager,
        granted_capabilities=set(granted if granted is not None else {"window.write"}),
        security_audit_logger=(audit_events.append if audit_events is not None else None),
        sensor_read_min_interval_s=sensor_read_min_interval_s,
        logical_width_px=float(width),
        logical_height_px=float(height),
        scene_buffer=scene_buffer,
    )
    return ctx, matrix, scene_buffer, hdi, sensor_manager


class ProcessIpcV3SchemaAndCodecTests(unittest.TestCase):
    def test_schema_file_published_and_covers_v3_protocol(self) -> None:
        from luvatrix_core.core.process_ipc import SCHEMA_PATH, load_process_ipc_v3_schema

        self.assertTrue(SCHEMA_PATH.is_file(), f"missing schema at {SCHEMA_PATH}")
        schema = load_process_ipc_v3_schema()
        self.assertEqual(schema.get("$schema"), "https://json-schema.org/draft/2020-12/schema")
        self.assertIn("oneOf", schema)
        defs = schema.get("$defs", {})
        for required_def in (
            "reqId",
            "errorObject",
            "hdiEvent",
            "sensorSample",
            "sceneNode",
            "sceneSubmitPayload",
            "contentOffsetPayload",
            "matrixSubmitPayload",
            "assetUploadPayload",
            "hostHello",
            "hostTick",
            "hostStop",
            "hostRpcResponse",
            "hostMcpCall",
            "appReady",
            "appFrameResponse",
            "appTickDone",
            "appRpcRequest",
            "appInvalidate",
            "appSetContinuousRender",
            "appMcpResult",
            "appMcpStateUpdate",
            "appStopOk",
            "assetUpload",
        ):
            self.assertIn(required_def, defs, f"schema missing $defs.{required_def}")

        # Verify SceneNode union covers both 2D and 3D primitives.
        scene_node_variants = defs["sceneNode"]["oneOf"]
        node_types = {
            variant["properties"]["type"]["const"]
            for variant in scene_node_variants
            if "properties" in variant and "type" in variant["properties"]
        }
        expected_nodes = {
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
        self.assertEqual(node_types, expected_nodes)

    def test_codec_round_trip_and_strict_rejection(self) -> None:
        from luvatrix_core.core.process_ipc import (
            IpcProtocolError,
            IpcValidationError,
            IpcVersionError,
            decode_message,
            encode_message,
            negotiate_ipc_version,
            validate_envelope,
        )

        msg = {"v": 3, "type": "app.invalidate", "reason": "data_updated"}
        line = encode_message(msg)
        self.assertTrue(line.endswith("\n"))
        self.assertNotIn("\n", line[:-1])
        decoded = decode_message(line)
        self.assertEqual(decoded, msg)
        validated = validate_envelope(decoded, expected_version=3, direction="app_to_host")
        self.assertEqual(validated["type"], "app.invalidate")

        with self.assertRaises(IpcProtocolError):
            encode_message({"v": 3, "type": "app.invalidate", "bad": float("nan")})
        with self.assertRaises(IpcProtocolError):
            decode_message("{not valid json}\n")
        with self.assertRaises(IpcProtocolError):
            decode_message("[1, 2, 3]\n")
        with self.assertRaises(IpcVersionError):
            validate_envelope({"v": 99, "type": "app.ready"}, expected_version=3)
        with self.assertRaises(IpcValidationError):
            validate_envelope({"v": 3, "type": "host.tick", "dt": 0.01}, expected_version=3, direction="app_to_host")
        with self.assertRaises(IpcValidationError):
            validate_envelope({"v": 3, "type": "app.unknown_type"}, expected_version=3, direction="app_to_host")

        self.assertEqual(negotiate_ipc_version("2"), 2)
        self.assertEqual(negotiate_ipc_version("3"), 3)
        with self.assertRaises(IpcVersionError):
            negotiate_ipc_version("99")

    def test_scene_node_2d_and_3d_round_trip(self) -> None:
        from luvatrix_core.core.process_ipc import (
            AssetStore,
            IpcValidationError,
            deserialize_scene_node,
            serialize_scene_node,
        )

        store = AssetStore()
        raw_px = bytes([10, 20, 30, 255] * 4)
        store.ingest_chunk(
            image_id="tex-1",
            width=2,
            height=2,
            data_b64=base64.b64encode(raw_px).decode("ascii"),
        )

        nodes = [
            ClearNode(color_rgba=(12, 14, 16, 255)),
            ShaderRectNode(x=1.0, y=2.0, width=10.0, height=20.0, shader="solid", color_rgba=(1, 2, 3, 255), uniforms=(0.5, 1.5), z_index=1),
            RectNode(x=0.0, y=0.0, width=5.0, height=6.0, color_rgba=(200, 100, 50, 255), z_index=2),
            RoundedRectNode(x=1.0, y=1.0, width=8.0, height=8.0, radius=2.5, color_rgba=(40, 50, 60, 255), z_index=3),
            CircleNode(cx=4.0, cy=5.0, radius=3.0, fill_rgba=(255, 0, 0, 255), stroke_rgba=(255, 255, 255, 255), stroke_width=1.0, z_index=4),
            TextNode(text="hello", x=2.0, y=3.0, font_family="Inter", font_size_px=16.0, color_rgba=(250, 250, 250, 255), max_width_px=120.0, rotation_deg=15.0, cache_key="k1", z_index=5),
            SvgNode(svg_markup="<svg/>", x=0.0, y=0.0, width=12.0, height=12.0, opacity=0.8, z_index=6),
            Camera3DNode(position=(0.0, 2.0, 5.0), target=(0.0, 0.0, 0.0), up=(0.0, 1.0, 0.0), fov_deg=55.0, near=0.2, far=90.0, z_index=0),
            Cube3DNode(center=(1.0, 2.0, 3.0), size=1.5, rotation=(0.1, 0.2, 0.3), color_rgba=(80, 180, 255, 255), edge_rgba=(255, 255, 255, 255), z_index=7),
            Cuboid3DNode(center=(0.0, 1.0, 0.0), size=(1.0, 2.0, 3.0), rotation=(0.0, 0.5, 0.0), z_index=8),
            RoundedCuboid3DNode(center=(0.0, 0.0, 0.0), size=(2.0, 2.0, 2.0), radius=0.3, z_index=9),
            Sphere3DNode(center=(1.0, 0.0, -1.0), radius=0.75, z_index=10),
            Model3DNode(asset="mesh.obj", center=(0.0, 0.0, 0.0), scale=(1.0, 2.0, 1.0), z_index=11),
            Image3DNode(asset="card.png", center=(0.0, 1.0, 0.0), size=(2.0, 1.5), opacity=0.9, z_index=12),
            DotGrid3DNode(center=(0.0, 0.0, 0.0), extent=10.0, spacing=1.0, point_size=2.0, z_index=13),
            DotPlane3DNode(center=(0.0, 0.0, 0.0), width=6.0, depth=8.0, spacing=0.5, z_index=14),
            InfiniteGround3DNode(y=-1.0, z_max=10.0, render_distance=100.0, z_index=-20),
            InfiniteDotPlane3DNode(y=0.0, z_max=5.0, spacing=1.0, render_distance=50.0, z_index=15),
            InfiniteGrid3DNode(y=0.0, minor_spacing=1.0, major_spacing=5.0, render_distance=120.0, z_index=-10),
            Line3DNode(start=(0.0, 0.0, 0.0), end=(1.0, 2.0, 3.0), width=2.0, z_index=16),
            GroundPlane3DNode(center=(0.0, 0.0, -10.0), width=20.0, depth=20.0, z_index=-19),
            Horizon3DNode(sky_horizon_rgba=(200, 210, 220, 255), horizon_width=0.02, z_index=-100),
            Text3DNode(text="3D", position=(0.0, 1.0, 0.0), height=0.5, depth=0.1, z_index=17),
        ]

        for node in nodes:
            wire = serialize_scene_node(node)
            rebuilt = deserialize_scene_node(wire, asset_store=store)
            self.assertEqual(rebuilt, node)

        # ImageNode resolves uploaded asset RGBA buffer by image_id.
        img_node = deserialize_scene_node(
            {"type": "ImageNode", "image_id": "tex-1", "x": 1.0, "y": 2.0, "width": 2.0, "height": 2.0, "z_index": 3},
            asset_store=store,
        )
        self.assertIsInstance(img_node, ImageNode)
        self.assertEqual(img_node.image_id, "tex-1")
        self.assertIsNotNone(img_node.rgba)
        self.assertEqual(tuple(img_node.rgba.shape), (2, 2, 4))

        # CpuLayerNode resolves uploaded asset RGBA buffer by image_id.
        cpu_node = deserialize_scene_node(
            {"type": "CpuLayerNode", "image_id": "tex-1", "x": 0.0, "y": 0.0, "width": 2.0, "height": 2.0},
            asset_store=store,
        )
        self.assertIsInstance(cpu_node, CpuLayerNode)
        self.assertEqual(tuple(cpu_node.rgba.shape), (2, 2, 4))

        with self.assertRaises(IpcValidationError):
            deserialize_scene_node({"type": "UnknownNode", "x": 0})
        with self.assertRaises(IpcValidationError):
            deserialize_scene_node({"type": "CircleNode", "cx": 0, "cy": 0, "radius": -5, "fill_rgba": [0, 0, 0, 255]})

    def test_asset_store_chunked_out_of_order_upload_and_validation(self) -> None:
        from luvatrix_core.core.process_ipc import AssetStore, IpcValidationError

        store = AssetStore(max_asset_bytes=1024)
        raw = bytes([i % 256 for i in range(4 * 3 * 4)])  # 4x3 RGBA8 = 48 bytes
        digest = hashlib.sha256(raw).hexdigest()
        part0 = base64.b64encode(raw[:20]).decode("ascii")
        part1 = base64.b64encode(raw[20:]).decode("ascii")

        # Out-of-order chunk delivery (chunk 1 before chunk 0).
        r1 = store.ingest_chunk(
            image_id="art-1",
            width=4,
            height=3,
            chunk_index=1,
            total_chunks=2,
            data_b64=part1,
            sha256=digest,
        )
        self.assertFalse(r1.complete)
        self.assertEqual(r1.received_chunks, 1)
        self.assertIsNone(store.get("art-1"))

        r0 = store.ingest_chunk(
            image_id="art-1",
            width=4,
            height=3,
            chunk_index=0,
            total_chunks=2,
            data_b64=part0,
            sha256=digest,
        )
        self.assertTrue(r0.complete)
        self.assertEqual(r0.received_chunks, 2)
        self.assertEqual(r0.byte_length, len(raw))
        arr = store.get("art-1")
        self.assertIsNotNone(arr)
        self.assertEqual(tuple(arr.shape), (3, 4, 4))
        self.assertEqual(int(arr[0, 0, 0]), raw[0])
        self.assertEqual(int(arr[2, 3, 3]), raw[-1])

        # SHA-256 mismatch is rejected.
        with self.assertRaises(IpcValidationError):
            store.ingest_chunk(
                image_id="bad-hash",
                width=1,
                height=1,
                data_b64=base64.b64encode(bytes([1, 2, 3, 4])).decode("ascii"),
                sha256="0" * 64,
            )

        # Size mismatch is rejected.
        with self.assertRaises(IpcValidationError):
            store.ingest_chunk(
                image_id="bad-len",
                width=2,
                height=2,
                data_b64=base64.b64encode(bytes([1, 2, 3, 4])).decode("ascii"),
            )

        # Quota overflow is rejected.
        with self.assertRaises(IpcValidationError):
            store.ingest_chunk(
                image_id="too-big",
                width=32,
                height=32,
                data_b64=base64.b64encode(bytes(32 * 32 * 4)).decode("ascii"),
            )

    def test_rpc_dispatcher_pluggable_hooks_and_multiplexer(self) -> None:
        from luvatrix_core.core.process_ipc import (
            AssetStore,
            RpcContext,
            RpcDispatcher,
            RpcMultiplexer,
            RpcRequest,
        )

        ctx, _matrix, _scene, hdi, sensors = _make_context(granted={"window.write", "storage.app"})
        try:
            dispatcher = RpcDispatcher()
            dispatcher.register(
                "storage.get",
                lambda rpc_ctx, params: {"value": f"v:{params['key']}"},
                required_capability="storage.app",
            )
            dispatcher.register(
                "secrets.get",
                lambda rpc_ctx, params: {"secret": "top-secret"},
                required_capability="secrets.app",
            )
            dispatcher.register_prefix(
                "desktop.",
                lambda rpc_ctx, params: {"prefix_method": rpc_ctx.method, "args": params},
            )
            # Pluggable fallback simulating P1-PR0 registry integration.
            fallback_calls: list[str] = []

            def _p1_pr0_registry_fallback(rpc_ctx: RpcContext, params: dict[str, object]) -> dict[str, object]:
                fallback_calls.append(rpc_ctx.method)
                if rpc_ctx.method == "ai.sample":
                    return {"text": f"sampled:{params.get('prompt', '')}"}
                raise KeyError(rpc_ctx.method)

            dispatcher.set_fallback(_p1_pr0_registry_fallback)

            store = AssetStore()
            mux = RpcMultiplexer(dispatcher)

            # Allowed exact RPC.
            ok_wire = mux.handle_app_rpc_request(
                {"v": 3, "type": "app.rpc_request", "req_id": "r-1", "method": "storage.get", "params": {"key": "theme"}},
                RpcContext(ctx=ctx, req_id="r-1", method="storage.get", asset_store=store),
            )
            self.assertTrue(ok_wire["ok"])
            self.assertEqual(ok_wire["status"], "OK")
            self.assertEqual(ok_wire["req_id"], "r-1")
            self.assertEqual(ok_wire["result"], {"value": "v:theme"})

            # Denied capability RPC produces DENIED envelope.
            denied_wire = mux.handle_app_rpc_request(
                {"v": 3, "type": "app.rpc_request", "req_id": "r-2", "method": "secrets.get", "params": {"key": "api"}},
                RpcContext(ctx=ctx, req_id="r-2", method="secrets.get", asset_store=store),
            )
            self.assertFalse(denied_wire["ok"])
            self.assertEqual(denied_wire["status"], "DENIED")
            self.assertEqual(denied_wire["req_id"], "r-2")
            self.assertEqual(denied_wire["error"]["capability"], "secrets.app")

            # Prefix handler works.
            prefix_wire = mux.handle_app_rpc_request(
                {"v": 3, "type": "app.rpc_request", "req_id": "r-3", "method": "desktop.notify", "params": {"title": "Hi"}},
                RpcContext(ctx=ctx, req_id="r-3", method="desktop.notify", asset_store=store),
            )
            self.assertTrue(prefix_wire["ok"])
            self.assertEqual(prefix_wire["result"]["prefix_method"], "desktop.notify")

            # Fallback registry hook works.
            fallback_resp = dispatcher.dispatch(
                RpcRequest(req_id="r-4", method="ai.sample", params={"prompt": "hi"}),
                RpcContext(ctx=ctx, req_id="r-4", method="ai.sample", asset_store=store),
            )
            self.assertTrue(fallback_resp.ok)
            self.assertEqual(fallback_resp.result, {"text": "sampled:hi"})
            self.assertEqual(fallback_calls, ["ai.sample"])

            # Host -> App req_id correlation supports out-of-order responses.
            req_a = mux.allocate_req_id("mcp")
            req_b = mux.allocate_req_id("mcp")
            mux.register_pending(req_a, "host.mcp_call")
            mux.register_pending(req_b, "host.mcp_call")
            self.assertTrue(mux.resolve_response(req_b, {"ok": True, "result": "B"}))
            self.assertTrue(mux.resolve_response(req_a, {"ok": True, "result": "A"}))
            self.assertEqual(mux.pop_response(req_a), {"ok": True, "result": "A"})
            self.assertEqual(mux.pop_response(req_b), {"ok": True, "result": "B"})
        finally:
            hdi.stop()
            sensors.stop()

    def test_process_runtime_and_ipc_do_not_import_torch(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        for rel in ("luvatrix_core/core/process_runtime.py", "luvatrix_core/core/process_ipc.py"):
            source = (repo_root / rel).read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(alias.name.split(".")[0], "torch", f"{rel} must not import torch")
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        self.assertNotEqual(node.module.split(".")[0], "torch", f"{rel} must not import torch")

    def test_importing_process_ipc_and_runtime_does_not_load_torch(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        probe = (
            "import sys; "
            "import luvatrix_core.core.process_ipc; "
            "import luvatrix_core.core.process_runtime; "
            "loaded = [m for m in ('torch', 'luvatrix_core.accel') if m in sys.modules]; "
            "assert not loaded, f'unexpectedly imported at module load: {loaded}'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r} stdout={proc.stdout!r}")


class ProcessLifecycleClientV3IntegrationTests(unittest.TestCase):
    def _write_worker(self, directory: Path, code: str) -> list[str]:
        worker_path = directory / "worker.py"
        worker_path.write_text(textwrap.dedent(code), encoding="utf-8")
        return [sys.executable, "-u", str(worker_path)]

    def test_v2_backward_compatibility_and_v3_downgrade_negotiation(self) -> None:
        worker_code = """
            from luvatrix_core.core.process_sdk import HostHello, TickEvent, run_stdio_jsonl

            class _V2App:
                def __init__(self):
                    self.ticks = 0
                def init(self, hello: HostHello) -> None:
                    assert hello.width == 4 and hello.height == 3
                def tick(self, event: TickEvent):
                    self.ticks += 1
                    return [{"op": "solid_fill", "rgba": [10 * self.ticks, 20, 30, 255]}]
                def stop(self) -> None:
                    pass

            if __name__ == "__main__":
                run_stdio_jsonl(_V2App())
        """
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            cmd = self._write_worker(app_dir, worker_code)

            # Explicit v2 protocol works.
            ctx, matrix, _scene, hdi, sensors = _make_context(width=4, height=3, with_scene=False)
            client = ProcessLifecycleClient(cmd, cwd=app_dir, protocol_version="2")
            try:
                client.init(ctx)
                self.assertEqual(client.negotiated_version, 2)
                client.loop(ctx, 0.016)
                client.loop(ctx, 0.016)
                self.assertEqual(matrix.revision, 2)
                snap = matrix.read_snapshot()
                self.assertEqual(int(snap[0, 0, 0]), 20)
                self.assertEqual(int(snap[0, 0, 1]), 20)
                self.assertEqual(int(snap[0, 0, 2]), 30)
            finally:
                client.stop(ctx)
                hdi.stop()
                sensors.stop()

            # v3 host talking to legacy v2 worker negotiates down cleanly via app.init_ok.
            ctx2, matrix2, _scene2, hdi2, sensors2 = _make_context(width=4, height=3, with_scene=False)
            client2 = ProcessLifecycleClient(cmd, cwd=app_dir, protocol_version="3")
            try:
                client2.init(ctx2)
                self.assertEqual(client2.negotiated_version, 2)
                client2.loop(ctx2, 0.016)
                self.assertEqual(matrix2.revision, 1)
            finally:
                client2.stop(ctx2)
                hdi2.stop()
                sensors2.stop()

    def test_v3_handshake_rejects_unsupported_wire_version(self) -> None:
        from luvatrix_core.core.process_ipc import IpcVersionError

        worker_code = """
            import json, sys
            _ = json.loads(sys.stdin.readline())
            sys.stdout.write(json.dumps({"v": 99, "type": "app.ready"}) + "\\n")
            sys.stdout.flush()
        """
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            cmd = self._write_worker(app_dir, worker_code)
            ctx, _matrix, _scene, hdi, sensors = _make_context()
            client = ProcessLifecycleClient(cmd, cwd=app_dir, protocol_version="3")
            try:
                with self.assertRaises(IpcVersionError):
                    client.init(ctx)
            finally:
                client.stop(ctx)
                hdi.stop()
                sensors.stop()

    def test_v3_scene_frame_2d_3d_retained_offset_and_chunked_asset_upload(self) -> None:
        worker_code = """
            import base64, hashlib, json, sys

            def send(obj):
                sys.stdout.write(json.dumps(obj) + "\\n")
                sys.stdout.flush()

            def recv():
                return json.loads(sys.stdin.readline())

            hello = recv()
            assert hello["v"] == 3
            assert hello["type"] == "host.hello"
            assert hello["render"]["supports_scene_graph"] is True
            send({"v": 3, "type": "app.ready", "continuous_render": True, "mcp_tools": [{"name": "ping", "description": "ping"}]})

            tick_num = 0
            while True:
                msg = recv()
                if msg["type"] == "host.stop":
                    send({"v": 3, "type": "app.stop_ok"})
                    break
                assert msg["type"] == "host.tick"
                tick_num += 1
                if tick_num == 1:
                    # Upload a 2x2 RGBA8 asset in 2 chunks with req_id acks.
                    raw = bytes([11, 22, 33, 255] * 4)
                    sha = hashlib.sha256(raw).hexdigest()
                    send({
                        "v": 3, "type": "asset.upload", "req_id": "up-0",
                        "image_id": "cover-1", "width": 2, "height": 2,
                        "chunk_index": 0, "total_chunks": 2,
                        "data_b64": base64.b64encode(raw[:8]).decode("ascii"),
                        "sha256": sha,
                    })
                    ack0 = recv()
                    assert ack0["type"] == "host.rpc_response" and ack0["req_id"] == "up-0" and ack0["result"]["complete"] is False

                    send({
                        "v": 3, "type": "asset.upload", "req_id": "up-1",
                        "image_id": "cover-1", "width": 2, "height": 2,
                        "chunk_index": 1, "total_chunks": 2,
                        "data_b64": base64.b64encode(raw[8:]).decode("ascii"),
                        "sha256": sha,
                    })
                    ack1 = recv()
                    assert ack1["type"] == "host.rpc_response" and ack1["req_id"] == "up-1" and ack1["result"]["complete"] is True

                    send({
                        "v": 3,
                        "type": "app.frame_response",
                        "scene": {
                            "clear_rgba": [5, 6, 7, 255],
                            "retained": True,
                            "content_offset": [0.0, 0.0],
                            "nodes": [
                                {"type": "RectNode", "x": 1.0, "y": 1.0, "width": 4.0, "height": 3.0, "color_rgba": [100, 120, 140, 255], "z_index": 1},
                                {"type": "TextNode", "text": "v3", "x": 1.0, "y": 1.0, "z_index": 2},
                                {"type": "ImageNode", "image_id": "cover-1", "x": 0.0, "y": 0.0, "width": 2.0, "height": 2.0, "z_index": 3},
                                {"type": "Camera3DNode", "position": [0.0, 1.0, 4.0], "target": [0.0, 0.0, 0.0], "z_index": 4},
                                {"type": "Cube3DNode", "center": [0.0, 0.0, 0.0], "size": 1.0, "z_index": 5},
                            ],
                        },
                    })
                elif tick_num == 2:
                    # Transform-only retained content_offset update without rebuilding nodes.
                    send({
                        "v": 3,
                        "type": "app.frame_response",
                        "ops": [{"op": "scene.set_content_offset", "x": 12.5, "y": 48.0}],
                    })
                else:
                    send({"v": 3, "type": "app.tick_done"})
        """
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            cmd = self._write_worker(app_dir, worker_code)
            ctx, _matrix, scene_buffer, hdi, sensors = _make_context(width=16, height=12, with_scene=True)
            assert scene_buffer is not None
            client = ProcessLifecycleClient(cmd, cwd=app_dir, protocol_version="3")
            try:
                client.init(ctx)
                self.assertEqual(client.negotiated_version, 3)
                self.assertEqual(len(client.mcp_tools), 1)

                client.loop(ctx, 0.016)
                frame1 = scene_buffer.latest_frame()
                self.assertIsNotNone(frame1)
                assert frame1 is not None
                self.assertTrue(frame1.retained)
                self.assertEqual((frame1.content_offset_x, frame1.content_offset_y), (0.0, 0.0))
                node_types = [type(n).__name__ for n in frame1.nodes]
                self.assertEqual(
                    node_types,
                    ["ClearNode", "RectNode", "TextNode", "ImageNode", "Camera3DNode", "Cube3DNode"],
                )
                image_node = frame1.nodes[3]
                assert isinstance(image_node, ImageNode)
                self.assertIsNotNone(image_node.rgba)
                self.assertEqual(int(image_node.rgba[0, 0, 0]), 11)
                self.assertEqual(int(image_node.rgba[0, 0, 1]), 22)

                # Tick 2: transform-only content_offset update preserves exact nodes tuple.
                client.loop(ctx, 0.016)
                frame2 = scene_buffer.latest_frame()
                self.assertIsNotNone(frame2)
                assert frame2 is not None
                self.assertEqual(frame2.revision, frame1.revision + 1)
                self.assertEqual((frame2.content_offset_x, frame2.content_offset_y), (12.5, 48.0))
                self.assertIs(frame2.nodes, frame1.nodes)
            finally:
                client.stop(ctx)
                hdi.stop()
                sensors.stop()

    def test_v3_gated_hdi_denied_and_sensor_and_multiplexed_rpcs(self) -> None:
        from luvatrix_core.core.process_ipc import RpcDispatcher, register_core_rpc_handlers

        worker_code = """
            import json, sys

            def send(obj):
                sys.stdout.write(json.dumps(obj) + "\\n")
                sys.stdout.flush()

            def recv():
                return json.loads(sys.stdin.readline())

            _ = recv()
            send({"v": 3, "type": "app.ready", "continuous_render": True})

            while True:
                msg = recv()
                if msg["type"] == "host.stop":
                    send({"v": 3, "type": "app.stop_ok"})
                    break
                if msg["type"] == "host.mcp_call":
                    # Interleave an app->host RPC before replying to host.mcp_call!
                    send({"v": 3, "type": "app.rpc_request", "req_id": "nested-1", "method": "custom.echo", "params": {"val": msg["arguments"]["x"]}})
                    nested_resp = recv()
                    assert nested_resp["type"] == "host.rpc_response" and nested_resp["req_id"] == "nested-1"
                    send({"v": 3, "type": "app.mcp_result", "req_id": msg["req_id"], "ok": True, "result": {"echoed": nested_resp["result"]["val"]}})
                    continue

                assert msg["type"] == "host.tick"
                # Fire 3 multiplexed RPCs in one tick: granted sensor, denied sensor, custom RPC.
                send({"v": 3, "type": "app.rpc_request", "req_id": "s-ok", "method": "sensor.read", "params": {"sensor_type": "thermal.temperature"}})
                send({"v": 3, "type": "app.rpc_request", "req_id": "s-deny", "method": "sensor.read", "params": {"sensor_type": "camera.device"}})
                send({"v": 3, "type": "app.rpc_request", "req_id": "c-1", "method": "custom.echo", "params": {"val": 42}})

                responses = {}
                for _ in range(3):
                    r = recv()
                    assert r["type"] == "host.rpc_response"
                    responses[r["req_id"]] = r

                summary = {
                    "hdi": msg["hdi_events"],
                    "sensor_ok": responses["s-ok"],
                    "sensor_denied": responses["s-deny"],
                    "custom": responses["c-1"],
                }
                send({"v": 3, "type": "app.mcp_state_update", "state": summary})
                send({"v": 3, "type": "app.tick_done"})
        """
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            cmd = self._write_worker(app_dir, worker_code)
            audit_events: list[dict[str, object]] = []
            source = _QueueHDISource(
                batches=[
                    [
                        HDIEvent(
                            event_id=1,
                            ts_ns=time.time_ns(),
                            window_id="win-1",
                            device="mouse",
                            event_type="click",
                            status="OK",
                            payload={"x": 2.0, "y": 3.0, "button": 0},
                        ),
                        HDIEvent(
                            event_id=2,
                            ts_ns=time.time_ns(),
                            window_id="win-1",
                            device="keyboard",
                            event_type="key_down",
                            status="OK",
                            payload={"key": "a"},
                        ),
                    ]
                ]
            )
            ctx, _matrix, _scene, hdi, sensors = _make_context(
                width=10,
                height=10,
                granted={"window.write", "hdi.mouse", "sensor.thermal"},
                hdi_source=source,
                sensors={"thermal.temperature": _StaticSensorProvider(42.37, "C")},
                sensor_read_min_interval_s=0.0,
                audit_events=audit_events,
            )
            sensors.start()
            # Wait briefly for the sensor thread to populate its first sample.
            deadline = time.monotonic() + 2.0
            while sensors.read_sensor("thermal.temperature").status != "OK" and time.monotonic() < deadline:
                time.sleep(0.01)

            dispatcher = RpcDispatcher()
            register_core_rpc_handlers(dispatcher)
            dispatcher.register("custom.echo", lambda rpc_ctx, params: {"val": params["val"]})

            client = ProcessLifecycleClient(
                cmd,
                cwd=app_dir,
                protocol_version="3",
                rpc_dispatcher=dispatcher,
            )
            try:
                client.init(ctx)
                hdi.collect_once()
                client.loop(ctx, 0.016)

                state = client.mcp_state
                hdi_events = state["hdi"]
                self.assertEqual(len(hdi_events), 2)

                mouse_ev = next(e for e in hdi_events if e["device"] == "mouse")
                self.assertEqual(mouse_ev["status"], "OK")
                self.assertIsNotNone(mouse_ev["payload"])
                self.assertEqual(mouse_ev["payload"]["button"], 0)

                kb_ev = next(e for e in hdi_events if e["device"] == "keyboard")
                self.assertEqual(kb_ev["status"], "DENIED")
                self.assertIsNone(kb_ev["payload"])

                # Granted thermal sensor quantized to 0.5 C (no sensor.high_precision).
                sensor_ok = state["sensor_ok"]
                self.assertTrue(sensor_ok["ok"])
                self.assertEqual(sensor_ok["status"], "OK")
                self.assertEqual(sensor_ok["result"]["status"], "OK")
                self.assertEqual(sensor_ok["result"]["value"], 42.5)

                # Unpermitted camera sensor returns DENIED envelope and audits denial.
                sensor_denied = state["sensor_denied"]
                self.assertFalse(sensor_denied["ok"])
                self.assertEqual(sensor_denied["status"], "DENIED")
                self.assertEqual(sensor_denied["result"]["status"], "DENIED")
                self.assertIsNone(sensor_denied["result"]["value"])
                self.assertTrue(
                    any(e.get("action") == "sensor_denied_capability" and e.get("sensor_type") == "camera.device" for e in audit_events)
                )

                # Custom RPC succeeded.
                self.assertEqual(state["custom"]["result"], {"val": 42})

                # Host -> App MCP call with interleaved App -> Host RPC.
                mcp_result = client.call_mcp_tool("ping", {"x": 99}, ctx=ctx)
                self.assertEqual(mcp_result, {"echoed": 99})
            finally:
                client.stop(ctx)
                hdi.stop()
                sensors.stop()

    def test_v3_render_on_invalidation_pacing(self) -> None:
        worker_code = """
            import json, sys

            def send(obj):
                sys.stdout.write(json.dumps(obj) + "\\n")
                sys.stdout.flush()

            def recv():
                return json.loads(sys.stdin.readline())

            _ = recv()
            send({"v": 3, "type": "app.ready", "continuous_render": False})

            ticks = 0
            while True:
                msg = recv()
                if msg["type"] == "host.stop":
                    send({"v": 3, "type": "app.stop_ok"})
                    break
                assert msg["type"] == "host.tick"
                ticks += 1
                send({"v": 3, "type": "app.mcp_state_update", "state": {"ticks_seen": ticks, "hdi_count": len(msg["hdi_events"])}})
                if ticks == 3:
                    # Re-enable continuous rendering on tick 3.
                    send({"v": 3, "type": "app.set_continuous_render", "enabled": True})
                send({"v": 3, "type": "app.tick_done"})
        """
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            cmd = self._write_worker(app_dir, worker_code)
            source = _QueueHDISource()
            ctx, _matrix, _scene, hdi, sensors = _make_context(
                width=10,
                height=10,
                granted={"window.write", "hdi.mouse"},
                hdi_source=source,
            )
            client = ProcessLifecycleClient(cmd, cwd=app_dir, protocol_version="3")
            try:
                client.init(ctx)
                self.assertFalse(client.continuous_render)

                # Tick 1: initial frame renders.
                client.loop(ctx, 0.016)
                self.assertEqual(client.ticks_sent, 1)
                self.assertEqual(client.mcp_state["ticks_seen"], 1)

                # Ticks 2 & 3: idle (no input, no invalidate) -> skipped.
                client.loop(ctx, 0.016)
                client.loop(ctx, 0.016)
                self.assertEqual(client.ticks_sent, 1)
                self.assertEqual(client.idle_ticks_skipped, 2)

                # HDI input wakes immediately.
                source.push_batch(
                    [
                        HDIEvent(
                            event_id=10,
                            ts_ns=time.time_ns(),
                            window_id="w",
                            device="mouse",
                            event_type="click",
                            status="OK",
                            payload={"x": 1.0, "y": 1.0, "button": 0},
                        )
                    ]
                )
                hdi.collect_once()
                client.loop(ctx, 0.016)
                self.assertEqual(client.ticks_sent, 2)
                self.assertEqual(client.mcp_state["ticks_seen"], 2)
                self.assertEqual(client.mcp_state["hdi_count"], 1)

                # Idle again -> skipped.
                client.loop(ctx, 0.016)
                self.assertEqual(client.ticks_sent, 2)
                self.assertEqual(client.idle_ticks_skipped, 3)

                # Explicit invalidate wakes immediately; tick 3 switches continuous_render=True.
                client.invalidate()
                client.loop(ctx, 0.016)
                self.assertEqual(client.ticks_sent, 3)
                self.assertTrue(client.continuous_render)

                # Now subsequent ticks run continuously without invalidate.
                client.loop(ctx, 0.016)
                self.assertEqual(client.ticks_sent, 4)
            finally:
                client.stop(ctx)
                hdi.stop()
                sensors.stop()

    def test_v3_unsolicited_app_invalidate_wakes_idle_host(self) -> None:
        worker_code = """
            import json, sys, threading, time

            def send(obj):
                sys.stdout.write(json.dumps(obj) + "\\n")
                sys.stdout.flush()

            def recv():
                return json.loads(sys.stdin.readline())

            _ = recv()
            send({"v": 3, "type": "app.ready", "continuous_render": False})

            ticks = 0
            while True:
                msg = recv()
                if msg["type"] == "host.stop":
                    send({"v": 3, "type": "app.stop_ok"})
                    break
                assert msg["type"] == "host.tick"
                ticks += 1
                send({"v": 3, "type": "app.mcp_state_update", "state": {"ticks_seen": ticks}})
                send({"v": 3, "type": "app.tick_done"})
                if ticks == 1:
                    # Emit an unsolicited async app.invalidate shortly after tick 1 completes.
                    def _wake():
                        time.sleep(0.03)
                        send({"v": 3, "type": "app.invalidate", "reason": "async_timer"})
                    threading.Thread(target=_wake, daemon=True).start()
        """
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            cmd = self._write_worker(app_dir, worker_code)
            ctx, _matrix, _scene, hdi, sensors = _make_context(width=8, height=6)
            client = ProcessLifecycleClient(cmd, cwd=app_dir, protocol_version="3")
            try:
                client.init(ctx)
                client.loop(ctx, 0.016)
                self.assertEqual(client.ticks_sent, 1)
                # Wait briefly so the worker's unsolicited app.invalidate hits stdout.
                time.sleep(0.08)
                client.loop(ctx, 0.016)
                self.assertEqual(client.ticks_sent, 2)
                self.assertEqual(client.mcp_state["ticks_seen"], 2)
            finally:
                client.stop(ctx)
                hdi.stop()
                sensors.stop()

    def test_v3_matrix_submit_and_sensor_rate_limit_denied(self) -> None:
        worker_code = """
            import base64, json, sys

            def send(obj):
                sys.stdout.write(json.dumps(obj) + "\\n")
                sys.stdout.flush()

            def recv():
                return json.loads(sys.stdin.readline())

            _ = recv()
            send({"v": 3, "type": "app.ready", "continuous_render": True})

            while True:
                msg = recv()
                if msg["type"] == "host.stop":
                    send({"v": 3, "type": "app.stop_ok"})
                    break
                assert msg["type"] == "host.tick"
                # Read sensor twice rapidly to trigger rate-limit DENIED.
                send({"v": 3, "type": "app.rpc_request", "req_id": "rl-1", "method": "sensor.read", "params": {"sensor_type": "thermal.temperature"}})
                r1 = recv()
                send({"v": 3, "type": "app.rpc_request", "req_id": "rl-2", "method": "sensor.read", "params": {"sensor_type": "thermal.temperature"}})
                r2 = recv()
                send({"v": 3, "type": "app.mcp_state_update", "state": {"r1": r1, "r2": r2}})

                patch = bytes([9, 8, 7, 255] * 4)  # 2x2 patch
                send({
                    "v": 3,
                    "type": "app.frame_response",
                    "matrix": {
                        "ops": [
                            {"op": "solid_fill", "rgba": [1, 2, 3, 255]},
                            {"op": "replace_rect", "x": 1, "y": 1, "width": 2, "height": 2, "rgba_b64": base64.b64encode(patch).decode("ascii")},
                            {"op": "shift_frame", "dx": 1, "dy": 0, "fill_rgba": [4, 5, 6, 255]},
                            {"op": "set_viewport", "x": 0, "y": 0, "width": 4, "height": 4, "wrap_x": False, "wrap_y": False},
                        ]
                    },
                })
        """
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            cmd = self._write_worker(app_dir, worker_code)
            ctx, matrix, _scene, hdi, sensors = _make_context(
                width=6,
                height=6,
                granted={"window.write", "sensor.thermal"},
                with_scene=False,
                sensors={"thermal.temperature": _StaticSensorProvider(36.0, "C")},
                sensor_read_min_interval_s=10.0,
            )
            sensors.start()
            deadline = time.monotonic() + 2.0
            while sensors.read_sensor("thermal.temperature").status != "OK" and time.monotonic() < deadline:
                time.sleep(0.01)

            client = ProcessLifecycleClient(cmd, cwd=app_dir, protocol_version="3")
            try:
                client.init(ctx)
                client.loop(ctx, 0.016)

                self.assertEqual(client.mcp_state["r1"]["status"], "OK")
                self.assertEqual(client.mcp_state["r2"]["status"], "DENIED")
                self.assertEqual(client.mcp_state["r2"]["result"]["status"], "DENIED")

                snap = matrix.read_snapshot()
                # Leftmost column filled by shift_frame dx=1.
                self.assertEqual([int(snap[0, 0, c]) for c in range(4)], [4, 5, 6, 255])
                # 2x2 patch originally at x=1..2 shifted right by dx=1 -> x=2..3.
                self.assertEqual([int(snap[1, 2, c]) for c in range(4)], [9, 8, 7, 255])
                vp = matrix.presentation_viewport
                self.assertIsNotNone(vp)
                assert vp is not None
                self.assertEqual((vp.width, vp.height), (4, 4))
            finally:
                client.stop(ctx)
                hdi.stop()
                sensors.stop()


if __name__ == "__main__":
    unittest.main()
