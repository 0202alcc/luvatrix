"""CPU scene rasterizer layer compositing.

The macOS Metal target draws CpuLayerNode/ImageNode textures with standard
source-alpha blending, so an art buffer alpha-clipped to a rounded
silhouette (Spotify Light's pill thumb, round 28) shows whatever is behind
it at the transparent pixels. The CPU rasterizer must composite the same
way — a straight copy paints the clipped corners' stale RGB and the two
render paths diverge.

The public draw path (App.scene_frame -> SceneFrame paints) must reach the
same CPU raster primitives the scene graph already renders: shadow layers,
image payloads, and the #411 text placement model (vertical/horizontal
centering, weight-hinted font files) mirrored here as end-to-end probes.
"""
from __future__ import annotations

import numpy as np
import pytest

from luvatrix_core.core.font_fallback import fallback_font_paths
from luvatrix_core.core.scene_graph import (
    CpuLayerNode,
    RectNode,
    SceneFrame,
)
from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame


def _frame(nodes) -> SceneFrame:
    return SceneFrame(
        revision=1,
        logical_width=8,
        logical_height=8,
        display_width=8,
        display_height=8,
        ts_ns=0,
        nodes=tuple(nodes),
    )


class TestLayerAlphaBlending:
    def test_transparent_pixels_show_the_backdrop(self):
        nodes = [
            RectNode(x=0, y=0, width=8, height=8, color_rgba=(20, 30, 40, 255), z_index=0),
            CpuLayerNode(x=0, y=0, width=2, height=2,
                         rgba=np.array([[(200, 100, 50, 0)] * 2] * 2, dtype=np.uint8),
                         z_index=1),
        ]
        img = rasterize_scene_frame(_frame(nodes))
        assert tuple(int(v) for v in img[0, 0, :3]) == (20, 30, 40), \
            "alpha-0 layer pixels must not paint over the backdrop"

    def test_opaque_pixels_paint_and_half_alpha_blends(self):
        rgba = np.zeros((2, 2, 4), dtype=np.uint8)
        rgba[0, 0] = (200, 100, 50, 255)
        rgba[0, 1] = (200, 100, 50, 128)
        nodes = [
            RectNode(x=0, y=0, width=8, height=8, color_rgba=(0, 0, 0, 255), z_index=0),
            CpuLayerNode(x=0, y=0, width=2, height=2, rgba=rgba, z_index=1),
        ]
        img = rasterize_scene_frame(_frame(nodes))
        assert tuple(int(v) for v in img[0, 0, :3]) == (200, 100, 50), "opaque paints as-is"
        blended = img[0, 1, :3].astype(int)
        expected = np.array([200, 100, 50]) * (128 / 255.0)
        assert all(abs(blended[i] - round(expected[i])) <= 1 for i in range(3)), \
            f"alpha 128 over black must halve the channels, got {tuple(blended)}"

    def test_partial_alpha_respects_the_backdrop_color(self):
        nodes = [
            RectNode(x=0, y=0, width=8, height=8, color_rgba=(255, 255, 255, 255), z_index=0),
            CpuLayerNode(x=0, y=0, width=1, height=1,
                         rgba=np.array([[(0, 0, 0, 128)]], dtype=np.uint8), z_index=1),
        ]
        img = rasterize_scene_frame(_frame(nodes))
        lum = int(img[0, 0, :3].sum()) / 3
        assert 120 <= lum <= 135, f"black at half alpha over white must land mid-gray, got {lum}"


class _NoopHDISource:
    def poll(self, window_active: bool, ts_ns: int) -> list:
        return []


def _public_scene_app(width: int, height: int):
    """An app whose scene draws land in a real SceneGraphBuffer."""
    from luvatrix.app import App
    from luvatrix_core.core.app_runtime import AppRuntime
    from luvatrix_core.core.hdi_thread import HDIThread
    from luvatrix_core.core.scene_graph import SceneGraphBuffer
    from luvatrix_core.core.sensor_manager import SensorManagerThread
    from luvatrix_core.core.window_matrix import WindowMatrix

    scene_buffer = SceneGraphBuffer()
    ctx = AppRuntime(
        matrix=WindowMatrix(width, height),
        hdi=HDIThread(source=_NoopHDISource()),
        sensor_manager=SensorManagerThread(providers={}),
    ).build_context({"window.write"})
    ctx.scene_buffer = scene_buffer
    app = App()
    app.init(ctx)
    return app, scene_buffer


