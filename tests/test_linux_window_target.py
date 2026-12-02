from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

from luvatrix_core.core.app_runtime import AppContext
from luvatrix_core.core.hdi_thread import HDIEvent, HDIThread
from luvatrix_core.core.matrix_viewport import MatrixViewport
from luvatrix_core.core.native_controls import GatedHDIEventSource
from luvatrix_core.core.scene_graph import ClearNode, RectNode, SceneFrame
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.unified_runtime import UnifiedRuntime
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.platform.linux.window_system import (
    HeadlessLinuxWindowSystem,
    LinuxDependencyError,
    LinuxRawInputEvent,
    LinuxWindowHDISource,
    LinuxWindowHandle,
    NativeLinuxWindowSystem,
    check_linux_window_dependencies,
    detect_linux_display_server,
)
from luvatrix_core.targets.base import DisplayFrame, RenderTarget
from luvatrix_core.targets.linux_target import (
    LinuxRuntimeBundle,
    LinuxWindowTarget,
    build_linux_runtime_bundle,
    create_linux_window_target,
)


def _solid_rgba(width: int, height: int, rgba: tuple[int, int, int, int]) -> np.ndarray:
    buf = np.zeros((height, width, 4), dtype=np.uint8)
    buf[:, :, 0] = rgba[0]
    buf[:, :, 1] = rgba[1]
    buf[:, :, 2] = rgba[2]
    buf[:, :, 3] = rgba[3]
    return buf


class _SimpleNativeInputGate:
    def __init__(self, *, suppress_kb: bool = False, consumed_rect: tuple[float, float, float, float] | None = None) -> None:
        self.suppress_kb = suppress_kb
        self.consumed_rect = consumed_rect

    def suppress_keyboard(self) -> bool:
        return self.suppress_kb

    def consume_point(self, x: float, y: float) -> bool:
        if self.consumed_rect is None:
            return False
        rx, ry, rw, rh = self.consumed_rect
        return rx <= x < rx + rw and ry <= y < ry + rh


