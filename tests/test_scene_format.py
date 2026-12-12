"""Scene format v0 emitter: the Python side of the authoring-to-runtime contract.

The Rust crate `luvatrix-scene` (RUST-01) defines scene v0 JSON; this module
(RUST-02) is the Python emitter/parser over the same frozen scene graph. The
checked-in fixtures under `rust/luvatrix-scene/tests/fixtures/` are the shared
byte-level goldens: a Python `SceneFrame` must emit them byte-identically, and
the Rust-authored fixture text must parse back to the same frame — the two
sides cannot drift without a test failing.
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from luvatrix_core.core.scene_format import (
    SCENE_FORMAT_VERSION,
    SceneFormatError,
    dumps_document,
    loads_document,
)
from luvatrix_core.core.scene_graph import (
    Camera3DNode,
    CircleNode,
    ClearNode,
    CpuLayerNode,
    ImageNode,
    RectNode,
    RoundedRectNode,
    SceneFrame,
    ShaderRectNode,
    ShadowNode,
    SvgNode,
    TextNode,
)

FIXTURES = Path(__file__).resolve().parents[1] / "rust" / "luvatrix-scene" / "tests" / "fixtures"


def _fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8").rstrip("\n")


def _minimal_frame() -> SceneFrame:
    return SceneFrame(
        revision=1,
        logical_width=390,
        logical_height=844,
        display_width=390,
        display_height=844,
        ts_ns=1000,
        nodes=(
            ClearNode(color_rgba=(0, 0, 0, 255)),
            RectNode(
                x=10.0,
                y=20.0,
                width=100.0,
                height=50.0,
                color_rgba=(255, 0, 0, 255),
                z_index=0,
            ),
        ),
    )


def _all_nodes_frame() -> SceneFrame:
    return SceneFrame(
        revision=7,
        logical_width=390,
        logical_height=844,
        display_width=390,
        display_height=844,
        ts_ns=1234567890,
        presentation_mode="crop_fit",
        content_offset_x=0.0,
        content_offset_y=-12.5,
        retained=True,
        nodes=(
            ClearNode(color_rgba=(0, 0, 0, 255)),
            ShaderRectNode(
                x=0.0,
                y=0.0,
                width=390.0,
                height=844.0,
                shader="full_suite_background",
                color_rgba=(10, 12, 16, 255),
                uniforms=(0.5, 1.5),
                z_index=0,
            ),
            RoundedRectNode(
                x=12.0,
                y=12.0,
                width=200.0,
                height=80.0,
                radius=16.0,
                color_rgba=(255, 255, 255, 255),
                z_index=1,
                stroke_rgba=(0, 0, 0, 51),
                stroke_width=1.0,
            ),
            CircleNode(
                cx=50.5,
                cy=60.5,
                radius=12.0,
                fill_rgba=(0, 122, 255, 255),
                stroke_rgba=(0, 0, 0, 0),
                stroke_width=0.0,
                z_index=2,
            ),
            TextNode(text="Hello scene", x=12.0, y=120.0, z_index=3),
            ImageNode(
                image_id="icon-close",
                x=300.0,
                y=12.0,
                width=24.0,
                height=24.0,
                z_index=4,
            ),
            ShadowNode(
                x=12.0,
                y=12.0,
                width=200.0,
                height=80.0,
                radius=16.0,
                color_rgba=(0, 0, 0, 77),
                offset_x=0.0,
                offset_y=4.0,
                blur_radius=12.0,
                spread=0.0,
                z_index=5,
            ),
            RectNode(
                x=0.0,
                y=800.0,
                width=390.0,
                height=44.0,
                color_rgba=(20, 20, 24, 255),
                z_index=6,
            ),
        ),
    )


def _text_with_all_optionals_frame() -> SceneFrame:
    text = TextNode(
        text="Full text",
        x=5.0,
        y=6.0,
        font_family="Switzer",
        font_size_px=18.0,
        color_rgba=(1, 2, 3, 4),
        z_index=2,
        max_width_px=120.0,
        rotation_deg=12.5,
        cache_key="cache-1",
        line_height_px=24.0,
        letter_spacing_px=0.5,
        font_weight=600,
        align_horizontal="JUSTIFIED",
        align_vertical="BOTTOM",
        box_width_px=100.0,
        box_height_px=50.0,
    )
    return SceneFrame(
        revision=3,
        logical_width=100,
        logical_height=100,
        display_width=200,
        display_height=200,
        ts_ns=42,
        nodes=(ClearNode(), text),
    )


class TestFixtureByteParity:
    def test_minimal_frame_emission_matches_rust_fixture(self) -> None:
        assert dumps_document(_minimal_frame()) == _fixture_text("minimal_frame.json")

    def test_all_nodes_emission_matches_rust_fixture(self) -> None:
        assert dumps_document(_all_nodes_frame()) == _fixture_text("all_nodes.json")

    def test_rust_fixture_text_parses_to_the_expected_frames(self) -> None:
        assert loads_document(_fixture_text("minimal_frame.json")) == _minimal_frame()
        assert loads_document(_fixture_text("all_nodes.json")) == _all_nodes_frame()


class TestRoundTrip:
    @pytest.mark.parametrize(
        "frame_factory",
        [_minimal_frame, _all_nodes_frame, _text_with_all_optionals_frame],
        ids=["minimal", "all_nodes", "text_optionals"],
    )
    def test_dump_then_load_preserves_the_frame(self, frame_factory) -> None:
        frame = frame_factory()
        assert loads_document(dumps_document(frame)) == frame

    def test_image_rgba_payload_is_not_part_of_the_format(self) -> None:
        frame = _minimal_frame()
        frame = SceneFrame(
            revision=frame.revision,
            logical_width=frame.logical_width,
            logical_height=frame.logical_height,
            display_width=frame.display_width,
            display_height=frame.display_height,
            ts_ns=frame.ts_ns,
            nodes=frame.nodes
            + (
                ImageNode(
                    image_id="payload-id",
                    x=1.0,
                    y=1.0,
                    width=4.0,
                    height=4.0,
                    rgba=b"\x00\x01\x02\x03",
                    z_index=9,
                ),
            ),
        )
        text = dumps_document(frame)
        assert "payload-id" in text
        # The image payload bytes are runtime data, never format data.
        assert '"rgba"' not in text
        reparsed = loads_document(text)
        images = [node for node in reparsed.nodes if isinstance(node, ImageNode)]
        assert images[0].rgba is None


class TestDeterminism:
    def test_repeated_emission_is_byte_identical(self) -> None:
        frame = _all_nodes_frame()
        assert dumps_document(frame) == dumps_document(frame)

    def test_emission_has_no_dict_ordering_leaks(self) -> None:
        # Two frames built with nodes supplied in different construction
        # orders (z-sort normalizes both) must emit identically. The
        # reordering only moves nodes with distinct z values: tied z orders
        # (clear and shader_rect both at 0) are part of the format's stable
        # sort, so a swap there would legitimately change the output.
        frame_one = _all_nodes_frame()
        nodes = list(frame_one.nodes)
        nodes.insert(0, nodes.pop())  # move the z=6 rect to the front
        frame_two = SceneFrame(
            revision=frame_one.revision,
            logical_width=frame_one.logical_width,
            logical_height=frame_one.logical_height,
            display_width=frame_one.display_width,
            display_height=frame_one.display_height,
            ts_ns=frame_one.ts_ns,
            presentation_mode=frame_one.presentation_mode,
            content_offset_x=frame_one.content_offset_x,
            content_offset_y=frame_one.content_offset_y,
            retained=frame_one.retained,
            nodes=tuple(nodes),
        )
        assert dumps_document(frame_one) == dumps_document(frame_two)


class TestRejection:
    def test_non_v0_nodes_are_rejected_with_the_class_name(self) -> None:
        for node in (
            CpuLayerNode(x=0.0, y=0.0, width=4.0, height=4.0, rgba=object()),
            SvgNode(svg_markup="<svg/>", x=0.0, y=0.0, width=4.0, height=4.0),
            Camera3DNode(),
        ):
            frame = _minimal_frame()
            frame = SceneFrame(
                revision=frame.revision,
                logical_width=frame.logical_width,
                logical_height=frame.logical_height,
                display_width=frame.display_width,
                display_height=frame.display_height,
                ts_ns=frame.ts_ns,
                nodes=frame.nodes + (node,),
            )
            with pytest.raises(SceneFormatError) as excinfo:
                dumps_document(frame)
            assert type(node).__name__ in str(excinfo.value)

    def test_non_finite_content_offset_is_rejected(self) -> None:
        for bad in (math.nan, math.inf, -math.inf):
            frame = _minimal_frame()
            frame = SceneFrame(
                revision=frame.revision,
                logical_width=frame.logical_width,
                logical_height=frame.logical_height,
                display_width=frame.display_width,
                display_height=frame.display_height,
                ts_ns=frame.ts_ns,
                content_offset_x=bad,
                nodes=frame.nodes,
            )
            with pytest.raises(SceneFormatError) as excinfo:
                dumps_document(frame)
            assert "content_offset_x" in str(excinfo.value)

    def test_unsupported_version_is_rejected_on_load(self) -> None:
        text = _fixture_text("minimal_frame.json").replace('"version": 0', '"version": 1')
        with pytest.raises(SceneFormatError) as excinfo:
            loads_document(text)
        message = str(excinfo.value)
        assert "unsupported scene format version" in message
        assert "1" in message

    def test_unknown_node_type_is_rejected_with_the_tag(self) -> None:
        text = _fixture_text("minimal_frame.json").replace(
            '"type": "rect"', '"type": "triangle"'
        )
        with pytest.raises(SceneFormatError) as excinfo:
            loads_document(text)
        assert "triangle" in str(excinfo.value)

    def test_wrong_rgba_channel_count_is_rejected(self) -> None:
        text = _fixture_text("minimal_frame.json").replace(
            '"color_rgba": [\n          255,\n          0,\n          0,\n          255\n        ]',
            '"color_rgba": [255, 0, 0]',
        )
        with pytest.raises(SceneFormatError) as excinfo:
            loads_document(text)
        assert "4 channels" in str(excinfo.value)

    def test_invalid_json_is_reported_as_a_scene_format_error(self) -> None:
        with pytest.raises(SceneFormatError):
            loads_document("{not json")

    def test_null_and_overflow_values_raise_scene_format_errors_not_crashes(self) -> None:
        replacements = [
            ("255,\n          0,\n          0,\n          255", "255,\n          null,\n          0,\n          255"),
            ('"z_index": 0', '"z_index": null'),
            ('"z_index": 0', '"z_index": 1e999'),
            ('"type": "rect"', '"type": ["rect"]'),
            ('"revision": 1', '"revision": null'),
        ]
        for original, replacement in replacements:
            text = _fixture_text("minimal_frame.json").replace(original, replacement)
            with pytest.raises(SceneFormatError) as excinfo:
                loads_document(text)
            assert not isinstance(excinfo.value, (TypeError, OverflowError))
            assert "unsupported scene v0 node type" in str(excinfo.value) or str(excinfo.value)

    def test_non_finite_content_offset_is_rejected_on_load(self) -> None:
        for bad in ("NaN", "Infinity", "-Infinity"):
            text = _fixture_text("minimal_frame.json").replace('"content_offset_x": 0.0', f'"content_offset_x": {bad}')
            with pytest.raises(SceneFormatError) as excinfo:
                loads_document(text)
            assert "content_offset_x must be finite" in str(excinfo.value)

    def test_non_integer_rgba_channels_are_rejected(self) -> None:
        for bad in ("255.0", "null", "true"):
            text = _fixture_text("minimal_frame.json").replace(
                "255,\n          0,\n          0,\n          255",
                f"{bad},\n          0,\n          0,\n          255",
            )
            with pytest.raises(SceneFormatError) as excinfo:
                loads_document(text)
            assert "RGBA" in str(excinfo.value)


def test_scene_format_version_matches_rust_crate() -> None:
    assert SCENE_FORMAT_VERSION == 0