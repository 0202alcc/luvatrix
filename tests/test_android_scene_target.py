from __future__ import annotations

import json
from pathlib import Path
import struct
import unittest

from luvatrix_core.core.scene_graph import CircleNode, ClearNode, RectNode, SceneFrame, ShaderRectNode, TextNode
from luvatrix_core.platform.android.scene_target import AndroidNativeSceneTarget


ROOT = Path(__file__).resolve().parents[1]
ANDROID_CPP_RENDERERS = (
    ROOT / "android" / "app" / "src" / "main" / "cpp" / "luvatrix_vulkan_renderer.cpp",
    ROOT / "luvatrix_core" / "templates" / "native" / "android" / "app" / "src" / "main" / "cpp" / "luvatrix_vulkan_renderer.cpp",
)
ANDROID_KOTLIN_VIEWS = (
    ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "luvatrix" / "app" / "LuvatrixVulkanView.kt",
    ROOT / "luvatrix_core" / "templates" / "native" / "android" / "app" / "src" / "main" / "java" / "com" / "luvatrix" / "app" / "LuvatrixVulkanView.kt",
)


class _Presenter:
    def __init__(self) -> None:
        self.calls = []

    def presentScene(self, payload: str, revision: int, width: int, height: int, presentation_mode: str = "") -> None:
        self.calls.append((payload, revision, width, height, presentation_mode))


class _DeltaPresenter(_Presenter):
    def __init__(self) -> None:
        super().__init__()
        self.transform_calls = []

    def presentSceneTransform(self, revision: int, content_offset_x: float, content_offset_y: float) -> None:
        self.transform_calls.append((revision, content_offset_x, content_offset_y))


class _BinaryPresenter(_DeltaPresenter):
    def __init__(self) -> None:
        super().__init__()
        self.binary_calls = []

    def presentSceneBinary(
        self,
        payload: bytes,
        revision: int,
        width: int,
        height: int,
        presentation_mode: str = "",
    ) -> None:
        self.binary_calls.append((payload, revision, width, height, presentation_mode))


class _DocumentPresenter(_DeltaPresenter):
    """The RUST-11 Kotlin shell presenter: full scene v0 over binary v1."""

    def __init__(self) -> None:
        super().__init__()
        self.document_calls = []

    def presentSceneDocument(
        self,
        payload: bytes,
        revision: int,
        width: int,
        height: int,
        presentation_mode: str = "",
    ) -> None:
        self.document_calls.append((payload, revision, width, height, presentation_mode))


class _DocumentOnlyPresenter:
    """Document presenter without the transform API (legacy-view parity)."""

    def __init__(self) -> None:
        self.document_calls = []

    def presentSceneDocument(
        self,
        payload: bytes,
        revision: int,
        width: int,
        height: int,
        presentation_mode: str = "",
    ) -> None:
        self.document_calls.append((payload, revision, width, height, presentation_mode))


