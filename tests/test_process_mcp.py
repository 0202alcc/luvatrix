"""Tests for P1-PR7: RPC registry bridge, native-control IPC proxies, and
process-lane --mcp support under UnifiedRuntime.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import urllib.error
import urllib.request

from luvatrix_core.core.app_runtime import AppContext
from luvatrix_core.core.hdi_thread import HDIEvent, HDIEventSource, HDIThread
from luvatrix_core.core.mcp_runtime import (
    discovery_file_path,
    read_discovery_file,
)
from luvatrix_core.core.native_controls import NullNativeControlBridge
from luvatrix_core.core.process_runtime import ProcessLifecycleClient
from luvatrix_core.core.rpc_registry import (
    RpcHandlerRegistry,
    RpcInvalidParamsError,
    get_default_rpc_registry,
    reset_default_rpc_registry,
)
from luvatrix_core.core.scene_graph import SceneGraphBuffer
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.unified_runtime import UnifiedRuntime
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.targets.base import DisplayFrame, RenderTarget
from luvatrix_core.targets.cpu_scene_target import CpuSceneTarget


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


class _RecordingNativeBridge(NullNativeControlBridge):
    """In-memory available bridge that records handle calls and supports triggering events."""

    def __init__(self) -> None:
        self.closed = False
        self.focused_handles: list[object] = []
        self.resigned_handles: list[object] = []

    @property
    def available(self) -> bool:
        return not self.closed

    def create_text_field(self, **kwargs):
        handle = super().create_text_field(**kwargs)
        bridge = self
        handle.within = kwargs.get("within")
        handle.secure = bool(kwargs.get("secure", False))
        handle.bordered = bool(kwargs.get("bordered", True))

        def _focus() -> None:
            bridge.focused_handles.append(handle)

        def _resign() -> None:
            bridge.resigned_handles.append(handle)

        handle.focus = _focus  # type: ignore[method-assign]
        handle.resign = _resign  # type: ignore[method-assign]
        return handle

    def create_button(self, **kwargs):
        handle = super().create_button(**kwargs)
        handle.within = kwargs.get("within")
        return handle

    def create_web_view(self, **kwargs):
        handle = super().create_web_view(**kwargs)
        handle._can_go_back = False
        handle.go_back_calls = 0

        def _load_url(url: str) -> None:
            handle.loaded_urls.append(url)
            if len(handle.loaded_urls) > 1:
                handle._can_go_back = True
                if handle._on_navigation_state is not None:
                    handle._on_navigation_state()

        def _go_back() -> None:
            handle.go_back_calls += 1

        handle.load_url = _load_url  # type: ignore[method-assign]
        handle.go_back = _go_back  # type: ignore[method-assign]
        return handle

    def close(self) -> None:
        self.closed = True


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


def _make_context(
    *,
    width: int = 8,
    height: int = 6,
    granted: set[str] | None = None,
) -> tuple[AppContext, WindowMatrix, SceneGraphBuffer, HDIThread, SensorManagerThread]:
    matrix = WindowMatrix(height=height, width=width)
    scene_buffer = SceneGraphBuffer()
    hdi = HDIThread(
        source=_NoopHDISource(),
        window_geometry_provider=lambda: (0.0, 0.0, float(width), float(height)),
        target_extent_provider=lambda: (float(width), float(height)),
        background_poll=False,
    )
    hdi.start()
    sensors = _FakeSensorManager()
    ctx = AppContext(
        matrix=matrix,
        hdi=hdi,
        sensor_manager=sensors,
        granted_capabilities=set(granted if granted is not None else {"window.write"}),
        logical_width_px=float(width),
        logical_height_px=float(height),
        scene_buffer=scene_buffer,
    )
    return ctx, matrix, scene_buffer, hdi, sensors


class RpcRegistryBridgeTests(unittest.TestCase):
    def tearDown(self) -> None:
        reset_default_rpc_registry()

    def test_attach_rpc_registry_bridges_ok_denied_and_error_outcomes(self) -> None:
        from luvatrix_core.core.process_ipc import (
            AssetStore,
            RpcContext,
            RpcDispatcher,
            RpcRequest,
            attach_rpc_registry,
        )

        registry = RpcHandlerRegistry()
        registry.register_method(
            "storage.get",
            lambda req, ctx: {"key": req.params["key"], "app_id": req.app_id, "has_ctx": ctx is not None},
            capability="storage.app",
        )
        registry.register_method(
            "secrets.get",
            lambda req, ctx: {"secret": "hidden"},
            capability="secrets.app",
        )
        registry.register_method(
            "fs.read",
            lambda req, ctx: {"path": req.params["path"]},
            capability_resolver=lambda params: f"fs.read:{params['scope']}",
        )
        registry.register_method(
            "demo.bad_params",
            lambda req, ctx: (_ for _ in ()).throw(RpcInvalidParamsError("bad param value")),
        )
        registry.register_method(
            "demo.boom",
            lambda req, ctx: (_ for _ in ()).throw(RuntimeError("handler exploded")),
        )
        registry.register_method(
            "demo.missing_key",
            lambda req, ctx: req.params["required_field"],
        )

        dispatcher = RpcDispatcher()
        attached = attach_rpc_registry(dispatcher, registry=registry)
        self.assertIs(attached, registry)

        ctx, _m, _s, hdi, sensors = _make_context(granted={"window.write", "storage.app"})
        store = AssetStore()
        try:
            # OK
            ok_resp = dispatcher.dispatch(
                RpcRequest(req_id="r-ok", method="storage.get", params={"key": "theme"}),
                RpcContext(ctx=ctx, req_id="r-ok", method="storage.get", asset_store=store, app_id="demo.app"),
            )
            self.assertTrue(ok_resp.ok)
            self.assertEqual(ok_resp.status, "OK")
            self.assertEqual(ok_resp.result, {"key": "theme", "app_id": "demo.app", "has_ctx": True})

            # DENIED with preserved static capability
            denied_resp = dispatcher.dispatch(
                RpcRequest(req_id="r-deny", method="secrets.get", params={"key": "tok"}),
                RpcContext(ctx=ctx, req_id="r-deny", method="secrets.get", asset_store=store, app_id="demo.app"),
            )
            self.assertFalse(denied_resp.ok)
            self.assertEqual(denied_resp.status, "DENIED")
            assert denied_resp.error is not None
            self.assertEqual(denied_resp.error["code"], "CAPABILITY_DENIED")
            self.assertEqual(denied_resp.error["capability"], "secrets.app")

            # DENIED with preserved dynamic capability_resolver capability
            dyn_denied = dispatcher.dispatch(
                RpcRequest(req_id="r-dyn", method="fs.read", params={"scope": "docs", "path": "a.txt"}),
                RpcContext(ctx=ctx, req_id="r-dyn", method="fs.read", asset_store=store, app_id="demo.app"),
            )
            self.assertFalse(dyn_denied.ok)
            self.assertEqual(dyn_denied.status, "DENIED")
            assert dyn_denied.error is not None
            self.assertEqual(dyn_denied.error["code"], "CAPABILITY_DENIED")
            self.assertEqual(dyn_denied.error["capability"], "fs.read:docs")

            # INVALID_PARAMS
            bad_resp = dispatcher.dispatch(
                RpcRequest(req_id="r-bad", method="demo.bad_params", params={}),
                RpcContext(ctx=ctx, req_id="r-bad", method="demo.bad_params", asset_store=store),
            )
            self.assertFalse(bad_resp.ok)
            self.assertEqual(bad_resp.status, "ERROR")
            assert bad_resp.error is not None
            self.assertEqual(bad_resp.error["code"], "INVALID_PARAMS")
            self.assertIn("bad param value", bad_resp.error["message"])

            # INTERNAL_ERROR from RuntimeError
            err_resp = dispatcher.dispatch(
                RpcRequest(req_id="r-err", method="demo.boom", params={}),
                RpcContext(ctx=ctx, req_id="r-err", method="demo.boom", asset_store=store),
            )
            self.assertFalse(err_resp.ok)
            self.assertEqual(err_resp.status, "ERROR")
            assert err_resp.error is not None
            self.assertEqual(err_resp.error["code"], "INTERNAL_ERROR")
            self.assertIn("handler exploded", err_resp.error["message"])

            # Handler raising plain KeyError must be INTERNAL_ERROR, not METHOD_NOT_FOUND
            key_resp = dispatcher.dispatch(
                RpcRequest(req_id="r-key", method="demo.missing_key", params={}),
                RpcContext(ctx=ctx, req_id="r-key", method="demo.missing_key", asset_store=store),
            )
            self.assertFalse(key_resp.ok)
            self.assertEqual(key_resp.status, "ERROR")
            assert key_resp.error is not None
            self.assertEqual(key_resp.error["code"], "INTERNAL_ERROR")

            # Unknown method -> METHOD_NOT_FOUND
            unknown_resp = dispatcher.dispatch(
                RpcRequest(req_id="r-unk", method="no.such.method", params={}),
                RpcContext(ctx=ctx, req_id="r-unk", method="no.such.method", asset_store=store),
            )
            self.assertFalse(unknown_resp.ok)
            self.assertEqual(unknown_resp.status, "ERROR")
            assert unknown_resp.error is not None
            self.assertEqual(unknown_resp.error["code"], "METHOD_NOT_FOUND")
        finally:
            hdi.stop()
            sensors.stop()

    def test_attach_rpc_registry_defaults_to_global_registry_and_wires_process_client(self) -> None:
        from luvatrix_core.core.process_ipc import (
            AssetStore,
            RpcContext,
            RpcRequest,
        )

        get_default_rpc_registry().register_method(
            "plugin.ping",
            lambda req, ctx: {"pong": req.params.get("msg", "ok")},
            capability="plugin.access",
        )

        ctx, _m, _s, hdi, sensors = _make_context(granted={"window.write", "plugin.access"})
        store = AssetStore()
        try:
            client = ProcessLifecycleClient([sys.executable, "-c", "pass"], cwd=Path.cwd(), protocol_version="3")
            resp = client.rpc_dispatcher.dispatch(
                RpcRequest(req_id="p-1", method="plugin.ping", params={"msg": "hello"}),
                RpcContext(ctx=ctx, req_id="p-1", method="plugin.ping", asset_store=store),
            )
            self.assertTrue(resp.ok)
            self.assertEqual(resp.status, "OK")
            self.assertEqual(resp.result, {"pong": "hello"})

            # Denied when capability missing
            ctx_no_cap, _m2, _s2, hdi2, sensors2 = _make_context(granted={"window.write"})
            try:
                denied = client.rpc_dispatcher.dispatch(
                    RpcRequest(req_id="p-2", method="plugin.ping", params={"msg": "nope"}),
                    RpcContext(ctx=ctx_no_cap, req_id="p-2", method="plugin.ping", asset_store=store),
                )
                self.assertFalse(denied.ok)
                self.assertEqual(denied.status, "DENIED")
                assert denied.error is not None
                self.assertEqual(denied.error["capability"], "plugin.access")
            finally:
                hdi2.stop()
                sensors2.stop()
        finally:
            hdi.stop()
            sensors.stop()


class NativeControlProxyTests(unittest.TestCase):
    def test_native_control_proxy_crud_and_events_for_all_four_kinds(self) -> None:
        from luvatrix_core.core.process_ipc import IpcValidationError, NativeControlProxy

        bridge = _RecordingNativeBridge()
        woken: list[dict] = []
        proxy = NativeControlProxy(bridge=bridge, on_event=woken.append)
        self.assertTrue(proxy.available)

        # 1. glass_surface
        glass_snap = proxy.apply_op(
            {
                "type": "control.upsert",
                "control_id": "panel-1",
                "kind": "glass_surface",
                "props": {"x": 10.0, "y": 20.0, "width": 300.0, "height": 120.0, "corner_radius": 14.0, "style": "clear"},
            }
        )
        self.assertEqual(glass_snap["control_id"], "panel-1")
        self.assertEqual(glass_snap["kind"], "glass_surface")
        self.assertEqual(glass_snap["frame"], [10.0, 20.0, 300.0, 120.0])
        self.assertEqual(glass_snap["props"]["corner_radius"], 14.0)

        # 2. text_field (parented within glass_surface)
        tf_snap = proxy.apply_op(
            {
                "type": "control.upsert",
                "control_id": "search",
                "kind": "text_field",
                "props": {
                    "x": 20.0,
                    "y": 30.0,
                    "width": 200.0,
                    "height": 32.0,
                    "placeholder": "Search...",
                    "value": "init",
                    "within": "panel-1",
                },
            }
        )
        self.assertEqual(tf_snap["kind"], "text_field")
        self.assertEqual(tf_snap["props"]["value"], "init")
        tf_handle = proxy.get_handle("search")
        self.assertIs(tf_handle.within, proxy.get_handle("panel-1"))

        # set_value updates handle + snapshot without echo loop
        tf_updated = proxy.apply_op({"type": "control.set_value", "control_id": "search", "value": "updated"})
        self.assertEqual(tf_updated["props"]["value"], "updated")
        self.assertEqual(tf_handle.value, "updated")
        self.assertEqual(proxy.drain_events(), [])

        # focus & blur
        focused = proxy.apply_op({"type": "control.focus", "control_id": "search"})
        self.assertTrue(focused["focused"])
        self.assertIn(tf_handle, bridge.focused_handles)
        blurred = proxy.apply_op({"type": "control.blur", "control_id": "search"})
        self.assertFalse(blurred["focused"])
        self.assertIn(tf_handle, bridge.resigned_handles)

        # 3. button
        btn_snap = proxy.apply_op(
            {
                "type": "control.upsert",
                "control_id": "go-btn",
                "kind": "button",
                "props": {"x": 230.0, "y": 30.0, "width": 60.0, "height": 32.0, "title": "Go", "within": "panel-1"},
            }
        )
        self.assertEqual(btn_snap["kind"], "button")
        self.assertEqual(btn_snap["props"]["title"], "Go")
        btn_handle = proxy.get_handle("go-btn")
        btn_handle.press()

        # 4. web_view
        wv_snap = proxy.apply_op(
            {
                "type": "control.upsert",
                "control_id": "oauth-web",
                "kind": "web_view",
                "props": {
                    "x": 0.0,
                    "y": 0.0,
                    "width": 400.0,
                    "height": 300.0,
                    "redirect_prefix": "myapp://callback",
                    "url": "https://auth.example/start",
                },
            }
        )
        self.assertEqual(wv_snap["kind"], "web_view")
        self.assertEqual(wv_snap["props"]["url"], "https://auth.example/start")
        wv_handle = proxy.get_handle("oauth-web")
        self.assertEqual(wv_handle.loaded_urls, ["https://auth.example/start"])

        # set_value on web_view loads new URL and triggers navigation state event
        proxy.apply_op({"type": "control.set_value", "control_id": "oauth-web", "value": "https://auth.example/step2"})
        self.assertEqual(wv_handle.loaded_urls[-1], "https://auth.example/step2")

        # User-driven callbacks emit events
        tf_handle.set_value("typed by user")
        tf_handle._on_submit("typed by user")
        wv_handle._on_redirect("myapp://callback?code=xyz")

        events = proxy.drain_events()
        types_by_id = [(ev["control_id"], ev["event_type"]) for ev in events]
        self.assertIn(("go-btn", "button.press"), types_by_id)
        self.assertIn(("oauth-web", "web_view.nav_state"), types_by_id)
        self.assertIn(("search", "text_field.change"), types_by_id)
        self.assertIn(("search", "text_field.submit"), types_by_id)
        self.assertIn(("oauth-web", "web_view.redirect"), types_by_id)
        self.assertGreaterEqual(len(woken), 4)
        self.assertEqual(proxy.get("search")["props"]["value"], "typed by user")

        # control.list returns all 4 snapshots
        listed = proxy.apply_op({"type": "control.list"})
        self.assertEqual(len(listed["controls"]), 4)
        self.assertEqual(
            {item["control_id"] for item in listed["controls"]},
            {"panel-1", "search", "go-btn", "oauth-web"},
        )

        # control.remove destroys handle and removes snapshot
        removed = proxy.apply_op({"type": "control.remove", "control_id": "go-btn"})
        self.assertTrue(removed["removed"])
        self.assertTrue(btn_handle.destroyed)
        self.assertIsNone(proxy.get("go-btn"))

        # Validation errors
        with self.assertRaises(IpcValidationError):
            proxy.apply_op({"type": "control.upsert", "control_id": "bad", "kind": "slider"})
        with self.assertRaises(IpcValidationError):
            proxy.apply_op({"type": "control.set_value", "control_id": "panel-1", "value": "nope"})
        with self.assertRaises(IpcValidationError):
            proxy.apply_op({"type": "control.focus", "control_id": "does-not-exist"})

        # close destroys remaining handles
        proxy.close()
        self.assertTrue(tf_handle.destroyed)
        self.assertTrue(wv_handle.destroyed)
        self.assertEqual(proxy.list_controls(), [])

    def test_process_client_native_controls_and_control_events_round_trip(self) -> None:
        worker_code = textwrap.dedent(
            """
            import json, sys

            def send(obj):
                sys.stdout.write(json.dumps(obj) + "\\n")
                sys.stdout.flush()

            def recv():
                return json.loads(sys.stdin.readline())

            hello = recv()
            assert hello["v"] == 3 and hello["type"] == "host.hello"
            assert hello["native_controls"]["available"] is True
            send({"v": 3, "type": "app.ready", "continuous_render": False})

            seen_events = []
            tick_num = 0
            while True:
                msg = recv()
                if msg["type"] == "host.stop":
                    send({"v": 3, "type": "app.stop_ok"})
                    break
                assert msg["type"] == "host.tick"
                tick_num += 1
                seen_events.extend(msg.get("control_events", []))
                if tick_num == 1:
                    send({
                        "v": 3, "type": "app.rpc_request", "req_id": "c1",
                        "method": "control.upsert",
                        "params": {
                            "control_id": "query",
                            "kind": "text_field",
                            "props": {"x": 8, "y": 8, "width": 160, "height": 28, "placeholder": "Query"},
                        },
                    })
                    r1 = recv()
                    assert r1["ok"] is True

                    send({
                        "v": 3, "type": "app.rpc_request", "req_id": "c2",
                        "method": "control.upsert",
                        "params": {
                            "control_id": "submit",
                            "kind": "button",
                            "props": {"x": 176, "y": 8, "width": 60, "height": 28, "title": "Go"},
                        },
                    })
                    r2 = recv()
                    assert r2["ok"] is True

                    send({
                        "v": 3, "type": "app.rpc_request", "req_id": "c3",
                        "method": "control.focus",
                        "params": {"control_id": "query"},
                    })
                    r3 = recv()
                    assert r3["ok"] is True and r3["result"]["focused"] is True

                    send({"v": 3, "type": "app.rpc_request", "req_id": "c4", "method": "control.list", "params": {}})
                    r4 = recv()
                    assert r4["ok"] is True and len(r4["result"]["controls"]) == 2
                send({"v": 3, "type": "app.mcp_state_update", "state": {"ticks": tick_num, "events": seen_events}})
                send({"v": 3, "type": "app.tick_done"})
            """
        )
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            worker_path = app_dir / "worker.py"
            worker_path.write_text(worker_code, encoding="utf-8")
            bridge = _RecordingNativeBridge()
            ctx, _m, _s, hdi, sensors = _make_context(width=10, height=10)
            client = ProcessLifecycleClient(
                [sys.executable, "-u", str(worker_path)],
                cwd=app_dir,
                protocol_version="3",
                native_control_bridge=bridge,
            )
            try:
                client.init(ctx)
                client.loop(ctx, 0.016)

                snapshots = {item["control_id"]: item for item in client.control_snapshots}
                self.assertEqual(set(snapshots.keys()), {"query", "submit"})
                self.assertTrue(snapshots["query"]["focused"])

                # Trigger native-control user events on the host handles -> wakes idle worker!
                query_handle = client.native_control_proxy.get_handle("query")
                submit_handle = client.native_control_proxy.get_handle("submit")
                query_handle.set_value("luvatrix")
                submit_handle.press()

                client.loop(ctx, 0.016)
                self.assertEqual(client.ticks_sent, 2)
                events = client.mcp_state["events"]
                self.assertEqual(
                    [(e["control_id"], e["event_type"]) for e in events],
                    [("query", "text_field.change"), ("submit", "button.press")],
                )
                self.assertEqual(events[0]["payload"], {"value": "luvatrix"})
            finally:
                client.stop(ctx)
                hdi.stop()
                sensors.stop()


class ProcessLaneUnifiedRuntimeMcpTests(unittest.TestCase):
    def _write_process_mcp_app(self, app_dir: Path, *, mcp_enabled: bool = True) -> None:
        worker_code = textwrap.dedent(
            """
            import json, sys, time

            def send(obj):
                sys.stdout.write(json.dumps(obj) + "\\n")
                sys.stdout.flush()

            def recv():
                line = sys.stdin.readline()
                if not line:
                    return None
                return json.loads(line)

            hello = recv()
            assert hello is not None and hello["v"] == 3 and hello["type"] == "host.hello"
            send({
                "v": 3,
                "type": "app.ready",
                "continuous_render": True,
                "mcp_tools": [
                    {
                        "name": "worker_echo",
                        "description": "Echo payload and report received clicks.",
                        "inputSchema": {"type": "object", "properties": {"msg": {"type": "string"}}},
                    },
                    {
                        "name": "worker_fail",
                        "description": "Returns an MCP tool error.",
                        "inputSchema": {"type": "object", "properties": {}},
                    },
                    {
                        "name": "worker_hang",
                        "description": "Never replies (tests host timeout).",
                        "inputSchema": {"type": "object", "properties": {}},
                    },
                ],
            })

            ticks = 0
            clicks = []
            while True:
                msg = recv()
                if msg is None or msg["type"] == "host.stop":
                    send({"v": 3, "type": "app.stop_ok"})
                    break
                if msg["type"] == "host.mcp_call":
                    name = msg["name"]
                    if name == "worker_echo":
                        send({
                            "v": 3,
                            "type": "app.mcp_result",
                            "req_id": msg["req_id"],
                            "ok": True,
                            "result": {
                                "echo": msg["arguments"].get("msg", ""),
                                "ticks": ticks,
                                "clicks": list(clicks),
                            },
                        })
                    elif name == "worker_fail":
                        send({
                            "v": 3,
                            "type": "app.mcp_result",
                            "req_id": msg["req_id"],
                            "ok": False,
                            "error": {"code": "WORKER_BOOM", "message": "intentional worker failure"},
                        })
                    elif name == "worker_hang":
                        # Deliberately do not reply so host timeout fires.
                        pass
                    continue

                assert msg["type"] == "host.tick"
                ticks += 1
                for ev in msg.get("hdi_events", []):
                    if ev["device"] == "mouse" and ev["event_type"] == "click" and ev["status"] == "OK":
                        clicks.append(ev["payload"])
                if ticks == 1:
                    send({
                        "v": 3,
                        "type": "control.upsert",
                        "control_id": "search-box",
                        "kind": "text_field",
                        "props": {"x": 0.0, "y": 0.0, "width": 2.0, "height": 1.0, "value": "hi"},
                    })
                send({"v": 3, "type": "app.mcp_state_update", "state": {"ticks": ticks, "click_count": len(clicks)}})
                send({
                    "v": 3,
                    "type": "app.frame_response",
                    "scene": {
                        "clear_rgba": [0, 0, 0, 255],
                        "retained": True,
                        "nodes": [
                            {"type": "RectNode", "x": 0.0, "y": 0.0, "width": 2.0, "height": 2.0, "color_rgba": [255, 0, 0, 255], "z_index": 1},
                        ],
                    },
                })
            """
        )
        worker_path = app_dir / "worker.py"
        worker_path.write_text(worker_code, encoding="utf-8")
        mcp_block = "\n[mcp]\nenabled = true\n" if mcp_enabled else ""
        (app_dir / "app.toml").write_text(
            'app_id = "test.process.mcp"\n'
            'protocol_version = "3"\n'
            'entrypoint = "app_main:create"\n'
            'required_capabilities = ["window.write", "hdi.mouse"]\n'
            "optional_capabilities = []\n"
            "\n[render]\npreferred = \"scene\"\nfallbacks = [\"scene\", \"matrix\"]\n"
            "\n[runtime]\n"
            'kind = "process"\n'
            'transport = "stdio_jsonl"\n'
            f'command = {json.dumps([sys.executable, "-u", str(worker_path)])}\n'
            + mcp_block,
            encoding="utf-8",
        )
        (app_dir / "app_main.py").write_text("def create():\n    return object()\n", encoding="utf-8")

    def test_process_app_mcp_requires_manifest_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            self._write_process_mcp_app(app_dir, mcp_enabled=False)
            target = _RecordingTarget()
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(width=4, height=4),
                target=target,
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
                mcp_enabled=True,
            )
            with self.assertRaises(ValueError) as ctx:
                runtime.run_app(app_dir, max_ticks=1, target_fps=60)
            self.assertIn("[mcp]", str(ctx.exception))

    def test_process_app_full_mcp_lifecycle_builtin_and_custom_tools(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            self._write_process_mcp_app(app_dir, mcp_enabled=True)
            target = _RecordingTarget()
            scene_target = CpuSceneTarget(target)
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(width=4, height=4),
                target=target,
                hdi=HDIThread(
                    source=_NoopHDISource(),
                    window_geometry_provider=lambda: (0.0, 0.0, 4.0, 4.0),
                    target_extent_provider=lambda: (4.0, 4.0),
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
                    "result", runtime.run_app(app_dir, max_ticks=None, target_fps=120)
                ),
                daemon=True,
            )
            thread.start()
            discovery = discovery_file_path(app_dir)
            deadline = time.monotonic() + 10.0
            while not discovery.exists():
                if time.monotonic() > deadline:
                    self.fail("MCP discovery file was not created for process-lane app")
                time.sleep(0.01)
            info = read_discovery_file(app_dir)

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
                # 1. tools/list exposes both built-in tools and app.ready tools
                status, body = _post_json(
                    info["url"],
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    token=info["token"],
                )
                self.assertEqual(status, 200)
                names = [t["name"] for t in body["result"]["tools"]]
                for expected in ("app_state", "app_screenshot", "app_scene_tree", "app_input", "app_stop", "worker_echo", "worker_fail"):
                    self.assertIn(expected, names)

                # 2. Wait for first scene frame & app state
                state = {}
                wait_deadline = time.monotonic() + 5.0
                while time.monotonic() < wait_deadline:
                    is_err, state = call(2, "app_state")
                    self.assertFalse(is_err, state)
                    assert isinstance(state, dict)
                    if state.get("app", {}).get("ticks", 0) >= 1:
                        break
                    time.sleep(0.02)
                self.assertEqual(state["app_id"], "test.process.mcp")
                self.assertGreaterEqual(state["app"]["ticks"], 1)
                self.assertEqual(len(state["runtime"]["native_controls"]), 1)
                self.assertEqual(state["runtime"]["native_controls"][0]["control_id"], "search-box")

                # 3. app_scene_tree reflects the process worker's scene submission
                is_err, tree = call(3, "app_scene_tree")
                self.assertFalse(is_err, tree)
                assert isinstance(tree, dict)
                self.assertTrue(tree["available"])
                self.assertEqual([n["type"] for n in tree["nodes"]], ["ClearNode", "RectNode"])

                # 4. app_screenshot returns rasterized RGBA pixels from the process worker's scene
                is_err, shot = call(4, "app_screenshot")
                self.assertFalse(is_err, shot)
                assert isinstance(shot, dict)
                self.assertEqual((shot["width"], shot["height"]), (4, 4))
                self.assertEqual(shot["source"], "scene_retained")
                rgba = base64.b64decode(shot["data_base64"])
                self.assertEqual(rgba[0:4], bytes([255, 0, 0, 255]))  # top-left red rect
                self.assertEqual(rgba[-4:], bytes([0, 0, 0, 255]))  # bottom-right black clear

                # 5. app_input injects a synthetic click that reaches the process worker
                is_err, inp = call(
                    5,
                    "app_input",
                    {"event": {"device": "mouse", "event_type": "click", "payload": {"x": 1.0, "y": 1.0, "button": 0}}},
                )
                self.assertFalse(is_err, inp)
                self.assertEqual(inp["accepted"], 1)

                # Poll worker_echo (host.mcp_call -> app.mcp_result) until the click is observed
                echo_res = {}
                click_deadline = time.monotonic() + 5.0
                while time.monotonic() < click_deadline:
                    is_err, echo_res = call(6, "worker_echo", {"msg": "ping-v3"})
                    self.assertFalse(is_err, echo_res)
                    assert isinstance(echo_res, dict)
                    if echo_res["clicks"]:
                        break
                    time.sleep(0.02)
                self.assertEqual(echo_res["echo"], "ping-v3")
                self.assertGreaterEqual(len(echo_res["clicks"]), 1)

                # 6. App-defined MCP tool error surfaces cleanly as MCP isError=True
                is_err, err_text = call(7, "worker_fail")
                self.assertTrue(is_err)
                self.assertIn("intentional worker failure", str(err_text))
            finally:
                # 7. app_stop shuts down the process-lane app cleanly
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

    def test_call_mcp_tool_timeout_raises_structured_ipc_error(self) -> None:
        from luvatrix_core.core.process_ipc import IpcRpcError

        worker_code = textwrap.dedent(
            """
            import json, sys, time
            _ = json.loads(sys.stdin.readline())
            sys.stdout.write(json.dumps({"v": 3, "type": "app.ready", "mcp_tools": [{"name": "hang"}]}) + "\\n")
            sys.stdout.flush()
            while True:
                line = sys.stdin.readline()
                if not line:
                    break
                msg = json.loads(line)
                if msg["type"] == "host.stop":
                    sys.stdout.write(json.dumps({"v": 3, "type": "app.stop_ok"}) + "\\n")
                    sys.stdout.flush()
                    break
                # Ignore host.mcp_call to force timeout
            """
        )
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            worker_path = app_dir / "worker.py"
            worker_path.write_text(worker_code, encoding="utf-8")
            ctx, _m, _s, hdi, sensors = _make_context()
            client = ProcessLifecycleClient(
                [sys.executable, "-u", str(worker_path)],
                cwd=app_dir,
                protocol_version="3",
                mcp_call_timeout_s=0.15,
            )
            try:
                client.init(ctx)
                t0 = time.monotonic()
                with self.assertRaises(IpcRpcError) as cm:
                    client.call_mcp_tool("hang", {}, ctx=ctx)
                elapsed = time.monotonic() - t0
                self.assertEqual(cm.exception.code, "MCP_TOOL_TIMEOUT")
                self.assertLess(elapsed, 2.0)
            finally:
                client.stop(ctx)
                hdi.stop()
                sensors.stop()


class TorchFreeImportIsolationTests(unittest.TestCase):
    def test_process_ipc_and_runtime_remain_torch_free_with_registry_and_controls(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        probe = (
            "import sys; "
            "import luvatrix_core.core.process_ipc as ipc; "
            "import luvatrix_core.core.process_runtime as pr; "
            "d = ipc.RpcDispatcher(); "
            "ipc.attach_rpc_registry(d); "
            "p = ipc.NativeControlProxy(); "
            "ipc.register_control_rpc_handlers(d, p); "
            "loaded = [m for m in ('torch', 'luvatrix_core.accel') if m in sys.modules]; "
            "assert not loaded, f'unexpectedly imported: {loaded}'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r} stdout={proc.stdout!r}")


if __name__ == "__main__":
    unittest.main()
