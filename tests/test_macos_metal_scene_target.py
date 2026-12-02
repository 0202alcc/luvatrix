from __future__ import annotations

import types
import unittest
import unittest.mock
import contextlib
import ctypes
import io

from luvatrix_core.core.scene_graph import CircleNode, ClearNode, CpuLayerNode, ImageNode, RectNode, RoundedRectNode, SceneFrame, ShaderRectNode, TextNode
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
        self.uploads: list[bytes] = []

    def replaceRegion_mipmapLevel_withBytes_bytesPerRow_(self, _region, _level, payload, _bpr) -> None:
        self.uploads.append(bytes(payload))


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


class MacOSMetalDebugMenuReadOnlyCwdTests(unittest.TestCase):
    """Live macOS LaunchServices bug: double-clicked / `open *.app` bundles start
    with `cwd = /` (read-only APFS root). `_write_debug_menu_manifest()` tried to
    mkdir relative `artifacts/debug_menu/runtime`, raising OSError(EROFS) and
    aborting Metal startup."""

    def _profile(self) -> dict[str, object]:
        return {
            "supported": True,
            "enable_default_debug_root": True,
            "declared_capabilities": ["debug.root.default"],
            "unsupported_reason": None,
            "host_os": "macos",
        }

    def test_configure_debug_menu_falls_back_on_read_only_cwd_erofs(self) -> None:
        import errno
        import json
        from pathlib import Path
        import tempfile

        backend = mst.MacOSMetalSceneBackend(window_system=types.SimpleNamespace())
        orig_mkdir = Path.mkdir

        with tempfile.TemporaryDirectory() as tmp:
            fallback_root = Path(tmp)

            def _erofs_on_relative(path_self: Path, *args, **kwargs):
                if not path_self.is_absolute():
                    raise OSError(errno.EROFS, "Read-only file system", str(path_self))
                return orig_mkdir(path_self, *args, **kwargs)

            with (
                unittest.mock.patch.object(Path, "mkdir", autospec=True, side_effect=_erofs_on_relative),
                unittest.mock.patch("tempfile.gettempdir", return_value=str(fallback_root)),
                unittest.mock.patch.object(mst.sys, "platform", "linux"),
            ):
                backend.configure_debug_menu(
                    app_id="examples.hello_world",
                    profile=self._profile(),
                )

                self.assertTrue(backend._debug_menu_artifact_dir.is_absolute())
                self.assertTrue(backend._debug_menu_artifact_dir.is_relative_to(fallback_root))
                manifest_path = backend._debug_menu_artifact_dir / "manifest.json"
                self.assertTrue(manifest_path.is_file())
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                self.assertEqual(manifest["app_id"], "examples.hello_world")
                self.assertEqual(
                    backend._debug_menu_events_path,
                    backend._debug_menu_artifact_dir / "events.jsonl",
                )

                result = backend.dispatch_debug_menu_action("debug.menu.capture.screenshot")
                self.assertEqual(result.status, "EXECUTED")
                self.assertTrue(backend._debug_menu_events_path.is_file())

    def test_configure_debug_menu_degrades_gracefully_when_even_fallback_fails(self) -> None:
        import errno
        from pathlib import Path

        backend = mst.MacOSMetalSceneBackend(window_system=types.SimpleNamespace())

        def _always_erofs(path_self: Path, *args, **kwargs):
            raise OSError(errno.EROFS, "Read-only file system", str(path_self))

        with unittest.mock.patch.object(Path, "mkdir", autospec=True, side_effect=_always_erofs):
            backend.configure_debug_menu(
                app_id="examples.hello_world",
                profile=self._profile(),
            )
            result = backend.dispatch_debug_menu_action("debug.menu.capture.screenshot")
            self.assertEqual(result.status, "EXECUTED")

    def test_configure_debug_menu_preserves_writable_artifact_dir_unchanged(self) -> None:
        import json
        from pathlib import Path
        import tempfile

        backend = mst.MacOSMetalSceneBackend(window_system=types.SimpleNamespace())
        with tempfile.TemporaryDirectory() as tmp:
            writable_dir = Path(tmp) / "artifacts" / "debug_menu" / "runtime"
            backend.configure_debug_menu(
                app_id="examples.hello_world",
                profile=self._profile(),
                artifact_dir=writable_dir,
            )
            self.assertEqual(backend._debug_menu_artifact_dir, writable_dir)
            manifest_path = writable_dir / "manifest.json"
            self.assertTrue(manifest_path.is_file())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["app_id"], "examples.hello_world")


class _PoolTracker:
    def __init__(self) -> None:
        self.enters = 0
        self.exits = 0
        self.depth = 0
        self.max_depth = 0

    def autorelease_pool(self):
        tracker = self

        class _PoolCtx:
            def __enter__(self_ctx):
                tracker.enters += 1
                tracker.depth += 1
                tracker.max_depth = max(tracker.max_depth, tracker.depth)
                return self_ctx

            def __exit__(self_ctx, exc_type, exc, tb):
                tracker.depth -= 1
                tracker.exits += 1
                return False

        return _PoolCtx()