class LinuxWindowTargetLifecycleTests(unittest.TestCase):
    def test_target_conforms_to_render_target_and_scene_target_contracts(self) -> None:
        ws = HeadlessLinuxWindowSystem(backing_scale=2.0)
        target = LinuxWindowTarget(width=320, height=240, title="Linux Smoke", window_system=ws)

        self.assertIsInstance(target, RenderTarget)
        self.assertFalse(target.should_close())
        self.assertEqual(target.backing_scale(), 1.0)

        with self.assertRaisesRegex(RuntimeError, "started"):
            target.present_frame(DisplayFrame(revision=1, width=320, height=240, rgba=_solid_rgba(320, 240, (1, 2, 3, 255))))
        with self.assertRaisesRegex(RuntimeError, "started"):
            target.present_scene(SceneFrame(1, 320, 240, 320, 240, ts_ns=1, nodes=(ClearNode(),)))

        target.start()
        target.start()  # idempotent
        self.assertEqual(ws.create_count, 1)
        self.assertEqual(target.backing_scale(), 2.0)
        self.assertEqual(target.window_geometry(), (0.0, 0.0, 320.0, 240.0))
        self.assertFalse(target.should_close())

        target.pump_events()
        self.assertEqual(ws.pump_count, 1)

        ws.request_close()
        self.assertTrue(target.should_close())

        target.stop()
        target.stop()  # idempotent
        self.assertEqual(ws.destroy_count, 1)
        self.assertFalse(target.should_close())

        with self.assertRaisesRegex(RuntimeError, "started"):
            target.present_scene(SceneFrame(2, 320, 240, 320, 240, ts_ns=2, nodes=(ClearNode(),)))

    def test_invalid_dimensions_raise_value_error(self) -> None:
        ws = HeadlessLinuxWindowSystem()
        with self.assertRaises(ValueError):
            LinuxWindowTarget(width=0, height=100, window_system=ws)
        with self.assertRaises(ValueError):
            LinuxWindowTarget(width=100, height=-5, window_system=ws)
        with self.assertRaises(ValueError):
            LinuxWindowTarget(width=20000, height=100, window_system=ws, max_dimension=16384)

    def test_matrix_frame_presentation_dirty_rect_and_viewport_reuse(self) -> None:
        ws = HeadlessLinuxWindowSystem()
        target = LinuxWindowTarget(width=4, height=4, window_system=ws)
        target.start()

        self.assertTrue(target.supports_matrix_viewport())

        with self.assertRaises(ValueError):
            target.present_frame(DisplayFrame(revision=1, width=4, height=4, rgba=None))
        with self.assertRaises(ValueError):
            target.present_frame(DisplayFrame(revision=1, width=4, height=4, rgba=np.zeros((4, 4, 3), dtype=np.uint8)))

        full = np.zeros((4, 4, 4), dtype=np.uint8)
        full[:, :, 3] = 255
        full[1:3, 2:4, 0] = 200
        full[1:3, 2:4, 1] = 100
        target.present_frame(DisplayFrame(revision=1, width=4, height=4, rgba=full, dirty_rect=(2, 1, 2, 2)))

        self.assertEqual(len(ws.presented_frames), 1)
        self.assertEqual(ws.presented_frames[0].dirty_rect, (2, 1, 2, 2))

        viewport = MatrixViewport(x=2, y=1, width=2, height=2)
        target.present_frame(
            DisplayFrame(revision=2, width=4, height=4, rgba=None, dirty_rect=(0, 0, 0, 0), viewport=viewport)
        )

        self.assertEqual(len(ws.presented_frames), 2)
        cropped = ws.presented_frames[1].rgba
        self.assertEqual(cropped.shape, (2, 2, 4))
        self.assertEqual(tuple(int(v) for v in cropped[0, 0, :]), (200, 100, 0, 255))
        telemetry = target.consume_telemetry()
        self.assertEqual(telemetry["viewport_only_presents"], 1)
        target.stop()

    def test_invalidation_driven_presentation_skips_clean_revisions_and_presents_on_invalidate(self) -> None:
        ws = HeadlessLinuxWindowSystem(supports_retained_scene=True)
        target = LinuxWindowTarget(width=100, height=80, window_system=ws, invalidation_driven=True)
        target.start()

        frame = SceneFrame(
            revision=1,
            logical_width=100,
            logical_height=80,
            display_width=100,
            display_height=80,
            ts_ns=1,
            nodes=(ClearNode((10, 20, 30, 255)), RectNode(5, 5, 10, 10, (255, 0, 0, 255))),
            retained=True,
        )

        target.present_scene(frame)
        self.assertFalse(target.needs_present())
        self.assertEqual(len(ws.retained_scenes), 1)

        # Clean repeat with identical revision is skipped without re-presenting.
        target.present_scene(frame)
        self.assertEqual(len(ws.retained_scenes), 1)
        self.assertEqual(target.consume_telemetry()["skipped_clean_presents"], 1)

        # Explicit invalidation forces presentation even for the same revision.
        target.invalidate(reason="expose")
        self.assertTrue(target.needs_present())
        target.present_scene(frame)
        self.assertEqual(len(ws.retained_scenes), 2)
        self.assertFalse(target.needs_present())

        # Window resize event during pump_events also invalidates automatically.
        ws.set_geometry(0.0, 0.0, 120.0, 90.0)
        target.pump_events()
        self.assertTrue(target.needs_present())
        target.present_scene(frame)
        self.assertEqual(len(ws.retained_scenes), 3)
        target.stop()

    def test_matrix_invalidation_driven_presentation_skips_clean_revision(self) -> None:
        ws = HeadlessLinuxWindowSystem()
        target = LinuxWindowTarget(width=4, height=4, window_system=ws, invalidation_driven=True)
        target.start()

        rgba = _solid_rgba(4, 4, (50, 60, 70, 255))
        frame = DisplayFrame(revision=5, width=4, height=4, rgba=rgba)
        target.present_frame(frame)
        target.present_frame(frame)
        self.assertEqual(len(ws.presented_frames), 1)

        target.invalidate()
        target.present_frame(frame)
        self.assertEqual(len(ws.presented_frames), 2)
        target.stop()


