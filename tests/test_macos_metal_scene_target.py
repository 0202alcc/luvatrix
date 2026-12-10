from __future__ import annotations

import os
import types
import unittest
import unittest.mock
import contextlib
import ctypes
import io

from luvatrix_core.core.scene_graph import CircleNode, ClearNode, CpuLayerNode, ImageNode, RectNode, RoundedRectNode, SceneFrame, ShaderRectNode, ShadowNode, TextNode
from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame
from luvatrix_core.platform.macos import metal_scene_target as mst
from luvatrix_core.platform.macos.metal_scene_target import (
    _MacOSMetalSceneState,
    _ReusableMetalBuffer,
    _clear_color,
    _collect_circle_instances,
    _collect_rect_instances,
    _collect_rounded_rect_instances,
    _needs_z_ordered_batches,
    _plan_z_ordered_batches,
    _scene_view_uniform,
    _write_reusable_float_buffer,
)


class _FakeContents:
    def __init__(self, storage: bytearray) -> None:
        self.storage = storage

    def as_buffer(self, length: int) -> memoryview:
        return memoryview(self.storage)[:length]


class _FakeBuffer:
    def __init__(self, capacity: int) -> None:
        self.storage = bytearray(capacity)

    def contents(self) -> _FakeContents:
        return _FakeContents(self.storage)


class _FakeDevice:
    def __init__(self) -> None:
        self.allocations: list[int] = []

    def newBufferWithLength_options_(self, capacity: int, _options: int) -> _FakeBuffer:
        self.allocations.append(capacity)
        return _FakeBuffer(capacity)


class MacOSMetalSceneTargetTests(unittest.TestCase):
    def test_scene_view_uniform_carries_content_translation(self) -> None:
        frame = SceneFrame(1, 200, 100, 200, 100, 1, (), content_offset_x=3.5, content_offset_y=17.25)

        self.assertEqual(list(_scene_view_uniform(frame)), [200.0, 100.0, 3.5, 17.25])

    def test_reusable_float_buffer_grows_by_capacity_and_reuses_allocation(self) -> None:
        device = _FakeDevice()
        slot = _ReusableMetalBuffer()
        small = (ctypes.c_float * 8)(*range(8))
        large = (ctypes.c_float * 2048)(*range(2048))

        first = _write_reusable_float_buffer(device, slot, small)
        second = _write_reusable_float_buffer(device, slot, small)
        grown = _write_reusable_float_buffer(device, slot, large)

        self.assertIs(first, second)
        self.assertIsNot(grown, first)
        self.assertEqual(len(device.allocations), 2)
        self.assertGreaterEqual(slot.capacity_bytes, ctypes.sizeof(large))
        self.assertEqual(bytes(grown.storage[: ctypes.sizeof(large)]), bytes(large))

    def test_collect_rect_instances_batches_rect_like_nodes(self) -> None:
        frame = SceneFrame(
            logical_width=100,
            logical_height=80,
            display_width=100,
            display_height=80,
            revision=1,
            ts_ns=1,
            nodes=(
                ClearNode((1, 2, 3, 255)),
                RectNode(1, 2, 3, 4, (10, 20, 30, 255)),
                # radius > 0 leaves the plain-rect batch (rounded pipeline)
                RoundedRectNode(5, 6, 7, 8, 2, (40, 50, 60, 128)),
                # radius == 0 stays on the cheap plain-rect path
                RoundedRectNode(13, 14, 15, 16, 0, (50, 60, 70, 128)),
                ShaderRectNode(9, 10, 11, 12, shader="solid", color_rgba=(70, 80, 90, 64)),
                CircleNode(20, 30, 5, (100, 110, 120, 255)),
                TextNode("not batched", 1, 1),
            ),
        )

        rects = _collect_rect_instances(frame)

        self.assertEqual(len(rects), 3)
        self.assertEqual(rects[0][:4], (1.0, 2.0, 3.0, 4.0))
        self.assertEqual(rects[1][:4], (13.0, 14.0, 15.0, 16.0))
        self.assertEqual(rects[2][:4], (9.0, 10.0, 11.0, 12.0))

    def test_collect_rounded_rect_instances_honors_radius(self) -> None:
        """Mac round-3 evidence: RoundedRectNode.radius was dropped entirely,
        so the login wall's glass-tint underlay rasterized square behind the
        (correctly rounded) native glass. The rounded pipeline must receive
        the radius in points alongside the fill."""
        frame = SceneFrame(
            logical_width=1280,
            logical_height=800,
            display_width=1280,
            display_height=800,
            revision=1,
            ts_ns=1,
            nodes=(
                RoundedRectNode(450, 420, 380, 40, 20, (255, 255, 255, 24)),
                RectNode(0, 0, 1280, 800, (18, 18, 18, 255)),
                CircleNode(20, 30, 5, (100, 110, 120, 255)),
            ),
        )

        rounded = _collect_rounded_rect_instances(frame)

        self.assertEqual(len(rounded), 1)
        inst = rounded[0]
        self.assertEqual(len(inst), 16)  # same packing as circle instances
        self.assertEqual(inst[:4], (450.0, 420.0, 380.0, 40.0))
        self.assertEqual(inst[4:8], (1.0, 1.0, 1.0, 24 / 255.0))
        self.assertEqual(inst[8:12], (0.0, 0.0, 0.0, 0.0))  # no stroke
        self.assertEqual(inst[12], 20.0)  # corner radius in points

    def test_collect_rounded_rect_instances_clamps_radius(self) -> None:
        frame = SceneFrame(
            logical_width=100,
            logical_height=80,
            display_width=100,
            display_height=80,
            revision=1,
            ts_ns=1,
            nodes=(RoundedRectNode(0, 0, 90, 36, 50, (1, 2, 3, 255)),),
        )

        rounded = _collect_rounded_rect_instances(frame)

        self.assertEqual(rounded[0][12], 18.0)  # min(w, h) / 2

    def test_collect_rounded_rect_instances_skips_zero_radius(self) -> None:
        frame = SceneFrame(
            logical_width=100,
            logical_height=80,
            display_width=100,
            display_height=80,
            revision=1,
            ts_ns=1,
            nodes=(RoundedRectNode(1, 2, 3, 4, 0, (10, 20, 30, 255)),),
        )

        self.assertEqual(_collect_rounded_rect_instances(frame), [])

    def test_collect_rounded_rect_instances_packs_stroke(self) -> None:
        """NATIVE-05 candidate 2: the SDF pipeline must receive the stroke in
        the same instance slots circles use (8-11 = stroke rgba, 13 =
        stroke width), or stroked frames render unstroked on Metal."""
        frame = SceneFrame(
            logical_width=100,
            logical_height=80,
            display_width=100,
            display_height=80,
            revision=1,
            ts_ns=1,
            nodes=(
                RoundedRectNode(
                    5, 6, 40, 20, 8, (255, 255, 255, 255),
                    stroke_rgba=(190, 192, 191, 255), stroke_width=0.5,
                ),
            ),
        )

        rounded = _collect_rounded_rect_instances(frame)

        self.assertEqual(len(rounded), 1)
        inst = rounded[0]
        self.assertEqual(inst[8:12], (190 / 255.0, 192 / 255.0, 191 / 255.0, 1.0))
        self.assertEqual(inst[12], 8.0)  # corner radius stays in params.x
        self.assertEqual(inst[13], 0.5)  # stroke width rides params.y

    def test_collect_rounded_rect_instances_keeps_zero_radius_with_stroke(self) -> None:
        """The Figma mapping emits zero-radius rounded rects for stroked
        square frames (the assistant sidebar: radius 0, stroke 0.5). Routing
        those to the plain-rect path silently dropped the stroke; a
        degenerate radius with an active stroke must stay on the SDF path,
        where radius 0 is exact."""
        frame = SceneFrame(
            logical_width=100,
            logical_height=80,
            display_width=100,
            display_height=80,
            revision=1,
            ts_ns=1,
            nodes=(
                RoundedRectNode(
                    0, 0, 256, 1080, 0, (255, 255, 255, 255),
                    stroke_rgba=(190, 192, 191, 255), stroke_width=0.5,
                ),
            ),
        )

        rounded = _collect_rounded_rect_instances(frame)
        rects = _collect_rect_instances(frame)

        self.assertEqual(len(rounded), 1)
        self.assertEqual(rects, [])
        self.assertEqual(mst._pass_kind_for_node(frame.nodes[0]), "rounded")

    def test_rounded_rect_shader_source_renders_stroke_ring(self) -> None:
        """The rounded-rect vertex/fragment pair must carry and composite the
        stroke like circles do: RoundedRectOut passes the stroke color and
        width, and the fragment gates on them and composites the ring over
        the fill (otherwise packing the stroke values would be inert)."""
        msl = mst._SCENE_MSL
        struct_start = msl.index("struct RoundedRectOut {")
        vertex_start = msl.index("vertex RoundedRectOut rounded_rect_vertex")
        fragment_start = msl.index("fragment float4 rounded_rect_fragment")
        fragment_end = msl.index("struct QuadUniforms {")
        struct_and_vertex = msl[struct_start:fragment_start]
        fragment_body = msl[fragment_start:fragment_end]

        self.assertIn("float4 stroke_color;", struct_and_vertex)
        self.assertIn("float stroke_width;", struct_and_vertex)
        self.assertIn("out.stroke_color = inst.stroke_color;", struct_and_vertex)
        self.assertIn("out.stroke_width = inst.params.y;", struct_and_vertex)
        self.assertIn("in.stroke_width", fragment_body)
        self.assertIn("in.stroke_color", fragment_body)
        self.assertIn("mix(fill, stroke, stroke_alpha)", fragment_body)

    def test_collect_circle_instances_batches_circles_separately(self) -> None:
        frame = SceneFrame(
            logical_width=100,
            logical_height=80,
            display_width=100,
            display_height=80,
            revision=1,
            ts_ns=1,
            nodes=(
                CircleNode(20, 30, 5, (100, 110, 120, 255), stroke_rgba=(10, 20, 30, 128), stroke_width=2),
                RectNode(1, 2, 3, 4, (10, 20, 30, 255)),
            ),
        )

        circles = _collect_circle_instances(frame)

        self.assertEqual(len(circles), 1)
        self.assertEqual(circles[0][:4], (15.0, 25.0, 10.0, 10.0))
        self.assertEqual(circles[0][4:8], (100 / 255.0, 110 / 255.0, 120 / 255.0, 1.0))
        self.assertEqual(circles[0][8:12], (10 / 255.0, 20 / 255.0, 30 / 255.0, 128 / 255.0))
        self.assertEqual(circles[0][12], 0.4)

    def test_clear_color_uses_scene_clear_node(self) -> None:
        frame = SceneFrame(10, 10, 10, 10, 1, 1, nodes=(ClearNode((4, 5, 6, 7)),))

        self.assertEqual(_clear_color(frame, (0, 0, 0, 255)), (4, 5, 6, 7))