def _render_public(app, scene_buffer):
    latest = scene_buffer.latest_frame()
    assert latest is not None, "scene frame never finalized"
    return np.asarray(rasterize_scene_frame(latest))


def _ink_top(image):
    ink = (image[:, :, :3] < 200).any(axis=2)
    rows, _cols = ink.nonzero()
    return int(rows.min())


def _ink_left(image):
    ink = (image[:, :, :3] < 200).any(axis=2)
    _rows, cols = ink.nonzero()
    return int(cols.min())


class TestPublicScenePaintPath:
    """The core SceneFrame paints must render on the CPU reference target."""

    def test_public_shadow_darkens_area_below_the_box(self):
        app, scene_buffer = _public_scene_app(400, 300)
        with app.scene_frame(clear=(255, 255, 255, 255)) as frame:
            frame.shadow(100, 100, 100, 40, 8.0, (0, 0, 0, 90), offset_y=8.0, blur_radius=6.0)
            frame.rounded_rect(x=100, y=100, width=100, height=40, radius=8.0, color=(255, 255, 255, 255))
        render = _render_public(app, scene_buffer)
        below_box = render[100 + 40 + 4, 100 + 50]
        above_shadow = render[100 - 20, 100 + 50]
        assert int(below_box[0]) < 250, "shadow should darken pixels below the box"
        assert int(above_shadow[0]) > 250, "pixels far above the shadow stay clean"

    def test_public_image_paints_payload_and_noops_without_one(self):
        payload = np.zeros((2, 2, 4), dtype=np.uint8)
        payload[:, :] = (200, 100, 50, 255)

        app, scene_buffer = _public_scene_app(8, 8)
        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            frame.image("tile.png", x=2, y=2, width=2, height=2, rgba=payload)
        painted = _render_public(app, scene_buffer)
        assert tuple(int(v) for v in painted[2, 2, :3]) == (200, 100, 50)

        app, scene_buffer = _public_scene_app(8, 8)
        with app.scene_frame(clear=(0, 0, 0, 255)) as frame:
            frame.image("tile.png", x=2, y=2, width=2, height=2)
        skipped = _render_public(app, scene_buffer)
        assert tuple(int(v) for v in skipped[2, 2, :3]) == (0, 0, 0), \
            "a geometry-only image node must no-op on the CPU target"

    @pytest.mark.skipif(not fallback_font_paths(), reason="no fallback fonts on this host")
    def test_public_text_vertical_centering_places_ink_around_box_center(self):
        app, scene_buffer = _public_scene_app(400, 300)
        with app.scene_frame(clear=(255, 255, 255, 255)) as frame:
            frame.text(
                "WW", x=20, y=40, font_size_px=24, color=(0, 0, 0, 255),
                line_height_px=32.0, align_vertical="TOP", box_height_px=60.0,
            )
        top = _render_public(app, scene_buffer)

        app, scene_buffer = _public_scene_app(400, 300)
        with app.scene_frame(clear=(255, 255, 255, 255)) as frame:
            frame.text(
                "WW", x=20, y=40, font_size_px=24, color=(0, 0, 0, 255),
                line_height_px=32.0, align_vertical="CENTER", box_height_px=60.0,
            )
        centered = _render_public(app, scene_buffer)

        assert 43 < _ink_top(top) < 52
        # Figma centers the line box with half-leading over the font's own
        # line height, mirroring the #411 probe's tolerance band.
        assert 55 < _ink_top(centered) < 75

    @pytest.mark.skipif(not fallback_font_paths(), reason="no fallback fonts on this host")
    def test_public_text_horizontal_centering_places_ink_around_box_center(self):
        app, scene_buffer = _public_scene_app(400, 300)
        with app.scene_frame(clear=(255, 255, 255, 255)) as frame:
            frame.text("WW", x=20, y=40, font_size_px=24, color=(0, 0, 0, 255),
                       align_horizontal="LEFT", box_width_px=300.0)
        left = _render_public(app, scene_buffer)

        app, scene_buffer = _public_scene_app(400, 300)
        with app.scene_frame(clear=(255, 255, 255, 255)) as frame:
            frame.text("WW", x=20, y=40, font_size_px=24, color=(0, 0, 0, 255),
                       align_horizontal="CENTER", box_width_px=300.0)
        centered = _render_public(app, scene_buffer)

        assert _ink_left(left) == 20
        assert 110 < _ink_left(centered) < 160

    @pytest.mark.skipif(not fallback_font_paths(), reason="no fallback fonts on this host")
    def test_public_text_font_weight_resolves_weight_hinted_files(self):
        import os
        import shutil
        import tempfile
        from pathlib import Path
        from unittest import mock

        from luvatrix_core.core import font_fallback as ff
        from luvatrix_core.core import scene_rasterizer

        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as raw_dir:
            font_dir = Path(raw_dir)
            source = root / "assets" / "fonts" / "Phosphor.ttf"
            shutil.copyfile(source, font_dir / "ParityFamily-Regular.ttf")
            shutil.copyfile(source, font_dir / "ParityFamily-Bold.ttf")

            with mock.patch.dict(os.environ, {"LUVATRIX_FONT_DIRS": str(font_dir)}):
                ff._CHAIN_CACHE.clear()
                scene_rasterizer._TEXT_MASK_CACHE.clear()
                real_get_chain = ff.get_font_chain
                resolved: list[object] = []

                def spy(family, size, weight=400):
                    chain = real_get_chain(family, size, weight=weight)
                    resolved.append(chain)
                    return chain

                app, scene_buffer = _public_scene_app(400, 300)
                with app.scene_frame(clear=(255, 255, 255, 255)) as frame:
                    frame.text("W", x=10, y=10, font_size_px=24, color=(0, 0, 0, 255),
                               font_family="ParityFamily", font_weight=700)
                with mock.patch.object(ff, "get_font_chain", spy):
                    _render_public(app, scene_buffer)
                ff._CHAIN_CACHE.clear()
                scene_rasterizer._TEXT_MASK_CACHE.clear()

            assert resolved, "the raster must resolve a font chain for the drawn text"
            bold_path = Path(getattr(resolved[0].primary.pil, "path", ""))
            assert bold_path.name == "ParityFamily-Bold.ttf", \
                "font_weight=700 through the public path must pick the weight-hinted file"