def _make_fake_metal_env(
    pool_tracker: _PoolTracker,
    *,
    drawable_returns_none: bool = False,
    command_buffer_returns_none: bool = False,
    fail_on_encode: bool = False,
    width: int = 200,
    height: int = 100,
):
    """Build fake Metal/PyObjC objects that verify every Metal call runs inside an autorelease pool."""
    call_depths: list[tuple[str, int]] = []
    vertex_bindings: list[tuple[object, int, int, bytes]] = []

    class _FakeDrawableTexture:
        def width(self) -> int:
            return width

        def height(self) -> int:
            return height

    class _FakeDrawable:
        def __init__(self) -> None:
            self._tex = _FakeDrawableTexture()

        def texture(self):
            return self._tex

    class _FakeColorAttachment:
        def setTexture_(self, _tex) -> None:
            pass

        def setLoadAction_(self, _action) -> None:
            pass

        def setStoreAction_(self, _action) -> None:
            pass

        def setClearColor_(self, _color) -> None:
            pass

    class _FakeAttachments:
        def __init__(self) -> None:
            self._a0 = _FakeColorAttachment()

        def objectAtIndexedSubscript_(self, _idx: int):
            return self._a0

    class _FakeRenderPassDescriptor:
        @classmethod
        def renderPassDescriptor(cls):
            call_depths.append(("renderPassDescriptor", pool_tracker.depth))
            return cls()

        def colorAttachments(self):
            return _FakeAttachments()

    class _FakeEncoder:
        def __init__(self) -> None:
            self.ended = False
            self.draw_calls: list[tuple[str, int]] = []
            self._last_binding: tuple[object, int] | None = None

        def setViewport_(self, _vp) -> None:
            pass

        def setRenderPipelineState_(self, _pso) -> None:
            pass

        def setVertexBuffer_offset_atIndex_(self, buf, offset: int, index: int) -> None:
            call_depths.append(("setVertexBuffer", pool_tracker.depth))
            self._last_binding = (buf, int(offset))
            snap = bytes(buf.storage) if hasattr(buf, "storage") else b""
            vertex_bindings.append((buf, int(offset), int(index), snap))

        def setVertexBytes_length_atIndex_(self, _payload, _length: int, _index: int) -> None:
            pass

        def setFragmentTexture_atIndex_(self, _tex, _index: int) -> None:
            pass

        def setFragmentSamplerState_atIndex_(self, _smp, _index: int) -> None:
            pass

        def drawPrimitives_vertexStart_vertexCount_(self, _prim, _start, count) -> None:
            self.draw_calls.append(("strip", int(count)))

        def drawPrimitives_vertexStart_vertexCount_instanceCount_(self, _prim, _start, _vcount, icount) -> None:
            if fail_on_encode:
                raise RuntimeError("simulated encoder failure")
            self.draw_calls.append(("instanced", int(icount)))

        def endEncoding(self) -> None:
            self.ended = True
            call_depths.append(("endEncoding", pool_tracker.depth))

    class _FakeCommandBuffer:
        def __init__(self) -> None:
            self.encoder = _FakeEncoder()
            self.committed = False
            self.presented = False

        def renderCommandEncoderWithDescriptor_(self, _desc):
            call_depths.append(("renderCommandEncoder", pool_tracker.depth))
            return self.encoder

        def presentDrawable_(self, _drawable) -> None:
            self.presented = True
            call_depths.append(("presentDrawable", pool_tracker.depth))

        def presentDrawable_atTime_(self, _drawable, _t: float) -> None:
            self.presented = True
            call_depths.append(("presentDrawable_atTime", pool_tracker.depth))

        def commit(self) -> None:
            self.committed = True
            call_depths.append(("commit", pool_tracker.depth))

    class _FakeCommandQueue:
        def __init__(self) -> None:
            self.buffers: list[_FakeCommandBuffer] = []

        def commandBuffer(self):
            call_depths.append(("commandBuffer", pool_tracker.depth))
            if command_buffer_returns_none:
                return None
            cb = _FakeCommandBuffer()
            self.buffers.append(cb)
            return cb

    class _FakeLayer:
        def setContentsScale_(self, _scale) -> None:
            pass

        def setDrawableSize_(self, _size) -> None:
            pass

        def nextDrawable(self):
            call_depths.append(("nextDrawable", pool_tracker.depth))
            if drawable_returns_none:
                return None
            return _FakeDrawable()

    class _FakeDeviceWithBytes(_FakeDevice):
        def __init__(self) -> None:
            super().__init__()
            self.bytes_allocations: list[int] = []

        def newBufferWithBytes_length_options_(self, payload: bytes, length: int, _options: int):
            self.bytes_allocations.append(int(length))
            buf = _FakeBuffer(int(length))
            buf.storage[:length] = payload[:length]
            return buf

    fake_metal = types.SimpleNamespace(
        MTLRenderPassDescriptor=_FakeRenderPassDescriptor,
        MTLClearColorMake=lambda r, g, b, a: (r, g, b, a),
    )
    fake_objc = types.SimpleNamespace(autorelease_pool=pool_tracker.autorelease_pool)
    device = _FakeDeviceWithBytes()
    queue = _FakeCommandQueue()
    layer = _FakeLayer()
    window = _FakeScaleWindow(1.0)
    handle = types.SimpleNamespace(window=window, layer=layer)
    state = _MacOSMetalSceneState(
        device=device,
        command_queue=queue,
        rect_pipeline_state="rect_pso",
        circle_pipeline_state="circle_pso",
        rounded_rect_pipeline_state="rounded_pso",
        textured_pipeline_state="textured_pso",
        atlas_pipeline_state="atlas_pso",
        sampler_state="sampler",
        window_handle=handle,
        window_system=types.SimpleNamespace(),
    )
    backend = mst.MacOSMetalSceneBackend(window_system=types.SimpleNamespace())
    backend._state = state
    return backend, state, device, queue, fake_metal, fake_objc, call_depths, vertex_bindings