class LinuxRetainedSceneContentOffsetTests(unittest.TestCase):
    def test_retained_scene_content_offset_uses_transform_only_fast_path(self) -> None:
        ws = HeadlessLinuxWindowSystem(supports_retained_scene=True)
        target = LinuxWindowTarget(width=120, height=80, window_system=ws)
        target.start()

        nodes = (
            ClearNode((0, 0, 0, 255)),
            RectNode(10, 20, 30, 15, (255, 128, 0, 255)),
        )
        first = SceneFrame(
            revision=1,
            logical_width=120,
            logical_height=80,
            display_width=120,
            display_height=80,
            ts_ns=1,
            nodes=nodes,
            retained=True,
        )
        scrolled = SceneFrame(
            revision=2,
            logical_width=120,
            logical_height=80,
            display_width=120,
            display_height=80,
            ts_ns=2,
            nodes=nodes,
            content_offset_x=12.5,
            content_offset_y=40.0,
            retained=True,
        )

        target.present_scene(first)
        target.present_scene(scrolled)

        self.assertEqual(len(ws.retained_scenes), 1)
        self.assertEqual(ws.transform_updates, [(2, 12.5, 40.0)])
        telemetry = target.consume_telemetry()
        self.assertEqual(telemetry["full_commits"], 1)
        self.assertEqual(telemetry["transform_commits"], 1)
        self.assertEqual(telemetry["geometry_cache_hits"], 1)

        # Geometry mutation triggers a full retained scene upload again.
        changed = SceneFrame(
            revision=3,
            logical_width=120,
            logical_height=80,
            display_width=120,
            display_height=80,
            ts_ns=3,
            nodes=(ClearNode((0, 0, 0, 255)), RectNode(10, 20, 50, 15, (255, 128, 0, 255))),
            content_offset_x=12.5,
            content_offset_y=40.0,
            retained=True,
        )
        target.present_scene(changed)
        self.assertEqual(len(ws.retained_scenes), 2)
        self.assertEqual(len(ws.transform_updates), 1)

        # Non-retained frames always perform a full commit even when only offset changes.
        non_ret_1 = SceneFrame(4, 120, 80, 120, 80, ts_ns=4, nodes=nodes, retained=False)
        non_ret_2 = SceneFrame(5, 120, 80, 120, 80, ts_ns=5, nodes=nodes, content_offset_y=9.0, retained=False)
        target.present_scene(non_ret_1)
        target.present_scene(non_ret_2)
        self.assertEqual(len(ws.transform_updates), 1)
        target.stop()

    def test_retained_scene_content_offset_raster_fallback_shifts_rendered_pixels(self) -> None:
        ws = HeadlessLinuxWindowSystem(supports_retained_scene=False)
        target = LinuxWindowTarget(width=32, height=32, window_system=ws)
        target.start()

        nodes = (
            ClearNode((0, 0, 0, 255)),
            RectNode(10, 20, 4, 4, (255, 0, 0, 255)),
        )
        target.present_scene(
            SceneFrame(1, 32, 32, 32, 32, ts_ns=1, nodes=nodes, content_offset_x=0.0, content_offset_y=0.0, retained=True)
        )
        target.present_scene(
            SceneFrame(2, 32, 32, 32, 32, ts_ns=2, nodes=nodes, content_offset_x=6.0, content_offset_y=15.0, retained=True)
        )

        self.assertEqual(len(ws.presented_frames), 2)
        first_rgba = ws.presented_frames[0].rgba
        second_rgba = ws.presented_frames[1].rgba

        self.assertEqual(tuple(int(v) for v in first_rgba[20, 10, :]), (255, 0, 0, 255))
        self.assertEqual(tuple(int(v) for v in second_rgba[5, 4, :]), (255, 0, 0, 255))
        self.assertEqual(tuple(int(v) for v in second_rgba[20, 10, :]), (0, 0, 0, 255))
        target.stop()