class RetinaScaleTests(unittest.TestCase):
    """Live Mac bug (Alec on `9f8b157`): "everything looks pixelated". The
    window is sized in POINTS (1280x800), so the submitted frame's display ==
    logical dims and `_frame_scale` is 1.0 — text textures rasterized at 1x
    while the Retina drawable is 2560x1600 → 2x GPU upscale → chunky text.
    Text must raster at the DRAWABLE scale, same as the viewport."""

    def _points_frame(self, presentation_mode=None) -> SceneFrame:
        return SceneFrame(
            logical_width=1280,
            logical_height=800,
            display_width=1280,   # points, not device pixels — the trap
            display_height=800,
            revision=1,
            ts_ns=1,
            nodes=(),
            presentation_mode=presentation_mode,
        )

    def test_frame_scale_is_1_for_points_frames(self) -> None:
        # Characterization of the bug: display==logical yields 1.0 even on a
        # 2x Retina drawable — this is why text rastered at 1x.
        self.assertEqual(mst._frame_scale(self._points_frame()), 1.0)

    def test_text_raster_scale_follows_drawable(self) -> None:
        frame = self._points_frame()
        self.assertEqual(mst._text_raster_scale(frame, 2560.0, 1600.0), 2.0)
        self.assertEqual(mst._text_raster_scale(frame, 1280.0, 800.0), 1.0)

    def test_text_raster_scale_matches_viewport_policy(self) -> None:
        # Default presentation: min() like _viewport; crop_fit: max().
        frame = self._points_frame()
        self.assertEqual(mst._text_raster_scale(frame, 2560.0, 800.0), 1.0)
        crop = self._points_frame(presentation_mode="crop_fit")
        self.assertEqual(mst._text_raster_scale(crop, 2560.0, 800.0), 2.0)


class _FakeScaleWindow:
    def __init__(self, scale: float) -> None:
        self.scale = scale

    def backingScaleFactor(self) -> float:
        return self.scale


class _FakeScaleLayer:
    def __init__(self) -> None:
        self.contents_scale: float | None = None
        self.drawable_size = None

    def setContentsScale_(self, scale) -> None:
        self.contents_scale = scale

    def setDrawableSize_(self, size) -> None:
        self.drawable_size = size


class LayerScaleLogTests(unittest.TestCase):
    """The Mac pass needs a stderr line proving what scale took — silent
    1x is exactly the failure mode we're killing."""

    def test_resize_applies_backing_scale_and_logs_once_per_change(self) -> None:
        from luvatrix_core.platform.macos.window_system import MacOSWindowHandle

        layer = _FakeScaleLayer()
        window = _FakeScaleWindow(2.0)
        handle = MacOSWindowHandle(window=window, layer=layer)
        log_state: dict = {}

        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            mst._resize_layer_for_window(layer, handle, 1280, 800, _log_state=log_state)
            mst._resize_layer_for_window(layer, handle, 1280, 800, _log_state=log_state)

        self.assertEqual(layer.contents_scale, 2.0)
        self.assertEqual((layer.drawable_size[0], layer.drawable_size[1]), (2560.0, 1600.0))
        self.assertIn("contentsScale=2.0", buf.getvalue())
        self.assertIn("drawable=2560x1600", buf.getvalue())
        self.assertEqual(buf.getvalue().count("contentsScale="), 1,
                         "called every present — must log only on change")

        window.scale = 1.0  # dragged to a 1x external display
        buf2 = io.StringIO()
        with contextlib.redirect_stderr(buf2):
            mst._resize_layer_for_window(layer, handle, 1280, 800, _log_state=log_state)
        self.assertIn("contentsScale=1.0", buf2.getvalue())


class _FakeTexture:
    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.uploads: list = []

    def replaceRegion_mipmapLevel_withBytes_bytesPerRow_(self, _region, _level, payload, _bpr) -> None:
        try:
            data: object = bytes(payload)
        except TypeError:
            # iOS uploads hand a raw c_void_p pointer; read the bytes it addresses.
            try:
                data = ctypes.string_at(int(payload), self.width * self.height * 4)
            except Exception:
                data = None
        self.uploads.append(data)


def _bare_state() -> _MacOSMetalSceneState:
    return _MacOSMetalSceneState(
        device=object(),
        command_queue=None,
        rect_pipeline_state=None,
        circle_pipeline_state=None,
        rounded_rect_pipeline_state=None,
        textured_pipeline_state=None,
        atlas_pipeline_state=None,
        sampler_state=None,
        window_handle=None,
        window_system=None,
    )


