from __future__ import annotations

import unittest

import torch
try:
    from matplotlib import font_manager
except ModuleNotFoundError:  # pragma: no cover - environment-dependent optional dependency
    font_manager = None

from luvatrix_core.core.app_runtime import AppContext
from luvatrix_core.core.sensor_manager import SensorSample
from luvatrix_core.core.ui_frame_renderer import MatrixUIFrameRenderer
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_ui.component_schema import CoordinatePoint
from luvatrix_ui.controls.stained_glass_button import StainedGlassButtonComponent
from luvatrix_ui.controls.svg_component import SVGComponent
from luvatrix_ui.text.component import TextComponent
from luvatrix_ui.text.renderer import FontSpec, TextAppearance, TextSizeSpec


class _NoopHDI:
    def poll_events(self, max_events: int):
        _ = max_events
        return []


class _NoopSensor:
    def read_sensor(self, sensor_type: str) -> SensorSample:
        return SensorSample(
            sample_id=1,
            ts_ns=1,
            sensor_type=sensor_type,
            status="UNAVAILABLE",
            value=None,
            unit=None,
        )


class MatrixUIFrameRendererTests(unittest.TestCase):
    def test_bitmap_cache_hits_for_repeat_svg_and_text_draws(self) -> None:
        from luvatrix_ui.component_schema import DisplayableArea

        renderer = MatrixUIFrameRenderer()
        renderer.set_bitmap_cache_enabled(True)
        area = DisplayableArea(content_width_px=80, content_height_px=50)
        svg = SVGComponent(
            component_id="rect",
            svg_markup='<svg width="10" height="5" viewBox="0 0 10 5"><rect x="0" y="0" width="10" height="5" fill="#ff0000"/></svg>',
            position=CoordinatePoint(3.0, 4.0, "screen_tl"),
            width=20.0,
            height=10.0,
        )
        text = TextComponent(
            component_id="txt",
            text="cache",
            position=CoordinatePoint(4.0, 20.0, "screen_tl"),
            appearance=TextAppearance(color_hex="#ffffff"),
            size=TextSizeSpec(unit="px", value=14.0),
        )

        renderer.begin_frame(area, clear_color=(0, 0, 0, 255))
        svg.render(renderer)
        text.render(renderer, area)
        renderer.end_frame()

        renderer.begin_frame(area, clear_color=(0, 0, 0, 255))
        svg.render(renderer)
        text.render(renderer, area)
        renderer.end_frame()
        stats = renderer.consume_bitmap_cache_stats()
        self.assertTrue(bool(stats.get("enabled", False)))
        self.assertGreaterEqual(int(stats.get("hits", 0)), 2)
        self.assertEqual(int(stats.get("misses", 0)), 0)

    def test_text_bitmap_cache_weight_matches_uncached_pixels(self) -> None:
        from luvatrix_ui.component_schema import DisplayableArea

        # The cached path rasterizes into a uint8 bitmap intermediate, so glyph
        # coverage is quantized one extra time; cached frames may differ from
        # uncached frames by at most 1 LSB. Dropping the weight instead costs
        # whole synthetic-bold strokes (diffs of tens-to-hundreds of LSBs).
        area = DisplayableArea(content_width_px=80, content_height_px=50)
        for weight in (400, 500, 700, 900):
            with self.subTest(weight=weight):
                uncached = MatrixUIFrameRenderer()
                uncached.set_bitmap_cache_enabled(False)
                cached = MatrixUIFrameRenderer()
                cached.set_bitmap_cache_enabled(True)
                text = TextComponent(
                    component_id="txt",
                    text="bold",
                    position=CoordinatePoint(4.0, 6.0, "screen_tl"),
                    appearance=TextAppearance(color_hex="#ffffff"),
                    size=TextSizeSpec(unit="px", value=14.0),
                    font=FontSpec(weight=weight),
                )
                uncached.begin_frame(area, clear_color=(0, 0, 0, 255))
                text.render(uncached, area)
                frame_uncached = uncached.end_frame()
                cached.begin_frame(area, clear_color=(0, 0, 0, 255))
                text.render(cached, area)
                frame_cached = cached.end_frame()
                stats = cached.consume_bitmap_cache_stats()
                self.assertGreaterEqual(int(stats.get("misses", 0)), 1)
                max_diff = int((frame_cached.int() - frame_uncached.int()).abs().max().item())
                self.assertLessEqual(max_diff, 1)

    def test_text_bitmap_cache_weights_coexist_as_distinct_entries(self) -> None:
        from luvatrix_ui.component_schema import DisplayableArea

        # One renderer, one cache: both weights must coexist as distinct
        # entries. Guards _text_bitmap_key's weight component — a regression
        # dropping it would serve the weight-400 bitmap to the weight-700
        # command (a cache hit instead of a fresh miss) and the frames would
        # come out identical.
        area = DisplayableArea(content_width_px=80, content_height_px=50)
        renderer = MatrixUIFrameRenderer()
        renderer.set_bitmap_cache_enabled(True)
        frames = []
        for weight in (400, 700):
            text = TextComponent(
                component_id="txt",
                text="bold",
                position=CoordinatePoint(4.0, 6.0, "screen_tl"),
                appearance=TextAppearance(color_hex="#ffffff"),
                size=TextSizeSpec(unit="px", value=14.0),
                font=FontSpec(weight=weight),
            )
            renderer.begin_frame(area, clear_color=(0, 0, 0, 255))
            text.render(renderer, area)
            frames.append(renderer.end_frame())
            # begin_frame resets the counters, so these are per-draw: each
            # weight must rasterize fresh (a miss) rather than serve the other
            # weight's cached bitmap (a hit).
            stats = renderer.consume_bitmap_cache_stats()
            self.assertEqual(int(stats.get("misses", 0)), 1)
            self.assertEqual(int(stats.get("hits", 0)), 0)
        self.assertFalse(torch.equal(frames[0], frames[1]))

    def test_text_bitmap_cache_bold_ink_survives_bitmap_edge(self) -> None:
        from luvatrix_ui.component_schema import DisplayableArea

        # Synthetic bold shifts glyph masks up to 1px right/down, so a trailing
        # glyph whose ink extends past its advance boundary paints its +1px bold
        # copy beyond the cached bitmap's edge-sized canvas while the uncached
        # path paints it onto the frame. Probing the renderer's resolved atlas
        # keeps this golden zero-font-bytes: any glyph inking past its advance
        # works, and environments whose font has none skip with that reason.
        probe_renderer = MatrixUIFrameRenderer()
        atlas = probe_renderer._ensure_atlas(FontSpec(), 14.0)
        trailing = None
        for ch in "#%&@AKRTVWXYZ_kw":
            glyph = probe_renderer._ensure_glyph(atlas, ch)
            ink_right = float(glyph.x_offset) + int(glyph.alpha_mask.shape[1])
            if ink_right > float(glyph.advance) + 1e-9:
                trailing = ch
                break
        if trailing is None:
            self.skipTest("no glyph in the environment font inks past its advance")

        area = DisplayableArea(content_width_px=80, content_height_px=50)
        text = TextComponent(
            component_id="txt",
            text=f"edge {trailing}",
            position=CoordinatePoint(4.0, 6.0, "screen_tl"),
            appearance=TextAppearance(color_hex="#ffffff"),
            size=TextSizeSpec(unit="px", value=14.0),
            font=FontSpec(weight=700),
        )
        uncached = MatrixUIFrameRenderer()
        uncached.set_bitmap_cache_enabled(False)
        uncached.begin_frame(area, clear_color=(0, 0, 0, 255))
        text.render(uncached, area)
        frame_uncached = uncached.end_frame()
        cached = MatrixUIFrameRenderer()
        cached.set_bitmap_cache_enabled(True)
        cached.begin_frame(area, clear_color=(0, 0, 0, 255))
        text.render(cached, area)
        frame_cached = cached.end_frame()
        stats = cached.consume_bitmap_cache_stats()
        self.assertGreaterEqual(int(stats.get("misses", 0)), 1)
        max_diff = int((frame_cached.int() - frame_uncached.int()).abs().max().item())
        self.assertLessEqual(max_diff, 1)

    def test_svg_renders_to_explicit_target_size(self) -> None:
        renderer = MatrixUIFrameRenderer()
        from luvatrix_ui.component_schema import DisplayableArea

        renderer.begin_frame(DisplayableArea(content_width_px=40, content_height_px=30), clear_color=(0, 0, 0, 255))
        svg = SVGComponent(
            component_id="rect",
            svg_markup='<svg width="10" height="5" viewBox="0 0 10 5"><rect x="0" y="0" width="10" height="5" fill="#ff0000"/></svg>',
            position=CoordinatePoint(3.0, 4.0, "screen_tl"),
            width=20.0,
            height=10.0,
        )
        batch = svg.render(renderer)
        self.assertEqual(len(batch.commands), 1)
        frame = renderer.end_frame()

        self.assertEqual(tuple(frame.shape), (30, 40, 4))
        self.assertTrue(torch.equal(frame[6, 5, :3], torch.tensor([255, 0, 0], dtype=torch.uint8)))
        self.assertTrue(torch.equal(frame[0, 0, :3], torch.tensor([0, 0, 0], dtype=torch.uint8)))
        self.assertTrue(torch.equal(frame[13, 23, :3], torch.tensor([0, 0, 0], dtype=torch.uint8)))

    def test_app_context_finalizes_svg_components_to_matrix(self) -> None:
        matrix = WindowMatrix(20, 20)
        ctx = AppContext(
            matrix=matrix,
            hdi=_NoopHDI(),  # type: ignore[arg-type]
            sensor_manager=_NoopSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
        )
        renderer = MatrixUIFrameRenderer()
        svg = SVGComponent(
            component_id="dot",
            svg_markup='<svg width="4" height="4" viewBox="0 0 4 4"><rect x="0" y="0" width="4" height="4" fill="#00ff00"/></svg>',
            position=CoordinatePoint(2.0, 3.0, "screen_tl"),
            width=6.0,
            height=6.0,
        )

        ctx.begin_ui_frame(renderer)
        ctx.mount_component(svg)
        event = ctx.finalize_ui_frame()

        self.assertEqual(event.revision, 1)
        snap = ctx.read_matrix_snapshot()
        self.assertTrue(torch.equal(snap[4, 4, :3], torch.tensor([0, 255, 0], dtype=torch.uint8)))

    def test_text_measure_and_draw_batch(self) -> None:
        renderer = MatrixUIFrameRenderer()
        from luvatrix_ui.component_schema import DisplayableArea
        from luvatrix_ui.text.renderer import TextMeasureRequest

        renderer.begin_frame(DisplayableArea(content_width_px=80, content_height_px=50), clear_color=(0, 0, 0, 255))
        text = TextComponent(
            component_id="txt",
            text="hello",
            position=CoordinatePoint(4.0, 6.0, "screen_tl"),
            appearance=TextAppearance(color_hex="#ffffff"),
            size=TextSizeSpec(unit="px", value=14.0),
        )
        metrics = renderer.measure_text(
            TextMeasureRequest(
                text="hello",
                font=FontSpec(),
                font_size_px=14.0,
                appearance=TextAppearance(color_hex="#ffffff"),
            )
        )
        self.assertGreater(metrics.width_px, 0.0)
        batch = text.render(renderer, DisplayableArea(content_width_px=80, content_height_px=50))
        self.assertEqual(len(batch.commands), 1)
        frame = renderer.end_frame()
        self.assertGreater(int(frame[:, :, :3].sum().item()), 0)

    def test_text_file_font_support(self) -> None:
        if font_manager is None:
            self.skipTest("matplotlib is not installed")
        renderer = MatrixUIFrameRenderer()
        from luvatrix_ui.component_schema import DisplayableArea
        from luvatrix_ui.text.renderer import TextMeasureRequest

        font_path = font_manager.findfont("DejaVu Sans")
        renderer.begin_frame(DisplayableArea(content_width_px=60, content_height_px=40), clear_color=(0, 0, 0, 255))
        metrics = renderer.measure_text(
            TextMeasureRequest(
                text="abc",
                font=FontSpec(family="", file_path=font_path),
                font_size_px=12.0,
                appearance=TextAppearance(color_hex="#ffffff"),
            )
        )
        self.assertGreater(metrics.width_px, 0.0)
        frame = renderer.end_frame()
        self.assertEqual(tuple(frame.shape), (40, 60, 4))

    def test_stained_glass_backdrop_cache_hits_on_repeated_frame(self) -> None:
        from luvatrix_ui.component_schema import DisplayableArea

        renderer = MatrixUIFrameRenderer()
        area = DisplayableArea(content_width_px=80, content_height_px=50)
        button = StainedGlassButtonComponent(
            component_id="cta",
            position=CoordinatePoint(8.0, 6.0, "screen_tl"),
            width=40.0,
            height=24.0,
            label="go",
            backdrop_cache_enabled=True,
            roi_inset_px=0.0,
            downsample_factor=1,
        )

        renderer.begin_frame(area, clear_color=(10, 20, 30, 255))
        button.render(renderer)
        renderer.end_frame()
        first = renderer.consume_stained_glass_cache_stats()

        renderer.begin_frame(area, clear_color=(10, 20, 30, 255))
        button.render(renderer)
        renderer.end_frame()
        second = renderer.consume_stained_glass_cache_stats()

        self.assertGreaterEqual(int(first.get("misses", 0)), 1)
        self.assertGreaterEqual(int(second.get("hits", 0)), 1)
        self.assertGreaterEqual(int(second.get("entry_count", 0)), 1)

    def test_stained_glass_downsample_and_roi_path_renders(self) -> None:
        from luvatrix_ui.component_schema import DisplayableArea

        renderer = MatrixUIFrameRenderer()
        area = DisplayableArea(content_width_px=120, content_height_px=80)
        button = StainedGlassButtonComponent(
            component_id="cta",
            position=CoordinatePoint(10.0, 10.0, "screen_tl"),
            width=80.0,
            height=48.0,
            label="drag",
            backdrop_cache_enabled=True,
            roi_inset_px=3.0,
            downsample_factor=2,
        )
        renderer.begin_frame(area, clear_color=(30, 40, 50, 255))
        button.render(renderer)
        frame = renderer.end_frame()
        stats = renderer.consume_stained_glass_cache_stats()
        self.assertEqual(tuple(frame.shape), (80, 120, 4))
        self.assertGreater(int(frame[:, :, :3].sum().item()), 0)
        self.assertGreaterEqual(int(stats.get("misses", 0)), 1)

    def test_app_context_finalizes_mixed_text_and_svg_components(self) -> None:
        matrix = WindowMatrix(24, 24)
        ctx = AppContext(
            matrix=matrix,
            hdi=_NoopHDI(),  # type: ignore[arg-type]
            sensor_manager=_NoopSensor(),  # type: ignore[arg-type]
            granted_capabilities={"window.write"},
        )
        renderer = MatrixUIFrameRenderer()
        svg = SVGComponent(
            component_id="shape",
            svg_markup='<svg width="4" height="4"><rect x="0" y="0" width="4" height="4" fill="#0000ff"/></svg>',
            position=CoordinatePoint(10.0, 10.0, "screen_tl"),
            width=8.0,
            height=8.0,
        )
        text = TextComponent(
            component_id="label",
            text="x",
            position=CoordinatePoint(1.0, 1.0, "screen_tl"),
            appearance=TextAppearance(color_hex="#ffffff"),
            size=TextSizeSpec(unit="px", value=12.0),
        )
        ctx.begin_ui_frame(renderer)
        ctx.mount_component(svg)
        ctx.mount_component(text)
        ctx.finalize_ui_frame()
        snap = ctx.read_matrix_snapshot()
        self.assertGreater(int(snap[:, :, :3].sum().item()), 0)


if __name__ == "__main__":
    unittest.main()