class MacOSMetalAutoreleasePoolTests(unittest.TestCase):
    """Live macOS 26.6 leak (~18.4 MB/s IOAccelerator): present_scene() runs on
    the background `luvatrix-scene-present` thread with no autorelease pool, so
    CAMetalDrawable / MTLCommandBuffer / MTLRenderCommandEncoder leaked forever."""

    @staticmethod
    def _simple_frame(revision: int = 1) -> SceneFrame:
        return SceneFrame(
            logical_width=200,
            logical_height=100,
            display_width=200,
            display_height=100,
            revision=revision,
            ts_ns=revision,
            nodes=(
                ClearNode((0, 0, 0, 255)),
                RectNode(0, 0, 50, 20, (255, 0, 0, 255), z_index=1),
            ),
        )

    def test_present_scene_enters_and_exits_autorelease_pool_every_frame(self) -> None:
        from luvatrix_core.targets.metal_target import MetalContext

        tracker = _PoolTracker()
        backend, _state, _dev, _q, fake_metal, fake_objc, call_depths, _ = _make_fake_metal_env(tracker)
        ctx = MetalContext(width=200, height=100, title="test")

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}):
            for rev in range(1, 4):
                backend.present_scene(ctx, self._simple_frame(rev))
                self.assertEqual(tracker.depth, 0)

        self.assertEqual(tracker.enters, 3)
        self.assertEqual(tracker.exits, 3)
        self.assertGreater(len(call_depths), 0)
        for name, depth in call_depths:
            self.assertGreaterEqual(depth, 1, f"{name} ran outside autorelease pool")

    def test_present_scene_exits_autorelease_pool_on_nil_drawable_early_return(self) -> None:
        from luvatrix_core.targets.metal_target import MetalContext

        tracker = _PoolTracker()
        backend, _state, _dev, _q, fake_metal, fake_objc, call_depths, _ = _make_fake_metal_env(
            tracker, drawable_returns_none=True
        )
        ctx = MetalContext(width=200, height=100, title="test")

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}):
            backend.present_scene(ctx, self._simple_frame())

        self.assertEqual(tracker.enters, 1)
        self.assertEqual(tracker.exits, 1)
        self.assertEqual(tracker.depth, 0)
        self.assertEqual(call_depths, [("nextDrawable", 1)])

    def test_present_scene_exits_autorelease_pool_on_nil_command_buffer_early_return(self) -> None:
        from luvatrix_core.targets.metal_target import MetalContext

        tracker = _PoolTracker()
        backend, _state, _dev, _q, fake_metal, fake_objc, call_depths, _ = _make_fake_metal_env(
            tracker, command_buffer_returns_none=True
        )
        ctx = MetalContext(width=200, height=100, title="test")

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}):
            backend.present_scene(ctx, self._simple_frame())

        self.assertEqual(tracker.enters, 1)
        self.assertEqual(tracker.exits, 1)
        self.assertEqual(tracker.depth, 0)
        self.assertEqual(call_depths, [("nextDrawable", 1), ("commandBuffer", 1)])

    def test_present_scene_exits_autorelease_pool_on_exception(self) -> None:
        from luvatrix_core.targets.metal_target import MetalContext

        tracker = _PoolTracker()
        backend, _state, _dev, queue, fake_metal, fake_objc, _call_depths, _ = _make_fake_metal_env(
            tracker, fail_on_encode=True
        )
        ctx = MetalContext(width=200, height=100, title="test")

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}):
            with self.assertRaisesRegex(RuntimeError, "simulated encoder failure"):
                backend.present_scene(ctx, self._simple_frame())

        self.assertEqual(tracker.enters, 1)
        self.assertEqual(tracker.exits, 1)
        self.assertEqual(tracker.depth, 0)
        self.assertTrue(queue.buffers[0].encoder.ended)

    def test_present_scene_falls_back_cleanly_without_objc(self) -> None:
        from luvatrix_core.targets.metal_target import MetalContext

        tracker = _PoolTracker()
        backend, _state, _dev, queue, fake_metal, _fake_objc, _call_depths, _ = _make_fake_metal_env(tracker)
        ctx = MetalContext(width=200, height=100, title="test")

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": None}):
            backend.present_scene(ctx, self._simple_frame())

        self.assertEqual(len(queue.buffers), 1)
        self.assertTrue(queue.buffers[0].committed)