class DynamicLayerTextureCacheTests(unittest.TestCase):
    """Live Mac bug (round-6c screenshot): every track card rendered the SAME
    photo. Root cause — one shared `state.dynamic_texture` re-uploaded per
    CpuLayerNode; Metal samples at execution time, so every quad drew the
    LAST upload of the frame. Textures must be keyed by content."""

    def _layer(self, rgba, x: float = 0.0):
        from luvatrix_core.core.scene_graph import CpuLayerNode

        return CpuLayerNode(x, 0.0, float(rgba.shape[1]), float(rgba.shape[0]), rgba, 2)

    def _rgba(self, rgb, size: int = 8):
        np = __import__("numpy")
        return np.full((size, size, 4), (*rgb, 255), dtype=np.uint8)

    def _patched_create(self, made: list):
        def fake_create(_device, w, h):
            tex = _FakeTexture(w, h)
            made.append(tex)
            return tex

        return unittest.mock.patch.object(mst, "_create_texture", side_effect=fake_create)

    def test_distinct_content_gets_distinct_textures(self) -> None:
        state = _bare_state()
        made: list = []
        with self._patched_create(made):
            red = mst._cached_dynamic_layer_texture(state, self._layer(self._rgba((200, 0, 0))))
            blue = mst._cached_dynamic_layer_texture(state, self._layer(self._rgba((0, 0, 200)), x=40.0))
        self.assertIsNot(red, blue, "two art images must not share one texture")
        self.assertEqual(len(made), 2)

    def test_repeat_content_reuses_texture_without_reupload(self) -> None:
        state = _bare_state()
        made: list = []
        art = self._rgba((0, 200, 0))
        with self._patched_create(made):
            first = mst._cached_dynamic_layer_texture(state, self._layer(art))
            second = mst._cached_dynamic_layer_texture(state, self._layer(art, x=40.0))
        self.assertIs(first, second)
        self.assertEqual(len(first.uploads), 1, "cache hit must not re-upload pixels")
        self.assertEqual(len(made), 1)

    def test_cache_is_bounded_lru(self) -> None:
        state = _bare_state()
        made: list = []
        limit = mst._DYNAMIC_LAYER_TEXTURE_LIMIT
        with self._patched_create(made):
            for i in range(limit + 8):
                mst._cached_dynamic_layer_texture(state, self._layer(self._rgba((i % 250, 0, 0))))
            self.assertLessEqual(len(state.dynamic_layer_textures), limit)
            evicted = mst._cached_dynamic_layer_texture(state, self._layer(self._rgba((0, 0, 0))))
        # The oldest entry was evicted, so image 0 creates a fresh texture.
        self.assertIn(evicted, made[1:])


class MacOSMetalZOrderedBatchTests(unittest.TestCase):
    """Mac round-11 evidence: the Metal encoder drew every rect, then every
    circle, then every rounded rect, then every texture — z_index only ordered
    nodes *within* a kind. A CircleNode at z=12 (spotify_light's play/pause
    button) was painted over by the pill's RoundedRectNode plates at z=10, so
    the white circle read as the pill's dark tint (43,43,43) on screen while
    the CPU raster and the MCP scene readback — both z-ordered — showed white.
    The z-ordered batch planner must interleave kinds exactly like the CPU
    raster does."""

    @staticmethod
    def _frame(nodes) -> SceneFrame:
        return SceneFrame(
            logical_width=200,
            logical_height=100,
            display_width=200,
            display_height=100,
            revision=1,
            ts_ns=1,
            nodes=tuple(nodes),
        )

    def test_grouped_kind_passes_do_not_need_z_ordered_batches(self) -> None:
        frame = self._frame([
            RectNode(0, 0, 10, 10, (1, 2, 3, 255), z_index=0),
            CircleNode(5, 5, 4, (255, 255, 255, 255), z_index=1),
            RoundedRectNode(0, 0, 10, 10, 4, (9, 9, 9, 255), z_index=2),
            TextNode("hi", 0, 0, z_index=3),
        ])
        self.assertFalse(_needs_z_ordered_batches(frame))

    def test_circle_between_rounded_and_text_needs_z_ordered_batches(self) -> None:
        # The dock pattern that rendered the pause circle dark on Mac.
        frame = self._frame([
            RoundedRectNode(0, 0, 100, 40, 20, (22, 22, 22, 255), z_index=10),
            CircleNode(50, 20, 15, (225, 225, 225, 255), z_index=12),
            TextNode("||", 45, 14, z_index=13),
        ])
        self.assertTrue(_needs_z_ordered_batches(frame))

    def test_scrim_rect_over_image_needs_z_ordered_batches(self) -> None:
        # The scroll scrim (rect z=6) must cover card art (image z=3).
        frame = self._frame([
            ImageNode("art", 0, 0, 50, 50, z_index=3),
            RectNode(0, 0, 50, 8, (13, 13, 13, 200), z_index=6),
        ])
        self.assertTrue(_needs_z_ordered_batches(frame))

    def test_plan_batches_coalesces_runs_and_preserves_order(self) -> None:
        a = RectNode(0, 0, 5, 5, (1, 1, 1, 255), z_index=0)
        b = RectNode(5, 0, 5, 5, (2, 2, 2, 255), z_index=1)
        c = CircleNode(10, 10, 4, (3, 3, 3, 255), z_index=2)
        d = RectNode(0, 5, 5, 5, (4, 4, 4, 255), z_index=3)

        batches, deferred = _plan_z_ordered_batches((a, b, c, d))

        self.assertEqual(deferred, [])
        self.assertEqual([kind for kind, _ in batches], ["rect", "circle", "rect"])
        self.assertEqual(batches[0][1], (a, b))
        self.assertEqual(batches[1][1], (c,))
        self.assertEqual(batches[2][1], (d,))

    def test_plan_batches_maps_degenerate_rounded_and_solid_shader_to_rect(self) -> None:
        a = RectNode(0, 0, 5, 5, (1, 1, 1, 255), z_index=0)
        b = RoundedRectNode(5, 0, 5, 5, 0.0, (2, 2, 2, 255), z_index=1)
        c = ShaderRectNode(10, 0, 5, 5, shader="solid", color_rgba=(3, 3, 3, 255), z_index=2)

        batches, _ = _plan_z_ordered_batches((a, b, c))

        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0][0], "rect")
        self.assertEqual(batches[0][1], (a, b, c))

    def test_plan_batches_groups_textureish_nodes_in_order(self) -> None:
        t = TextNode("x", 0, 0, z_index=1)
        i = ImageNode("art", 0, 0, 8, 8, z_index=2)
        cpu = CpuLayerNode(0, 0, 8, 8, object(), z_index=3)

        batches, _ = _plan_z_ordered_batches((t, i, cpu))

        self.assertEqual([kind for kind, _ in batches], ["texture"])
        self.assertEqual(batches[0][1], (t, i, cpu))

    def test_plan_batches_defers_rotated_text_to_the_atlas_pass(self) -> None:
        r = TextNode("spin", 0, 0, rotation_deg=90.0, z_index=0)
        t = TextNode("flat", 0, 0, z_index=1)

        batches, deferred = _plan_z_ordered_batches((r, t))

        self.assertEqual(deferred, [r])
        self.assertEqual([kind for kind, _ in batches], ["texture"])
        self.assertEqual(batches[0][1], (t,))

    def test_cpu_raster_pins_cross_target_compositing_contract(self) -> None:
        # Spec lock: a light circle above a dark rounded plate composites over
        # it. The CPU raster is the reference the Metal target must match.
        frame = self._frame([
            RoundedRectNode(0, 0, 60, 60, 30, (22, 22, 22, 255), z_index=10),
            CircleNode(30, 30, 15, (225, 225, 225, 255), z_index=12),
        ])
        rgba = rasterize_scene_frame(frame)
        pixel = rgba[30][30]
        self.assertEqual(tuple(int(channel) for channel in pixel[:3]), (225, 225, 225))


