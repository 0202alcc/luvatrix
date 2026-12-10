from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

import luvatrix.app as luvatrix_app_api
from luvatrix.app import (
    App,
    CoordinateFrames,
    InputManager,
    InputState,
    InteractionAwareWorkScheduler,
    MatrixViewport,
    MissingOptionalDependencyError,
    PLATFORM_ANDROID,
    PLATFORM_IOS,
    PLATFORM_MACOS,
    PLATFORM_WEB,
    ScrollbarController,
    SwipeMomentumController,
    apply_hdi_events,
    SUPPORTED_APP_PLATFORMS,
    check_app_install,
    draw_rounded_rect_to_matrix,
    draw_text_to_matrix,
    load_app_manifest,
    validate_app_install,
)
from luvatrix import __version__
from luvatrix_core import accel
from luvatrix_core.core.app_runtime import AppRuntime
from luvatrix_core.core.coordinates import CoordinateFrameRegistry
from luvatrix_core.core.figma_scene import FigmaSceneMapping, draw_figma_scene
from luvatrix_core.core.hdi_thread import HDIEvent, HDIThread
from luvatrix_core.core.scene_graph import (
    ImageNode,
    RectNode,
    RoundedRectNode,
    SceneGraphBuffer,
    SceneFrame as SceneGraphFrame,
    ShadowNode,
    TextNode,
)
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.window_matrix import WindowMatrix


class _NoopHDISource:
    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        return []


def _write_app(root: Path, platform_support: list[str] | None = None) -> None:
    lines = [
        'app_id = "tests.public_api"',
        'protocol_version = "1"',
        'entrypoint = "app_main:create"',
        "required_capabilities = []",
        "optional_capabilities = []",
    ]
    if platform_support is not None:
        values = ", ".join(f'"{item}"' for item in platform_support)
        lines.append(f"platform_support = [{values}]")
    (root / "app.toml").write_text("\n".join(lines), encoding="utf-8")
    (root / "app_main.py").write_text(
        "class App:\n"
        "    def init(self, ctx): pass\n"
        "    def loop(self, ctx, dt): pass\n"
        "    def stop(self, ctx): pass\n"
        "def create():\n"
        "    return App()\n",
        encoding="utf-8",
    )


def _rgba_at(frame, row: int, col: int) -> tuple[int, int, int, int]:
    value = frame[row, col, :]
    if hasattr(value, "detach"):
        return tuple(int(v) for v in value.detach().cpu().reshape(-1).tolist())
    if hasattr(value, "tolist"):
        return tuple(int(v) for v in value.tolist())
    if hasattr(value, "_data"):
        return tuple(int(v) for v in value._data[:4])
    return tuple(int(v) for v in value)


class _ChannelOnlyMatrix:
    def __init__(self, height: int = 6, width: int = 6) -> None:
        self.shape = (height, width, 4)
        self.writes: list[tuple[int, int, int, int, int, int]] = []

    def __setitem__(self, key, value) -> None:
        y_key, x_key, channel = key
        if isinstance(channel, slice):
            raise AssertionError("matrix helper must write per-channel scalars")
        self.writes.append(
            (
                int(y_key.start),
                int(y_key.stop),
                int(x_key.start),
                int(x_key.stop),
                int(channel),
                int(value),
            )
        )