class AndroidNativeSceneTargetTests(unittest.TestCase):
    def test_present_scene_uses_versioned_binary_packet_when_supported(self) -> None:
        presenter = _BinaryPresenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()
        frame = SceneFrame(
            revision=7,
            logical_width=100,
            logical_height=200,
            display_width=100,
            display_height=200,
            ts_ns=1,
            nodes=(
                ClearNode((1, 2, 3, 255)),
                RectNode(1, 2, 30, 40, (4, 5, 6, 255)),
                CircleNode(10, 20, 5, fill_rgba=(7, 8, 9, 255)),
                TextNode("hello", x=1, y=2, font_size_px=12, color_rgba=(10, 11, 12, 255)),
            ),
            content_offset_x=4.5,
            content_offset_y=-12.25,
        )

        target.present_scene(frame)

        self.assertEqual(presenter.calls, [])
        payload, revision, width, height, mode = presenter.binary_calls[0]
        self.assertEqual((revision, width, height, mode), (7, 100, 200, ""))
        magic, version, node_count, offset_x, offset_y = struct.unpack_from("<4sBHdd", payload)
        self.assertEqual((magic, version, node_count), (b"LVXS", 1, 5))
        self.assertEqual((offset_x, offset_y), (4.5, -12.25))
        self.assertEqual(payload[struct.calcsize("<4sBHdd")], 1)  # meta node

    def test_present_scene_serializes_supported_nodes(self) -> None:
        presenter = _Presenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()
        frame = SceneFrame(
            revision=2,
            logical_width=100,
            logical_height=200,
            display_width=100,
            display_height=200,
            ts_ns=1,
            nodes=(
                ClearNode((1, 2, 3, 255)),
                ShaderRectNode(0, 0, 100, 200, shader="full_suite_background", uniforms=(1.0, 2.0, 3.0)),
                CircleNode(10, 20, 5, fill_rgba=(4, 5, 6, 128), stroke_rgba=(7, 8, 9, 255), stroke_width=2),
                TextNode("hello", x=1, y=2, font_size_px=12, color_rgba=(10, 11, 12, 255)),
            ),
        )

        target.present_scene(frame, target_present_time=123.456)

        self.assertEqual(target.frames_presented, 1)
        self.assertEqual(presenter.calls[0][1:4], (2, 100, 200))
        payload = json.loads(presenter.calls[0][0])
        self.assertEqual([node["type"] for node in payload], ["meta", "clear", "shader_rect", "circle", "text"])
        self.assertEqual(
            payload[0],
            {
                "type": "meta",
                "presentation_mode": "",
                "content_offset_x": 0.0,
                "content_offset_y": 0.0,
            },
        )
        self.assertEqual(payload[2]["uniforms"], [1.0, 2.0, 3.0])

    def test_present_scene_serializes_content_offset(self) -> None:
        presenter = _Presenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()
        frame = SceneFrame(
            revision=3,
            logical_width=100,
            logical_height=200,
            display_width=100,
            display_height=200,
            ts_ns=1,
            nodes=(ClearNode((0, 0, 0, 255)),),
            content_offset_x=4.5,
            content_offset_y=-12.25,
        )

        target.present_scene(frame)

        payload = json.loads(presenter.calls[0][0])
        self.assertEqual(payload[0]["content_offset_x"], 4.5)
        self.assertEqual(payload[0]["content_offset_y"], -12.25)

    def test_retained_offset_revision_uses_transform_only_present(self) -> None:
        presenter = _DeltaPresenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()
        nodes = (ClearNode((0, 0, 0, 255)), RectNode(1, 2, 30, 40, (1, 2, 3, 255)))
        first = SceneFrame(1, 100, 200, 100, 200, ts_ns=1, nodes=nodes, retained=True)
        transformed = SceneFrame(
            2,
            100,
            200,
            100,
            200,
            ts_ns=2,
            nodes=nodes,
            content_offset_x=4.5,
            content_offset_y=17.25,
            retained=True,
        )

        target.present_scene(first)
        target.present_scene(transformed)

        self.assertEqual(len(presenter.calls), 1)
        self.assertEqual(presenter.transform_calls, [(2, 4.5, 17.25)])
        self.assertEqual(target.consume_telemetry()["transform_commits"], 1)

    def test_retained_geometry_change_uses_full_scene_present(self) -> None:
        presenter = _DeltaPresenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()
        target.present_scene(
            SceneFrame(
                1,
                100,
                200,
                100,
                200,
                ts_ns=1,
                nodes=(RectNode(0, 0, 10, 10, (255, 255, 255, 255)),),
                retained=True,
            )
        )
        target.present_scene(
            SceneFrame(
                2,
                100,
                200,
                100,
                200,
                ts_ns=2,
                nodes=(RectNode(0, 0, 20, 10, (255, 255, 255, 255)),),
                retained=True,
            )
        )

        self.assertEqual(len(presenter.calls), 2)
        self.assertEqual(presenter.transform_calls, [])

    def test_offset_revision_falls_back_for_presenter_without_transform_api(self) -> None:
        presenter = _Presenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()
        nodes = (RectNode(0, 0, 10, 10, (255, 255, 255, 255)),)
        target.present_scene(SceneFrame(1, 100, 200, 100, 200, ts_ns=1, nodes=nodes, retained=True))
        target.present_scene(
            SceneFrame(2, 100, 200, 100, 200, ts_ns=2, nodes=nodes, content_offset_y=8, retained=True)
        )

        self.assertEqual(len(presenter.calls), 2)

    def test_non_retained_offset_revision_uses_full_scene_present(self) -> None:
        presenter = _DeltaPresenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()
        nodes = (RectNode(0, 0, 10, 10, (255, 255, 255, 255)),)
        target.present_scene(SceneFrame(1, 100, 200, 100, 200, ts_ns=1, nodes=nodes))
        target.present_scene(
            SceneFrame(2, 100, 200, 100, 200, ts_ns=2, nodes=nodes, content_offset_y=8)
        )

        self.assertEqual(len(presenter.calls), 2)
        self.assertEqual(presenter.transform_calls, [])

    def test_native_renderer_applies_serialized_content_offset(self) -> None:
        for source in ANDROID_CPP_RENDERERS:
            with self.subTest(source=source):
                text = source.read_text(encoding="utf-8")
                self.assertIn("double content_offset_x = 0.0;", text)
                self.assertIn('parse_number_key(node, "content_offset_x"', text)
                self.assertIn("shifted.x -= scene.content_offset_x;", text)
                self.assertIn("shifted.cx -= scene.content_offset_x;", text)
                self.assertIn("shifted.y -= scene.content_offset_y;", text)
                self.assertIn('key += "/offset="', text)

    def test_native_overlay_cache_key_tracks_every_rasterized_primitive_field(self) -> None:
        for source in ANDROID_CPP_RENDERERS:
            with self.subTest(source=source):
                text = source.read_text(encoding="utf-8")
                cache_key_body = text.split("std::string overlay_cache_key_for_scene", 1)[1].split(
                    "\nbool import_latest_hardware_buffer_for_preview", 1
                )[0]

                for field in (
                    "scene.background",
                    "scene.has_rainbow_background",
                    "scene.background_t",
                    "scene.background_rotation",
                    "scene.background_scroll_y",
                    "rect.x",
                    "rect.y",
                    "rect.width",
                    "rect.height",
                    "rect.color",
                    "circle.cx",
                    "circle.cy",
                    "circle.radius",
                    "circle.stroke_width",
                    "circle.fill",
                    "circle.stroke",
                    "text.x",
                    "text.y",
                    "text.size",
                    "text.color",
                    "text.text",
                ):
                    self.assertIn(field, cache_key_body)

    def test_native_scene_fallback_uploads_only_changed_pixel_bounds(self) -> None:
        for source in ANDROID_CPP_RENDERERS:
            with self.subTest(source=source):
                text = source.read_text(encoding="utf-8")
                self.assertIn("cpu_scene_pixels", text)
                self.assertIn("changed_pixel_bounds", text)
                self.assertIn("render_rgba_matrix_region(vk, dirty_pixels", text)

    def test_canvas_fallback_applies_serialized_content_offset(self) -> None:
        for source in ANDROID_KOTLIN_VIEWS:
            with self.subTest(source=source):
                text = source.read_text(encoding="utf-8")
                self.assertIn('contentOffsetX = node.optDouble("content_offset_x"', text)
                self.assertIn('node.optDouble("x", 0.0) - contentOffsetX', text)
                self.assertIn('node.optDouble("cx", 0.0) - contentOffsetX', text)
                self.assertIn('node.optDouble("y", 0.0) - contentOffsetY', text)

    def test_native_android_bridge_exposes_transform_only_scene_present(self) -> None:
        for source in ANDROID_KOTLIN_VIEWS:
            with self.subTest(source=source):
                text = source.read_text(encoding="utf-8")
                self.assertIn("fun presentSceneTransform(", text)
                self.assertIn("NativeVulkan.presentSceneTransform(", text)
                self.assertIn("retainedSceneJson", text)
        for source in ANDROID_CPP_RENDERERS:
            with self.subTest(source=source):
                text = source.read_text(encoding="utf-8")
                self.assertIn("NativeVulkan_presentSceneTransform", text)
                self.assertIn("g_retained_scene.content_offset_x", text)
                self.assertIn("const auto nodes = parse_node_objects(json);", text)
                self.assertEqual(text.count("parse_node_objects(json)"), 1)

    def test_native_android_bridge_exposes_binary_scene_present(self) -> None:
        for source in ANDROID_KOTLIN_VIEWS:
            with self.subTest(source=source):
                text = source.read_text(encoding="utf-8")
                self.assertIn("fun presentSceneBinary(", text)
                self.assertIn("NativeVulkan.presentSceneBinary(", text)
        for source in ANDROID_CPP_RENDERERS:
            with self.subTest(source=source):
                text = source.read_text(encoding="utf-8")
                self.assertIn("NativeVulkan_presentSceneBinary", text)
                self.assertIn("parse_scene_binary", text)
                self.assertIn("LVXS", text)

    def test_present_scene_requires_start(self) -> None:
        target = AndroidNativeSceneTarget(_Presenter())
        frame = SceneFrame(1, 1, 1, 1, 1, ts_ns=1, nodes=(ClearNode(),))

        with self.assertRaisesRegex(RuntimeError, "before start"):
            target.present_scene(frame)


