from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest

from unittest.mock import patch

import numpy as np

from luvatrix_core.core.app_runtime import AppContext
from luvatrix_core.core.display_runtime import DisplayRuntime
from luvatrix_core.core.hdi_thread import HDIThread
from luvatrix_core.core.matrix_viewport import MatrixViewport
from luvatrix_core.core.native_controls import GatedHDIEventSource
from luvatrix_core.core.scene_display_runtime import SceneDisplayRuntime
from luvatrix_core.core.scene_graph import ClearNode, RectNode, SceneFrame, SceneGraphBuffer
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.unified_runtime import UnifiedRuntime
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.targets.base import DisplayFrame, RenderTarget
from luvatrix_core.platform.windows.window_system import (
    Win32WindowSystem,
    WindowsBackendUnavailableError,
    WindowsWindowHandle,
    WindowsWindowHDISource,
)
from luvatrix_core.targets.windows_target import (
    Win32DXGIPresenter,
    Win32VulkanPresenter,
    WindowsTargetBundle,
    WindowsWindowTarget,
    create_windows_target,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class _FakeWindowsWindowSystem:
    dpi: int = 96
    is_open: bool = True
    is_active: bool = True
    created_calls: list[dict[str, object]] = field(default_factory=list)
    destroyed_handles: list[WindowsWindowHandle] = field(default_factory=list)
    pump_count: int = 0
    queued_events: list[dict[str, object]] = field(default_factory=list)
    last_handle: WindowsWindowHandle | None = None

    def create_window(
        self,
        width: int,
        height: int,
        title: str,
        *,
        presentation_mode: object = "stretch",
        lock_window_size: bool = False,
        bar_color_rgba: tuple[int, int, int, int] | None = None,
        icon_path: str | Path | None = None,
        titlebar_style: str = "default",
    ) -> WindowsWindowHandle:
        self.created_calls.append(
            {
                "width": width,
                "height": height,
                "title": title,
                "presentation_mode": presentation_mode,
                "lock_window_size": lock_window_size,
                "bar_color_rgba": bar_color_rgba,
                "icon_path": icon_path,
                "titlebar_style": titlebar_style,
            }
        )
        scale = max(0.25, float(self.dpi) / 96.0)
        handle = WindowsWindowHandle(
            hwnd=0x1234,
            window_id="windows.test",
            width=int(width),
            height=int(height),
            title=str(title),
            dpi=int(self.dpi),
            backing_scale=scale,
            is_open=self.is_open,
            is_active=self.is_active,
        )
        self.last_handle = handle
        return handle

    def destroy_window(self, handle: WindowsWindowHandle) -> None:
        handle.is_open = False
        self.is_open = False
        self.destroyed_handles.append(handle)

    def pump_events(self) -> None:
        self.pump_count += 1
        if self.last_handle is not None:
            self.last_handle.dpi = int(self.dpi)
            self.last_handle.backing_scale = max(0.25, float(self.dpi) / 96.0)
            self.last_handle.is_open = self.is_open
            self.last_handle.is_active = self.is_active

    def is_window_open(self, handle: WindowsWindowHandle) -> bool:
        _ = handle
        return bool(self.is_open)

    def is_window_active(self, handle: WindowsWindowHandle) -> bool:
        _ = handle
        return bool(self.is_active)

    def get_window_dpi(self, handle: WindowsWindowHandle) -> int:
        _ = handle
        return int(self.dpi)

    def get_backing_scale(self, handle: WindowsWindowHandle) -> float:
        _ = handle
        return max(0.25, float(self.dpi) / 96.0)

    def get_client_size(self, handle: WindowsWindowHandle) -> tuple[int, int]:
        return (int(handle.width), int(handle.height))

    def drain_input_events(self, handle: WindowsWindowHandle) -> list[dict[str, object]]:
        _ = handle
        events = list(self.queued_events)
        self.queued_events.clear()
        return events


@dataclass
class _FakeWindowsPresenter:
    support_viewport: bool = True
    support_retained_offset: bool = True
    init_calls: int = 0
    shutdown_calls: int = 0
    presents: list[dict[str, object]] = field(default_factory=list)

    def initialize(self, handle: WindowsWindowHandle) -> None:
        _ = handle
        self.init_calls += 1

    def present_rgba(
        self,
        handle: WindowsWindowHandle,
        rgba: object | None,
        *,
        revision: int,
        width: int,
        height: int,
        backing_scale: float,
        dirty_rect: tuple[int, int, int, int] | None = None,
        viewport: MatrixViewport | None = None,
        content_offset: tuple[float, float] = (0.0, 0.0),
        retained_reuse: bool = False,
    ) -> None:
        self.presents.append(
            {
                "hwnd": handle.hwnd,
                "rgba": None if rgba is None else np.array(rgba, copy=True),
                "revision": int(revision),
                "width": int(width),
                "height": int(height),
                "backing_scale": float(backing_scale),
                "dirty_rect": dirty_rect,
                "viewport": viewport,
                "content_offset": (float(content_offset[0]), float(content_offset[1])),
                "retained_reuse": bool(retained_reuse),
            }
        )

    def shutdown(self, handle: WindowsWindowHandle) -> None:
        _ = handle
        self.shutdown_calls += 1

    def supports_matrix_viewport(self) -> bool:
        return bool(self.support_viewport)

    def supports_retained_scene_offset(self) -> bool:
        return bool(self.support_retained_offset)


class _FakeRawInputBackend:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []
        self.closed = False

    def poll_raw_events(self, handle: WindowsWindowHandle) -> list[dict[str, object]]:
        _ = handle
        out = list(self.events)
        self.events.clear()
        return out

    def close(self) -> None:
        self.closed = True


class _FakeNativeInputGate:
    def __init__(self, *, suppress_kb: bool = False, consumed_rect: tuple[float, float, float, float] | None = None) -> None:
        self.suppress_kb = suppress_kb
        self.consumed_rect = consumed_rect
        self.closed = False

    def suppress_keyboard(self) -> bool:
        return bool(self.suppress_kb)

    def consume_point(self, x: float, y: float) -> bool:
        if self.consumed_rect is None:
            return False
        rx, ry, rw, rh = self.consumed_rect
        return rx <= x < rx + rw and ry <= y < ry + rh

    def close(self) -> None:
        self.closed = True


class WindowsLazyImportAndPlatformGuardTests(unittest.TestCase):
    def test_imports_are_lazy_and_safe_on_non_windows(self) -> None:
        script = textwrap.dedent(
            """
            import json
            import sys

            import luvatrix_core.platform.windows
            from luvatrix_core.platform.windows.window_system import (
                Win32WindowSystem,
                WindowsBackendUnavailableError,
                WindowsWindowHDISource,
            )
            from luvatrix_core.targets import WindowsWindowTarget, create_windows_target
            from luvatrix_core.targets.windows_target import Win32DXGIPresenter, Win32VulkanPresenter

            # Constructing target & backends must not eagerly load platform bindings.
            _ = WindowsWindowTarget(width=320, height=200)
            _ = Win32WindowSystem()
            _ = Win32DXGIPresenter()
            _ = Win32VulkanPresenter()

            print(json.dumps({"modules": sorted(sys.modules)}))
            """
        )
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPOSITORY_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        modules = json.loads(completed.stdout)["modules"]
        forbidden = (
            "torch",
            "numpy",
            "PIL",
            "vulkan",
            "win32api",
            "win32gui",
            "win32con",
            "comtypes",
            "AppKit",
            "Metal",
            "Quartz",
        )
        loaded = [p for p in forbidden if any(m == p or m.startswith(f"{p}.") for m in modules)]
        self.assertEqual(loaded, [], f"unexpected eager imports: {loaded}")

    def test_native_win32_window_system_gives_actionable_error_on_non_windows(self) -> None:
        if sys.platform == "win32":
            self.skipTest("non-Windows guard test")
        ws = Win32WindowSystem()
        with self.assertRaises(WindowsBackendUnavailableError) as ctx:
            ws.create_window(640, 480, "Test")
        msg = str(ctx.exception).lower()
        self.assertIn("windows", msg)
        self.assertIn("headless", msg)

    def test_native_presenters_give_actionable_errors_on_non_windows(self) -> None:
        if sys.platform == "win32":
            self.skipTest("non-Windows guard test")
        handle = WindowsWindowHandle(hwnd=1, window_id="win", width=320, height=240, title="Test")
        with self.assertRaises(WindowsBackendUnavailableError) as dxgi_ctx:
            Win32DXGIPresenter().initialize(handle)
        self.assertIn("dxgi", str(dxgi_ctx.exception).lower())

        with self.assertRaises(WindowsBackendUnavailableError) as vk_ctx:
            Win32VulkanPresenter().initialize(handle)
        vk_msg = str(vk_ctx.exception).lower()
        self.assertIn("vulkan", vk_msg)
        self.assertTrue("uv sync --extra vulkan" in vk_msg or "windows" in vk_msg)

    def test_vulkan_presenter_missing_bindings_on_windows_gives_install_hint(self) -> None:
        handle = WindowsWindowHandle(hwnd=1, window_id="win", width=320, height=240, title="Test")
        with (
            patch("luvatrix_core.platform.windows.window_system.sys.platform", "win32"),
            patch.dict("sys.modules", {"vulkan": None}),
        ):
            with self.assertRaises(WindowsBackendUnavailableError) as ctx:
                Win32VulkanPresenter().initialize(handle)
        self.assertIn("uv sync --extra vulkan", str(ctx.exception).lower())

    def test_target_start_without_injected_backend_fails_cleanly_on_non_windows(self) -> None:
        if sys.platform == "win32":
            self.skipTest("non-Windows guard test")
        target = WindowsWindowTarget(width=640, height=480, title="No Win32")
        with self.assertRaises(WindowsBackendUnavailableError):
            target.start()
        self.assertFalse(target.should_close())


class WindowsTargetLifecycleAndMatrixTests(unittest.TestCase):
    def test_conforms_to_render_target_and_enforces_lifecycle(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=96)
        presenter = _FakeWindowsPresenter()
        target = WindowsWindowTarget(
            width=640,
            height=360,
            title="Win Lifecycle",
            window_system=ws,
            presenter=presenter,
        )
        self.assertIsInstance(target, RenderTarget)
        self.assertFalse(target.should_close())
        self.assertEqual(target.backing_scale(), 1.0)

        frame = DisplayFrame(
            revision=1,
            width=640,
            height=360,
            rgba=np.zeros((360, 640, 4), dtype=np.uint8),
        )
        with self.assertRaises(RuntimeError):
            target.present_frame(frame)

        # Idempotent start
        target.start()
        target.start()
        self.assertEqual(len(ws.created_calls), 1)
        self.assertEqual(presenter.init_calls, 1)
        self.assertFalse(target.should_close())

        # Pump and present matrix frame
        target.pump_events()
        self.assertEqual(ws.pump_count, 1)
        target.present_frame(frame)
        self.assertEqual(len(presenter.presents), 1)
        self.assertEqual(presenter.presents[0]["revision"], 1)
        self.assertEqual(presenter.presents[0]["backing_scale"], 1.0)

        # Window close state propagates
        ws.is_open = False
        self.assertTrue(target.should_close())

        # Idempotent stop
        target.stop()
        target.stop()
        self.assertEqual(len(ws.destroyed_handles), 1)
        self.assertEqual(presenter.shutdown_calls, 1)
        self.assertFalse(target.should_close())

        with self.assertRaises(RuntimeError):
            target.present_frame(frame)

    def test_invalid_dimensions_or_backend_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            WindowsWindowTarget(width=0, height=100)
        with self.assertRaises(ValueError):
            WindowsWindowTarget(width=100, height=-5)
        with self.assertRaises(ValueError):
            WindowsWindowTarget(width=100, height=100, backend="metal")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            WindowsWindowTarget(width=100, height=100, presentation_mode="invalid_mode")

    def test_matrix_viewport_transform_only_frame_and_display_runtime_integration(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=144)  # 150% DPI
        presenter = _FakeWindowsPresenter(support_viewport=True)
        target = WindowsWindowTarget(
            width=32,
            height=16,
            window_system=ws,
            presenter=presenter,
        )
        self.assertTrue(target.supports_matrix_viewport())

        matrix = WindowMatrix(height=16, width=32)
        display_runtime = DisplayRuntime(matrix=matrix, target=target)
        target.start()
        try:
            rgba = np.full((16, 32, 4), 120, dtype=np.uint8)
            matrix.submit_write_batch(
                matrix._build_replace_all_batch(rgba) if hasattr(matrix, "_build_replace_all_batch") else _full_replace_batch(rgba)
            )
            tick1 = display_runtime.run_once(timeout=0.0)
            self.assertIsNotNone(tick1)
            self.assertEqual(len(presenter.presents), 1)
            self.assertAlmostEqual(float(presenter.presents[0]["backing_scale"]), 1.5)

            # Direct transform-only DisplayFrame with rgba=None succeeds when viewport-capable
            vp = MatrixViewport(x=4, y=2, width=16, height=8)
            target.present_frame(DisplayFrame(revision=2, width=32, height=16, rgba=None, dirty_rect=(0, 0, 0, 0), viewport=vp))
            self.assertEqual(len(presenter.presents), 2)
            self.assertIsNone(presenter.presents[1]["rgba"])
            self.assertEqual(presenter.presents[1]["viewport"], vp)
        finally:
            target.stop()

    def test_matrix_none_rgba_rejected_when_presenter_lacks_viewport_support(self) -> None:
        ws = _FakeWindowsWindowSystem()
        presenter = _FakeWindowsPresenter(support_viewport=False)
        target = WindowsWindowTarget(width=32, height=16, window_system=ws, presenter=presenter)
        self.assertFalse(target.supports_matrix_viewport())
        target.start()
        try:
            with self.assertRaises(ValueError):
                target.present_frame(DisplayFrame(revision=1, width=32, height=16, rgba=None))
        finally:
            target.stop()


class WindowsDpiAndRetainedSceneTests(unittest.TestCase):
    def test_dpi_scale_updates_dynamically_and_invalidates_retained_cache(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=144)  # 1.5x
        presenter = _FakeWindowsPresenter(support_retained_offset=True)
        target = WindowsWindowTarget(width=100, height=80, window_system=ws, presenter=presenter)
        target.start()
        try:
            self.assertAlmostEqual(target.backing_scale(), 1.5)
            nodes = (
                ClearNode((10, 20, 30, 255)),
                RectNode(10, 10, 20, 20, (255, 0, 0, 255)),
            )
            f1 = SceneFrame(
                revision=1,
                logical_width=100,
                logical_height=80,
                display_width=150,
                display_height=120,
                ts_ns=1,
                nodes=nodes,
                content_offset_x=0.0,
                content_offset_y=0.0,
                retained=True,
            )
            target.present_scene(f1)
            self.assertEqual(len(presenter.presents), 1)
            self.assertFalse(presenter.presents[0]["retained_reuse"])
            self.assertIsNotNone(presenter.presents[0]["rgba"])
            self.assertAlmostEqual(float(presenter.presents[0]["backing_scale"]), 1.5)

            # Scroll retained scene with content_offset only -> transform-only cache hit (no re-upload)
            f2 = SceneFrame(
                revision=2,
                logical_width=100,
                logical_height=80,
                display_width=150,
                display_height=120,
                ts_ns=2,
                nodes=nodes,
                content_offset_x=12.5,
                content_offset_y=34.0,
                retained=True,
            )
            target.present_scene(f2)
            self.assertEqual(len(presenter.presents), 2)
            self.assertTrue(presenter.presents[1]["retained_reuse"])
            self.assertIsNone(presenter.presents[1]["rgba"])
            self.assertEqual(presenter.presents[1]["content_offset"], (12.5, 34.0))

            telemetry = target.consume_telemetry()
            self.assertEqual(telemetry["present_commits"], 2)
            self.assertEqual(telemetry["scene_uploads"], 1)
            self.assertEqual(telemetry["geometry_cache_hits"], 1)

            # Simulate WM_DPICHANGED to 200% (192 DPI) -> backing_scale updates and cache invalidates
            ws.dpi = 192
            target.pump_events()
            self.assertAlmostEqual(target.backing_scale(), 2.0)

            f3 = SceneFrame(
                revision=3,
                logical_width=100,
                logical_height=80,
                display_width=200,
                display_height=160,
                ts_ns=3,
                nodes=nodes,
                content_offset_x=12.5,
                content_offset_y=34.0,
                retained=True,
            )
            target.present_scene(f3)
            self.assertEqual(len(presenter.presents), 3)
            self.assertFalse(presenter.presents[2]["retained_reuse"])
            self.assertIsNotNone(presenter.presents[2]["rgba"])
            self.assertAlmostEqual(float(presenter.presents[2]["backing_scale"]), 2.0)
            self.assertEqual(presenter.presents[2]["rgba"].shape, (160, 200, 4))
        finally:
            target.stop()

    def test_scene_graph_buffer_submit_content_offset_works_with_scene_display_runtime(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=96)
        presenter = _FakeWindowsPresenter(support_retained_offset=True)
        target = WindowsWindowTarget(width=64, height=64, window_system=ws, presenter=presenter)
        scene_buffer = SceneGraphBuffer()
        runtime = SceneDisplayRuntime(scene_buffer=scene_buffer, target=target)

        target.start()
        try:
            scene_buffer.submit(
                SceneFrame(
                    revision=0,
                    logical_width=64,
                    logical_height=64,
                    display_width=64,
                    display_height=64,
                    ts_ns=1,
                    nodes=(ClearNode((0, 0, 0, 255)), RectNode(20, 20, 10, 10, (0, 255, 0, 255))),
                    retained=True,
                )
            )
            tick1 = runtime.run_once(timeout=0.0)
            self.assertIsNotNone(tick1)
            self.assertFalse(presenter.presents[0]["retained_reuse"])

            scene_buffer.submit_content_offset(5.0, 10.0)
            tick2 = runtime.run_once(timeout=0.0)
            self.assertIsNotNone(tick2)
            self.assertTrue(presenter.presents[1]["retained_reuse"])
            self.assertEqual(presenter.presents[1]["content_offset"], (5.0, 10.0))
        finally:
            target.stop()

    def test_fallback_presenter_without_gpu_offset_shifts_rasterized_pixels(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=96)
        presenter = _FakeWindowsPresenter(support_retained_offset=False)
        target = WindowsWindowTarget(width=40, height=40, window_system=ws, presenter=presenter)
        target.start()
        try:
            nodes = (
                ClearNode((0, 0, 0, 255)),
                RectNode(20, 20, 6, 6, (255, 0, 0, 255)),
            )
            target.present_scene(
                SceneFrame(1, 40, 40, 40, 40, 1, nodes, content_offset_x=0.0, content_offset_y=0.0, retained=True)
            )
            target.present_scene(
                SceneFrame(2, 40, 40, 40, 40, 2, nodes, content_offset_x=10.0, content_offset_y=5.0, retained=True)
            )
            img1 = presenter.presents[0]["rgba"]
            img2 = presenter.presents[1]["rgba"]
            self.assertIsNotNone(img1)
            self.assertIsNotNone(img2)
            self.assertFalse(presenter.presents[1]["retained_reuse"])
            # Red rect at (20,20) in frame 1 shifts to (10,15) in frame 2
            self.assertEqual(tuple(int(c) for c in img1[22, 22]), (255, 0, 0, 255))
            self.assertEqual(tuple(int(c) for c in img2[22, 22]), (0, 0, 0, 255))
            self.assertEqual(tuple(int(c) for c in img2[17, 12]), (255, 0, 0, 255))
        finally:
            target.stop()

    def test_retained_cache_invalidates_on_node_change_and_non_retained_always_uploads(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=96)
        presenter = _FakeWindowsPresenter(support_retained_offset=True)
        target = WindowsWindowTarget(width=64, height=64, window_system=ws, presenter=presenter)
        target.start()
        try:
            nodes_a = (ClearNode((0, 0, 0, 255)), RectNode(5, 5, 10, 10, (255, 0, 0, 255)))
            nodes_b = (ClearNode((0, 0, 0, 255)), RectNode(5, 5, 10, 10, (0, 0, 255, 255)))
            target.present_scene(SceneFrame(1, 64, 64, 64, 64, 1, nodes_a, content_offset_x=4.0, retained=True))
            target.present_scene(SceneFrame(2, 64, 64, 64, 64, 2, nodes_a, content_offset_x=12.0, retained=True))
            target.present_scene(SceneFrame(3, 64, 64, 64, 64, 3, nodes_b, content_offset_x=12.0, retained=True))
            target.present_scene(SceneFrame(4, 64, 64, 64, 64, 4, nodes_b, content_offset_x=12.0, retained=False))

            self.assertFalse(presenter.presents[0]["retained_reuse"])
            self.assertTrue(presenter.presents[1]["retained_reuse"])
            self.assertFalse(presenter.presents[2]["retained_reuse"])
            self.assertFalse(presenter.presents[3]["retained_reuse"])
            self.assertIsNotNone(presenter.presents[2]["rgba"])
            self.assertIsNotNone(presenter.presents[3]["rgba"])
            telemetry = target.consume_telemetry()
            self.assertEqual(telemetry["scene_uploads"], 3)
            self.assertEqual(telemetry["geometry_cache_hits"], 1)
        finally:
            target.stop()

    def test_unified_runtime_runs_hello_world_with_windows_target_bundle(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=144)
        presenter = _FakeWindowsPresenter(support_retained_offset=True)
        bundle = create_windows_target(
            width=320,
            height=200,
            title="Hello Win",
            window_system=ws,
            presenter=presenter,
        )
        runtime = UnifiedRuntime(
            matrix=WindowMatrix(height=200, width=320),
            target=bundle.target,
            scene_target=bundle.scene_target,
            hdi=HDIThread(
                source=bundle.hdi_source,
                window_active_provider=bundle.active_provider,
                window_geometry_provider=bundle.window_geometry_provider,
                target_extent_provider=lambda: (320.0, 200.0),
                background_poll=False,
            ),
            sensor_manager=SensorManagerThread(providers={}),
            capability_decider=lambda _cap: True,
            active_provider=bundle.active_provider,
            render_mode="scene",
            host_os="windows",
        )
        result = runtime.run_app(
            REPOSITORY_ROOT / "examples" / "hello_world",
            max_ticks=2,
            target_fps=60,
            on_targets_started=bundle.on_targets_started,
        )
        self.assertEqual(result.ticks_run, 2)
        self.assertGreaterEqual(result.frames_presented, 1)
        self.assertGreaterEqual(len(presenter.presents), 1)
        self.assertAlmostEqual(float(presenter.presents[0]["backing_scale"]), 1.5)
        self.assertEqual(presenter.shutdown_calls, 1)
        self.assertEqual(len(ws.destroyed_handles), 1)


class WindowsHDINormalizationAndCapabilityGatingTests(unittest.TestCase):
    def test_win32_event_normalization_and_dpi_scaling(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=192)  # 2.0x scaling
        handle = ws.create_window(400, 300, "HDI")
        raw_backend = _FakeRawInputBackend()
        raw_backend.events.extend(
            [
                {"msg": "WM_KEYDOWN", "vk_code": 0x41, "scan_code": 30},  # 'a'
                {"msg": "WM_KEYUP", "vk_code": 0x41, "scan_code": 30},
                {"msg": "WM_MOUSEMOVE", "x": 200, "y": 100, "buttons_mask": 0},
                {"msg": "WM_MOUSEMOVE", "x": 200, "y": 100, "buttons_mask": 0},  # duplicate -> deduped
                {"msg": "WM_LBUTTONDOWN", "x": 240, "y": 120, "click_count": 1},
                {"msg": "WM_LBUTTONUP", "x": 240, "y": 120, "click_count": 1},
                {"msg": "WM_MOUSEWHEEL", "x": 240, "y": 120, "wheel_delta": 120},
                {"msg": "WM_MOUSEWHEEL", "x": 240, "y": 120, "wheel_delta": 120},  # coalesced
                {"msg": "WM_POINTERDOWN", "touch_id": 7, "x": 100, "y": 60, "pressure": 0.75},
            ]
        )

        source = WindowsWindowHDISource(handle, window_system=ws, raw_backend=raw_backend)
        events = source.poll(window_active=True, ts_ns=1000)

        # Expect: key_down, key_up, 1 pointer_move (deduped), click down, click up, 1 coalesced scroll, 1 touch
        self.assertEqual(len(events), 7)

        self.assertEqual((events[0].device, events[0].event_type, events[0].status), ("keyboard", "key_down", "OK"))
        self.assertEqual(events[0].payload["key"], "a")
        self.assertEqual(events[0].payload["code"], 0x41)

        self.assertEqual((events[1].device, events[1].event_type, events[1].status), ("keyboard", "key_up", "OK"))
        self.assertEqual(events[1].payload["key"], "a")

        # 200/2.0 = 100.0, 100/2.0 = 50.0
        self.assertEqual((events[2].device, events[2].event_type), ("mouse", "pointer_move"))
        self.assertAlmostEqual(float(events[2].payload["x"]), 100.0)
        self.assertAlmostEqual(float(events[2].payload["y"]), 50.0)

        # 240/2.0 = 120.0, 120/2.0 = 60.0
        self.assertEqual((events[3].device, events[3].event_type), ("mouse", "click"))
        self.assertEqual(events[3].payload["button"], 0)
        self.assertEqual(events[3].payload["phase"], "down")
        self.assertAlmostEqual(float(events[3].payload["x"]), 120.0)
        self.assertAlmostEqual(float(events[3].payload["y"]), 60.0)

        self.assertEqual(events[4].payload["phase"], "up")

        # Coalesced scroll: two +120 wheel notches -> summed
        self.assertEqual((events[5].device, events[5].event_type), ("mouse", "scroll"))
        self.assertEqual(events[5].payload["coalesced_count"], 2)
        self.assertEqual(events[5].payload["coalesce_mode"], "sum")
        self.assertGreater(float(events[5].payload["delta_y"]), 0.0)

        # Touch: 100/2.0 = 50.0, 60/2.0 = 30.0
        self.assertEqual((events[6].device, events[6].event_type), ("touch", "touch"))
        self.assertEqual(events[6].payload["touch_id"], 7)
        self.assertEqual(events[6].payload["phase"], "down")
        self.assertAlmostEqual(float(events[6].payload["x"]), 50.0)
        self.assertAlmostEqual(float(events[6].payload["y"]), 30.0)

        source.close()
        self.assertTrue(raw_backend.closed)

    def test_inactive_window_suppresses_and_discards_background_events(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=96)
        handle = ws.create_window(400, 300, "Inactive")
        ws.queued_events.append({"msg": "WM_KEYDOWN", "vk_code": 0x42})
        source = WindowsWindowHDISource(handle, window_system=ws)

        # Inactive poll suppresses and discards queued events
        self.assertEqual(source.poll(window_active=False, ts_ns=100), [])
        # Reactivation must not replay stale events captured while inactive
        self.assertEqual(source.poll(window_active=True, ts_ns=200), [])

    def test_source_level_capability_gating_and_dynamic_revocation(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=96)
        handle = ws.create_window(400, 300, "Gated")
        caps: set[str] = {"hdi.keyboard"}
        source = WindowsWindowHDISource(
            handle,
            window_system=ws,
            granted_capabilities=lambda: caps,
        )

        ws.queued_events.extend(
            [
                {"msg": "WM_KEYDOWN", "vk_code": 0x0D},  # Enter
                {"msg": "WM_LBUTTONDOWN", "x": 50, "y": 50},
                {"msg": "WM_POINTERDOWN", "touch_id": 1, "x": 20, "y": 20},
            ]
        )
        events = source.poll(window_active=True, ts_ns=500)
        self.assertEqual(len(events), 3)

        self.assertEqual(events[0].device, "keyboard")
        self.assertEqual(events[0].status, "OK")
        self.assertEqual(events[0].payload["key"], "Enter")

        self.assertEqual(events[1].device, "mouse")
        self.assertEqual(events[1].status, "DENIED")
        self.assertIsNone(events[1].payload)

        self.assertEqual(events[2].device, "touch")
        self.assertEqual(events[2].status, "DENIED")
        self.assertIsNone(events[2].payload)

        # Dynamic revocation of hdi.keyboard
        caps.clear()
        ws.queued_events.append({"msg": "WM_KEYUP", "vk_code": 0x0D})
        revoked_events = source.poll(window_active=True, ts_ns=600)
        self.assertEqual(len(revoked_events), 1)
        self.assertEqual(revoked_events[0].status, "DENIED")
        self.assertIsNone(revoked_events[0].payload)

    def test_end_to_end_hdi_thread_and_app_context_capability_gating_parity(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=144)  # 1.5x DPI
        presenter = _FakeWindowsPresenter()
        bundle = create_windows_target(
            width=400,
            height=300,
            title="E2E HDI",
            window_system=ws,
            presenter=presenter,
        )
        self.assertIsInstance(bundle, WindowsTargetBundle)

        # Safe to poll before start
        self.assertEqual(bundle.hdi_source.poll(window_active=True, ts_ns=1), [])

        bundle.target.start()
        bundle.on_targets_started()
        try:
            hdi = HDIThread(
                source=bundle.hdi_source,
                window_active_provider=bundle.active_provider,
                window_geometry_provider=bundle.window_geometry_provider,
                target_extent_provider=lambda: (400.0, 300.0),
                background_poll=False,
            )
            hdi.start()
            ctx = AppContext(
                matrix=WindowMatrix(height=300, width=400),
                hdi=hdi,
                sensor_manager=SensorManagerThread(providers={}),
                granted_capabilities={"window.write", "hdi.keyboard", "hdi.mouse"},
            )

            ws.queued_events.extend(
                [
                    {"msg": "WM_KEYDOWN", "vk_code": 0x41},  # 'a' -> granted
                    {"msg": "WM_LBUTTONDOWN", "x": 300, "y": 150},  # logical (200, 100) -> granted
                    {"msg": "WM_POINTERDOWN", "touch_id": 3, "x": 90, "y": 45},  # touch -> DENIED by AppContext
                ]
            )
            hdi.collect_once()
            polled = ctx.poll_hdi_events(max_events=16)

            self.assertEqual(len(polled), 3)
            # Keyboard normalized by HDIThread to press/down and allowed
            self.assertEqual((polled[0].device, polled[0].event_type, polled[0].status), ("keyboard", "press", "OK"))
            self.assertEqual(polled[0].payload["key"], "a")
            self.assertEqual(polled[0].payload["phase"], "down")

            # Mouse click scaled by 1.5x DPI to logical (200, 100) and allowed
            self.assertEqual((polled[1].device, polled[1].event_type, polled[1].status), ("mouse", "click", "OK"))
            self.assertAlmostEqual(float(polled[1].payload["x"]), 200.0, places=1)
            self.assertAlmostEqual(float(polled[1].payload["y"]), 100.0, places=1)

            # Touch normalized by HDIThread then denied by AppContext._gate_hdi_event
            self.assertEqual((polled[2].device, polled[2].status), ("touch", "DENIED"))
            self.assertIsNone(polled[2].payload)
        finally:
            bundle.target.stop()

    def test_native_control_gated_hdi_source_integration(self) -> None:
        ws = _FakeWindowsWindowSystem(dpi=96)
        presenter = _FakeWindowsPresenter()
        gate = _FakeNativeInputGate(suppress_kb=True, consumed_rect=(10.0, 10.0, 100.0, 30.0))
        bundle = create_windows_target(
            width=400,
            height=300,
            window_system=ws,
            presenter=presenter,
            native_input_gate=gate,
        )
        self.assertIsInstance(bundle.hdi_source, GatedHDIEventSource)
        bundle.target.start()
        bundle.on_targets_started()
        try:
            ws.queued_events.extend(
                [
                    {"msg": "WM_KEYDOWN", "vk_code": 0x41},  # suppressed by gate
                    {"msg": "WM_LBUTTONDOWN", "x": 50, "y": 20},  # inside native control -> consumed
                    {"msg": "WM_MOUSEMOVE", "x": 50, "y": 20},  # hover always passes
                    {"msg": "WM_LBUTTONDOWN", "x": 200, "y": 200},  # outside native control -> passes
                ]
            )
            events = bundle.hdi_source.poll(window_active=True, ts_ns=999)
            self.assertEqual([(e.device, e.event_type) for e in events], [("mouse", "pointer_move"), ("mouse", "click")])
            self.assertAlmostEqual(float(events[1].payload["x"]), 200.0)
        finally:
            bundle.target.stop()


def _full_replace_batch(rgba: np.ndarray):
    from luvatrix_core.core.window_matrix import FullRewrite, WriteBatch

    return WriteBatch(operations=[FullRewrite(rgba)])


if __name__ == "__main__":
    unittest.main()