class MacOSMetalTextTextureCacheLRUTests(unittest.TestCase):
    """Dynamic per-frame text (live uptime/FPS counters) must not evict hot
    static labels or grow text_node_textures past a strict LRU cap."""

    def test_cached_text_texture_enforces_strict_bounded_lru(self) -> None:
        np = __import__("numpy")
        state = _bare_state()
        made: list[_FakeTexture] = []

        def fake_raster(_node, *, scale: float):
            _ = scale
            return np.full((8, 16, 4), 255, dtype=np.uint8)

        def fake_create(_device, w: int, h: int):
            tex = _FakeTexture(w, h)
            made.append(tex)
            return tex

        self.assertTrue(
            hasattr(mst, "_TEXT_NODE_TEXTURE_LIMIT"),
            "metal_scene_target must expose a strict _TEXT_NODE_TEXTURE_LIMIT constant",
        )
        limit = int(mst._TEXT_NODE_TEXTURE_LIMIT)
        self.assertGreater(limit, 0)
        self.assertLessEqual(limit, 256)

        hot_label = TextNode("Static Header", x=10, y=10)
        cold_first = TextNode("uptime: 0.000s", x=10, y=30)

        with (
            unittest.mock.patch.object(mst, "_rasterize_text_node", side_effect=fake_raster),
            unittest.mock.patch.object(mst, "_create_texture", side_effect=fake_create),
        ):
            hot_cached = mst._cached_text_texture(state, hot_label, scale=2.0)
            cold_cached = mst._cached_text_texture(state, cold_first, scale=2.0)
            self.assertIsNotNone(hot_cached)
            self.assertIsNotNone(cold_cached)

            for i in range(1, limit + 40):
                # Re-touch the hot static label periodically so true LRU retains it.
                if i % 16 == 0:
                    still_hot = mst._cached_text_texture(state, hot_label, scale=2.0)
                    self.assertIs(still_hot, hot_cached, "LRU must retain frequently-used static text")
                mst._cached_text_texture(state, TextNode(f"uptime: {i * 0.016:.3f}s", x=10, y=30), scale=2.0)
                self.assertLessEqual(len(state.text_node_textures), limit)

            # Hot static label must still be cached without re-allocating.
            hot_after = mst._cached_text_texture(state, hot_label, scale=2.0)
            self.assertIs(hot_after, hot_cached)

            # Oldest cold dynamic label must have been evicted and require a new texture.
            cold_reallocated = mst._cached_text_texture(state, cold_first, scale=2.0)
            self.assertIsNot(cold_reallocated, cold_cached)


class MacOSMetalZOrderedBufferPoolTests(unittest.TestCase):
    """_present_z_ordered() previously called _new_float_buffer() on every
    batch per frame. It must reuse triple-buffered frame ring slots with
    aligned sub-offsets so repeated frames perform zero new allocations."""

    @staticmethod
    def _z_ordered_frame(revision: int) -> SceneFrame:
        return SceneFrame(
            logical_width=200,
            logical_height=100,
            display_width=200,
            display_height=100,
            revision=revision,
            ts_ns=revision,
            nodes=(
                ClearNode((0, 0, 0, 255)),
                RectNode(float(revision), 1.0, 20.0, 10.0, (255, 0, 0, 255), z_index=1),
                CircleNode(50.0, 50.0, 10.0, (0, 255, 0, 255), z_index=2),
                RectNode(float(revision) + 5.0, 20.0, 30.0, 12.0, (0, 0, 255, 255), z_index=3),
                RoundedRectNode(10.0, 40.0, 40.0, 20.0, 6.0, (200, 200, 0, 255), z_index=4),
                CircleNode(80.0, 60.0, 8.0, (255, 0, 255, 255), z_index=5),
            ),
        )

    def test_z_ordered_repeated_frames_reuse_triple_buffered_ring_without_growth(self) -> None:
        from luvatrix_core.targets.metal_target import MetalContext

        tracker = _PoolTracker()
        backend, _state, device, _queue, fake_metal, fake_objc, _depths, vertex_bindings = _make_fake_metal_env(tracker)
        ctx = MetalContext(width=200, height=100, title="test")

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}):
            for rev in range(1, 31):
                backend.present_scene(ctx, self._z_ordered_frame(rev))

        # Must not allocate fresh per-batch buffers via newBufferWithBytes.
        self.assertEqual(len(device.bytes_allocations), 0)
        # Triple-buffered ring: at most 3 total GPU buffer allocations across 30 frames (150 batches).
        self.assertEqual(len(device.allocations), 3)

        # Inspect the last frame's 5 geometry batches: distinct, aligned offsets in the same slot buffer,
        # and batch 0's payload is NOT overwritten by batches 1..4.
        last_frame_bindings = vertex_bindings[-5:]
        slot_buf = last_frame_bindings[0][0]
        offsets = [offset for _buf, offset, _idx, _snap in last_frame_bindings]
        self.assertTrue(all(buf is slot_buf for buf, _, _, _ in last_frame_bindings))
        self.assertEqual(len(set(offsets)), 5, "each batch in a frame needs a non-overlapping buffer offset")
        for off in offsets:
            self.assertEqual(off % 256, 0, f"Metal vertex buffer offset {off} must be 256-byte aligned")

        # Verify batch 0 (RectNode at x=30.0) and batch 2 (RectNode at x=35.0) both survive intact
        # in the final buffer snapshot at their respective bound offsets.
        final_bytes = bytes(slot_buf.storage)
        b0_floats = ctypes.cast(
            ctypes.c_char_p(final_bytes[offsets[0] : offsets[0] + 32]),
            ctypes.POINTER(ctypes.c_float),
        )
        b2_floats = ctypes.cast(
            ctypes.c_char_p(final_bytes[offsets[2] : offsets[2] + 32]),
            ctypes.POINTER(ctypes.c_float),
        )
        self.assertAlmostEqual(b0_floats[0], 30.0, places=3)
        self.assertAlmostEqual(b2_floats[0], 35.0, places=3)

    def test_z_ordered_mid_frame_buffer_growth_preserves_prior_batches_and_stabilizes(self) -> None:
        from luvatrix_core.targets.metal_target import MetalContext

        tracker = _PoolTracker()
        backend, _state, device, _queue, fake_metal, fake_objc, _depths, vertex_bindings = _make_fake_metal_env(tracker)
        ctx = MetalContext(width=200, height=100, title="test")

        # Build a frame with >4096 bytes of interleaved geometry (>20 batches * 256B = >5120B).
        nodes: list[object] = [ClearNode((0, 0, 0, 255))]
        for idx in range(24):
            if idx % 2 == 0:
                nodes.append(RectNode(float(idx), 0.0, 10.0, 10.0, (255, 0, 0, 255), z_index=idx + 1))
            else:
                nodes.append(CircleNode(float(idx), 5.0, 4.0, (0, 255, 0, 255), z_index=idx + 1))
        big_frame = SceneFrame(
            logical_width=200,
            logical_height=100,
            display_width=200,
            display_height=100,
            revision=1,
            ts_ns=1,
            nodes=tuple(nodes),
        )

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}):
            for _ in range(9):
                backend.present_scene(ctx, big_frame)
            allocs_after_warmup = len(device.allocations)
            for _ in range(9):
                backend.present_scene(ctx, big_frame)

        self.assertEqual(len(device.bytes_allocations), 0)
        self.assertEqual(
            len(device.allocations),
            allocs_after_warmup,
            "once ring slots grow to frame size, subsequent frames must allocate zero new buffers",
        )
        # First batch of the very first frame stayed intact in its original buffer even after mid-frame growth.
        first_buf, first_off, _, _ = vertex_bindings[0]
        first_x = ctypes.c_float.from_buffer_copy(bytes(first_buf.storage[first_off : first_off + 4])).value
        self.assertAlmostEqual(first_x, 0.0, places=3)