class TestBoxClampTruncation:
    """Alec's Dec 12 defect: session titles must end with an ellipsis
    inside their declared clamp box, mirroring the Figma design's own
    textAutoResize truncation and the rust runtime's clamp (PR #436)."""

    def _render(self, text: str, box_width_px):
        from luvatrix_core.core.scene_graph import ClearNode, SceneFrame, TextNode

        nodes = (
            ClearNode(color_rgba=(255, 255, 255, 255)),
            TextNode(
                text=text,
                x=18.0,
                y=40.0,
                font_size_px=14.0,
                color_rgba=(0, 0, 0, 255),
                box_width_px=box_width_px,
            ),
        )
        frame = SceneFrame(
            revision=1,
            logical_width=400,
            logical_height=120,
            display_width=400,
            display_height=120,
            ts_ns=0,
            nodes=nodes,
        )
        return rasterize_scene_frame(frame)

    def _ink_width(self, out) -> int:
        import numpy as np

        dark = (out[:, :, :3].astype(int).sum(axis=2) < 720)
        cols = np.where(dark.any(axis=0))[0]
        assert len(cols) > 0, "no ink rendered"
        return int(cols.max() - cols.min() + 1)

    def test_long_title_clamps_inside_its_box(self):
        out = self._render("Write a thesis statement for your agreement", 120.0)
        width = self._ink_width(out)
        assert width <= 124, f"the clamped title must fit the 120px box, got {width}"

    def test_short_title_is_never_truncated(self):
        clamped = self._ink_width(self._render("Energy Efficient Architecture", 600.0))
        free = self._ink_width(self._render("Energy Efficient Architecture", None))
        assert clamped == free, "an inside-the-box line is untouched"