class MacOSMetalBackingScaleTests(unittest.TestCase):
    """The app loop reads the display backing scale through the scene target so
    raster artwork can be requested at device pixels, not logical points."""

    class _Layer:
        def __init__(self) -> None:
            self.calls: dict[str, object] = {}

        def setContentsScale_(self, value) -> None:
            self.calls["contents"] = value

        def setDrawableSize_(self, size) -> None:
            self.calls["drawable"] = (float(size[0]), float(size[1]))

    class _Window:
        def __init__(self, scale: float) -> None:
            self._scale = scale

        def backingScaleFactor(self) -> float:
            return self._scale

    class _Handle:
        def __init__(self, scale: float) -> None:
            self.window = MacOSMetalBackingScaleTests._Window(scale)

    def test_resize_layer_reports_backing_scale(self) -> None:
        layer = self._Layer()
        scale = mst._resize_layer_for_window(layer, self._Handle(2.0), 1280, 800)
        self.assertEqual(scale, 2.0)
        self.assertEqual(layer.calls["contents"], 2.0)
        self.assertEqual(layer.calls["drawable"], (2560.0, 1600.0))

    def test_resize_layer_passes_size_as_a_sequence_for_pyobjc(self) -> None:
        """PyObjC depythonifies a CGSize argument from a two-element sequence;
        a hand-rolled ctypes struct raises 'depythonifying struct, got no
        sequence' (observed on the Mac, build 670b15c, Retina XDR panel —
        drawable stayed 1:1 and art rendered soft)."""

        class _PyObjCLayer:
            def __init__(self) -> None:
                self.drawable = None

            def setContentsScale_(self, value) -> None:
                pass

            def setDrawableSize_(self, size) -> None:
                if not isinstance(size, (tuple, list)):
                    raise TypeError("depythonifying struct, got no sequence")
                self.drawable = tuple(float(v) for v in size)

        layer = _PyObjCLayer()
        scale = mst._resize_layer_for_window(layer, self._Handle(2.0), 1280, 800)
        self.assertEqual(scale, 2.0)
        self.assertEqual(layer.drawable, (2560.0, 1600.0))

    def test_resize_layer_returns_none_on_failure(self) -> None:
        class _Broken:
            @property
            def window(self):
                raise RuntimeError("window gone")

        self.assertIsNone(mst._resize_layer_for_window(self._Layer(), _Broken(), 100, 100))

    def test_backend_last_backing_scale_defaults_to_one(self) -> None:
        backend = object.__new__(mst.MacOSMetalSceneBackend)
        self.assertEqual(backend.last_backing_scale, 1.0)

    def test_target_exposes_backend_backing_scale(self) -> None:
        backend = types.SimpleNamespace(last_backing_scale=2.0)
        target = mst.MacOSMetalSceneTarget(width=100, height=100, backend=backend)
        self.assertEqual(target.backing_scale(), 2.0)

    def test_target_defaults_to_one_without_backend_scale(self) -> None:
        target = mst.MacOSMetalSceneTarget(width=100, height=100, backend=types.SimpleNamespace())
        self.assertEqual(target.backing_scale(), 1.0)

    def test_resize_layer_logs_failure_reason_once(self) -> None:
        class _Broken:
            @property
            def window(self):
                raise RuntimeError("window gone")

        log_state: dict = {}
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            self.assertIsNone(mst._resize_layer_for_window(self._Layer(), _Broken(), 100, 100, _log_state=log_state))
            self.assertIsNone(mst._resize_layer_for_window(self._Layer(), _Broken(), 100, 100, _log_state=log_state))
        out = buf.getvalue()
        self.assertIn("layer resize failed", out)
        self.assertIn("window gone", out)
        self.assertEqual(out.count("layer resize failed"), 1)

if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# NATIVE-02 (figma-native plan): Metal-native paints — ShadowNode gaussian
# textures (the D2 stretch goal), weight-aware text placement, and payload
# ImageNode quads in the textured pass. Metal itself cannot run on Linux;
# these exercise the target's pure helpers against fakes, with the CPU
# rasterizer as the parity reference. Real-Metal acceptance (shadow texture
# render on device, glyph atlas placement) rides the macos-gui-smoke lane
# per the AGENTS.md macOS-renderer-test convention (decision D6).
# ---------------------------------------------------------------------------

_DEJAVU_MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
_needs_dejavu = unittest.skipUnless(os.path.exists(_DEJAVU_MONO), "DejaVuSansMono missing")


class ShadowNodePassTests(unittest.TestCase):
    """Shadows ride the textured pass so the z-order planner interleaves them
    beneath their boxes; the kind-grouped fast path would otherwise paint the
    shadow over the box it belongs to."""

    @staticmethod
    def _frame(nodes) -> SceneFrame:
        return SceneFrame(
            logical_width=200,
            logical_height=100,
            display_width=200,
            display_height=100,
            revision=1,
            ts_ns=1,
            nodes=tuple(nodes),
        )

    def test_pass_kind_maps_shadow_to_texture_pass(self):
        node = ShadowNode(0, 0, 10, 10, 2, (0, 0, 0, 128), blur_radius=4)
        self.assertEqual(mst._pass_kind_for_node(node), "texture")

    def test_shadow_before_rect_forces_z_ordered_batches(self):
        frame = self._frame([
            ShadowNode(10, 10, 60, 20, 4, (0, 0, 0, 90), blur_radius=6, z_index=1),
            RectNode(0, 0, 100, 40, (1, 2, 3, 255), z_index=2),
        ])
        self.assertTrue(_needs_z_ordered_batches(frame))

    def test_shadow_only_frame_stays_on_the_fast_path(self):
        frame = self._frame([ShadowNode(10, 10, 60, 20, 4, (0, 0, 0, 90), z_index=1)])
        self.assertFalse(_needs_z_ordered_batches(frame))


class _FakeEncoder:
    """Encoder that records the quad uniforms the textured pass submits."""

    def __init__(self) -> None:
        self.quads: list[tuple[float, float, float, float]] = []
        self.textures: list[object] = []
        self.draws = 0

    def setRenderPipelineState_(self, _state) -> None:
        pass

    def setFragmentSamplerState_atIndex_(self, _sampler, _index) -> None:
        pass

    def setVertexBytes_length_atIndex_(self, payload, _length, index) -> None:
        if index == 0:
            quad = mst._QuadUniforms.from_buffer_copy(bytes(payload))
            self.quads.append((quad.x, quad.y, quad.width, quad.height))

    def setFragmentTexture_atIndex_(self, texture, _index) -> None:
        self.textures.append(texture)

    def drawPrimitives_vertexStart_vertexCount_(self, _prim, _start, _count) -> None:
        self.draws += 1


