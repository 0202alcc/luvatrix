"""iOS Metal text must raster at drawable scale (Retina), not points."""

from __future__ import annotations

import unittest

from luvatrix_core.core.scene_graph import SceneFrame
from luvatrix_core.platform.ios import scene_target as ist


class IOSRetinaTextScaleTests(unittest.TestCase):
    """Port of macOS ``RetinaScaleTests``: points frames look 1.0 until drawable."""

    def _points_frame(self, presentation_mode=None) -> SceneFrame:
        return SceneFrame(
            logical_width=402,
            logical_height=874,
            display_width=402,  # points — the trap on iPhone sim
            display_height=874,
            revision=1,
            ts_ns=1,
            nodes=(),
            presentation_mode=presentation_mode,
        )

    def test_display_logical_ratio_is_1_for_points_frames(self) -> None:
        frame = self._points_frame()
        # Characterization of the old bug path used by iOS `_draw_text_nodes`.
        legacy = min(
            float(frame.display_width) / max(1.0, float(frame.logical_width)),
            float(frame.display_height) / max(1.0, float(frame.logical_height)),
        )
        self.assertEqual(legacy, 1.0)

    def test_text_raster_scale_follows_drawable(self) -> None:
        frame = self._points_frame()
        # iPhone 18 Pro sim is ~3x; 402pt → 1206px wide.
        self.assertEqual(ist._text_raster_scale(frame, 1206.0, 2622.0), 3.0)
        self.assertEqual(ist._text_raster_scale(frame, 402.0, 874.0), 1.0)

    def test_text_raster_scale_matches_viewport_policy(self) -> None:
        frame = self._points_frame()
        self.assertEqual(ist._text_raster_scale(frame, 1206.0, 800.0), 800.0 / 874.0)
        crop = self._points_frame(presentation_mode="crop_fit")
        self.assertEqual(ist._text_raster_scale(crop, 1206.0, 800.0), 1206.0 / 402.0)

    def test_drawable_pixel_extent_prefers_live_texture(self) -> None:
        class _Tex:
            def width(self):
                return 393

            def height(self):
                return 852

        class _Drawable:
            texture = _Tex()

        from luvatrix_core.targets.metal_target import MetalContext

        ctx = MetalContext(width=1179, height=2556, title="t")
        # Live texture is point-sized — report that so heal/raster stay consistent.
        self.assertEqual(
            ist._drawable_pixel_extent(_Drawable(), ctx),
            (393.0, 852.0),
        )

    def test_ensure_retina_drawable_size_heals_point_texture(self) -> None:
        class _Tex:
            def width(self):
                return 393

            def height(self):
                return 852

        class _Drawable:
            texture = _Tex()

        class _Layer:
            def __init__(self):
                self.size = None

            def setDrawableSize_(self, size):
                self.size = size

        from luvatrix_core.targets.metal_target import MetalContext

        layer = _Layer()
        ctx = MetalContext(width=1179, height=2556, title="t")
        self.assertTrue(ist._ensure_retina_drawable_size(layer, ctx, _Drawable()))
        self.assertIsNotNone(layer.size)


if __name__ == "__main__":
    unittest.main()