class Rust11DocumentRoutingTests(unittest.TestCase):
    """RUST-11: the Android target routes the FULL scene v0 document."""

    def _full_document_frame(self) -> SceneFrame:
        from luvatrix_core.core.scene_graph import ImageNode, RoundedRectNode, ShadowNode

        return SceneFrame(
            revision=11,
            logical_width=390,
            logical_height=844,
            display_width=390,
            display_height=844,
            ts_ns=42,
            presentation_mode="crop_fit",
            content_offset_x=3.5,
            content_offset_y=-7.25,
            retained=True,
            nodes=(
                ClearNode((1, 2, 3, 255)),
                ShaderRectNode(0, 0, 390, 844, shader="full_suite_background", uniforms=(1.0, 2.0)),
                RectNode(1, 2, 30, 40, (4, 5, 6, 255)),
                RoundedRectNode(12, 12, 200, 80, 16, (255, 255, 255, 255), stroke_rgba=(0, 0, 0, 51), stroke_width=1.5),
                CircleNode(50, 60, 12, fill_rgba=(7, 8, 9, 255)),
                TextNode("hello", x=1, y=2, font_size_px=12, color_rgba=(10, 11, 12, 255)),
                ImageNode("icon-close", 300, 12, 24, 24),
                ShadowNode(12, 12, 200, 80, 16, (0, 0, 0, 77), offset_y=4, blur_radius=12),
            ),
        )

    def test_present_scene_routes_full_scene_v0_document_when_supported(self) -> None:
        from luvatrix_core.core.scene_binary import (
            BINARY_ENCODING_VERSION,
            MAGIC,
            loads_document_binary,
        )

        presenter = _DocumentPresenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()
        frame = self._full_document_frame()

        target.present_scene(frame)

        self.assertEqual(len(presenter.document_calls), 1)
        payload, revision, width, height, mode = presenter.document_calls[0]
        self.assertEqual((revision, width, height, mode), (11, 390, 844, "crop_fit"))
        self.assertEqual(payload[:4], MAGIC)
        self.assertEqual(payload[4], BINARY_ENCODING_VERSION)
        # The lossless contract: every node type survives the wire — the
        # rounded rect, image, and shadow the LVXS packet dropped decode
        # back to an equal frame.
        self.assertEqual(loads_document_binary(payload), frame)
        self.assertEqual(presenter.calls, [])

    def test_document_route_supersedes_legacy_packet_when_both_supported(self) -> None:
        class _BothPresenter(_DocumentPresenter, _BinaryPresenter):
            pass

        presenter = _BothPresenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()

        target.present_scene(self._full_document_frame())

        self.assertEqual(len(presenter.document_calls), 1)
        self.assertEqual(presenter.binary_calls, [])
        self.assertEqual(presenter.calls, [])

    def test_retained_offset_revision_routes_transform_only_with_document_presenter(self) -> None:
        presenter = _DocumentPresenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()
        nodes = self._full_document_frame().nodes
        first = SceneFrame(1, 100, 200, 100, 200, ts_ns=1, nodes=nodes, retained=True)
        transformed = SceneFrame(
            2, 100, 200, 100, 200, ts_ns=2, nodes=nodes, content_offset_y=8, retained=True
        )

        target.present_scene(first)
        target.present_scene(transformed)

        self.assertEqual(len(presenter.document_calls), 1)
        self.assertEqual(presenter.transform_calls, [(2, 0.0, 8.0)])
        telemetry = target.consume_telemetry()
        self.assertEqual(telemetry["transform_commits"], 1)
        self.assertEqual(telemetry["document_commits"], 1)

    def test_document_presenter_without_transform_api_replays_full_document(self) -> None:
        presenter = _DocumentOnlyPresenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()
        nodes = (RectNode(0, 0, 10, 10, (255, 255, 255, 255)),)
        target.present_scene(SceneFrame(1, 100, 200, 100, 200, ts_ns=1, nodes=nodes, retained=True))
        target.present_scene(
            SceneFrame(2, 100, 200, 100, 200, ts_ns=2, nodes=nodes, content_offset_y=8, retained=True)
        )

        self.assertEqual(len(presenter.document_calls), 2)

    def test_presenters_without_document_api_keep_the_lvxs_packet(self) -> None:
        # The legacy C++ renderer path is untouched (retirement is the
        # follow-up removal PR, never this row).
        presenter = _BinaryPresenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()

        target.present_scene(self._full_document_frame())

        self.assertEqual(len(presenter.binary_calls), 1)
        magic, version, node_count, _, _ = struct.unpack_from("<4sBHdd", presenter.binary_calls[0][0])
        self.assertEqual((magic, version), (b"LVXS", 1))
        # The lossy packet still drops what it always dropped (5 nodes of 8).
        self.assertEqual(node_count, 6)

    def test_document_commits_are_counted_in_telemetry(self) -> None:
        presenter = _DocumentPresenter()
        target = AndroidNativeSceneTarget(presenter)
        target.start()

        target.present_scene(self._full_document_frame())

        telemetry = target.consume_telemetry()
        self.assertEqual(telemetry["document_commits"], 1)
        self.assertEqual(telemetry["full_commits"], 1)
        self.assertEqual(telemetry["present_commits"], 1)