class TexturedPassDrawTests(unittest.TestCase):
    """The shared per-node textured-pass draw: text quads carry the placement
    offset, shadow quads sit at the reference rect, payload images keep the
    content-keyed texture path, and unimplemented shapes keep the skip."""

    @staticmethod
    def _frame() -> SceneFrame:
        return SceneFrame(1, 200, 100, 200, 100, 1, ())

    def test_text_node_draws_at_the_placement_offset(self):
        enc = _FakeEncoder()
        state = _bare_state()
        node = TextNode("WW", 20, 40, font_weight=700)
        cached = types.SimpleNamespace(texture=object(), width=44, height=26, offset_x=147.5, offset_y=12.5)
        with unittest.mock.patch.object(mst, "_cached_text_texture", return_value=cached):
            drawn = mst._draw_texture_node(enc, state, node, self._frame(), scale=1.0)
        self.assertTrue(drawn)
        self.assertEqual(len(enc.quads), 1)
        self.assertEqual(enc.quads[0], (20.0 + 147.5, 40.0 + 12.5, 44.0, 26.0))
        self.assertIs(enc.textures[0], cached.texture)

    def test_rotated_text_defers_to_the_atlas_pass(self):
        enc = _FakeEncoder()
        state = _bare_state()
        node = TextNode("spin", 0, 0, rotation_deg=90.0)
        with unittest.mock.patch.object(mst, "_cached_text_texture", return_value=None) as texture:
            drawn = mst._draw_texture_node(enc, state, node, self._frame(), scale=1.0)
        self.assertFalse(drawn)
        texture.assert_not_called()

    def test_shadow_node_draws_a_texture_quad(self):
        enc = _FakeEncoder()
        state = _bare_state()
        node = ShadowNode(100, 100, 80, 30, 8, (10, 10, 10, 90), offset_x=4, offset_y=8, blur_radius=6, spread=2)
        cached = types.SimpleNamespace(texture=object(), width=104, height=54, margin=10.0)
        with unittest.mock.patch.object(mst, "_cached_shadow_texture", return_value=cached):
            drawn = mst._draw_texture_node(enc, state, node, self._frame(), scale=1.0)
        self.assertTrue(drawn)
        self.assertEqual(enc.quads[0], (92.0, 96.0, 104.0, 54.0))
        self.assertIs(enc.textures[0], cached.texture)

    def test_shadow_without_texture_keeps_the_graceful_skip(self):
        enc = _FakeEncoder()
        state = _bare_state()
        node = ShadowNode(0, 0, 10, 10, 2, (0, 0, 0, 128), blur_radius=4)
        with unittest.mock.patch.object(mst, "_cached_shadow_texture", return_value=None):
            self.assertFalse(mst._draw_texture_node(enc, state, node, self._frame(), scale=1.0))
        self.assertEqual(enc.quads, [])

    def test_payload_image_draws_quad_and_geometry_only_image_skips(self):
        np = __import__("numpy")
        enc = _FakeEncoder()
        state = _bare_state()
        rgba = np.full((4, 6, 4), (9, 9, 9, 255), dtype=np.uint8)

        def fake_dynamic(_state, node):
            return object() if node.rgba is not None else None

        with unittest.mock.patch.object(mst, "_cached_dynamic_layer_texture", side_effect=fake_dynamic):
            payload = ImageNode("art", 5, 6, 20, 10, rgba=rgba)
            geometry_only = ImageNode("art", 5, 6, 20, 10)
            self.assertTrue(mst._draw_texture_node(enc, state, payload, self._frame(), scale=1.0))
            self.assertFalse(mst._draw_texture_node(enc, state, geometry_only, self._frame(), scale=1.0))
        self.assertEqual(len(enc.quads), 1)
        self.assertEqual(enc.quads[0], (5.0, 6.0, 20.0, 10.0))

    def test_non_texture_kinds_do_not_draw(self):
        enc = _FakeEncoder()
        state = _bare_state()
        node = RectNode(0, 0, 5, 5, (1, 1, 1, 255))
        self.assertFalse(mst._draw_texture_node(enc, state, node, self._frame(), scale=1.0))
        self.assertEqual(enc.quads, [])


class ShadowTextureTests(unittest.TestCase):
    """D2 stretch goal: ShadowNode renders natively as a gaussian-blurred
    silhouette texture with retained LRU caching, compositing identically
    to the CPU reference gaussian."""

    def _node(self, **overrides):
        params = dict(
            x=100.0,
            y=100.0,
            width=80.0,
            height=30.0,
            radius=8.0,
            color_rgba=(10, 10, 10, 90),
            offset_x=4.0,
            offset_y=8.0,
            blur_radius=6.0,
            spread=2.0,
        )
        params.update(overrides)
        return ShadowNode(**params)

    def _patched_create(self, made: list):
        def fake_create(_device, w, h):
            tex = _FakeTexture(w, h)
            made.append(tex)
            return tex

        return unittest.mock.patch.object(mst, "_create_texture", side_effect=fake_create)

    def test_shadow_texture_composites_like_the_cpu_reference(self):
        np = __import__("numpy")
        node = self._node()
        state = _bare_state()
        made: list = []
        with self._patched_create(made):
            cached = mst._cached_shadow_texture(state, node, scale=1.0)
        self.assertIsNotNone(cached)

        quad_x, quad_y, _quad_w, _quad_h = mst._shadow_quad_rect(node, cached, scale=1.0)
        arr = np.frombuffer(made[0].uploads[0], dtype=np.uint8).reshape(made[0].height, made[0].width, 4)
        # Rebuild the fragment shader's straight-alpha source-over composite
        # over a white canvas at the quad position.
        canvas = np.full((240, 240, 4), 255, dtype=np.uint8)
        x0, y0 = int(round(quad_x)), int(round(quad_y))
        patch = canvas[y0:y0 + made[0].height, x0:x0 + made[0].width]
        alpha = arr[:, :, 3].astype(np.float32) / 255.0
        patch[:, :, :3] = np.clip(
            arr[:, :, :3].astype(np.float32) * alpha[:, :, None]
            + patch[:, :, :3].astype(np.float32) * (1.0 - alpha[:, :, None]),
            0, 255,
        ).astype(np.uint8)

        frame = SceneFrame(1, 240, 240, 240, 240, 1, (ClearNode((255, 255, 255, 255)), node))
        reference = rasterize_scene_frame(frame)
        diff = np.abs(canvas[:, :, :3].astype(int) - reference[:, :, :3].astype(int))
        self.assertLessEqual(int(diff.max()), 2, "shadow texture must composite like the CPU gaussian")

    def test_shadow_texture_cache_retains_by_shape_and_is_bounded(self):
        state = _bare_state()
        made: list = []
        with self._patched_create(made):
            first = mst._cached_shadow_texture(state, self._node(), scale=1.0)
            moved = mst._cached_shadow_texture(state, self._node(offset_x=40.0, offset_y=99.0), scale=1.0)
            other_blur = mst._cached_shadow_texture(state, self._node(blur_radius=3.0), scale=1.0)
            repeat = mst._cached_shadow_texture(state, self._node(), scale=1.0)
        self.assertIsNot(first, None)
        self.assertIs(first, moved, "offsets ride the quad and must not fork the silhouette cache")
        self.assertIs(first, repeat, "same shadow shape must reuse the retained texture")
        self.assertIsNot(first, other_blur)
        self.assertEqual(len(made), 2)
        self.assertEqual(len(made[0].uploads), 1, "cache hits must not re-upload pixels")

        limit = mst._SHADOW_TEXTURE_LIMIT
        with self._patched_create(made):
            for i in range(limit + 8):
                mst._cached_shadow_texture(state, self._node(blur_radius=float(i % 90) + 0.5), scale=1.0)
        self.assertLessEqual(len(state.shadow_textures), limit)

    def test_shadow_texture_skips_gracefully_when_unbounded(self):
        state = _bare_state()
        made: list = []
        with self._patched_create(made):
            self.assertIsNone(mst._cached_shadow_texture(state, self._node(blur_radius=1e6), scale=1.0))
            self.assertIsNone(mst._cached_shadow_texture(state, self._node(width=20000.0), scale=2.0))
            self.assertIsNone(mst._cached_shadow_texture(state, self._node(color_rgba=(0, 0, 0, 0)), scale=1.0))
        self.assertEqual(made, [])

    def test_shadow_quad_rect_extends_by_spread_and_margin(self):
        cached = types.SimpleNamespace(width=104, height=54, margin=10.0)
        node = self._node()
        self.assertEqual(
            mst._shadow_quad_rect(node, cached, scale=1.0),
            (92.0, 96.0, 104.0, 54.0),
        )
        self.assertEqual(
            mst._shadow_quad_rect(node, cached, scale=2.0),
            (97.0, 101.0, 52.0, 27.0),
        )