class LuvatrixPublicAppApiTests(unittest.TestCase):
    def test_public_interaction_helpers_are_explicit_exports(self) -> None:
        for name in (
            "ScrollbarController",
            "ScrollbarMetrics",
            "ScrollbarUpdate",
            "SwipeMomentumController",
            "SwipeMomentumUpdate",
            "InteractionAwareWorkScheduler",
        ):
            self.assertIn(name, luvatrix_app_api.__all__)
            self.assertIsNotNone(getattr(luvatrix_app_api, name))

    def test_matrix_viewport_is_a_public_app_api_contract(self) -> None:
        self.assertIn("MatrixViewport", luvatrix_app_api.__all__)
        self.assertEqual(MatrixViewport(x=1, y=2, width=3, height=4).height, 4)

    def test_vertical_scrollbar_supports_track_click_drag_and_release_capture(self) -> None:
        controller = ScrollbarController("vertical", min_thumb_extent=20.0)
        state = InputState(mouse_x=95.0, mouse_y=100.0, left_clicked=True, left_down=True)

        clicked = controller.update(
            state,
            x=90.0,
            y=0.0,
            width=12.0,
            height=200.0,
            content_extent=1000.0,
            viewport_extent=200.0,
            offset=0.0,
        )
        state.left_clicked = False
        state.mouse_x = 20.0  # Pointer capture keeps the drag alive outside the track.
        state.mouse_y = 180.0
        dragged = controller.update(
            state,
            x=90.0,
            y=0.0,
            width=12.0,
            height=200.0,
            content_extent=1000.0,
            viewport_extent=200.0,
            offset=clicked.offset,
        )
        state.left_down = False
        released = controller.update(
            state,
            x=90.0,
            y=0.0,
            width=12.0,
            height=200.0,
            content_extent=1000.0,
            viewport_extent=200.0,
            offset=dragged.offset,
        )

        self.assertTrue(clicked.consumed)
        self.assertTrue(clicked.dragging)
        self.assertGreater(clicked.offset, 0.0)
        self.assertTrue(dragged.consumed)
        self.assertGreater(dragged.offset, clicked.offset)
        self.assertTrue(released.consumed)
        self.assertFalse(released.dragging)

    def test_horizontal_scrollbar_preserves_thumb_anchor(self) -> None:
        controller = ScrollbarController("horizontal", min_thumb_extent=20.0)
        state = InputState(mouse_x=25.0, mouse_y=5.0, left_clicked=True, left_down=True)
        started = controller.update(
            state,
            x=0.0,
            y=0.0,
            width=200.0,
            height=12.0,
            content_extent=1000.0,
            viewport_extent=200.0,
            offset=100.0,
        )

        self.assertTrue(started.dragging)
        self.assertAlmostEqual(started.offset, 100.0)

    def test_swipe_momentum_samples_drag_velocity_and_requests_render(self) -> None:
        renders: list[str] = []
        controller = SwipeMomentumController("y", direction=-1.0, request_render=lambda: renders.append("render"))
        state = InputState(active_touches={7: (0.0, 100.0)}, touch_count=1)

        started = controller.update(state, 1.0 / 120.0)
        state.active_touches[7] = (0.0, 90.0)
        moved = controller.update(state, 1.0 / 60.0)

        self.assertTrue(started.dragging)
        self.assertFalse(started.needs_render)
        self.assertEqual(moved.delta, 10.0)
        self.assertAlmostEqual(moved.velocity, 270.0)
        self.assertTrue(moved.dragging)
        self.assertFalse(moved.inertial)
        self.assertTrue(moved.needs_render)
        self.assertEqual(renders, ["render"])

    def test_swipe_momentum_applies_inertia_after_release(self) -> None:
        renders: list[str] = []
        controller = SwipeMomentumController("y", direction=-1.0, request_render=lambda: renders.append("render"))
        state = InputState(active_touches={7: (0.0, 100.0)}, touch_count=1)
        controller.update(state, 1.0 / 120.0)
        state.active_touches[7] = (0.0, 90.0)
        controller.update(state, 1.0 / 60.0)

        state.active_touches.clear()
        state.touch_count = 0
        inertial = controller.update(state, 1.0 / 60.0)

        self.assertGreater(inertial.delta, 0.0)
        self.assertAlmostEqual(inertial.delta, 4.5)
        self.assertAlmostEqual(inertial.velocity, 270.0 - 3200.0 / 60.0)
        self.assertFalse(inertial.dragging)
        self.assertTrue(inertial.inertial)
        self.assertTrue(inertial.needs_render)
        self.assertEqual(renders, ["render", "render"])

    def test_swipe_momentum_reports_active_drag_and_inertia(self) -> None:
        controller = SwipeMomentumController("y")
        state = InputState(active_touches={7: (0.0, 100.0)}, touch_count=1)

        self.assertFalse(controller.active)
        controller.update(state, 1.0 / 120.0)
        self.assertTrue(controller.active)
        state.active_touches[7] = (0.0, 90.0)
        controller.update(state, 1.0 / 60.0)
        state.active_touches.clear()
        state.touch_count = 0
        controller.update(state, 1.0 / 60.0)

        self.assertTrue(controller.active)

    def test_swipe_momentum_hold_cancels_release_inertia(self) -> None:
        controller = SwipeMomentumController("y", direction=-1.0)
        state = InputState(active_touches={7: (0.0, 100.0)}, touch_count=1)
        controller.update(state, 1.0 / 120.0)
        state.active_touches[7] = (0.0, 90.0)
        controller.update(state, 1.0 / 60.0)

        for _ in range(5):
            controller.update(state, 1.0 / 30.0)
        state.active_touches.clear()
        state.touch_count = 0
        released = controller.update(state, 1.0 / 60.0)

        self.assertEqual(released.delta, 0.0)
        self.assertEqual(released.velocity, 0.0)
        self.assertFalse(released.inertial)
        self.assertFalse(released.needs_render)

    def test_swipe_momentum_rejects_invalid_axis(self) -> None:
        with self.assertRaises(ValueError):
            SwipeMomentumController("z")

    def test_app_render_on_invalidation_skips_clean_ticks(self) -> None:
        class CountingApp(App):
            def __init__(self) -> None:
                self.updates = 0
                self.renders = 0
                self._continuous_render = False
                self._render_requested = True

            def update(self, dt: float) -> None:
                _ = dt
                self.updates += 1

            def render(self) -> None:
                self.renders += 1

        app = CountingApp()

        app.loop(None, 0.01)  # type: ignore[arg-type]
        app.loop(None, 0.01)  # type: ignore[arg-type]
        app.invalidate()
        app.loop(None, 0.01)  # type: ignore[arg-type]

        self.assertEqual(app.updates, 3)
        self.assertEqual(app.renders, 2)

    def test_draw_text_to_matrix_rasterizes_default_matrix_font(self) -> None:
        self.assertIn("draw_text_to_matrix", luvatrix_app_api.__all__)
        frame = accel.zeros((14, 24, 4))

        result = draw_text_to_matrix(
            frame,
            "04",
            x=1,
            y=0,
            font_size_px=7.0,
            color=(10, 20, 30, 255),
        )

        self.assertIs(result, frame)
        self.assertEqual(_rgba_at(frame, 0, 4), (0, 0, 0, 0))
        self.assertEqual(_rgba_at(frame, 2, 4), (10, 20, 30, 211))
        self.assertEqual(_rgba_at(frame, 2, 5), (10, 20, 30, 143))
        self.assertEqual(_rgba_at(frame, 2, 6), (10, 20, 30, 232))
        self.assertEqual(_rgba_at(frame, 2, 7), (10, 20, 30, 140))
        self.assertEqual(_rgba_at(frame, 2, 13), (10, 20, 30, 164))
        self.assertEqual(_rgba_at(frame, 2, 14), (10, 20, 30, 255))
        self.assertEqual(_rgba_at(frame, 2, 15), (10, 20, 30, 119))

    def test_draw_rounded_rect_to_matrix_preserves_corner_background(self) -> None:
        self.assertIn("draw_rounded_rect_to_matrix", luvatrix_app_api.__all__)
        background = (255, 250, 232, 255)
        color = (65, 105, 225, 255)
        frame = accel.from_sequence(list(background) * (8 * 12), (8, 12, 4))

        result = draw_rounded_rect_to_matrix(
            frame,
            x=2,
            y=1,
            width=8,
            height=6,
            radius=3,
            color=color,
        )

        self.assertIs(result, frame)
        self.assertEqual(_rgba_at(frame, 1, 2), background)
        self.assertEqual(_rgba_at(frame, 1, 6), color)
        self.assertNotEqual(_rgba_at(frame, 4, 2), background)
        self.assertNotEqual(_rgba_at(frame, 4, 2), color)
        self.assertEqual(_rgba_at(frame, 4, 3), color)
        self.assertEqual(_rgba_at(frame, 6, 9), background)

    def test_draw_text_to_matrix_can_threshold_glyphs_for_crisp_output(self) -> None:
        frame = accel.zeros((14, 24, 4))

        draw_text_to_matrix(
            frame,
            "04",
            x=1,
            y=0,
            font_size_px=7.0,
            color=(10, 20, 30, 255),
            antialias=False,
        )

        self.assertEqual(_rgba_at(frame, 2, 4), (10, 20, 30, 255))
        self.assertEqual(_rgba_at(frame, 2, 5), (10, 20, 30, 255))
        self.assertEqual(_rgba_at(frame, 2, 15), (0, 0, 0, 0))

    def test_crisp_matrix_text_preserves_requested_color_alpha(self) -> None:
        frame = accel.zeros((14, 24, 4))

        draw_text_to_matrix(
            frame,
            "0",
            x=1,
            y=0,
            font_size_px=7.0,
            color=(10, 20, 30, 96),
            antialias=False,
        )

        self.assertEqual(_rgba_at(frame, 2, 4), (10, 20, 30, 96))

    def test_matrix_text_uses_native_pretext_wrapping(self) -> None:
        self.assertIn("TextWrapping", luvatrix_app_api.__all__)
        frame = accel.zeros((30, 30, 4))

        draw_text_to_matrix(
            frame,
            "AB CD",
            x=0,
            y=0,
            font_size_px=12.0,
            color=(255, 255, 255, 255),
            max_width_px=16.0,
            wrapping="pretext",
            line_height_multiplier=1.0,
        )

        self.assertTrue(any(_rgba_at(frame, y, x)[3] for y in range(0, 12) for x in range(30)))
        self.assertTrue(any(_rgba_at(frame, y, x)[3] for y in range(12, 24) for x in range(30)))

    def test_default_matrix_font_uses_packaged_table(self) -> None:
        luvatrix_app_api._DEFAULT_MATRIX_FONT = None
        font = luvatrix_app_api._default_matrix_font()

        self.assertEqual((font.width, font.height, font.advance), (9, 12, 8))
        self.assertEqual(len(font.glyphs["0"]), 12)
        self.assertEqual(font.glyphs["a"], font.glyphs["A"])
        self.assertTrue(any(0 < value < 255 for row in font.glyphs["0"] for value in row))

    def test_bitmap_font_parser_skips_malformed_glyph_rows(self) -> None:
        font = luvatrix_app_api._parse_bitmap_font_table(
            "\n".join(
                [
                    "width=3",
                    "height=2",
                    "advance=4",
                    "A=7",
                    "B=3,3",
                    "C=zz,3",
                ]
            )
        )

        self.assertNotIn("A", font.glyphs)
        self.assertNotIn("C", font.glyphs)
        self.assertEqual(font.glyphs["B"], ((0, 255, 255), (0, 255, 255)))

    def test_bitmap_font_parser_supports_alpha_glyph_rows(self) -> None:
        font = luvatrix_app_api._parse_bitmap_font_table(
            "\n".join(
                [
                    "format=alpha",
                    "width=2",
                    "height=2",
                    "advance=3",
                    "A=00ff,4080",
                ]
            )
        )

        self.assertEqual(font.glyphs["A"], ((0, 255), (64, 128)))

    def test_bitmap_font_parser_rejects_unknown_format(self) -> None:
        with self.assertRaises(ValueError):
            luvatrix_app_api._parse_bitmap_font_table(
                "\n".join(
                    [
                        "format=vector",
                        "width=2",
                        "height=2",
                        "advance=3",
                        "A=00ff,4080",
                    ]
                )
            )

    def test_draw_text_to_matrix_keeps_straight_rgba_for_transparent_pixels(self) -> None:
        old_font = luvatrix_app_api._DEFAULT_MATRIX_FONT
        luvatrix_app_api._DEFAULT_MATRIX_FONT = luvatrix_app_api._BitmapFont(
            width=1,
            height=1,
            advance=1,
            glyphs={
                " ": ((0,),),
                "A": ((128,),),
            },
        )
        frame = accel.zeros((1, 1, 4))

        try:
            draw_text_to_matrix(frame, "A", x=0, y=0, font_size_px=1.0, color=(200, 0, 0, 255))
        finally:
            luvatrix_app_api._DEFAULT_MATRIX_FONT = old_font

        self.assertEqual(_rgba_at(frame, 0, 0), (200, 0, 0, 128))

    def test_draw_text_to_matrix_blends_alpha_coverage_into_existing_pixels(self) -> None:
        old_font = luvatrix_app_api._DEFAULT_MATRIX_FONT
        luvatrix_app_api._DEFAULT_MATRIX_FONT = luvatrix_app_api._BitmapFont(
            width=1,
            height=1,
            advance=1,
            glyphs={
                " ": ((0,),),
                "A": ((128,),),
            },
        )
        frame = accel.zeros((1, 1, 4))
        frame[0:1, 0:1, 0] = 100
        frame[0:1, 0:1, 1] = 100
        frame[0:1, 0:1, 2] = 100
        frame[0:1, 0:1, 3] = 255

        try:
            draw_text_to_matrix(frame, "A", x=0, y=0, font_size_px=1.0, color=(200, 0, 0, 255))
        finally:
            luvatrix_app_api._DEFAULT_MATRIX_FONT = old_font

        self.assertEqual(_rgba_at(frame, 0, 0), (150, 50, 50, 255))

    def test_draw_text_to_matrix_writes_backend_safe_channel_slices(self) -> None:
        luvatrix_app_api._DEFAULT_MATRIX_FONT = None
        matrix = _ChannelOnlyMatrix()

        result = draw_text_to_matrix(matrix, "1", x=1, y=1, font_size_px=7.0, color=(7, 8, 9, 10))

        self.assertIs(result, matrix)
        self.assertIn((3, 4, 5, 6, 3, 10), matrix.writes)
        self.assertTrue(all(not isinstance(write[4], slice) for write in matrix.writes))

    def test_draw_text_to_matrix_clips_at_matrix_edges(self) -> None:
        frame = accel.zeros((4, 4, 4))

        draw_text_to_matrix(frame, "8", x=-3, y=-2, font_size_px=7.0, color="#ffffff")

        self.assertEqual(_rgba_at(frame, 0, 0), (255, 255, 255, 212))

    def test_v3_manifest_parses_render_and_display_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_MACOS, PLATFORM_IOS])
            text = (root / "app.toml").read_text(encoding="utf-8")
            text = text.replace('protocol_version = "1"', 'protocol_version = "3"')
            text += "\n[display]\ndefault_coordinate_frame = \"cartesian_bl\"\n"
            text += "\n[render]\npreferred = \"auto\"\nfallbacks = [\"scene\", \"ui\", \"matrix\"]\n"
            (root / "app.toml").write_text(text, encoding="utf-8")

            manifest = load_app_manifest(root, host_os="macos", host_arch="arm64")

            self.assertEqual(manifest.protocol_version, "3")
            self.assertEqual(manifest.display_default_coordinate_frame, "cartesian_bl")
            self.assertEqual(manifest.render_preferred, "auto")
            self.assertEqual(manifest.render_fallbacks, ["scene", "ui", "matrix"])

    def test_public_manifest_loader_supports_macos_ios_platform_declaration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_MACOS, PLATFORM_IOS])

            manifest = load_app_manifest(root, host_os="macos", host_arch="arm64")

            self.assertEqual(manifest.platform_support, [PLATFORM_MACOS, PLATFORM_IOS])

    def test_public_manifest_loader_supports_android_platform_declaration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_ANDROID])

            manifest = load_app_manifest(root, host_os="android", host_arch="arm64")

            self.assertEqual(manifest.platform_support, [PLATFORM_ANDROID])
            self.assertIn(PLATFORM_ANDROID, SUPPORTED_APP_PLATFORMS)

    def test_android_validation_has_no_host_optional_extra_requirements_yet(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_ANDROID])

            validation = check_app_install(root, render="android-emulator", host_arch="arm64")

            self.assertTrue(validation.ok)
            self.assertEqual(validation.target_platform, PLATFORM_ANDROID)
            self.assertEqual(validation.required_extras, ("android",))
            self.assertEqual(validation.missing_modules, ())

    def test_headless_validation_has_no_optional_extra_requirements(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_MACOS, PLATFORM_IOS])

            validation = check_app_install(root, render="headless", host_os="macos", host_arch="arm64")

            self.assertTrue(validation.ok)
            self.assertEqual(validation.required_extras, ())
            self.assertEqual(validation.missing_modules, ())
            self.assertEqual(validation.resolved_variant.variant_id, "default")

    def test_headless_validation_infers_single_non_host_supported_platform(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_ANDROID])

            validation = check_app_install(root, render="headless", host_os="macos", host_arch="arm64")

            self.assertTrue(validation.ok)
            self.assertEqual(validation.target_platform, PLATFORM_ANDROID)
            self.assertEqual(validation.required_extras, ())
            self.assertEqual(validation.missing_modules, ())

    def test_headless_validation_infers_first_declared_platform_for_multi_platform_apps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_IOS, PLATFORM_WEB])

            validation = check_app_install(root, render="headless", host_os="macos", host_arch="arm64")

            self.assertTrue(validation.ok)
            self.assertEqual(validation.target_platform, PLATFORM_IOS)
            self.assertEqual(validation.required_extras, ())
            self.assertEqual(validation.missing_modules, ())

    def test_macos_vulkan_validation_reports_actionable_optional_extra_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_MACOS])

            validation = check_app_install(
                root,
                render="macos",
                host_arch="arm64",
                module_available=lambda name: False,
            )

            self.assertFalse(validation.ok)
            self.assertEqual(validation.required_extras, ("macos", "vulkan"))
            self.assertIn("AppKit", validation.missing_modules)
            self.assertIn("vulkan", validation.missing_modules)
            self.assertIn('pip install "luvatrix[macos,vulkan]"', validation.install_hint)

    def test_validate_app_install_raises_for_missing_render_extra(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_MACOS])

            with self.assertRaises(MissingOptionalDependencyError) as cm:
                validate_app_install(
                    root,
                    render="macos-metal",
                    host_arch="arm64",
                    module_available=lambda name: False,
                )

            self.assertIn('pip install "luvatrix[macos]"', str(cm.exception))

    def test_ios_validation_is_scoped_to_ios_extra_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_IOS])
            checked_modules: list[str] = []

            validation = check_app_install(
                root,
                render="ios-simulator",
                host_arch="arm64",
                module_available=lambda name: checked_modules.append(name) or False,
            )

            self.assertTrue(validation.ok)
            self.assertEqual(validation.target_platform, PLATFORM_IOS)
            self.assertEqual(validation.required_extras, ("ios",))
            self.assertEqual(validation.missing_modules, ())
            self.assertEqual(checked_modules, [])

    def test_importing_public_api_and_cli_does_not_import_platform_modules(self) -> None:
        code = (
            "import sys\n"
            "from luvatrix.app import App, InputState\n"
            "import main\n"
            "blocked_prefixes = (\n"
            "    'luvatrix_core.platform.macos',\n"
            "    'luvatrix_core.platform.ios',\n"
            "    'luvatrix_core.platform.web',\n"
            "    'luvatrix_core.platform.android',\n"
            ")\n"
            "blocked_modules = {'AppKit', 'Quartz', 'Metal', 'objc', 'vulkan', 'websocket', 'websockets'}\n"
            "blocked = [name for name in sys.modules "
            "if name.startswith(blocked_prefixes) or name in blocked_modules]\n"
            "if blocked:\n"
            "    raise SystemExit('\\n'.join(blocked))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_public_app_subclass_loads_as_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "tests.v3_app"',
                        'protocol_version = "3"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write"]',
                        "optional_capabilities = []",
                        "",
                        "[render]",
                        'preferred = "matrix"',
                        'fallbacks = ["matrix"]',
                    ]
                ),
                encoding="utf-8",
            )
            (root / "app_main.py").write_text(
                "from luvatrix.app import App\n"
                "class Demo(App):\n"
                "    def render(self):\n"
                "        with self.frame(clear=(1, 2, 3, 255)) as frame:\n"
                "            frame.rect(x=0, y=0, width=1, height=1, color=(255, 255, 255, 255))\n"
                "def create():\n"
                "    return Demo()\n",
                encoding="utf-8",
            )
            runtime = AppRuntime(
                matrix=WindowMatrix(2, 2),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=SensorManagerThread(providers={}),
            )

            lifecycle = runtime.load_lifecycle(root, "app_main:create")
            self.assertIsInstance(lifecycle, App)
            runtime.run(root, max_ticks=1, target_fps=1000)

    def test_migrated_hello_world_renders_non_empty_headless_frame(self) -> None:
        root = Path(__file__).resolve().parents[1]
        matrix = WindowMatrix(32, 32)
        runtime = AppRuntime(
            matrix=matrix,
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        )

        runtime.run(root / "examples" / "hello_world", max_ticks=1, target_fps=1000)

        self.assertGreater(int(matrix.read_snapshot().sum()), 0)

    def test_scene_frame_helpers_use_default_coordinate_frame(self) -> None:
        scene_buffer = SceneGraphBuffer()
        ctx = AppRuntime(
            matrix=WindowMatrix(101, 101),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        ).build_context({"window.write"})
        ctx.scene_buffer = scene_buffer
        ctx.coordinate_frames = CoordinateFrameRegistry(101, 101, default_frame="cartesian_center")
        app = App()
        app.init(ctx)

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            frame.rect(x=0, y=0, width=10, height=10, color=(255, 255, 255, 255))

        latest = scene_buffer.latest_frame()
        self.assertIsNotNone(latest)
        assert latest is not None
        rect = next(node for node in latest.nodes if isinstance(node, RectNode))
        self.assertEqual((rect.x, rect.y, rect.width, rect.height), (50.0, 40.0, 10.0, 10.0))

    def test_scene_frame_text_font_family_reaches_text_node(self) -> None:
        """Apps could not pick a typeface through the public frame API: every
        label fell back to the Comic Mono default, which is why Spotify Light
        rendered entirely in a monospace face. `frame.text` must accept a
        family and carry it onto the emitted TextNode; omitting it keeps the
        historical default."""
        scene_buffer = SceneGraphBuffer()
        ctx = AppRuntime(
            matrix=WindowMatrix(101, 101),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        ).build_context({"window.write"})
        ctx.scene_buffer = scene_buffer
        app = App()
        app.init(ctx)

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            frame.text("styled", x=0, y=0, font_family="Helvetica Neue")
            frame.text("plain", x=0, y=20)

        latest = scene_buffer.latest_frame()
        assert latest is not None
        texts = {node.text: node for node in latest.nodes if isinstance(node, TextNode)}
        self.assertEqual(texts["styled"].font_family, "Helvetica Neue")
        self.assertEqual(texts["plain"].font_family, "Comic Mono")

    def test_scene_frame_rounded_rect_stroke_reaches_node(self) -> None:
        """Web-shim parity for the core paint surface: `frame.rounded_rect`
        must accept `stroke`/`stroke_width` (like `frame.circle` already
        does) and carry them onto the emitted RoundedRectNode, so the Figma
        mapping's stroked frames survive the native compile path. Omitting
        them keeps the historical neutral defaults."""
        scene_buffer = SceneGraphBuffer()
        ctx = AppRuntime(
            matrix=WindowMatrix(101, 101),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        ).build_context({"window.write"})
        ctx.scene_buffer = scene_buffer
        app = App()
        app.init(ctx)

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            frame.rounded_rect(
                x=0, y=0, width=40, height=20, radius=8, color=(255, 255, 255, 255),
                stroke=(190, 192, 191, 255), stroke_width=0.5,
            )
            frame.rounded_rect(x=0, y=30, width=40, height=20, radius=4, color=(10, 20, 30, 255))

        latest = scene_buffer.latest_frame()
        assert latest is not None
        rects = [node for node in latest.nodes if isinstance(node, RoundedRectNode)]
        self.assertEqual(len(rects), 2)
        stroked = next(node for node in rects if node.radius == 8.0)
        self.assertEqual(stroked.stroke_rgba, (190, 192, 191, 255))
        self.assertEqual(stroked.stroke_width, 0.5)
        plain = next(node for node in rects if node.radius == 4.0)
        self.assertEqual(plain.stroke_rgba, (0, 0, 0, 0))
        self.assertEqual(plain.stroke_width, 0.0)

    def test_display_backing_scale_defaults_to_one_and_tracks_provider(self) -> None:
        ctx = AppRuntime(
            matrix=WindowMatrix(101, 101),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        ).build_context({"window.write"})
        app = App()
        app.init(ctx)

        self.assertEqual(app.display.backing_scale, 1.0)
        ctx.set_backing_scale_provider(lambda: 2.0)
        self.assertEqual(app.display.backing_scale, 2.0)

        def _broken() -> float:
            raise RuntimeError("window gone")

        ctx.set_backing_scale_provider(_broken)
        self.assertEqual(app.display.backing_scale, 1.0)
        ctx.set_backing_scale_provider(None)
        self.assertEqual(app.display.backing_scale, 1.0)

    def test_measure_text_is_proportional_and_provider_backed(self) -> None:
        """Round 15 (live search-view pass on `670b15c`): the search caret used
        a mono-width estimate (len * size * 0.52), so under a proportional
        family like Helvetica Neue it drifted off the end of the query — far
        right for narrow glyphs (iiii), far left for wide ones (WWWW). Apps
        need a renderer-consistent text measure."""
        ctx = AppRuntime(
            matrix=WindowMatrix(101, 101),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        ).build_context({"window.write"})

        wide = ctx.measure_text("WWWW", font_size_px=14.0, font_family="Helvetica Neue")
        narrow = ctx.measure_text("iiii", font_size_px=14.0, font_family="Helvetica Neue")
        self.assertGreater(wide, narrow * 2.0,
                           "proportional measure: WWWW runs much wider than iiii")
        self.assertEqual(
            ctx.measure_text("", font_size_px=14.0, font_family="Helvetica Neue"), 0.0)

        ctx.set_text_measure_provider(lambda text, size_px, family: float(len(text)))
        self.assertEqual(ctx.measure_text("abcdef", font_size_px=14.0), 6.0)

        def _broken(text, size_px, family) -> float:
            raise RuntimeError("no fonts")

        ctx.set_text_measure_provider(_broken)
        self.assertGreater(ctx.measure_text("WWWW", font_size_px=10.0), 0.0,
                           "a broken provider falls back to a heuristic, not a crash")
        ctx.set_text_measure_provider(None)
        self.assertGreater(ctx.measure_text("WWWW", font_size_px=10.0), 0.0)

    def test_measure_text_resolves_weight_hinted_fonts(self) -> None:
        """NATIVE-02 follow-up (Alec, Dec 9 6:03 PM): text metrics must honor
        font_weight like the render paths do. #418's bugbot pass found the
        shared measure path resolving default weight-400 faces, so 500/600-
        weight Assistant text measured (and so caret/underline placement
        drifted) against the regular face while the render paths draw the
        hinted face."""
        import os
        import shutil
        from unittest import mock

        from luvatrix_core.core import font_fallback as ff

        ctx = AppRuntime(
            matrix=WindowMatrix(101, 101),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        ).build_context({"window.write"})

        with tempfile.TemporaryDirectory() as raw_dir:
            font_dir = Path(raw_dir)
            source = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "Phosphor.ttf"
            shutil.copyfile(source, font_dir / "ParityFamily-Regular.ttf")
            shutil.copyfile(source, font_dir / "ParityFamily-SemiBold.ttf")

            with mock.patch.dict(os.environ, {"LUVATRIX_FONT_DIRS": str(font_dir)}):
                ff._CHAIN_CACHE.clear()
                with mock.patch(
                    "luvatrix_core.core.font_fallback.get_font_chain",
                    wraps=ff.get_font_chain,
                ) as spy:
                    ctx.measure_text(
                        "WW", font_size_px=24.0, font_family="ParityFamily", font_weight=600
                    )
                    ctx.measure_text("WW", font_size_px=24.0, font_family="ParityFamily")
                semi_bold = ff.get_font_chain("ParityFamily", 24.0, weight=600)
                regular = ff.get_font_chain("ParityFamily", 24.0, weight=400)
                ff._CHAIN_CACHE.clear()

        self.assertEqual(
            Path(semi_bold.primary.pil.path).name,
            "ParityFamily-SemiBold.ttf",
            "weight 600 must resolve the hinted SemiBold face",
        )
        self.assertEqual(
            Path(regular.primary.pil.path).name,
            "ParityFamily-Regular.ttf",
            "the default measure (no weight) stays on the regular face",
        )
        spy.assert_any_call("ParityFamily", 24.0, weight=600)
        spy.assert_any_call("ParityFamily", 24.0, weight=400)

    def test_input_state_reduces_hdi_events(self) -> None:
        class _Event:
            def __init__(self, device, event_type, payload, status="OK") -> None:
                self.device = device
                self.event_type = event_type
                self.status = status
                self.payload = payload

        state = InputState()
        apply_hdi_events(
            state,
            [
                _Event("keyboard", "key_down", {"key": "a", "phase": "down", "active_keys": ["a"]}),
                _Event("mouse", "pointer_move", {"x": 12.0, "y": 34.0}),
                _Event("trackpad", "scroll", {"delta_x": 1.0, "delta_y": -2.0}),
            ],
        )

        self.assertEqual(state.key_last, "a")
        self.assertEqual(state.keys_down, ["a"])
        self.assertTrue(state.mouse_in_window)
        self.assertEqual(state.pointer, (12.0, 34.0))
        self.assertEqual(state.scroll_y, -2.0)

    def test_input_state_preserves_fast_clicks_inside_one_snapshot(self) -> None:
        class _Event:
            def __init__(self, device, event_type, payload, status="OK") -> None:
                self.device = device
                self.event_type = event_type
                self.status = status
                self.payload = payload

        state = InputState()
        apply_hdi_events(
            state,
            [
                _Event("mouse", "click", {"x": 12.0, "y": 34.0, "button": 0, "phase": "down"}),
                _Event("mouse", "click", {"x": 12.0, "y": 34.0, "button": 0, "phase": "up"}),
                _Event("mouse", "pointer_move", {"x": 12.0, "y": 34.0, "buttons_mask": 0}),
            ],
        )

        self.assertTrue(state.left_clicked)
        self.assertFalse(state.left_down)
        self.assertEqual(state.pointer, (12.0, 34.0))

    def test_input_state_updates_button_hold_from_pointer_mask(self) -> None:
        class _Event:
            def __init__(self, device, event_type, payload, status="OK") -> None:
                self.device = device
                self.event_type = event_type
                self.status = status
                self.payload = payload

        state = InputState()
        apply_hdi_events(state, [_Event("mouse", "pointer_move", {"buttons_mask": 1})])
        self.assertTrue(state.left_down)

        apply_hdi_events(state, [_Event("mouse", "pointer_move", {"buttons_mask": 0})])
        self.assertFalse(state.left_down)

    def test_input_state_accumulates_same_frame_scroll_events(self) -> None:
        class _Event:
            def __init__(self, device, event_type, payload, status="OK") -> None:
                self.device = device
                self.event_type = event_type
                self.status = status
                self.payload = payload

        state = InputState()
        apply_hdi_events(
            state,
            [
                _Event("trackpad", "scroll", {"x": 10.0, "y": 20.0, "delta_y": 1.5}),
                _Event("trackpad", "scroll", {"x": 11.0, "y": 21.0, "delta_y": 2.5}),
            ],
        )

        self.assertTrue(state.mouse_in_window)
        self.assertEqual(state.pointer, (11.0, 21.0))
        self.assertEqual(state.scroll_y, 4.0)

    def test_input_manager_resets_transient_deltas_between_snapshots(self) -> None:
        class _Event:
            def __init__(self, device, event_type, payload, status="OK") -> None:
                self.device = device
                self.event_type = event_type
                self.status = status
                self.payload = payload

        class _Ctx:
            def __init__(self) -> None:
                self.calls = 0

            def poll_hdi_events(self, max_events=256, frame=None):
                self.calls += 1
                if self.calls == 1:
                    return [_Event("trackpad", "scroll", {"delta_x": 1.0, "delta_y": -2.0})]
                return []

        manager = InputManager(_Ctx())

        first = manager.snapshot()
        self.assertEqual(first.scroll_x, 1.0)
        self.assertEqual(first.scroll_y, -2.0)

        second = manager.snapshot()
        self.assertEqual(second.scroll_x, 0.0)
        self.assertEqual(second.scroll_y, 0.0)

    def test_coordinate_switch_helper_maps_default_keys(self) -> None:
        class _Ctx:
            def __init__(self) -> None:
                self.default_coordinate_frame = "screen_tl"

            def set_default_coordinate_frame(self, frame_name: str) -> None:
                self.default_coordinate_frame = frame_name

            def from_render_coords(self, x, y, frame=None):
                return (x, y)

            def to_render_coords(self, x, y, frame=None):
                return (x, y)

        coords = CoordinateFrames(_Ctx())  # type: ignore[arg-type]
        self.assertEqual(coords.bind_switch_keys(InputState(key_last="2", key_state="down")), "cartesian_bl")
        self.assertEqual(coords.default, "cartesian_bl")
        self.assertEqual(coords.bind_switch_keys(InputState(key_last="c", key_state="down")), "cartesian_center")

    def test_platform_heavy_dependencies_are_optional_extras(self) -> None:
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        with pyproject.open("rb") as f:
            data = tomllib.load(f)

        base_deps = data["project"]["dependencies"]
        optional = data["project"]["optional-dependencies"]
        ios_deps = optional["ios"]

        self.assertNotIn("vulkan>=1.3.275.1", base_deps)
        self.assertFalse(any(dep.startswith("pyobjc-") for dep in base_deps))
        self.assertIn("vulkan>=1.3.275.1", optional["vulkan"])
        self.assertTrue(any(dep.startswith("pyobjc-core") for dep in optional["macos"]))
        self.assertFalse(any(dep.startswith("pyobjc-") for dep in ios_deps))
        self.assertFalse(any(dep.startswith("vulkan") for dep in ios_deps))
        self.assertFalse(any("websocket" in dep.lower() for dep in ios_deps))

    def test_public_version_matches_package_metadata(self) -> None:
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        with pyproject.open("rb") as f:
            data = tomllib.load(f)

        self.assertEqual(__version__, data["project"]["version"])

    def test_main_branch_required_release_contexts_are_defined(self) -> None:
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "main-required-release-checks.yml"
        ).read_text(encoding="utf-8")

        self.assertIn("name: gateflow-continuity", workflow)
        self.assertIn("name: uvx-published-smoke (${{ matrix.os }})", workflow)
        self.assertIn("ubuntu-latest", workflow)
        self.assertIn("macos-latest", workflow)