class Rust11ShellContractTests(unittest.TestCase):
    """RUST-11 stage F: permissions, JNI surface, and the FFL boundary."""

    def test_android_app_permissions_are_unchanged(self) -> None:
        manifest = (
            ROOT / "android" / "app" / "src" / "main" / "AndroidManifest.xml"
        ).read_text(encoding="utf-8")
        declared = sorted(
            line.split('android:name="')[1].split('"')[0]
            for line in manifest.splitlines()
            if "uses-permission" in line
        )
        # No new network/storage/anything permissions ride in with the
        # Rust shell — the permission set is frozen at the pre-RUST-11
        # state (stage F).
        self.assertEqual(
            declared,
            sorted(
                [
                    "android.permission.INTERNET",
                    "android.permission.ACCESS_NETWORK_STATE",
                    "android.permission.CAMERA",
                    "android.permission.RECORD_AUDIO",
                ]
            ),
        )

    def test_kotlin_runtime_lib_binds_the_minimal_jni_surface(self) -> None:
        source = (
            ROOT
            / "android"
            / "app"
            / "src"
            / "main"
            / "java"
            / "com"
            / "luvatrix"
            / "app"
            / "LuvatrixRuntimeLib.kt"
        ).read_text(encoding="utf-8")
        # The shell loads exactly the library cargo-ndk builds (stage B:
        # libluvatrix_runtime.so), and the external fun surface is the
        # minimal validated one.
        self.assertIn('System.loadLibrary("luvatrix_runtime")', source)
        for external in (
            "nativeCreate",
            "nativeDestroy",
            "nativePresentDocument",
            "nativeSetContentOffset",
            "nativeSetAsset",
            "nativeAddFontBytes",
            "nativeChecksum",
            "nativeFrameRgba",
            "nativeAdapterName",
            "nativeLastError",
        ):
            self.assertIn(f"fun {external}(", source)
        external_count = source.count("external fun")
        self.assertEqual(
            external_count,
            10,
            f"the JNI surface must stay minimal: found {external_count} external funs",
        )

    def test_kotlin_runtime_view_loads_app_embedded_fonts_only(self) -> None:
        source = (
            ROOT
            / "android"
            / "app"
            / "src"
            / "main"
            / "java"
            / "com"
            / "luvatrix"
            / "app"
            / "LuvatrixRuntimeView.kt"
        ).read_text(encoding="utf-8")
        # The presenter contract the Python scene target duck-types on.
        self.assertIn("fun presentSceneDocument(", source)
        self.assertIn("fun presentSceneTransform(", source)
        # Fonts come from the app's own assets (FFL: app-embedded, never
        # repo-vendored, never downloaded).
        self.assertIn("context.assets", source)
        self.assertIn("nativeAddFontBytes", source)
        for forbidden in (
            "URL(",
            "HttpURLConnection",
            "openConnection",
            "java.net.URL",
        ):
            self.assertNotIn(forbidden, source, "the shell view adds no network surface")

    def test_no_font_bytes_are_committed_under_android_assets(self) -> None:
        assets = ROOT / "android" / "app" / "src" / "main" / "assets"
        font_extensions = {".ttf", ".otf", ".woff", ".woff2"}
        committed = [
            path.name for path in assets.rglob("*") if path.suffix.lower() in font_extensions
        ]
        self.assertEqual(
            committed,
            [],
            "FFL boundary: font bytes are app-embedded at build time, never committed",
        )

    def _runtime_view_source(self) -> str:
        return (
            ROOT
            / "android"
            / "app"
            / "src"
            / "main"
            / "java"
            / "com"
            / "luvatrix"
            / "app"
            / "LuvatrixRuntimeView.kt"
        ).read_text(encoding="utf-8")

    def test_kotlin_runtime_view_replays_presentation_state_across_recreation(self) -> None:
        source = self._runtime_view_source()
        # The replay contract (the Bugbot finding-1 fix, blocking in
        # substance): a runtime recreation on a surface-size change —
        # rotation, split-screen, multi-window resize — must restore every
        # presentation source instead of blanking the view.
        # - The latest scene document is durable: queued while no runtime is
        #   ready (never dropped with a bare log) and replayed after every
        #   recreation.
        self.assertIn("lastDocument", source)
        self.assertIn("scene document queued", source)
        self.assertIn("nativePresentDocument(handle, replay", source)
        # - Assets registered through the view survive recreation: they are
        #   recorded durably and re-registered on every fresh handle (the
        #   runtime fails closed on missing assets, so losing them wedges
        #   image-bearing documents).
        self.assertIn("registeredAssets", source)
        self.assertIn("nativeSetAsset(handle, imageId", source)
        # - Fonts live in a durable queue that re-applies to every handle;
        #   the queue is never cleared (the old pending list vanished on
        #   recreation).
        self.assertIn("fontQueue", source)
        self.assertNotIn("pendingFonts", source)
        # - The retained content-offset revision rides along with the
        #   replay, so a scrolled view restores its scroll.
        self.assertIn("lastTransform", source)
        self.assertIn("nativeSetContentOffset(handle, x, y", source)

    def test_kotlin_runtime_view_refreshes_checksum_on_transform_revisions(self) -> None:
        source = self._runtime_view_source()
        # The Bugbot finding-2 fix: after a retained content-offset
        # revision, lastChecksum must describe the presented frame — the
        # transform path refreshes it like the document path does.
        transform_body = source.split("fun presentSceneTransform(", 1)[1].split("\n    }", 1)[0]
        self.assertIn(
            "lastChecksum = LuvatrixRuntimeLib.nativeChecksum(runtimeHandle)",
            transform_body,
            "presentSceneTransform must refresh the parity-evidence checksum",
        )


if __name__ == "__main__":
    unittest.main()