class MacOSMetalSceneInitializeOwnershipMetadataTests(unittest.TestCase):
    """MacOSMetalSceneBackend.initialize() (invoked by MacOSMetalSceneTarget.start())
    must register PyObjC Metal ownership metadata BEFORE creating the device
    or any Metal resources."""

    def test_initialize_registers_metal_ownership_metadata_before_device_creation(self) -> None:
        events: list[str] = []

        class _InitLayer:
            def setDevice_(self, _d) -> None:
                pass

            def setPixelFormat_(self, _fmt) -> None:
                pass

            def setFramebufferOnly_(self, _flag) -> None:
                pass

            def setAllowsNextDrawableTimeout_(self, _flag) -> None:
                pass

            def setContentsScale_(self, _s) -> None:
                pass

            def setDrawableSize_(self, _sz) -> None:
                pass

            def pixelFormat(self) -> int:
                return 80

        class _InitWindowSystem:
            def create_window(self, *_args, **_kwargs):
                return types.SimpleNamespace(window=_FakeScaleWindow(2.0), layer=_InitLayer())

        class _InitDevice:
            def newCommandQueue(self):
                events.append("newCommandQueue")
                return object()

        def fake_create_device():
            events.append("MTLCreateSystemDefaultDevice")
            return _InitDevice()

        def fake_register(_cls: bytes, selector: bytes, _meta: dict) -> None:
            if selector == b"newTextureWithDescriptor:":
                events.append("registerMetaDataForSelector:newTextureWithDescriptor:")

        fake_metal = types.SimpleNamespace(MTLCreateSystemDefaultDevice=fake_create_device)
        fake_objc = types.SimpleNamespace(
            registerMetaDataForSelector=fake_register,
            autorelease_pool=lambda: contextlib.nullcontext(),
        )

        backend = mst.MacOSMetalSceneBackend(window_system=_InitWindowSystem())
        target = mst.MacOSMetalSceneTarget(width=320, height=200, backend=backend)

        with (
            unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}),
            unittest.mock.patch.object(mst, "_compile_pipeline", return_value="pso"),
            unittest.mock.patch.object(mst, "_create_sampler", return_value="smp"),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            target.start()

        self.assertIn("registerMetaDataForSelector:newTextureWithDescriptor:", events)
        self.assertIn("MTLCreateSystemDefaultDevice", events)
        self.assertLess(
            events.index("registerMetaDataForSelector:newTextureWithDescriptor:"),
            events.index("MTLCreateSystemDefaultDevice"),
            "ownership metadata must be registered before creating Metal device/resources",
        )