class LuvatrixPublicScenePaintSurfaceTests(unittest.TestCase):
    """Core SceneFrame image/shadow paints and text extensions (NATIVE-01).

    The web shim grew `image`/`shadow` and extended-text parameters in the
    figma chain; the core scene draw path must offer the same contracts so
    `draw_figma_scene` picks them up natively instead of skipping them with
    capability warnings. Validation mirrors the web-shim contracts: positive
    rect, opacity in [0, 1], blur radius >= 0.
    """

    def _scene_app(self) -> tuple[App, SceneGraphBuffer]:
        scene_buffer = SceneGraphBuffer()
        ctx = AppRuntime(
            matrix=WindowMatrix(101, 101),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        ).build_context({"window.write"})
        ctx.scene_buffer = scene_buffer
        app = App()
        app.init(ctx)
        return app, scene_buffer

    def test_scene_frame_image_emits_image_node(self) -> None:
        app, scene_buffer = self._scene_app()

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            frame.image("assets/icons/send.svg", x=1, y=2, width=16, height=16, z_index=3)

        latest = scene_buffer.latest_frame()
        self.assertIsNotNone(latest)
        assert latest is not None
        image = next(node for node in latest.nodes if isinstance(node, ImageNode))
        self.assertEqual(image.image_id, "assets/icons/send.svg")
        self.assertEqual((image.x, image.y, image.width, image.height), (1.0, 2.0, 16.0, 16.0))
        self.assertEqual(image.z_index, 3)
        self.assertIsNone(image.rgba)

    def test_scene_frame_image_scales_payload_alpha_by_opacity(self) -> None:
        app, scene_buffer = self._scene_app()
        payload = accel.from_sequence([200, 100, 50, 255], (1, 1, 4))

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            frame.image("assets/tile.png", x=0, y=0, width=1, height=1, rgba=payload, opacity=0.5)

        latest = scene_buffer.latest_frame()
        assert latest is not None
        image = next(node for node in latest.nodes if isinstance(node, ImageNode))
        self.assertEqual(_rgba_at(image.rgba, 0, 0), (200, 100, 50, 128))
        self.assertEqual(_rgba_at(payload, 0, 0), (200, 100, 50, 255), "caller payload must not be mutated")

    def test_scene_frame_image_opacity_scales_cross_backend_payload(self) -> None:
        """Bugbot (local pass 1): with the torch accel tier active (the desktop
        extra), a numpy rgba payload hit the vectorized alpha scale and
        crashed with an uncaught AttributeError instead of falling back — the
        documented torch/numpy/accel payload contract must hold on every
        backend mix."""
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy not available")

        app, scene_buffer = self._scene_app()
        payload = np.full((1, 1, 4), (200, 100, 50, 255), dtype=np.uint8)

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            frame.image("assets/tile.png", x=0, y=0, width=1, height=1, rgba=payload, opacity=0.5)

        latest = scene_buffer.latest_frame()
        assert latest is not None
        image = next(node for node in latest.nodes if isinstance(node, ImageNode))
        self.assertEqual(_rgba_at(image.rgba, 0, 0), (200, 100, 50, 128))
        self.assertEqual(_rgba_at(payload, 0, 0), (200, 100, 50, 255), "caller payload must not be mutated")

    def test_scene_frame_image_validates_web_shim_contract(self) -> None:
        app, _ = self._scene_app()

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            for kwargs in (
                {"asset": "", "x": 1, "y": 2, "width": 4, "height": 4},
                {"asset": "a.png", "x": 1, "y": 2, "width": 0, "height": 4},
                {"asset": "a.png", "x": 1, "y": 2, "width": 4, "height": -1},
                {"asset": "a.png", "x": 1, "y": 2, "width": 4, "height": 4, "opacity": -0.1},
                {"asset": "a.png", "x": 1, "y": 2, "width": 4, "height": 4, "opacity": 1.1},
            ):
                with self.assertRaises(ValueError, msg=str(kwargs)):
                    frame.image(**kwargs)

    def test_scene_frame_shadow_emits_shadow_node(self) -> None:
        app, scene_buffer = self._scene_app()

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            frame.shadow(
                1,
                2,
                100,
                40,
                8.0,
                (0, 0, 0, 90),
                offset_x=0.0,
                offset_y=8.0,
                blur_radius=6.0,
                spread=-2.0,
                z_index=5,
            )

        latest = scene_buffer.latest_frame()
        assert latest is not None
        shadow = next(node for node in latest.nodes if isinstance(node, ShadowNode))
        self.assertEqual((shadow.x, shadow.y, shadow.width, shadow.height), (1.0, 2.0, 100.0, 40.0))
        self.assertEqual(shadow.radius, 8.0)
        self.assertEqual(shadow.color_rgba, (0, 0, 0, 90))
        self.assertEqual((shadow.offset_x, shadow.offset_y, shadow.blur_radius, shadow.spread), (0.0, 8.0, 6.0, -2.0))
        self.assertEqual(shadow.z_index, 5)

    def test_scene_frame_shadow_validates_web_shim_contract(self) -> None:
        app, _ = self._scene_app()

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            for args in (
                (1, 2, 0, 40, 8.0, (0, 0, 0, 90)),
                (1, 2, 100, 0, 8.0, (0, 0, 0, 90)),
                (1, 2, 100, 40, -1.0, (0, 0, 0, 90)),
            ):
                with self.assertRaises(ValueError, msg=str(args)):
                    frame.shadow(*args)
            with self.assertRaises(ValueError):
                frame.shadow(1, 2, 100, 40, 8.0, (0, 0, 0, 90), blur_radius=-1.0)

    def test_scene_frame_text_extension_params_reach_text_node(self) -> None:
        app, scene_buffer = self._scene_app()

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            frame.text(
                "hello",
                x=1,
                y=2,
                font_family="Switzer",
                max_width_px=200.0,
                line_height_px=32.0,
                letter_spacing_px=-2.0,
                font_weight=600,
                align_horizontal="CENTER",
                align_vertical="CENTER",
                box_width_px=488.0,
                box_height_px=32.0,
            )
            frame.text("plain", x=0, y=20)

        latest = scene_buffer.latest_frame()
        assert latest is not None
        texts = {node.text: node for node in latest.nodes if isinstance(node, TextNode)}
        styled = texts["hello"]
        self.assertEqual(styled.font_family, "Switzer")
        self.assertEqual(styled.max_width_px, 200.0)
        self.assertEqual(styled.line_height_px, 32.0)
        self.assertEqual(styled.letter_spacing_px, -2.0)
        self.assertEqual(styled.font_weight, 600)
        self.assertEqual(styled.align_horizontal, "CENTER")
        self.assertEqual(styled.align_vertical, "CENTER")
        self.assertEqual(styled.box_width_px, 488.0)
        self.assertEqual(styled.box_height_px, 32.0)
        plain = texts["plain"]
        self.assertIsNone(plain.line_height_px)
        self.assertEqual(plain.letter_spacing_px, 0.0)
        self.assertEqual(plain.font_weight, 400)
        self.assertEqual(plain.align_horizontal, "LEFT")
        self.assertEqual(plain.align_vertical, "TOP")
        self.assertIsNone(plain.box_width_px)
        self.assertIsNone(plain.box_height_px)

    def test_scene_frame_text_extension_params_validate_bounds(self) -> None:
        app, _ = self._scene_app()

        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            for kwargs in (
                {"line_height_px": 0.0},
                {"letter_spacing_px": float("nan")},
                {"font_weight": 0},
                {"align_horizontal": "MIDDLE"},
                {"align_vertical": "JUSTIFIED"},
                {"box_width_px": 0.0},
                {"box_height_px": -3.0},
                {"max_width_px": 0.0},
            ):
                with self.assertRaises(ValueError, msg=str(kwargs)):
                    frame.text("t", x=0, y=0, **kwargs)

    def test_draw_figma_scene_picks_up_core_image_shadow_and_text_natively(self) -> None:
        mapping = FigmaSceneMapping(
            frame=SceneGraphFrame(
                revision=1,
                logical_width=101,
                logical_height=101,
                display_width=101,
                display_height=101,
                ts_ns=1,
                nodes=(
                    ImageNode(image_id="assets/icons/send.svg", x=1, y=2, width=16, height=16, z_index=1),
                    ShadowNode(
                        x=4, y=4, width=40, height=20, radius=6.0,
                        color_rgba=(0, 0, 0, 90), offset_y=4.0, blur_radius=6.0, z_index=2,
                    ),
                    TextNode(
                        "hello", x=8, y=32, font_size_px=24,
                        line_height_px=32.0, letter_spacing_px=-1.0, font_weight=600,
                        align_horizontal="CENTER", align_vertical="CENTER",
                        box_width_px=80.0, box_height_px=32.0, z_index=3,
                    ),
                ),
            )
        )
        app, scene_buffer = self._scene_app()

        with app.scene_frame(clear=(255, 255, 255, 255)) as frame:
            self.assertTrue(hasattr(frame, "image"), "draw_figma_scene feature-detects image via hasattr")
            self.assertTrue(hasattr(frame, "shadow"), "draw_figma_scene feature-detects shadow via hasattr")
            warnings = draw_figma_scene(frame, mapping)

        self.assertEqual(warnings, (), "the core SceneFrame must serve image/shadow natively")
        latest = scene_buffer.latest_frame()
        assert latest is not None
        images = [node for node in latest.nodes if isinstance(node, ImageNode)]
        shadows = [node for node in latest.nodes if isinstance(node, ShadowNode)]
        texts = [node for node in latest.nodes if isinstance(node, TextNode)]
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0].image_id, "assets/icons/send.svg")
        self.assertEqual((images[0].x, images[0].y, images[0].width, images[0].height), (1.0, 2.0, 16.0, 16.0))
        self.assertEqual(len(shadows), 1)
        self.assertEqual((shadows[0].blur_radius, shadows[0].offset_y), (6.0, 4.0))
        self.assertEqual(len(texts), 1)
        self.assertEqual(texts[0].font_weight, 600)
        self.assertEqual(texts[0].line_height_px, 32.0)
        self.assertEqual(texts[0].align_horizontal, "CENTER")


if __name__ == "__main__":
    unittest.main()
