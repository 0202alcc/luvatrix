from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import py_compile
import tempfile
import unittest

import torch

from luvatrix_ui.component_schema import CoordinatePoint, DisplayableArea
from luvatrix_ui.controls.svg_component import SVGComponent
from luvatrix_ui.controls.svg_renderer import SVGRenderBatch
from luvatrix_ui.text.component import TextComponent
from luvatrix_ui.text.renderer import TextLayoutMetrics, TextMeasureRequest, TextRenderBatch, TextSizeSpec

from luvatrix_core.core.app_runtime import (
    APP_PROTOCOL_VERSION,
    AppRuntime,
    read_app_display_config,
)
from luvatrix_core.core.hdi_thread import HDIEvent, HDIThread
from luvatrix_core.core.sensor_manager import SensorManagerThread, SensorSample
from luvatrix_core.core.window_matrix import FullRewrite, WindowMatrix, WriteBatch


@dataclass
class _LifecycleRecorder:
    init_called: bool = False
    loop_calls: int = 0
    stop_called: bool = False
    saw_sensor_status: str | None = None
    saw_hdi_count: int | None = None

    def init(self, ctx) -> None:
        self.init_called = True
        ctx.submit_write_batch(
            WriteBatch([FullRewrite(torch.zeros((1, 1, 4), dtype=torch.uint8))])
        )

    def loop(self, ctx, dt: float) -> None:
        self.loop_calls += 1
        self.saw_hdi_count = len(ctx.poll_hdi_events(16))
        self.saw_sensor_status = ctx.read_sensor("thermal.temperature").status

    def stop(self, ctx) -> None:
        self.stop_called = True


class _LifecycleRaisesInLoop(_LifecycleRecorder):
    def loop(self, ctx, dt: float) -> None:
        super().loop(ctx, dt)
        raise RuntimeError("boom")


class _FakeHDI:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    def poll_events(self, max_events: int) -> list[HDIEvent]:
        return [
            HDIEvent(1, 1, "w", "keyboard", "key_down", "OK", {"key": "a"}),
            HDIEvent(2, 2, "w", "mouse", "pointer_move", "OK", {"x": 0.0, "y": 0.0}),
        ]


class _FakeSensor:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    def read_sensor(self, sensor_type: str) -> SensorSample:
        return SensorSample(
            sample_id=1,
            ts_ns=1,
            sensor_type=sensor_type,
            status="OK",
            value=42,
            unit="u",
        )


class _CameraMetadataSensor:
    def read_sensor(self, sensor_type: str) -> SensorSample:
        return SensorSample(
            sample_id=1,
            ts_ns=1,
            sensor_type=sensor_type,
            status="OK",
            value={"available": True, "device_count": 2, "default_present": True, "raw_name": "internal"},
            unit="metadata",
        )


class _FakeUIRenderer:
    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.started_display: DisplayableArea | None = None
        self.clear_color: tuple[int, int, int, int] | None = None
        self.measure_requests: list[TextMeasureRequest] = []
        self.batches: list[TextRenderBatch] = []
        self.svg_batches: list[SVGRenderBatch] = []

    def begin_frame(self, display: DisplayableArea, clear_color: tuple[int, int, int, int]) -> None:
        self.started_display = display
        self.clear_color = clear_color

    def measure_text(self, request: TextMeasureRequest) -> TextLayoutMetrics:
        self.measure_requests.append(request)
        return TextLayoutMetrics(
            width_px=float(len(request.text)) * request.font_size_px * 0.5,
            height_px=request.font_size_px,
            baseline_px=request.font_size_px * 0.8,
        )

    def draw_text_batch(self, batch: TextRenderBatch) -> None:
        self.batches.append(batch)

    def draw_svg_batch(self, batch: SVGRenderBatch) -> None:
        self.svg_batches.append(batch)

    def end_frame(self) -> torch.Tensor:
        return torch.zeros((self.height, self.width, 4), dtype=torch.uint8)