class MacOSMetalSceneShaderCompileTests(unittest.TestCase):
    """MacOSMetalSceneBackend.initialize() must compile _SCENE_MSL once into a
    shared MTLLibrary and reuse it across all 5 built-in pipelines."""

    def test_initialize_compiles_scene_msl_once_across_all_five_pipelines(self) -> None:
        class _CompileLayer:
            def setDevice_(self, _d) -> None:
                pass

            def setPixelFormat_(self, _fmt) -> None:
                pass

            def setFramebufferOnly_(self, _flag) -> None:
                pass

            def setAllowsNextDrawableTimeout_(self, _flag) -> None:
                pass

            def setContentsScale_(self, _s) -> None:
                pass

            def setDrawableSize_(self, _sz) -> None:
                pass

            def pixelFormat(self) -> int:
                return 80

        class _CompileWindowSystem:
            def create_window(self, *_args, **_kwargs):
                return types.SimpleNamespace(window=_FakeScaleWindow(2.0), layer=_CompileLayer())

        class _FakeLibrary:
            def __init__(self, source: str) -> None:
                self.source = source
                self.requested_functions: list[str] = []

            def newFunctionWithName_(self, name: str):
                self.requested_functions.append(name)
                return f"fn:{name}"

        class _FakeColorAttach:
            def setPixelFormat_(self, _fmt) -> None:
                pass

            def setBlendingEnabled_(self, _flag) -> None:
                pass

            def setRgbBlendOperation_(self, _op) -> None:
                pass

            def setAlphaBlendOperation_(self, _op) -> None:
                pass

            def setSourceRGBBlendFactor_(self, _f) -> None:
                pass

            def setSourceAlphaBlendFactor_(self, _f) -> None:
                pass

            def setDestinationRGBBlendFactor_(self, _f) -> None:
                pass

            def setDestinationAlphaBlendFactor_(self, _f) -> None:
                pass

        class _FakeAttachments:
            def objectAtIndexedSubscript_(self, _idx: int):
                return _FakeColorAttach()

        class _FakePipelineDescriptor:
            def __init__(self) -> None:
                self.vertex_fn = None
                self.fragment_fn = None

            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

            def setVertexFunction_(self, fn) -> None:
                self.vertex_fn = fn

            def setFragmentFunction_(self, fn) -> None:
                self.fragment_fn = fn

            def colorAttachments(self):
                return _FakeAttachments()

        class _CompileDevice:
            def __init__(self) -> None:
                self.compiled_sources: list[str] = []
                self.libraries: list[_FakeLibrary] = []
                self.pipelines: list[tuple[object, object]] = []

            def newCommandQueue(self):
                return object()

            def newLibraryWithSource_options_error_(self, source: str, _options, _error):
                self.compiled_sources.append(source)
                lib = _FakeLibrary(source)
                self.libraries.append(lib)
                return (lib, None)

            def newRenderPipelineStateWithDescriptor_error_(self, desc, _error):
                pso = (desc.vertex_fn, desc.fragment_fn)
                self.pipelines.append(pso)
                return (pso, None)

        device = _CompileDevice()
        fake_metal = types.SimpleNamespace(
            MTLCreateSystemDefaultDevice=lambda: device,
            MTLRenderPipelineDescriptor=_FakePipelineDescriptor,
        )
        fake_objc = types.SimpleNamespace(
            registerMetaDataForSelector=lambda *_a, **_kw: None,
            autorelease_pool=lambda: contextlib.nullcontext(),
        )

        backend = mst.MacOSMetalSceneBackend(window_system=_CompileWindowSystem())
        with (
            unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}),
            unittest.mock.patch.object(mst, "_create_sampler", return_value="smp"),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            backend.initialize(320, 200, "test")

        self.assertEqual(
            len(device.compiled_sources),
            1,
            f"expected _SCENE_MSL to compile once per initialize(), got {len(device.compiled_sources)}",
        )
        self.assertEqual(device.compiled_sources[0], mst._SCENE_MSL)
        self.assertEqual(
            device.pipelines,
            [
                ("fn:rect_vertex", "fn:rect_fragment"),
                ("fn:circle_vertex", "fn:circle_fragment"),
                ("fn:rounded_rect_vertex", "fn:rounded_rect_fragment"),
                ("fn:textured_vertex", "fn:textured_fragment"),
                ("fn:glyph_vertex", "fn:glyph_fragment"),
            ],
        )
        self.assertIsNotNone(backend._state)
        self.assertEqual(backend._state.rect_pipeline_state, ("fn:rect_vertex", "fn:rect_fragment"))
        self.assertEqual(backend._state.atlas_pipeline_state, ("fn:glyph_vertex", "fn:glyph_fragment"))

    def test_compile_pipeline_supports_custom_source_string(self) -> None:
        class _FakeLibrary:
            def newFunctionWithName_(self, name: str):
                return f"fn:{name}"

        class _FakeColorAttach:
            def __getattr__(self, _name):
                return lambda *_a, **_kw: None

        class _FakePipelineDescriptor:
            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

            def setVertexFunction_(self, fn) -> None:
                self.vertex_fn = fn

            def setFragmentFunction_(self, fn) -> None:
                self.fragment_fn = fn

            def colorAttachments(self):
                return types.SimpleNamespace(objectAtIndexedSubscript_=lambda _i: _FakeColorAttach())

        compiled: list[str] = []

        class _CustomDevice:
            def newLibraryWithSource_options_error_(self, source: str, _options, _error):
                compiled.append(source)
                return (_FakeLibrary(), None)

            def newRenderPipelineStateWithDescriptor_error_(self, desc, _error):
                return ((desc.vertex_fn, desc.fragment_fn), None)

        fake_metal = types.SimpleNamespace(MTLRenderPipelineDescriptor=_FakePipelineDescriptor)
        layer = types.SimpleNamespace(pixelFormat=lambda: 80)
        custom_msl = "// custom shader source"

        with unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal}):
            pso = mst._compile_pipeline(_CustomDevice(), layer, "custom_v", "custom_f", source=custom_msl)

        self.assertEqual(compiled, [custom_msl])
        self.assertEqual(pso, ("fn:custom_v", "fn:custom_f"))