class LinuxHDIEventNormalizationAndGatingTests(unittest.TestCase):
    def test_hdi_source_normalizes_keyboard_mouse_scroll_and_touch_events(self) -> None:
        ws = HeadlessLinuxWindowSystem()
        handle = ws.create_window(200, 100, "HDI Test")
        source = LinuxWindowHDISource(ws, handle)

        # Inject keyboard down/up, duplicate pointer moves, click, two coalesced scrolls, and multi-touch.
        ws.inject_key("a", phase="down", code=38, ts_ns=10)
        ws.inject_key("a", phase="up", code=38, ts_ns=20)
        ws.inject_pointer_move(40.0, 25.0, buttons_mask=0, ts_ns=30)
        ws.inject_pointer_move(40.0, 25.0, buttons_mask=0, ts_ns=31)  # duplicate move suppressed
        ws.inject_mouse_click(40.0, 25.0, button=0, phase="down", click_count=1, ts_ns=35)
        ws.inject_scroll(40.0, 25.0, delta_x=1.0, delta_y=2.0, precise=True, phase="changed", ts_ns=40)
        ws.inject_scroll(40.0, 25.0, delta_x=0.5, delta_y=3.0, precise=True, phase="changed", ts_ns=41)
        ws.inject_touch(1, "down", 10.0, 10.0, ts_ns=50)
        ws.inject_touch(2, "down", 30.0, 10.0, ts_ns=51)

        raw_polled = source.poll(window_active=True, ts_ns=60)
        scroll_events = [e for e in raw_polled if e.event_type == "scroll"]
        self.assertEqual(len(scroll_events), 1)
        assert isinstance(scroll_events[0].payload, dict)
        self.assertAlmostEqual(float(scroll_events[0].payload["delta_x"]), 1.5)
        self.assertAlmostEqual(float(scroll_events[0].payload["delta_y"]), 5.0)
        self.assertEqual(scroll_events[0].payload["coalesced_count"], 2)

        move_events = [e for e in raw_polled if e.event_type == "pointer_move"]
        self.assertEqual(len(move_events), 1)

        # Re-inject and run through HDIThread to verify full normalization contract.
        ws.inject_key("k", phase="down", code=45, ts_ns=100)
        ws.inject_key("k", phase="up", code=45, ts_ns=110)
        ws.inject_pointer_move(50.0, 20.0, ts_ns=120)
        ws.inject_mouse_click(50.0, 20.0, button=0, phase="down", ts_ns=125)
        ws.inject_touch(1, "down", 10.0, 10.0, ts_ns=130)
        ws.inject_touch(2, "down", 30.0, 10.0, ts_ns=131)

        hdi = HDIThread(
            source=source,
            background_poll=False,
            window_active_provider=lambda: ws.is_window_active(handle),
            window_geometry_provider=lambda: ws.window_geometry(handle),
            target_extent_provider=lambda: (200.0, 100.0),
        )
        hdi.start()
        hdi.collect_once()
        hdi.stop()

        events = hdi.poll_events(max_events=64)
        press_phases = [
            e.payload["phase"]
            for e in events
            if e.device == "keyboard" and e.event_type == "press" and isinstance(e.payload, dict)
        ]
        self.assertIn("down", press_phases)
        self.assertIn("up", press_phases)
        self.assertIn("single", press_phases)

        clicks = [e for e in events if e.device == "mouse" and e.event_type == "click"]
        self.assertEqual(len(clicks), 1)
        self.assertEqual(clicks[0].status, "OK")

        gestures = [e for e in events if e.device == "touch" and e.event_type == "gesture"]
        self.assertEqual({g.payload["kind"] for g in gestures if isinstance(g.payload, dict)}, {"pan", "pinch", "rotate"})

    def test_hdi_source_handles_window_focus_loss_and_inactive_state(self) -> None:
        ws = HeadlessLinuxWindowSystem()
        handle = ws.create_window(200, 100, "Focus Test")
        source = LinuxWindowHDISource(ws, handle)

        hdi = HDIThread(
            source=source,
            background_poll=False,
            window_active_provider=lambda: ws.is_window_active(handle),
            window_geometry_provider=lambda: ws.window_geometry(handle),
        )
        hdi.start()
        ws.inject_key("w", phase="down", ts_ns=10)
        hdi.collect_once()
        first = hdi.poll_events(max_events=16)
        self.assertEqual(first[0].payload["phase"], "down")  # type: ignore[index]

        # Window loses focus -> held key is cancelled and inactive events are not leaked as OK.
        ws.set_active(False, handle)
        ws.inject_pointer_move(10.0, 10.0, ts_ns=20)
        hdi.collect_once()
        hdi.stop()

        after_blur = hdi.poll_events(max_events=16)
        cancel_events = [
            e for e in after_blur if e.device == "keyboard" and isinstance(e.payload, dict) and e.payload.get("phase") == "cancel"
        ]
        self.assertEqual(len(cancel_events), 1)
        self.assertTrue(all(e.status != "OK" or e.device == "keyboard" for e in after_blur))

    def test_hdi_capability_gating_direct_and_via_app_context(self) -> None:
        ws = HeadlessLinuxWindowSystem()
        handle = ws.create_window(200, 100, "Cap Gate")

        # 1. Direct source-level capability gating
        gated_source = LinuxWindowHDISource(ws, handle, granted_capabilities={"hdi.keyboard"})
        ws.inject_key("x", phase="down", ts_ns=10)
        ws.inject_mouse_click(12.0, 15.0, button=0, phase="down", ts_ns=11)
        ws.inject_scroll(12.0, 15.0, delta_x=0.0, delta_y=2.0, ts_ns=12)
        ws.inject_touch(1, "down", 12.0, 15.0, ts_ns=13)

        direct_events = gated_source.poll(window_active=True, ts_ns=20)
        by_device = {e.device: e for e in direct_events}
        self.assertEqual(by_device["keyboard"].status, "OK")
        self.assertIsNotNone(by_device["keyboard"].payload)
        for denied_dev in ("mouse", "trackpad", "touch"):
            self.assertEqual(by_device[denied_dev].status, "DENIED")
            self.assertIsNone(by_device[denied_dev].payload)

        # 2. End-to-end AppContext capability gating (source emits OK -> HDIThread -> AppContext gates)
        raw_source = LinuxWindowHDISource(ws, handle)
        hdi = HDIThread(
            source=raw_source,
            background_poll=False,
            window_active_provider=lambda: ws.is_window_active(handle),
            window_geometry_provider=lambda: ws.window_geometry(handle),
        )
        hdi.start()
        ws.inject_key("z", phase="down", ts_ns=30)
        ws.inject_mouse_click(25.0, 30.0, button=0, phase="down", ts_ns=31)
        hdi.collect_once()
        hdi.stop()

        ctx = AppContext(
            matrix=WindowMatrix(width=200, height=100),
            hdi=hdi,
            sensor_manager=SensorManagerThread(providers={}),
            granted_capabilities={"window.write", "hdi.mouse"},
        )
        app_events = ctx.poll_hdi_events(max_events=16)
        kb = [e for e in app_events if e.device == "keyboard"]
        mouse = [e for e in app_events if e.device == "mouse" and e.event_type == "click"]
        self.assertEqual(len(kb), 1)
        self.assertEqual(kb[0].status, "DENIED")
        self.assertIsNone(kb[0].payload)
        self.assertEqual(len(mouse), 1)
        self.assertEqual(mouse[0].status, "OK")
        assert isinstance(mouse[0].payload, dict)
        self.assertAlmostEqual(float(mouse[0].payload["x"]), 25.0)
        self.assertAlmostEqual(float(mouse[0].payload["y"]), 30.0)

        # 3. Dynamic capability revocation via callable granted_capabilities
        caps = {"hdi.keyboard"}
        dynamic_source = LinuxWindowHDISource(ws, handle, granted_capabilities=lambda: caps)
        ws.inject_key("a", phase="down", ts_ns=40)
        before_revoke = dynamic_source.poll(window_active=True, ts_ns=41)
        self.assertEqual(before_revoke[0].status, "OK")

        caps.clear()
        ws.inject_key("b", phase="down", ts_ns=42)
        after_revoke = dynamic_source.poll(window_active=True, ts_ns=43)
        self.assertEqual(after_revoke[0].status, "DENIED")
        self.assertIsNone(after_revoke[0].payload)

    def test_hdi_source_works_with_native_input_gate(self) -> None:
        ws = HeadlessLinuxWindowSystem()
        handle = ws.create_window(200, 100, "Gate Test")
        gate = _SimpleNativeInputGate(suppress_kb=True, consumed_rect=(0.0, 0.0, 50.0, 50.0))
        gated = GatedHDIEventSource(LinuxWindowHDISource(ws, handle), gate)

        ws.inject_key("a", phase="down", ts_ns=1)
        ws.inject_mouse_click(10.0, 10.0, button=0, phase="down", ts_ns=2)  # inside native control -> dropped
        ws.inject_mouse_click(100.0, 60.0, button=0, phase="down", ts_ns=3)  # outside -> passes
        ws.inject_pointer_move(10.0, 10.0, ts_ns=4)  # hover move always passes

        events = gated.poll(window_active=True, ts_ns=5)
        self.assertEqual([(e.device, e.event_type) for e in events], [("mouse", "click"), ("mouse", "pointer_move")])
        assert isinstance(events[0].payload, dict)
        self.assertAlmostEqual(float(events[0].payload["x"]), 100.0)