class AppRuntimeTests(unittest.TestCase):
    def test_app_context_reports_first_presented_frame_from_runtime_telemetry(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        frames_presented = 0
        ctx = AppContext(
            matrix=WindowMatrix(1, 1),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
            runtime_telemetry_provider=lambda: {"frames_presented": frames_presented},
        )

        self.assertFalse(ctx.has_presented_frame())
        frames_presented = 1
        self.assertTrue(ctx.has_presented_frame())

    def test_app_runtime_loads_sourceless_bytecode_entrypoint(self) -> None:
        from luvatrix_core.core.app_runtime import AppRuntime

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            source = app_dir / "app_main.py"
            source.write_text(
                "class App:\n"
                "    def init(self, ctx): pass\n"
                "    def loop(self, ctx, dt): pass\n"
                "    def stop(self, ctx): pass\n"
                "def create(): return App()\n",
                encoding="utf-8",
            )
            py_compile.compile(str(source), cfile=str(app_dir / "app_main.pyc"), doraise=True)
            source.unlink()
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=_FakeHDI(),  # type: ignore[arg-type]
                sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            )

            lifecycle = runtime.load_lifecycle(app_dir, "app_main:create")

            self.assertTrue(callable(lifecycle.init))
            self.assertTrue(callable(lifecycle.loop))
            self.assertTrue(callable(lifecycle.stop))

    def test_manifest_parses_platform_support_and_variants(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "x"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'platform_support = ["macos", "linux"]',
                        "required_capabilities = []",
                        "optional_capabilities = []",
                        "",
                        "[[variants]]",
                        'id = "mac-arm64"',
                        'os = ["macos"]',
                        'arch = ["arm64"]',
                        'module_root = "variants/macos_arm64"',
                    ]
                )
            )
            (root / "app_main.py").write_text("def create():\n    return object()\n")
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=SensorManagerThread(providers={}),
            )
            manifest = runtime.load_manifest(root)
            self.assertEqual(manifest.platform_support, ["macos", "linux"])
            self.assertEqual(len(manifest.variants), 1)
            self.assertEqual(manifest.variants[0].variant_id, "mac-arm64")
            self.assertEqual(manifest.runtime_kind, "python_inproc")
            self.assertEqual(manifest.runtime_transport, "stdio_jsonl")
            self.assertEqual(manifest.process_command, [])

    def test_manifest_parses_v2_process_runtime_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "x"',
                        'protocol_version = "2"',
                        'entrypoint = "app_main:create"',
                        "required_capabilities = []",
                        "optional_capabilities = []",
                        "",
                        "[runtime]",
                        'kind = "process"',
                        'transport = "stdio_jsonl"',
                        'command = ["python", "-u", "worker.py"]',
                    ]
                )
            )
            (root / "app_main.py").write_text("def create():\n    return object()\n")
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=SensorManagerThread(providers={}),
            )
            manifest = runtime.load_manifest(root)
            self.assertEqual(manifest.runtime_kind, "process")
            self.assertEqual(manifest.runtime_transport, "stdio_jsonl")
            self.assertEqual(manifest.process_command, ["python", "-u", "worker.py"])

    def test_read_app_display_config_reads_title_and_icon(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "x"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = []',
                        'optional_capabilities = []',
                        "[display]",
                        'native_width = 200',
                        'native_height = 100',
                        'bar_color_rgba = [10, 20, 30, 40]',
                        'title = "Custom App"',
                        'icon = "assets/app_icon.png"',
                    ]
                )
            )
            native_w, native_h, bar_color, title, icon = read_app_display_config(root)
            self.assertEqual(native_w, 200)
            self.assertEqual(native_h, 100)
            self.assertEqual(bar_color, (10, 20, 30, 40))
            self.assertEqual(title, "Custom App")
            self.assertEqual(icon, "assets/app_icon.png")

    def test_manifest_loads_display_title_and_icon(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "x"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = []',
                        'optional_capabilities = []',
                        "[display]",
                        'native_width = 200',
                        'native_height = 100',
                        'bar_color_rgba = [10, 20, 30, 40]',
                        'title = "Custom App"',
                        'icon = "assets/app_icon.png"',
                    ]
                )
            )
            (root / "app_main.py").write_text("def create():\n    return object()\n")
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=SensorManagerThread(providers={}),
            )
            manifest = runtime.load_manifest(root)
            self.assertEqual(manifest.display_title, "Custom App")
            self.assertEqual(manifest.display_icon, "assets/app_icon.png")

    def test_manifest_parses_v2_process_runtime_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "x"',
                        'protocol_version = "2"',
                        'entrypoint = "app_main:create"',
                        "required_capabilities = []",
                        "optional_capabilities = []",
                        "",
                        "[runtime]",
                        'kind = "process"',
                    ]
                )
            )
            (root / "app_main.py").write_text("def create():\n    return object()\n")
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=SensorManagerThread(providers={}),
            )
            with self.assertRaises(ValueError):
                runtime.load_manifest(root)

    def test_resolve_variant_picks_host_match_with_arch_priority(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "x"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'platform_support = ["macos"]',
                        "required_capabilities = []",
                        "optional_capabilities = []",
                        "",
                        "[[variants]]",
                        'id = "mac-any"',
                        'os = ["macos"]',
                        "",
                        "[[variants]]",
                        'id = "mac-arm64"',
                        'os = ["macos"]',
                        'arch = ["arm64"]',
                        'module_root = "variants/macos_arm64"',
                        'entrypoint = "variant_main:create"',
                    ]
                )
            )
            (root / "app_main.py").write_text("def create():\n    return object()\n")
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=SensorManagerThread(providers={}),
                host_os="macos",
                host_arch="arm64",
            )
            manifest = runtime.load_manifest(root)
            resolved = runtime.resolve_variant(root, manifest)
            self.assertEqual(resolved.variant_id, "mac-arm64")
            self.assertEqual(resolved.entrypoint, "variant_main:create")
            self.assertEqual(resolved.module_dir, (root / "variants/macos_arm64").resolve())

    def test_resolve_variant_rejects_unsupported_platform(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "x"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'platform_support = ["linux"]',
                        "required_capabilities = []",
                        "optional_capabilities = []",
                    ]
                )
            )
            (root / "app_main.py").write_text("def create():\n    return object()\n")
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=SensorManagerThread(providers={}),
                host_os="macos",
                host_arch="arm64",
            )
            manifest = runtime.load_manifest(root)
            with self.assertRaises(RuntimeError):
                runtime.resolve_variant(root, manifest)

    def test_variant_module_root_cannot_escape_app_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "x"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        "required_capabilities = []",
                        "optional_capabilities = []",
                        "",
                        "[[variants]]",
                        'id = "bad"',
                        'os = ["macos"]',
                        'module_root = "../escape"',
                    ]
                )
            )
            (root / "app_main.py").write_text("def create():\n    return object()\n")
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=SensorManagerThread(providers={}),
                host_os="macos",
                host_arch="arm64",
            )
            manifest = runtime.load_manifest(root)
            with self.assertRaises(ValueError):
                runtime.resolve_variant(root, manifest)

    def test_app_context_hdi_events_denied_without_device_capability(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        ctx = AppContext(
            matrix=WindowMatrix(1, 1),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write", "hdi.mouse"},
        )
        events = ctx.poll_hdi_events(8)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].device, "keyboard")
        self.assertEqual(events[0].status, "DENIED")
        self.assertIsNone(events[0].payload)
        self.assertEqual(events[1].device, "mouse")
        self.assertEqual(events[1].status, "OK")

    def test_app_context_hdi_coordinates_can_be_requested_in_custom_frame(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        ctx = AppContext(
            matrix=WindowMatrix(100, 100),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write", "hdi.mouse", "hdi.keyboard"},
        )
        ctx.set_default_coordinate_frame("cartesian_bl")
        events = ctx.poll_hdi_events(8)
        mouse = [e for e in events if e.device == "mouse"][0]
        assert isinstance(mouse.payload, dict)
        self.assertEqual(mouse.payload["x"], 0.0)
        self.assertEqual(mouse.payload["y"], 99.0)

    def test_app_context_render_coordinate_helpers(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        ctx = AppContext(
            matrix=WindowMatrix(10, 10),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
        )
        ctx.set_default_coordinate_frame("cartesian_bl")
        rx, ry = ctx.to_render_coords(0.0, 0.0)
        self.assertEqual((rx, ry), (0.0, 9.0))
        fx, fy = ctx.from_render_coords(0.0, 9.0)
        self.assertEqual((fx, fy), (0.0, 0.0))

    def test_app_context_ui_frame_compiles_text_components_to_matrix_write(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        matrix = WindowMatrix(20, 30)
        renderer = _FakeUIRenderer(width=30, height=20)
        ctx = AppContext(
            matrix=matrix,
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
        )

        component = TextComponent(
            component_id="title",
            text="Hello",
            position=CoordinatePoint(2.0, 3.0, "screen_tl"),
        )
        ctx.begin_ui_frame(renderer)
        ctx.mount_component(component)
        event = ctx.finalize_ui_frame()

        self.assertEqual(event.revision, 1)
        self.assertEqual(matrix.revision, 1)
        self.assertEqual(len(renderer.batches), 1)
        self.assertEqual(len(renderer.batches[0].commands), 1)
        self.assertEqual(renderer.batches[0].commands[0].text, "Hello")
        self.assertEqual(renderer.batches[0].commands[0].font.family, "Comic Mono")

    def test_app_context_ui_frame_uses_displayable_area_for_ratio_sizing(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        renderer = _FakeUIRenderer(width=50, height=40)
        ctx = AppContext(
            matrix=WindowMatrix(40, 50),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
        )
        component = TextComponent(
            component_id="status",
            text="ratio",
            size=TextSizeSpec(unit="ratio_display_height", value=0.25),
        )
        ctx.begin_ui_frame(renderer, content_width_px=24, content_height_px=12)
        ctx.mount_component(component)
        ctx.finalize_ui_frame()

        self.assertIsNotNone(renderer.started_display)
        assert renderer.started_display is not None
        self.assertEqual(renderer.started_display.content_width_px, 24.0)
        self.assertEqual(renderer.started_display.content_height_px, 12.0)
        self.assertEqual(renderer.measure_requests[-1].font_size_px, 3.0)

    def test_app_context_ui_frame_requires_begin(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        ctx = AppContext(
            matrix=WindowMatrix(5, 5),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
        )
        with self.assertRaises(RuntimeError):
            ctx.mount_component(TextComponent(component_id="x", text="x"))
        with self.assertRaises(RuntimeError):
            ctx.finalize_ui_frame()

    def test_app_context_ui_frame_compiles_svg_components_with_explicit_size(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        renderer = _FakeUIRenderer(width=64, height=64)
        ctx = AppContext(
            matrix=WindowMatrix(64, 64),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
        )
        svg = SVGComponent(
            component_id="logo",
            svg_markup="""<svg width="8" height="8"><rect x="0" y="0" width="8" height="8" fill="#ff0000"/></svg>""",
            position=CoordinatePoint(5.0, 7.0, "screen_tl"),
            width=48.0,
            height=20.0,
        )
        ctx.begin_ui_frame(renderer)
        ctx.mount_component(svg)
        ctx.finalize_ui_frame()

        self.assertEqual(len(renderer.svg_batches), 1)
        self.assertEqual(len(renderer.svg_batches[0].commands), 1)
        cmd = renderer.svg_batches[0].commands[0]
        self.assertEqual(cmd.component_id, "logo")
        self.assertEqual((cmd.width, cmd.height), (48.0, 20.0))

    def test_app_context_ui_frame_can_shift_then_patch_dirty_rects(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        matrix = WindowMatrix(2, 3)
        base = torch.tensor(
            [
                [[1, 0, 0, 255], [2, 0, 0, 255], [3, 0, 0, 255]],
                [[4, 0, 0, 255], [5, 0, 0, 255], [6, 0, 0, 255]],
            ],
            dtype=torch.uint8,
        )
        matrix.submit_write_batch(WriteBatch([FullRewrite(base)]))
        renderer = _FakeUIRenderer(width=3, height=2)
        ctx = AppContext(
            matrix=matrix,
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
        )
        ctx.begin_ui_frame(renderer, dirty_rects=[(2, 0, 1, 2)], scroll_shift=(-1, 0))
        ctx.finalize_ui_frame()
        snap = matrix.read_snapshot()
        self.assertEqual(snap[0, :, 0].tolist(), [2, 3, 0])
        self.assertEqual(snap[1, :, 0].tolist(), [5, 6, 0])
        telemetry = ctx.consume_ui_copy_telemetry()
        self.assertGreaterEqual(int(telemetry.get("copy_count", 0)), 1)
        self.assertGreaterEqual(int(telemetry.get("copy_bytes", 0)), 8)
        self.assertGreaterEqual(int(telemetry.get("ui_pack_ns", 0)), 0)
        self.assertGreaterEqual(int(telemetry.get("matrix_stage_clone_ns", 0)), 0)

    def test_app_context_sensor_denied_without_sensor_capability(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        ctx = AppContext(
            matrix=WindowMatrix(1, 1),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
        )
        sample = ctx.read_sensor("thermal.temperature")
        self.assertEqual(sample.status, "DENIED")
        self.assertIsNone(sample.value)

    def test_app_context_sensor_rate_limit_blocks_abusive_reads(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        ctx = AppContext(
            matrix=WindowMatrix(1, 1),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write", "sensor.thermal"},
            sensor_read_min_interval_s=5.0,
        )
        first = ctx.read_sensor("thermal.temperature")
        second = ctx.read_sensor("thermal.temperature")
        self.assertEqual(first.status, "OK")
        self.assertEqual(second.status, "DENIED")

    def test_app_context_camera_sensor_requires_capability_and_sanitizes(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        denied_ctx = AppContext(
            matrix=WindowMatrix(1, 1),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_CameraMetadataSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
        )
        denied = denied_ctx.read_sensor("camera.device")
        self.assertEqual(denied.status, "DENIED")
        self.assertIsNone(denied.value)

        allowed_ctx = AppContext(
            matrix=WindowMatrix(1, 1),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_CameraMetadataSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write", "sensor.camera"},
            sensor_read_min_interval_s=0.0,
        )
        allowed = allowed_ctx.read_sensor("camera.device")
        self.assertEqual(allowed.status, "OK")
        assert isinstance(allowed.value, dict)
        self.assertEqual(
            allowed.value,
            {"available": True, "device_count": 2, "default_present": True},
        )

    def test_app_context_camera_sensor_preserves_android_inventory(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        class _AndroidCameraSensor:
            def read_sensor(self, sensor_type: str) -> SensorSample:
                return SensorSample(
                    sample_id=1,
                    ts_ns=1,
                    sensor_type=sensor_type,
                    status="OK",
                    value={
                        "camera_id": "0",
                        "primary_camera_id": "0",
                        "active_camera_ids": ["0"],
                        "dual_supported": False,
                        "inventory": {
                            "probe_summary": {
                                "public_108mp_verdict": "no_complete",
                                "probe_status": "complete",
                            },
                            "cameras": [
                                {
                                    "camera_id": "0",
                                    "facing": "back",
                                    "resolution_probe": {
                                        "public_108mp_candidate": False,
                                    },
                                },
                            ]
                        },
                        "raw_capture": {
                            "status": "saved",
                            "raw_supported": True,
                            "width": 4000,
                            "height": 3000,
                            "last_dng_path": "/data/user/0/com.luvatrix.app/files/raw/camera_raw_1.dng",
                        },
                        "raw_controls": {
                            "mode": "manual",
                            "requested_iso": 800,
                        },
                        "preview_controls": {
                            "mode": "manual",
                            "requested_iso": 800,
                            "actual_iso": 790,
                        },
                        "preview_quality": "max",
                        "preview_target_mode": "raw",
                        "preview_pipeline_mode": "rawish",
                        "preview_pipeline": {
                            "mode": "rawish",
                            "manual_preview": True,
                        },
                        "preview_renderer": "cpu_yuv",
                        "preview_gpu_ready": False,
                        "private_preview": {
                            "status": "fallback",
                            "width": 1920,
                            "height": 1080,
                        },
                        "gpu_preview": {
                            "status": "fallback",
                            "imports": 1,
                            "draws": 0,
                            "failures": 0,
                        },
                        "session_targets": ["private_preview", "yuv_cache", "raw_sensor"],
                        "raw_name": "internal",
                    },
                    unit="metadata",
                )

        ctx = AppContext(
            matrix=WindowMatrix(1, 1),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_AndroidCameraSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write", "sensor.camera"},
            sensor_read_min_interval_s=0.0,
        )

        sample = ctx.read_sensor("camera.device")

        assert isinstance(sample.value, dict)
        self.assertEqual(sample.value["camera_id"], "0")
        self.assertEqual(sample.value["active_camera_ids"], ["0"])
        self.assertEqual(
            sample.value["raw_capture"],
            {
                "status": "saved",
                "raw_supported": True,
                "width": 4000,
                "height": 3000,
                "last_dng_path": "/data/user/0/com.luvatrix.app/files/raw/camera_raw_1.dng",
            },
        )
        self.assertEqual(sample.value["raw_controls"], {"mode": "manual", "requested_iso": 800})
        self.assertEqual(sample.value["preview_controls"], {"mode": "manual", "requested_iso": 800, "actual_iso": 790})
        self.assertEqual(sample.value["preview_quality"], "max")
        self.assertEqual(sample.value["preview_target_mode"], "raw")
        self.assertEqual(sample.value["preview_pipeline_mode"], "rawish")
        self.assertEqual(sample.value["preview_pipeline"], {"mode": "rawish", "manual_preview": True})
        self.assertEqual(sample.value["preview_renderer"], "cpu_yuv")
        self.assertFalse(sample.value["preview_gpu_ready"])
        self.assertEqual(sample.value["private_preview"], {"status": "fallback", "width": 1920, "height": 1080})
        self.assertEqual(sample.value["gpu_preview"], {"status": "fallback", "imports": 1, "draws": 0, "failures": 0})
        self.assertEqual(sample.value["session_targets"], ["private_preview", "yuv_cache", "raw_sensor"])
        self.assertEqual(
            sample.value["inventory"],
            {
                "probe_summary": {
                    "public_108mp_verdict": "no_complete",
                    "probe_status": "complete",
                },
                "cameras": [
                    {
                        "camera_id": "0",
                        "facing": "back",
                        "resolution_probe": {
                            "public_108mp_candidate": False,
                        },
                    }
                ],
            },
        )
        self.assertNotIn("raw_name", sample.value)

    def test_app_context_display_refresh_sensor_preserves_android_telemetry(self) -> None:
        from luvatrix_core.core.app_runtime import AppContext

        class _AndroidDisplaySensor:
            def read_sensor(self, sensor_type: str) -> SensorSample:
                return SensorSample(
                    sample_id=1,
                    ts_ns=1,
                    sensor_type=sensor_type,
                    status="OK",
                    value={
                        "supported_modes": [{"refresh_hz": 60.0}, {"refresh_hz": 120.0}],
                        "requested_refresh_hz": 120.0,
                        "selected_mode_id": 7,
                        "actual_refresh_hz": 60.0,
                        "surface_frame_rate_hz": 120.0,
                        "honored": False,
                        "camera_active": True,
                        "last_error": "",
                        "raw_name": "internal",
                    },
                    unit="metadata",
                )

        ctx = AppContext(
            matrix=WindowMatrix(1, 1),
            hdi=_FakeHDI(),  # type: ignore[arg-type]
            sensor_manager=_AndroidDisplaySensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write", "sensor.display"},
            sensor_read_min_interval_s=0.0,
        )

        sample = ctx.read_sensor("display.refresh")

        assert isinstance(sample.value, dict)
        self.assertEqual(sample.value["requested_refresh_hz"], 120.0)
        self.assertEqual(sample.value["selected_mode_id"], 7)
        self.assertFalse(sample.value["honored"])
        self.assertNotIn("raw_name", sample.value)

    def test_manifest_protocol_mismatch_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "x"',
                        'protocol_version = "999"',
                        'entrypoint = "app_main:create"',
                        "required_capabilities = []",
                        "optional_capabilities = []",
                    ]
                )
            )
            (root / "app_main.py").write_text("def create():\n    return object()\n")
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=SensorManagerThread(providers={}),
            )
            with self.assertRaises(ValueError):
                runtime.load_manifest(root)

    def test_manifest_runtime_protocol_bounds_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "x"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'min_runtime_protocol_version = "4"',
                        "required_capabilities = []",
                        "optional_capabilities = []",
                    ]
                )
            )
            (root / "app_main.py").write_text("def create():\n    return object()\n")
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=SensorManagerThread(providers={}),
            )
            with self.assertRaises(ValueError):
                runtime.load_manifest(root)

    def test_required_capability_denial_fails_fast(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app_files(root, lifecycle_expr="_LifecycleRecorder()")
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=_FakeHDI(),  # type: ignore[arg-type]
                sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
                capability_decider=lambda capability: capability != "window.write",
            )
            with self.assertRaises(PermissionError):
                runtime.run(root, max_ticks=1)

    def test_capability_audit_logger_receives_decisions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app_files(root, lifecycle_expr="_LifecycleRecorder()")
            events: list[dict[str, object]] = []
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=_FakeHDI(),  # type: ignore[arg-type]
                sensor_manager=_FakeSensor(),  # type: ignore[arg-type]
                capability_decider=lambda capability: capability != "sensor.thermal",
                capability_audit_logger=events.append,
            )
            runtime.run(root, max_ticks=1, target_fps=1000)
            actions = {str(e.get("action")) for e in events}
            self.assertIn("granted_required", actions)
            self.assertIn("denied_optional", actions)

    def test_runtime_wires_context_and_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app_files(root, lifecycle_expr="_LifecycleRecorder()")
            hdi = _FakeHDI()
            sensor = _FakeSensor()
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=hdi,  # type: ignore[arg-type]
                sensor_manager=sensor,  # type: ignore[arg-type]
                capability_decider=lambda capability: True,
            )
            runtime.run(root, max_ticks=2, target_fps=1000)
            self.assertEqual(hdi.started, 1)
            self.assertEqual(hdi.stopped, 1)
            self.assertEqual(sensor.started, 1)
            self.assertEqual(sensor.stopped, 1)

    def test_runtime_stop_called_on_loop_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app_files(root, lifecycle_expr="_LifecycleRaisesInLoop()")
            hdi = _FakeHDI()
            sensor = _FakeSensor()
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=hdi,  # type: ignore[arg-type]
                sensor_manager=sensor,  # type: ignore[arg-type]
                capability_decider=lambda capability: True,
            )
            with self.assertRaises(RuntimeError):
                runtime.run(root, max_ticks=1, target_fps=1000)
            self.assertIsNotNone(runtime.last_error)
            self.assertEqual(hdi.stopped, 1)
            self.assertEqual(sensor.stopped, 1)

    def test_runtime_calls_on_tick_hook(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app_files(root, lifecycle_expr="_LifecycleRecorder()")
            hdi = _FakeHDI()
            sensor = _FakeSensor()
            runtime = AppRuntime(
                matrix=WindowMatrix(1, 1),
                hdi=hdi,  # type: ignore[arg-type]
                sensor_manager=sensor,  # type: ignore[arg-type]
                capability_decider=lambda capability: True,
            )
            ticks = {"n": 0}

            def on_tick() -> None:
                ticks["n"] += 1

            runtime.run(root, max_ticks=3, target_fps=1000, on_tick=on_tick)
            self.assertGreaterEqual(ticks["n"], 3)

    def test_load_lifecycle_imports_sibling_modules_top_level_and_lazy(self) -> None:
        import sys

        saved_sys_path = list(sys.path)
        try:
            with tempfile.TemporaryDirectory() as td:
                app_dir = Path(td)
                (app_dir / "app.toml").write_text(
                    'app_id = "ai.nomic.drive_assistant"\n'
                    'protocol_version = "3"\n'
                    'entrypoint = "app_main:create"\n',
                    encoding="utf-8",
                )
                (app_dir / "config.py").write_text(
                    'APP_LABEL = "drive-desktop"\n',
                    encoding="utf-8",
                )
                (app_dir / "lazy_helper.py").write_text(
                    'def compute_badge(tag: str) -> str:\n    return f"badge:{tag}"\n',
                    encoding="utf-8",
                )
                (app_dir / "app_main.py").write_text(
                    "from config import APP_LABEL\n"
                    "\n"
                    "class DriveApp:\n"
                    "    def __init__(self, badge: str) -> None:\n"
                    "        self.label = APP_LABEL\n"
                    "        self.create_badge = badge\n"
                    "        self.init_badge = None\n"
                    "        self.loop_badge = None\n"
                    "    def init(self, ctx) -> None:\n"
                    "        from lazy_helper import compute_badge\n"
                    "        self.init_badge = compute_badge('init')\n"
                    "    def loop(self, ctx, dt) -> None:\n"
                    "        from lazy_helper import compute_badge\n"
                    "        self.loop_badge = compute_badge('loop')\n"
                    "    def stop(self, ctx) -> None:\n"
                    "        pass\n"
                    "\n"
                    "def create():\n"
                    "    from lazy_helper import compute_badge\n"
                    "    return DriveApp(compute_badge('create'))\n",
                    encoding="utf-8",
                )
                runtime = AppRuntime(
                    matrix=WindowMatrix(1, 1),
                    hdi=HDIThread(source=_NoopHDISource()),
                    sensor_manager=SensorManagerThread(providers={}),
                )

                lifecycle = runtime.load_lifecycle(app_dir, "app_main:create")
                lifecycle.init(None)  # type: ignore[arg-type]
                lifecycle.loop(None, 0.016)  # type: ignore[arg-type]

                self.assertEqual(lifecycle.label, "drive-desktop")  # type: ignore[attr-defined]
                self.assertEqual(lifecycle.create_badge, "badge:create")  # type: ignore[attr-defined]
                self.assertEqual(lifecycle.init_badge, "badge:init")  # type: ignore[attr-defined]
                self.assertEqual(lifecycle.loop_badge, "badge:loop")  # type: ignore[attr-defined]

                # Reloading the same app directory must not duplicate sys.path entries.
                runtime.load_lifecycle(app_dir, "app_main:create")
                resolved_str = str(app_dir.resolve())
                self.assertEqual(sys.path.count(resolved_str), 1)
        finally:
            sys.path[:] = saved_sys_path
            for mod_name in ("config", "lazy_helper"):
                sys.modules.pop(mod_name, None)

    def test_load_lifecycle_supports_nested_module_root_and_dotted_entrypoint(self) -> None:
        import sys

        saved_sys_path = list(sys.path)
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                variant_dir = root / "variants" / "macos_arm64"
                variant_dir.mkdir(parents=True)
                (root / "app.toml").write_text(
                    "\n".join(
                        [
                            'app_id = "test.nested.variant"',
                            f'protocol_version = "{APP_PROTOCOL_VERSION}"',
                            'entrypoint = "app_main:create"',
                            'platform_support = ["macos"]',
                            "",
                            "[[variants]]",
                            'id = "mac-arm64"',
                            'os = ["macos"]',
                            'arch = ["arm64"]',
                            'module_root = "variants/macos_arm64"',
                            'entrypoint = "pkg.variant_main:create"',
                        ]
                    ),
                    encoding="utf-8",
                )
                (root / "shared_root_cfg.py").write_text(
                    'ROOT_TOKEN = "root-ok"\n',
                    encoding="utf-8",
                )
                (variant_dir / "variant_cfg.py").write_text(
                    'VARIANT_TOKEN = "variant-ok"\n',
                    encoding="utf-8",
                )
                pkg_dir = variant_dir / "pkg"
                pkg_dir.mkdir()
                (pkg_dir / "sibling_cfg.py").write_text(
                    'SIBLING_TOKEN = "sibling-ok"\n',
                    encoding="utf-8",
                )
                (pkg_dir / "variant_main.py").write_text(
                    "from sibling_cfg import SIBLING_TOKEN\n"
                    "from variant_cfg import VARIANT_TOKEN\n"
                    "from shared_root_cfg import ROOT_TOKEN\n"
                    "\n"
                    "class VariantApp:\n"
                    "    def __init__(self) -> None:\n"
                    "        self.tokens = (SIBLING_TOKEN, VARIANT_TOKEN, ROOT_TOKEN)\n"
                    "    def init(self, ctx) -> None: pass\n"
                    "    def loop(self, ctx, dt) -> None: pass\n"
                    "    def stop(self, ctx) -> None: pass\n"
                    "\n"
                    "def create():\n"
                    "    return VariantApp()\n",
                    encoding="utf-8",
                )

                runtime = AppRuntime(
                    matrix=WindowMatrix(1, 1),
                    hdi=HDIThread(source=_NoopHDISource()),
                    sensor_manager=SensorManagerThread(providers={}),
                    host_os="macos",
                    host_arch="arm64",
                )
                manifest = runtime.load_manifest(root)
                resolved = runtime.resolve_variant(root, manifest)
                lifecycle = runtime.load_lifecycle(
                    resolved.module_dir,
                    resolved.entrypoint,
                    app_root=root,
                )
                self.assertEqual(
                    lifecycle.tokens,  # type: ignore[attr-defined]
                    ("sibling-ok", "variant-ok", "root-ok"),
                )
        finally:
            sys.path[:] = saved_sys_path
            for mod_name in ("sibling_cfg", "variant_cfg", "shared_root_cfg"):
                sys.modules.pop(mod_name, None)

    def test_load_lifecycle_sequential_apps_do_not_collide_on_sibling_module_name(self) -> None:
        import sys

        saved_sys_path = list(sys.path)
        try:
            with tempfile.TemporaryDirectory() as td_a, tempfile.TemporaryDirectory() as td_b:
                app_a = Path(td_a)
                app_b = Path(td_b)
                (app_a / "config.py").write_text('APP_TAG = "alpha"\n', encoding="utf-8")
                (app_a / "app_main.py").write_text(
                    "from config import APP_TAG\n"
                    "class A:\n"
                    "    tag = APP_TAG\n"
                    "    def init(self, ctx): pass\n"
                    "    def loop(self, ctx, dt): pass\n"
                    "    def stop(self, ctx): pass\n"
                    "def create(): return A()\n",
                    encoding="utf-8",
                )
                (app_b / "config.py").write_text('APP_TAG = "beta"\n', encoding="utf-8")
                (app_b / "app_main.py").write_text(
                    "class B:\n"
                    "    def __init__(self, tag): self.tag = tag\n"
                    "    def init(self, ctx): pass\n"
                    "    def loop(self, ctx, dt): pass\n"
                    "    def stop(self, ctx): pass\n"
                    "def create():\n"
                    "    from config import APP_TAG\n"
                    "    return B(APP_TAG)\n",
                    encoding="utf-8",
                )

                runtime = AppRuntime(
                    matrix=WindowMatrix(1, 1),
                    hdi=HDIThread(source=_NoopHDISource()),
                    sensor_manager=SensorManagerThread(providers={}),
                )
                lifecycle_a = runtime.load_lifecycle(app_a, "app_main:create")
                lifecycle_b = runtime.load_lifecycle(app_b, "app_main:create")

                self.assertEqual(lifecycle_a.tag, "alpha")  # type: ignore[attr-defined]
                self.assertEqual(lifecycle_b.tag, "beta")  # type: ignore[attr-defined]
        finally:
            sys.path[:] = saved_sys_path
            sys.modules.pop("config", None)


class _NoopHDISource:
    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        return []


def _write_app_files(root: Path, lifecycle_expr: str) -> None:
    (root / "app.toml").write_text(
        "\n".join(
            [
                'app_id = "sample.app"',
                f'protocol_version = "{APP_PROTOCOL_VERSION}"',
                'entrypoint = "app_main:create"',
                'required_capabilities = ["window.write"]',
                'optional_capabilities = ["sensor.thermal"]',
            ]
        )
    )
    (root / "app_main.py").write_text(
        "\n".join(
            [
                "import torch",
                "from luvatrix_core.core.window_matrix import FullRewrite, WriteBatch",
                "",
                "class _LifecycleRecorder:",
                "    def __init__(self):",
                "        self.init_called = False",
                "        self.loop_calls = 0",
                "        self.stop_called = False",
                "",
                "    def init(self, ctx):",
                "        self.init_called = True",
                "        ctx.submit_write_batch(WriteBatch([FullRewrite(torch.zeros((1, 1, 4), dtype=torch.uint8))]))",
                "",
                "    def loop(self, ctx, dt):",
                "        self.loop_calls += 1",
                "        ctx.poll_hdi_events(16)",
                "        ctx.read_sensor('thermal.temperature')",
                "",
                "    def stop(self, ctx):",
                "        self.stop_called = True",
                "",
                "class _LifecycleRaisesInLoop(_LifecycleRecorder):",
                "    def loop(self, ctx, dt):",
                "        super().loop(ctx, dt)",
                "        raise RuntimeError('boom')",
                "",
                "def create():",
                f"    return {lifecycle_expr}",
            ]
        )
    )


if __name__ == "__main__":
    unittest.main()