class WeightAwareTextPlacementTests(unittest.TestCase):
    """NATIVE-02: Metal text must select weight-hinted font files and share
    the CPU reference's half-leading box placement (the #411 model)."""

    def test_text_node_texture_key_separates_weight_and_placement(self):
        base = dict(text="hi", x=10, y=10, font_size_px=14.0, color_rgba=(255, 255, 255, 255))
        plain = mst._text_node_texture_key(TextNode(**base), 1.0)
        bold = mst._text_node_texture_key(TextNode(**base | {"font_weight": 700}), 1.0)
        boxed = mst._text_node_texture_key(
            TextNode(**base | {"align_horizontal": "CENTER", "align_vertical": "CENTER",
                               "box_width_px": 300.0, "box_height_px": 60.0}),
            1.0,
        )
        spaced = mst._text_node_texture_key(
            TextNode(**base | {"letter_spacing_px": 1.5, "line_height_px": 32.0}),
            1.0,
        )
        self.assertNotEqual(plain, bold)
        self.assertNotEqual(plain, boxed)
        self.assertNotEqual(plain, spaced)

    @_needs_dejavu
    def test_rasterized_text_requests_weight_hinted_chain(self):
        from luvatrix_core.core import font_fallback as ff

        node = TextNode("hi-70w", 0, 0, font_family="DejaVu Sans Mono",
                        font_size_px=26.0, font_weight=700)
        with unittest.mock.patch(
            "luvatrix_core.core.font_fallback.get_font_chain", wraps=ff.get_font_chain
        ) as spy:
            result = mst._rasterize_text_node(node, scale=1.0)
        self.assertIsNotNone(result)
        spy.assert_any_call("DejaVu Sans Mono", 26.0, weight=700)

    @_needs_dejavu
    def test_boxed_centered_text_texture_places_ink_like_cpu_reference(self):
        from luvatrix_core.core.scene_rasterizer import _text_mask_for_node

        node = TextNode(
            "WW", x=20, y=40, font_family="DejaVu Sans Mono", font_size_px=24.0,
            color_rgba=(0, 0, 0, 255), line_height_px=32.0,
            align_horizontal="CENTER", align_vertical="CENTER",
            box_width_px=300.0, box_height_px=60.0,
        )
        mode, _mask, paste_x, paste_y = _text_mask_for_node(node, 1.0, 1.0)
        self.assertEqual(mode, "blend")

        state = _bare_state()
        made: list = []
        with unittest.mock.patch.object(mst, "_create_texture", side_effect=lambda _d, w, h: made.append(_FakeTexture(w, h)) or made[-1]):
            cached = mst._cached_text_texture(state, node, scale=1.0)
        self.assertIsNotNone(cached)
        self.assertEqual((cached.offset_x, cached.offset_y), (paste_x - 20.0, paste_y - 40.0))
        # Probe bands (mirrors tests/test_figma_scene centering probes).
        self.assertTrue(110 < 20.0 + cached.offset_x < 160)
        self.assertTrue(55 < 40.0 + cached.offset_y < 75)

    @_needs_dejavu
    def test_unboxed_text_texture_keeps_ink_at_node_origin(self):
        node = TextNode("WW", 5, 7, font_family="DejaVu Sans Mono", font_size_px=24.0,
                        color_rgba=(0, 0, 0, 255))
        state = _bare_state()
        made: list = []
        with unittest.mock.patch.object(mst, "_create_texture", side_effect=lambda _d, w, h: made.append(_FakeTexture(w, h)) or made[-1]):
            cached = mst._cached_text_texture(state, node, scale=1.0)
        self.assertIsNotNone(cached)
        self.assertEqual((cached.offset_x, cached.offset_y), (0.0, 0.0))

    @_needs_dejavu
    def test_glyph_atlas_is_weight_aware(self):
        from luvatrix_core.core import font_fallback as ff

        state = _bare_state()
        made: list = []
        with unittest.mock.patch.object(mst, "_create_texture", side_effect=lambda _d, w, h: made.append(_FakeTexture(w, h)) or made[-1]), \
             unittest.mock.patch(
                 "luvatrix_core.core.font_fallback.get_font_chain", wraps=ff.get_font_chain
             ) as spy:
            atlas_400 = mst._glyph_atlas(state, "DejaVu Sans Mono", 20.0, 1.0, weight=400)
            atlas_700 = mst._glyph_atlas(state, "DejaVu Sans Mono", 20.0, 1.0, weight=700)
        self.assertIsNotNone(atlas_400)
        self.assertIsNot(atlas_400, atlas_700)
        spy.assert_any_call("DejaVu Sans Mono", 20.0, weight=700)
        self.assertEqual(len(state.glyph_atlases), 2)


class IOSSceneTargetNativePaintTests(unittest.TestCase):
    """The iOS scene target shares the NATIVE-02 paint contracts: text
    placement through the same CPU reference path, shadows through the
    dynamic overlay pipeline (the iOS target's supported dynamic-paint
    path, with straight-alpha compositing).

    These live in the Metal scene-target suite because the NATIVE-02 row's
    test surface is tests/test_macos_metal_scene_target.py; no separate iOS
    scene-target suite exists.
    """

    @staticmethod
    def _bare_ios_state():
        from luvatrix_core.platform.ios import scene_target as ios

        return ios, ios._IOSMetalSceneState(
            device=object(),
            command_queue=None,
            scene_pipeline_state=None,
            overlay_pipeline_state=None,
            primitive_pipeline_state=None,
            textured_quad_pipeline_state=None,
            atlas_pipeline_state=None,
            sampler_state=None,
            window_handle=None,
            window_system=None,
        )

    def test_dynamic_overlay_includes_shadow_nodes(self):
        from luvatrix_core.platform.ios import scene_target as ios

        shadow = ShadowNode(0, 0, 10, 10, 2, (0, 0, 0, 128), blur_radius=4)
        self.assertTrue(ios._is_dynamic_overlay_node(shadow))
        self.assertFalse(ios._is_dynamic_overlay_node(TextNode("x", 0, 0)))

    def test_overlay_shadow_composites_like_cpu_reference(self):
        np = __import__("numpy")
        from luvatrix_core.platform.ios import scene_target as ios

        node = ShadowNode(100, 100, 100, 40, 8, (10, 10, 10, 90), offset_y=8, blur_radius=6)
        frame = SceneFrame(1, 240, 240, 240, 240, 1, (ClearNode((255, 255, 255, 255)), node))
        overlay = ios._rasterize_overlay(frame, ios._is_dynamic_overlay_node)
        self.assertIsNotNone(overlay, "shadow nodes must reach the dynamic overlay raster")

        # The overlay pipeline composites straight-alpha source-over; rebuild
        # that over white and compare with the CPU reference.
        alpha = overlay[:, :, 3:4].astype(np.float32) / 255.0
        composited = np.clip(
            overlay[:, :, :3].astype(np.float32) * alpha + 255.0 * (1.0 - alpha),
            0, 255,
        ).astype(np.uint8)
        reference = rasterize_scene_frame(frame)
        diff = np.abs(composited.astype(int) - reference[:, :, :3].astype(int))
        self.assertLessEqual(int(diff.max()), 2, "overlay shadow must composite like the CPU gaussian")
        self.assertEqual(int(overlay[80, 150, 3]), 0, "pixels far above the shadow stay untouched")

    def test_ios_text_texture_key_separates_weight_and_placement(self):
        from luvatrix_core.platform.ios import scene_target as ios

        base = dict(text="hi", x=10, y=10, font_size_px=14.0, color_rgba=(255, 255, 255, 255))
        plain = ios._text_node_texture_key(TextNode(**base), 1.0)
        bold = ios._text_node_texture_key(TextNode(**base | {"font_weight": 700}), 1.0)
        boxed = ios._text_node_texture_key(
            TextNode(**base | {"align_horizontal": "CENTER", "box_width_px": 300.0, "box_height_px": 60.0}),
            1.0,
        )
        rotated = ios._text_node_texture_key(TextNode(**base | {"rotation_deg": 90.0}), 1.0)
        self.assertNotEqual(plain, bold)
        self.assertNotEqual(plain, boxed)
        self.assertNotEqual(plain, rotated)

    @_needs_dejavu
    def test_ios_boxed_text_texture_places_ink_like_cpu_reference(self):
        from luvatrix_core.core.scene_rasterizer import _text_mask_for_node

        ios, state = self._bare_ios_state()
        node = TextNode(
            "WW", x=20, y=40, font_family="DejaVu Sans Mono", font_size_px=24.0,
            color_rgba=(0, 0, 0, 255), line_height_px=32.0,
            align_horizontal="CENTER", align_vertical="CENTER",
            box_width_px=300.0, box_height_px=60.0,
        )
        mode, _mask, paste_x, paste_y = _text_mask_for_node(node, 1.0, 1.0)
        self.assertEqual(mode, "blend")

        textures: list = []

        def fake_create(_device, w, h):
            tex = _FakeTexture(w, h)
            textures.append(tex)
            return tex

        with unittest.mock.patch.object(ios, "_create_texture", side_effect=fake_create), \
             unittest.mock.patch.object(ios, "_texture_region", side_effect=lambda texture, w, h: ("region", w, h)):
            cached = ios._cached_text_texture(state, node, scale=1.0)
        self.assertIsNotNone(cached)
        self.assertEqual((cached.offset_x, cached.offset_y), (paste_x - 20.0, paste_y - 40.0))
        self.assertTrue(55 < 40.0 + cached.offset_y < 75)