class MacOSDisplayLinkVsyncTests(unittest.TestCase):
    """macOS 14+ CADisplayLink VSync wiring must run on NSRunLoop.mainRunLoop(),
    stream 8-byte targetTimestamp packets over a non-blocking pipe, enable
    CAMetalLayer.displaySyncEnabled, fall back cleanly when unavailable, and
    invalidate + close all FDs on shutdown."""

    def test_initialize_enables_display_sync_on_metal_layer(self) -> None:
        display_sync_values: list[bool] = []

        class _SyncLayer:
            def setDevice_(self, _d) -> None:
                pass

            def setPixelFormat_(self, _fmt) -> None:
                pass

            def setFramebufferOnly_(self, _flag) -> None:
                pass

            def setAllowsNextDrawableTimeout_(self, _flag) -> None:
                pass

            def setDisplaySyncEnabled_(self, flag: bool) -> None:
                display_sync_values.append(bool(flag))

            def setContentsScale_(self, _s) -> None:
                pass

            def setDrawableSize_(self, _sz) -> None:
                pass

            def pixelFormat(self) -> int:
                return 80

        class _SyncWindowSystem:
            def create_window(self, *_args, **_kwargs):
                return types.SimpleNamespace(window=_FakeScaleWindow(2.0), layer=_SyncLayer())

        class _SyncDevice:
            def newCommandQueue(self):
                return object()

        fake_metal = types.SimpleNamespace(MTLCreateSystemDefaultDevice=lambda: _SyncDevice())
        fake_objc = types.SimpleNamespace(
            registerMetaDataForSelector=lambda *_a, **_kw: None,
            autorelease_pool=lambda: contextlib.nullcontext(),
        )
        backend = mst.MacOSMetalSceneBackend(window_system=_SyncWindowSystem())
        with (
            unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}),
            unittest.mock.patch.object(mst, "_compile_pipeline", return_value="pso"),
            unittest.mock.patch.object(mst, "_create_sampler", return_value="smp"),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            backend.initialize(320, 200, "test")

        self.assertEqual(display_sync_values, [True])

    def test_macos_display_link_vsync_signals_pipe_and_cleans_up_fds(self) -> None:
        import os
        import struct
        from luvatrix_core.platform.macos.vsync import MacOSDisplayLinkVsync

        scheduled: list[tuple[object, object]] = []
        invalidated = [0]
        frame_rate_ranges: list[tuple[float, float, float]] = []
        created_targets: list[tuple[object, str]] = []

        class _FakeDisplayLink:
            def __init__(self, target, selector: str) -> None:
                self.target = target
                self.selector = selector
                self._target_ts = 987.625

            def targetTimestamp(self) -> float:
                return self._target_ts

            def setPreferredFrameRateRange_(self, rng) -> None:
                frame_rate_ranges.append(tuple(float(v) for v in rng))

            def addToRunLoop_forMode_(self, run_loop, mode) -> None:
                scheduled.append((run_loop, mode))

            def invalidate(self) -> None:
                invalidated[0] += 1

        class _FakeDisplayLinkWindow:
            def displayLinkWithTarget_selector_(self, target, selector: str):
                created_targets.append((target, selector))
                self.link = _FakeDisplayLink(target, selector)
                return self.link

        class _FakeNSObject:
            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

        main_rl = object()
        fake_foundation = types.SimpleNamespace(
            NSObject=_FakeNSObject,
            NSRunLoop=types.SimpleNamespace(mainRunLoop=lambda: main_rl),
            NSRunLoopCommonModes="NSRunLoopCommonModes",
        )
        fake_objc = types.SimpleNamespace(lookUpClass=lambda _name: None)

        window = _FakeDisplayLinkWindow()
        vsync = MacOSDisplayLinkVsync()
        with unittest.mock.patch.dict("sys.modules", {"Foundation": fake_foundation, "objc": fake_objc}):
            started = vsync.start(window, preferred_fps=120)

        self.assertTrue(started)
        self.assertTrue(vsync.active)
        self.assertIsNotNone(vsync.read_fd)
        read_fd = vsync.read_fd
        assert read_fd is not None
        self.assertEqual(len(created_targets), 1)
        target_obj, selector = created_targets[0]
        self.assertEqual(selector, "onDisplayLink:")
        self.assertEqual(frame_rate_ranges, [(60.0, 120.0, 120.0)])
        self.assertEqual(scheduled, [(main_rl, "NSRunLoopCommonModes")])

        # Invoke the ObjC callback on the main thread and read the 8-byte timestamp packet.
        target_obj.onDisplayLink_(window.link)
        packet = os.read(read_fd, 8)
        self.assertEqual(len(packet), 8)
        (ts_val,) = struct.unpack("<d", packet)
        self.assertAlmostEqual(ts_val, 987.625, places=6)

        # Updating preferred FPS updates the live display link range.
        vsync.set_preferred_fps(60)
        self.assertEqual(frame_rate_ranges[-1], (60.0, 60.0, 60.0))

        # Teardown invalidates link, closes FDs, and is idempotent.
        vsync.stop()
        vsync.stop()
        self.assertFalse(vsync.active)
        self.assertIsNone(vsync.read_fd)
        self.assertEqual(invalidated[0], 1)
        with self.assertRaises(OSError):
            os.fstat(read_fd)

    def test_macos_display_link_vsync_falls_back_when_window_lacks_api(self) -> None:
        from luvatrix_core.platform.macos.vsync import MacOSDisplayLinkVsync

        vsync = MacOSDisplayLinkVsync()
        self.assertFalse(vsync.start(object(), preferred_fps=120))
        self.assertFalse(vsync.active)
        self.assertIsNone(vsync.read_fd)

    def test_macos_display_link_vsync_cleans_up_on_schedule_failure(self) -> None:
        import os
        from luvatrix_core.platform.macos.vsync import MacOSDisplayLinkVsync

        invalidated = [0]
        created_fds: list[tuple[int, int]] = []

        from luvatrix_core.core.scene_display_runtime import create_vsync_pipe as real_create

        def spy_create():
            pair = real_create()
            if pair is not None:
                created_fds.append(pair)
            return pair

        class _FailingLink:
            def setPreferredFrameRateRange_(self, _rng) -> None:
                pass

            def addToRunLoop_forMode_(self, _rl, _mode) -> None:
                raise RuntimeError("runloop unavailable")

            def invalidate(self) -> None:
                invalidated[0] += 1

        class _Window:
            def displayLinkWithTarget_selector_(self, _target, _sel):
                return _FailingLink()

        class _FakeNSObject:
            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

        fake_foundation = types.SimpleNamespace(
            NSObject=_FakeNSObject,
            NSRunLoop=types.SimpleNamespace(mainRunLoop=lambda: object()),
            NSRunLoopCommonModes="NSRunLoopCommonModes",
        )
        fake_objc = types.SimpleNamespace(lookUpClass=lambda _name: None)

        vsync = MacOSDisplayLinkVsync()
        with (
            unittest.mock.patch.dict("sys.modules", {"Foundation": fake_foundation, "objc": fake_objc}),
            unittest.mock.patch("luvatrix_core.platform.macos.vsync.create_vsync_pipe", side_effect=spy_create),
        ):
            started = vsync.start(_Window(), preferred_fps=120)

        self.assertFalse(started)
        self.assertEqual(invalidated[0], 1)
        self.assertEqual(len(created_fds), 1)
        for fd in created_fds[0]:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_metal_scene_target_exposes_vsync_fd_and_stops_vsync_on_shutdown(self) -> None:
        events: list[str] = []

        class _FakeVsync:
            def __init__(self) -> None:
                self._fd: int | None = None

            def start(self, _window, *, preferred_fps: int = 120) -> bool:
                events.append(f"vsync.start:{preferred_fps}")
                self._fd = 77
                return True

            @property
            def read_fd(self) -> int | None:
                return self._fd

            def set_preferred_fps(self, fps: int) -> None:
                events.append(f"vsync.fps:{fps}")

            def stop(self) -> None:
                events.append("vsync.stop")
                self._fd = None

        class _InitLayer:
            def setDevice_(self, _d) -> None:
                pass

            def setPixelFormat_(self, _fmt) -> None:
                pass

            def setFramebufferOnly_(self, _flag) -> None:
                pass

            def setAllowsNextDrawableTimeout_(self, _flag) -> None:
                pass

            def setDisplaySyncEnabled_(self, _flag) -> None:
                pass

            def setContentsScale_(self, _s) -> None:
                pass

            def setDrawableSize_(self, _sz) -> None:
                pass

            def pixelFormat(self) -> int:
                return 80

        class _InitWindowSystem:
            def create_window(self, *_args, **_kwargs):
                return types.SimpleNamespace(window=_FakeScaleWindow(2.0), layer=_InitLayer())

            def destroy_window(self, _handle) -> None:
                events.append("window.destroy")

        class _InitDevice:
            def newCommandQueue(self):
                return object()

        fake_metal = types.SimpleNamespace(MTLCreateSystemDefaultDevice=lambda: _InitDevice())
        fake_objc = types.SimpleNamespace(
            registerMetaDataForSelector=lambda *_a, **_kw: None,
            autorelease_pool=lambda: contextlib.nullcontext(),
        )
        backend = mst.MacOSMetalSceneBackend(window_system=_InitWindowSystem())
        target = mst.MacOSMetalSceneTarget(width=320, height=200, backend=backend)

        with (
            unittest.mock.patch.dict("sys.modules", {"Metal": fake_metal, "objc": fake_objc}),
            unittest.mock.patch.object(mst, "_compile_pipeline", return_value="pso"),
            unittest.mock.patch.object(mst, "_create_sampler", return_value="smp"),
            unittest.mock.patch("luvatrix_core.platform.macos.vsync.MacOSDisplayLinkVsync", _FakeVsync),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            target.start()
            self.assertEqual(target.vsync_read_fd(), 77)
            target.set_vsync_preferred_fps(60)
            target.stop()
            self.assertIsNone(target.vsync_read_fd())

        self.assertEqual(events, ["vsync.start:120", "vsync.fps:60", "vsync.stop", "window.destroy"])



if __name__ == "__main__":
    unittest.main()