class LinuxLazyImportsAndMissingDepsTests(unittest.TestCase):
    def test_importing_linux_target_and_window_system_is_strictly_lazy(self) -> None:
        code = (
            "import json, sys\n"
            "import luvatrix_core.platform.linux\n"
            "import luvatrix_core.platform.linux.window_system as lws\n"
            "import luvatrix_core.targets.linux_target as lt\n"
            "target = lt.create_linux_window_target(width=100, height=80, backend='auto')\n"
            "forbidden = ['sdl2', 'Xlib', 'pywayland', 'wayland', 'vulkan', 'torch', 'AppKit', 'Quartz', 'Metal']\n"
            "loaded = [m for m in forbidden if m in sys.modules]\n"
            "print(json.dumps({'loaded': loaded, 'is_target': target is not None}))\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        result = json.loads(proc.stdout.strip())
        self.assertTrue(result["is_target"])
        self.assertEqual(result["loaded"], [])

    def test_detect_linux_display_server_prefers_wayland_then_x11_then_headless(self) -> None:
        self.assertEqual(detect_linux_display_server({"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}), "wayland")
        self.assertEqual(detect_linux_display_server({"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"}), "wayland")
        self.assertEqual(detect_linux_display_server({"DISPLAY": ":0"}), "x11")
        self.assertEqual(detect_linux_display_server({}), "headless")

    def test_missing_native_dependencies_raise_actionable_install_hints(self) -> None:
        def _missing_import(name: str):
            raise ModuleNotFoundError(f"No module named '{name}'", name=name)

        def _missing_cdll(name: str):
            raise OSError(f"cannot open shared object file: {name}")

        # 1. Missing SDL2
        sdl_ws = NativeLinuxWindowSystem(
            backend="sdl2",
            env={"DISPLAY": ":0"},
            import_module=_missing_import,
            load_cdll=_missing_cdll,
        )
        with self.assertRaises(LinuxDependencyError) as ctx:
            sdl_ws.create_window(320, 240, "SDL2 Missing")
        self.assertIsInstance(ctx.exception, RuntimeError)
        self.assertIn("pysdl2", str(ctx.exception).lower())
        self.assertIn("libsdl2", str(ctx.exception).lower())
        self.assertTrue(ctx.exception.install_hint)

        # 2. Missing X11 bindings
        x11_ws = NativeLinuxWindowSystem(
            backend="x11",
            env={"DISPLAY": ":0"},
            import_module=_missing_import,
            load_cdll=_missing_cdll,
        )
        with self.assertRaises(LinuxDependencyError) as ctx:
            x11_ws.create_window(320, 240, "X11 Missing")
        self.assertIn("python-xlib", str(ctx.exception).lower())
        self.assertIn("libx11", str(ctx.exception).lower())

        # 3. Missing DISPLAY for X11
        x11_no_display = NativeLinuxWindowSystem(
            backend="x11",
            env={},
            import_module=_missing_import,
            load_cdll=_missing_cdll,
        )
        with self.assertRaises(LinuxDependencyError) as ctx:
            x11_no_display.create_window(320, 240, "No DISPLAY")
        self.assertIn("DISPLAY", str(ctx.exception))

        # 4. Missing Wayland bindings / WAYLAND_DISPLAY
        wl_ws = NativeLinuxWindowSystem(
            backend="wayland",
            env={"WAYLAND_DISPLAY": "wayland-0"},
            import_module=_missing_import,
            load_cdll=_missing_cdll,
        )
        with self.assertRaises(LinuxDependencyError) as ctx:
            wl_ws.create_window(320, 240, "Wayland Missing")
        self.assertIn("pywayland", str(ctx.exception).lower())
        self.assertIn("libwayland", str(ctx.exception).lower())

        # 5. Missing Vulkan bindings / loader
        vk_ws = NativeLinuxWindowSystem(
            backend="vulkan",
            env={"DISPLAY": ":0"},
            import_module=_missing_import,
            load_cdll=_missing_cdll,
        )
        with self.assertRaises(LinuxDependencyError) as ctx:
            vk_ws.create_window(320, 240, "Vulkan Missing")
        self.assertIn("luvatrix[vulkan]", str(ctx.exception))
        self.assertIn("libvulkan", str(ctx.exception).lower())

        # 6. Auto with no display server at all suggests --render headless
        auto_ws = NativeLinuxWindowSystem(
            backend="auto",
            env={},
            import_module=_missing_import,
            load_cdll=_missing_cdll,
        )
        with self.assertRaises(LinuxDependencyError) as ctx:
            auto_ws.create_window(320, 240, "No Display Server")
        self.assertIn("--render headless", str(ctx.exception))

        ok, hint = check_linux_window_dependencies(
            backend="auto",
            env={},
            import_module=_missing_import,
            load_cdll=_missing_cdll,
        )
        self.assertFalse(ok)
        self.assertIsNotNone(hint)
        assert hint is not None
        self.assertIn("--render headless", hint)

    def test_targets_package_lazy_exports_linux_target_helpers(self) -> None:
        from luvatrix_core.targets import (
            LinuxRuntimeBundle as ExportedBundle,
            LinuxWindowTarget as ExportedTarget,
            build_linux_runtime_bundle as exported_bundle_fn,
            create_linux_window_target as exported_factory_fn,
        )

        self.assertIs(ExportedTarget, LinuxWindowTarget)
        self.assertIs(ExportedBundle, LinuxRuntimeBundle)
        self.assertIs(exported_factory_fn, create_linux_window_target)
        self.assertIs(exported_bundle_fn, build_linux_runtime_bundle)

    def test_native_sdl2_backend_lazy_lifecycle_and_dirty_rect_present_with_mock_module(self) -> None:
        import ctypes
        import types

        calls: list[str] = []

        class _FakeRect(ctypes.Structure):
            _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("w", ctypes.c_int), ("h", ctypes.c_int)]

        class _FakeEvent(ctypes.Structure):
            _fields_ = [("type", ctypes.c_uint32)]

            def __init__(self) -> None:
                super().__init__()
                self.window = types.SimpleNamespace(event=0, data1=0, data2=0)
                self.key = types.SimpleNamespace(keysym=types.SimpleNamespace(sym=97, scancode=4))
                self.motion = types.SimpleNamespace(x=0, y=0, state=0)
                self.button = types.SimpleNamespace(x=0, y=0, button=1, clicks=1)
                self.wheel = types.SimpleNamespace(x=0, y=0)

        fake_events = [
            {"type": 768, "sym": 97, "scancode": 4},  # SDL_KEYDOWN 'a'
            {"type": 1024, "x": 15, "y": 25, "state": 1},  # SDL_MOUSEMOTION
            {"type": 256},  # SDL_QUIT
        ]

        def _poll_event(ev_ptr) -> int:
            if not fake_events:
                return 0
            ev = ev_ptr._obj
            item = fake_events.pop(0)
            ev.type = item["type"]
            if item["type"] == 768:
                ev.key.keysym.sym = item["sym"]
                ev.key.keysym.scancode = item["scancode"]
            elif item["type"] == 1024:
                ev.motion.x = item["x"]
                ev.motion.y = item["y"]
                ev.motion.state = item["state"]
            return 1

        def _get_output_size(_renderer, w_ptr, h_ptr) -> int:
            w_ptr._obj.value = 160
            h_ptr._obj.value = 120
            return 0

        fake_sdl2 = types.SimpleNamespace(
            SDL_INIT_VIDEO=0x20,
            SDL_WINDOW_SHOWN=0x4,
            SDL_WINDOW_ALLOW_HIGHDPI=0x2000,
            SDL_WINDOW_RESIZABLE=0x20,
            SDL_WINDOWPOS_CENTERED=0,
            SDL_RENDERER_ACCELERATED=0x2,
            SDL_RENDERER_PRESENTVSYNC=0x4,
            SDL_RENDERER_SOFTWARE=0x1,
            SDL_PIXELFORMAT_ABGR8888=1,
            SDL_TEXTUREACCESS_STREAMING=1,
            SDL_QUIT=256,
            SDL_WINDOWEVENT=512,
            SDL_WINDOWEVENT_CLOSE=14,
            SDL_WINDOWEVENT_FOCUS_GAINED=12,
            SDL_WINDOWEVENT_FOCUS_LOST=13,
            SDL_WINDOWEVENT_RESIZED=5,
            SDL_WINDOWEVENT_SIZE_CHANGED=6,
            SDL_KEYDOWN=768,
            SDL_KEYUP=769,
            SDL_MOUSEMOTION=1024,
            SDL_MOUSEBUTTONDOWN=1025,
            SDL_MOUSEBUTTONUP=1026,
            SDL_MOUSEWHEEL=1027,
            SDL_Rect=_FakeRect,
            SDL_Event=_FakeEvent,
            SDL_Init=lambda flags: (calls.append("init"), 0)[1],
            SDL_GetError=lambda: b"",
            SDL_CreateWindow=lambda *a: (calls.append("create_window"), object())[1],
            SDL_CreateRenderer=lambda *a: (calls.append("create_renderer"), object())[1],
            SDL_GetRendererOutputSize=_get_output_size,
            SDL_CreateTexture=lambda *a: (calls.append("create_texture"), object())[1],
            SDL_UpdateTexture=lambda tex, rect, ptr, pitch: calls.append(f"update_texture:{'rect' if rect is not None else 'full'}"),
            SDL_RenderClear=lambda r: calls.append("clear"),
            SDL_RenderCopy=lambda *a: calls.append("copy"),
            SDL_RenderPresent=lambda r: calls.append("present"),
            SDL_PollEvent=_poll_event,
            SDL_GetKeyName=lambda sym: b"A",
            SDL_DestroyTexture=lambda t: calls.append("destroy_texture"),
            SDL_DestroyRenderer=lambda r: calls.append("destroy_renderer"),
            SDL_DestroyWindow=lambda w: calls.append("destroy_window"),
        )

        ws = NativeLinuxWindowSystem(
            backend="sdl2",
            env={"DISPLAY": ":0"},
            import_module=lambda name: fake_sdl2 if name == "sdl2" else (_ for _ in ()).throw(ModuleNotFoundError(name)),
            load_cdll=lambda name: object() if name == "libSDL2-2.0.so.0" else (_ for _ in ()).throw(OSError(name)),
        )
        target = LinuxWindowTarget(width=80, height=60, title="Mock SDL2", window_system=ws)
        hdi_source = LinuxWindowHDISource(ws, window_handle_provider=lambda: target.window_handle)

        target.start()
        self.assertEqual(ws.resolved_backend, "sdl2")
        self.assertEqual(target.backing_scale(), 2.0)

        target.present_frame(DisplayFrame(revision=1, width=80, height=60, rgba=_solid_rgba(80, 60, (1, 2, 3, 255))))
        target.present_frame(
            DisplayFrame(revision=2, width=80, height=60, rgba=_solid_rgba(80, 60, (4, 5, 6, 255)), dirty_rect=(2, 3, 10, 10))
        )
        self.assertIn("update_texture:full", calls)
        self.assertIn("update_texture:rect", calls)

        target.pump_events()
        self.assertTrue(target.should_close())
        polled = hdi_source.poll(window_active=True, ts_ns=999)
        self.assertEqual([(e.device, e.event_type) for e in polled], [("keyboard", "key_down"), ("mouse", "pointer_move")])

        target.stop()
        self.assertIn("destroy_texture", calls)
        self.assertIn("destroy_renderer", calls)
        self.assertIn("destroy_window", calls)


class LinuxRuntimeBundleIntegrationTests(unittest.TestCase):
    def test_create_linux_window_target_factory_supports_headless_backend(self) -> None:
        target = create_linux_window_target(width=128, height=96, title="Factory Test", backend="headless")
        self.assertIsInstance(target, LinuxWindowTarget)
        target.start()
        self.assertFalse(target.should_close())
        target.stop()

    def test_unified_runtime_end_to_end_scene_scroll_and_hdi_with_linux_bundle(self) -> None:
        ws = HeadlessLinuxWindowSystem(supports_retained_scene=True)
        bundle = build_linux_runtime_bundle(
            width=64,
            height=48,
            title="Unified Linux App",
            window_system=ws,
        )
        self.assertIsInstance(bundle, LinuxRuntimeBundle)

        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "linux_scroll_app"
            app_dir.mkdir()
            (app_dir / "app.toml").write_text(
                'app_id = "tests.linux_scroll_app"\n'
                'protocol_version = "3"\n'
                'entrypoint = "app_main:create"\n'
                'platform_support = ["linux"]\n'
                'required_capabilities = ["window.write", "hdi.keyboard"]\n'
                'optional_capabilities = []\n'
                "[render]\n"
                'preferred = "scene"\n',
                encoding="utf-8",
            )
            marker_path = Path(tmp) / "keys_seen.json"
            (app_dir / "app_main.py").write_text(
                "import json\n"
                "from pathlib import Path\n"
                "from luvatrix_core.core.scene_graph import ClearNode, RectNode\n"
                "\n"
                "class LinuxScrollApp:\n"
                "    def __init__(self):\n"
                "        self.tick = 0\n"
                "        self.keys_seen = []\n"
                "    def init(self, ctx):\n"
                "        ctx.begin_scene_frame(retained=True, content_offset=(0.0, 0.0))\n"
                "        ctx.add_scene_node(ClearNode((0, 0, 0, 255)))\n"
                "        ctx.add_scene_node(RectNode(4, 6, 10, 10, (255, 0, 0, 255)))\n"
                "        ctx.finalize_scene_frame()\n"
                "    def loop(self, ctx, dt):\n"
                "        self.tick += 1\n"
                "        for ev in ctx.poll_hdi_events(16):\n"
                "            if ev.device == 'keyboard' and ev.status == 'OK' and isinstance(ev.payload, dict):\n"
                "                self.keys_seen.append(ev.payload.get('key'))\n"
                "        if self.tick == 3:\n"
                "            ctx.set_scene_content_offset(0.0, 12.0)\n"
                "    def stop(self, ctx):\n"
                f"        Path({str(marker_path)!r}).write_text(json.dumps(self.keys_seen), encoding='utf-8')\n"
                "\n"
                "def create():\n"
                "    return LinuxScrollApp()\n",
                encoding="utf-8",
            )

            hdi = HDIThread(
                source=bundle.hdi_source,
                background_poll=False,
                window_active_provider=bundle.active_provider,
                window_geometry_provider=bundle.window_geometry_provider,
                target_extent_provider=bundle.target_extent_provider,
            )
            sensors = SensorManagerThread(providers={})
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(width=64, height=48),
                target=bundle.target,
                scene_target=bundle.scene_target,
                hdi=hdi,
                sensor_manager=sensors,
                capability_decider=lambda cap: cap in {"window.write", "hdi.keyboard"},
                logical_width_px=64.0,
                logical_height_px=48.0,
                render_mode="scene",
                active_provider=bundle.active_provider,
                host_os="linux",
            )

            def _on_started() -> None:
                bundle.on_targets_started()
                ws.inject_key("j", phase="down", ts_ns=100)

            result = runtime.run_app(
                app_dir,
                max_ticks=5,
                target_fps=60,
                present_fps=240,
                on_targets_started=_on_started,
            )
            keys_seen = json.loads(marker_path.read_text(encoding="utf-8"))

        self.assertEqual(result.ticks_run, 5)
        self.assertGreaterEqual(result.frames_presented, 2)
        self.assertFalse(result.stopped_by_target_close)
        self.assertEqual(keys_seen, ["j"])
        self.assertEqual(len(ws.retained_scenes), 1)
        # Ensure offset transform reached the window system without rebuilding retained scene geometry
        self.assertTrue(any(y == 12.0 for _, _, y in ws.transform_updates))


if __name__ == "__main__":
    unittest.main()