class IOSPrimitiveRoundedRectTests(unittest.TestCase):
    """NATIVE-05 candidate 3: RoundedRectNode must reach the iOS GPU
    primitive pass. Today the pass handles only RectNode and CircleNode, so
    every rounded rect in a scene silently disappears on iOS (the assistant
    composer, badge and plates). The primitive shader gains an SDF branch
    (shape 2): point-space rounded-rect distance with the corner radius from
    pad0, quad size bound at fragment index 1, and the same inner-stroke
    ring circles already render. A degenerate radius without a stroke keeps
    the cheap plain quad; with a stroke it stays on the SDF path."""

    @staticmethod
    def _bare_ios_state():
        from luvatrix_core.platform.ios import scene_target as ios

        return ios, ios._IOSMetalSceneState(
            device=object(),
            command_queue=None,
            scene_pipeline_state=None,
            overlay_pipeline_state=None,
            primitive_pipeline_state=object(),
            textured_quad_pipeline_state=None,
            atlas_pipeline_state=None,
            sampler_state=None,
            window_handle=None,
            window_system=None,
        )

    @staticmethod
    def _frame_for(nodes):
        return SceneFrame(
            logical_width=390,
            logical_height=844,
            display_width=390,
            display_height=844,
            revision=1,
            ts_ns=1,
            nodes=tuple(nodes),
        )

    @staticmethod
    def _snapshot_uni(uni):
        return tuple(getattr(uni, field) for field, _ in uni._fields_)

    def test_rounded_rect_reaches_gpu_primitives_as_sdf_shape(self) -> None:
        ios, state = self._bare_ios_state()
        frame = self._frame_for([
            ClearNode((0, 0, 0, 255)),
            RoundedRectNode(16, 736, 358, 64, 8, (255, 255, 255, 255)),
        ])

        draws = []
        enc = types.SimpleNamespace(
            setRenderPipelineState_=lambda pipeline: draws.append(("pipeline", pipeline)),
            setVertexBytes_length_atIndex_=lambda payload, length, index: draws.append(
                ("vertex", index, self._snapshot_uni(ios._QUAD_UNI))
            ),
            setFragmentBytes_length_atIndex_=lambda payload, length, index: draws.append(
                ("fragment", index, self._snapshot_uni(ios._PRIM_UNI), self._snapshot_uni(ios._QUAD_UNI))
            ),
            drawPrimitives_vertexStart_vertexCount_=lambda prim, start, count: draws.append(("draw", count)),
        )
        ios._draw_gpu_primitives(enc, state, frame)

        fragments = [d for d in draws if d[0] == "fragment" and d[1] == 0]
        self.assertEqual(len(fragments), 1, "rounded rect must draw through the GPU primitive pass")
        index, prim, quad = fragments[0][1], fragments[0][2], fragments[0][3]
        self.assertEqual(index, 0)
        self.assertEqual(quad, (16.0, 736.0, 358.0, 64.0, 390.0, 844.0))
        r, g, b, a, sr, sg, sb, sa, stroke_width, shape, pad0, pad1 = prim
        self.assertEqual((r, g, b, a), (1.0, 1.0, 1.0, 1.0))
        self.assertEqual((sr, sg, sb, sa), (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(stroke_width, 0.0)
        self.assertEqual(shape, 2.0)
        self.assertEqual(pad0, 8.0)
        self.assertEqual(draws[-1], ("draw", 4))

    def test_stroked_rounded_rect_carries_stroke_and_quad_binding(self) -> None:
        ios, state = self._bare_ios_state()
        frame = self._frame_for([
            RoundedRectNode(0, 0, 256, 1080, 0, (255, 255, 255, 255),
                            stroke_rgba=(190, 192, 191, 255), stroke_width=0.5),
        ])

        fragment_indices = []
        enc = types.SimpleNamespace(
            setRenderPipelineState_=lambda pipeline: None,
            setVertexBytes_length_atIndex_=lambda payload, length, index: None,
            setFragmentBytes_length_atIndex_=lambda payload, length, index: fragment_indices.append(index),
            drawPrimitives_vertexStart_vertexCount_=lambda prim, start, count: None,
        )
        ios._draw_gpu_primitives(enc, state, frame)

        self.assertEqual(fragment_indices, [0, 1], "the SDF fragment needs the quad size at buffer 1")

    def test_every_primitive_draw_binds_the_quad_fragment_buffer(self) -> None:
        """The fragment shader declares QuadUniforms at buffer 1 statically,
        so every draw must bind it — Metal's debug validation checks
        argument bindings per draw against the shader's static reflection,
        not the executed branch, and a plain rect/circle draw with buffer 1
        unbound would fail validation on device/simulator debug runs."""
        ios, state = self._bare_ios_state()
        frame = self._frame_for([
            ClearNode((0, 0, 0, 255)),
            RectNode(0, 0, 10, 10, (1, 2, 3, 255)),
            CircleNode(20, 20, 5, (4, 5, 6, 255)),
            RoundedRectNode(30, 30, 40, 20, 8, (7, 8, 9, 255)),
        ])

        draws: list[list[int]] = []
        current: list[int] = []
        enc = types.SimpleNamespace(
            setRenderPipelineState_=lambda pipeline: None,
            setVertexBytes_length_atIndex_=lambda payload, length, index: None,
            setFragmentBytes_length_atIndex_=lambda payload, length, index: (
                current.append(index),
                None,
            )[1],
            drawPrimitives_vertexStart_vertexCount_=lambda prim, start, count: (
                draws.append(current[:]),
                current.clear(),
            )[1],
        )
        ios._draw_gpu_primitives(enc, state, frame)

        self.assertEqual(len(draws), 3)
        for bound in draws:
            self.assertEqual(bound, [0, 1], "every primitive draw must bind both fragment buffers")

    def test_degenerate_rounded_rect_routes_by_stroke(self) -> None:
        ios, state = self._bare_ios_state()
        frame = self._frame_for([
            RoundedRectNode(0, 0, 10, 10, 0, (1, 2, 3, 255)),
            RoundedRectNode(0, 20, 10, 10, 0, (4, 5, 6, 255),
                            stroke_rgba=(7, 8, 9, 255), stroke_width=2.0),
        ])

        shapes = []
        enc = types.SimpleNamespace(
            setRenderPipelineState_=lambda pipeline: None,
            setVertexBytes_length_atIndex_=lambda payload, length, index: None,
            setFragmentBytes_length_atIndex_=lambda payload, length, index: shapes.append(
                self._snapshot_uni(ios._PRIM_UNI)[9] if index == 0 else None
            ),
            drawPrimitives_vertexStart_vertexCount_=lambda prim, start, count: None,
        )
        ios._draw_gpu_primitives(enc, state, frame)

        self.assertEqual([s for s in shapes if s is not None], [0.0, 2.0])

    def test_primitive_shader_source_renders_rounded_rect_sdf(self) -> None:
        from luvatrix_core.platform.ios import scene_target as ios

        source = ios._PRIMITIVE_MSL_SOURCE
        signature = source[source.index("fragment float4 primitive_fragment"):]
        self.assertIn("constant QuadUniforms& q [[buffer(1)]]", signature)
        body = signature[: signature.index("fragment float4 textured_fragment")]
        self.assertIn("p.shape > 1.5", body)
        self.assertIn("p.pad0", body)
        self.assertIn("q.width", body)
        self.assertIn("p.stroke_width", body)
        self.assertIn("p.stroke_color", body)


class DrawableChecksumTests(unittest.TestCase):
    """Alec's requirement 3 (Dec 9): a cheap one-shot GPU readback proof,
    env-gated to the macOS Metal path so Linux/headless stays green, and
    log-only by design so it can never change the run verdict."""

    @staticmethod
    def _fake_drawable(width=4, height=3, fill=(7, 8, 9)):
        np = __import__("numpy")
        arr = np.full((height, width, 4), (*fill, 255), dtype=np.uint8)

        class _Tex:
            def width(self):
                return width

            def height(self):
                return height

            def getBytes_bytesPerRow_fromRegion_mipmapLevel_(self, buf, _row_bytes, _region, _level):
                buf[:] = arr.tobytes()

        class _Drawable:
            def texture(self):
                return _Tex()

        return _Drawable()

    def test_logs_checksum_of_drawable_bytes(self):
        import hashlib

        np = __import__("numpy")
        arr = np.full((3, 4, 4), (7, 8, 9, 255), dtype=np.uint8)
        expected = hashlib.sha256(arr.tobytes()).hexdigest()[:16]

        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            digest = mst._log_drawable_checksum(self._fake_drawable())
        self.assertEqual(digest, expected)
        out = buf.getvalue()
        self.assertIn(f"[macos-metal-scene] drawable checksum={expected} 4x3", out)
        self.assertIn("distinct_bytes=4", out, "a uniform frame must report its small distinct-byte count")

    def test_readback_failure_is_logged_not_raised(self):
        class _BrokenDrawable:
            def texture(self):
                raise RuntimeError("drawable gone")

        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            digest = mst._log_drawable_checksum(_BrokenDrawable())
        self.assertIsNone(digest)
        self.assertIn("drawable checksum unavailable", buf.getvalue())
        self.assertIn("drawable gone", buf.getvalue())

    def test_second_present_reports_checksum_variation(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            first = mst._log_drawable_checksum(self._fake_drawable(fill=(7, 8, 9)))
        self.assertIsNotNone(first)
        buf2 = io.StringIO()
        with contextlib.redirect_stderr(buf2):
            second = mst._log_drawable_checksum(
                self._fake_drawable(fill=(99, 3, 200)), previous=first
            )
        self.assertIsNotNone(second)
        self.assertNotEqual(second, first)
        self.assertIn("changed=yes", buf2.getvalue(), "different content must be flagged as changed")
        buf3 = io.StringIO()
        with contextlib.redirect_stderr(buf3):
            repeat = mst._log_drawable_checksum(self._fake_drawable(fill=(7, 8, 9)), previous=first)
        self.assertEqual(repeat, first)
        self.assertIn("changed=no", buf3.getvalue(), "identical content must be flagged as unchanged")

    def test_distinct_bytes_exposes_blank_drawables(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            mst._log_drawable_checksum(self._fake_drawable(fill=(0, 0, 0)))
        self.assertIn("distinct_bytes=2\n", buf.getvalue(), "clear-color frame: only the clear color's distinct byte values")

        np = __import__("numpy")

        class _VariedDrawable:
            class _Tex:
                def width(self):
                    return 4

                def height(self):
                    return 2

                def getBytes_bytesPerRow_fromRegion_mipmapLevel_(self, buf, _row_bytes, _region, _level):
                    rows = [bytes([r % 251, (r * 37) % 251, (r * 11) % 251, 255]) * 4 for r in range(2)]
                    buf[:] = b"".join(rows)

            def texture(self):
                return self._Tex()

        buf2 = io.StringIO()
        with contextlib.redirect_stderr(buf2):
            mst._log_drawable_checksum(_VariedDrawable())
        _ = np
        self.assertIn("distinct_bytes=", buf2.getvalue())
        self.assertNotIn("distinct_bytes=2\n", buf2.getvalue(), "rendered content must show more distinct bytes than a blank frame")

    def test_checksum_gate_is_env_gated_and_one_shot(self):
        backend = mst.MacOSMetalSceneBackend(window_system=object())
        self.assertFalse(backend._drawable_checksum_pending)
        with unittest.mock.patch.dict(os.environ, {"LUVATRIX_MACOS_DRAWABLE_CHECKSUM": "1"}):
            self.assertTrue(mst._drawable_checksum_enabled())
            armed = mst.MacOSMetalSceneBackend(window_system=object())
            self.assertTrue(armed._drawable_checksum_pending)
        self.assertFalse(mst._drawable_checksum_enabled())


class MetalAssistantWeightRangeTests(unittest.TestCase):
    """Golden pin for the #418-bugbot scenario (Alec, Dec 9 6:03 PM): 500/600-
    weight Assistant text must not fall back to the regular face on the Metal
    text paths. Both paths pass the node weight into the font chain — the flat
    path via the CPU reference mask (scene_rasterizer), the glyph atlas via its
    weight-aware group key. These pins are green by design on this branch; the
    stack sync carries these file versions to the codegen/layout branches where
    the bugbot found the unweighted base calls."""

    @_needs_dejavu
    def test_flat_text_path_passes_assistant_weight_range(self) -> None:
        from luvatrix_core.core import font_fallback as ff

        for weight in (500, 600):
            node = TextNode(
                f"ww-{weight}", 0, 0, font_family="DejaVu Sans Mono",
                font_size_px=26.0, font_weight=weight,
            )
            with unittest.mock.patch(
                "luvatrix_core.core.font_fallback.get_font_chain",
                wraps=ff.get_font_chain,
            ) as spy:
                mst._rasterize_text_node(node, scale=1.0)
            spy.assert_any_call("DejaVu Sans Mono", 26.0, weight=weight)

    @_needs_dejavu
    def test_glyph_atlas_passes_assistant_weight_range(self) -> None:
        from luvatrix_core.core import font_fallback as ff

        for weight in (500, 600):
            state = _bare_state()
            made: list = []
            with unittest.mock.patch.object(
                mst, "_create_texture",
                side_effect=lambda _d, w, h: made.append(_FakeTexture(w, h)) or made[-1],
            ), unittest.mock.patch(
                "luvatrix_core.core.font_fallback.get_font_chain",
                wraps=ff.get_font_chain,
            ) as spy:
                mst._glyph_atlas(state, "DejaVu Sans Mono", 20.0, 1.0, weight=weight)
            spy.assert_any_call("DejaVu Sans Mono", 20.0, weight=weight)
