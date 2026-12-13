"""Stroked-shape rendering (LUV-107): stroke parity across the CPU reference
and the mapped scene schema.

Figma strokes (weight, color, alignment INSIDE/CENTER/OUTSIDE as Figma
defines them, including 0.5pt hairlines) map into RoundedRectNode /
CircleNode and must render on the CPU rasterizer with the same alignment
semantics the native/wasm shape shader draws. The scene schema carries
``stroke_align``; scene v0 JSON round-trips it; the Figma mapping passes
the node's ``strokeAlign`` through (Figma's absent-field default is
INSIDE), and the ellipse -> CircleNode mapping keeps ellipse strokes
instead of dropping them.
"""

from __future__ import annotations

import unittest

from luvatrix_core.core.figma_document import parse_figma_document
from luvatrix_core.core.figma_scene import map_figma_frame_to_scene
from luvatrix_core.core.scene_format import document_from_dict, document_to_dict
from luvatrix_core.core.scene_graph import CircleNode, ClearNode, RoundedRectNode, SceneFrame
from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame


def _frame(nodes, *, width: int = 120, height: int = 80) -> SceneFrame:
    return SceneFrame(
        1,
        width,
        height,
        width,
        height,
        1,
        tuple(nodes),
    )


def _px(render, x: int, y: int):
    return tuple(int(v) for v in render[y, x, :3])


WHITE_CLEAR = ClearNode(color_rgba=(255, 255, 255, 255))


# ── schema: stroke_align on the shape nodes ────────────────────────────────


class StrokeAlignSchemaTests(unittest.TestCase):
    def test_stroked_nodes_default_to_inside_alignment(self) -> None:
        self.assertEqual(RoundedRectNode(0, 0, 10, 10, 2, (0, 0, 0, 255)).stroke_align, "INSIDE")
        self.assertEqual(CircleNode(5, 5, 4, (0, 0, 0, 255)).stroke_align, "INSIDE")

    def test_stroked_nodes_accept_every_figma_alignment(self) -> None:
        for align in ("INSIDE", "CENTER", "OUTSIDE"):
            rounded = RoundedRectNode(
                0, 0, 10, 10, 2, (0, 0, 0, 255), stroke_width=1.0, stroke_align=align
            )
            circle = CircleNode(5, 5, 4, (0, 0, 0, 255), stroke_width=1.0, stroke_align=align)
            self.assertEqual(rounded.stroke_align, align)
            self.assertEqual(circle.stroke_align, align)

    def test_stroked_nodes_reject_unknown_alignment(self) -> None:
        with self.assertRaises(ValueError):
            RoundedRectNode(0, 0, 10, 10, 2, (0, 0, 0, 255), stroke_width=1.0, stroke_align="LEFT")
        with self.assertRaises(ValueError):
            CircleNode(5, 5, 4, (0, 0, 0, 255), stroke_width=1.0, stroke_align="left")


# ── CPU rasterizer: Figma alignment bands ──────────────────────────────────


class RoundedRectStrokeAlignmentTests(unittest.TestCase):
    """A 4px stroke on a rect at (20, 20, 80x40): where the band lands per
    alignment, probed on the vertical edge (integer-aligned so the boolean
    masks have crisp rows)."""

    def _render(self, align: str):
        return rasterize_scene_frame(
            _frame(
                (
                    WHITE_CLEAR,
                    RoundedRectNode(
                        20,
                        20,
                        80,
                        40,
                        0.0,
                        (255, 0, 0, 255),
                        stroke_rgba=(0, 0, 255, 255),
                        stroke_width=4.0,
                        stroke_align=align,
                    ),
                )
            )
        )

    def test_inside_stroke_stays_within_the_fill_bounds(self) -> None:
        render = self._render("INSIDE")
        self.assertEqual(_px(render, 60, 18), (255, 255, 255), "outside the rect stays clear")
        self.assertEqual(_px(render, 60, 19), (255, 255, 255), "outside the rect stays clear")
        self.assertEqual(_px(render, 60, 20), (0, 0, 255), "the boundary row is stroke")
        self.assertEqual(_px(render, 60, 22), (0, 0, 255), "the inside band is stroke")
        self.assertEqual(_px(render, 60, 24), (255, 0, 0), "past the band the fill stays")

    def test_center_stroke_straddles_the_boundary(self) -> None:
        render = self._render("CENTER")
        self.assertEqual(_px(render, 60, 18), (0, 0, 255), "half the band outside")
        self.assertEqual(_px(render, 60, 19), (0, 0, 255), "half the band outside")
        self.assertEqual(_px(render, 60, 20), (0, 0, 255), "the boundary row is stroke")
        self.assertEqual(_px(render, 60, 21), (0, 0, 255), "the inside half is stroke")
        self.assertEqual(_px(render, 60, 23), (255, 0, 0), "past the band the fill stays")

    def test_outside_stroke_paints_beyond_the_fill_bounds(self) -> None:
        render = self._render("OUTSIDE")
        self.assertEqual(_px(render, 60, 15), (255, 255, 255), "beyond the band stays clear")
        self.assertEqual(_px(render, 60, 16), (0, 0, 255), "the band starts outside")
        self.assertEqual(_px(render, 60, 19), (0, 0, 255), "the band ends at the boundary")
        self.assertEqual(_px(render, 60, 21), (255, 0, 0), "the whole interior stays fill")


class CircleStrokeAlignmentTests(unittest.TestCase):
    """A 4px stroke on a circle at (60, 40) radius 20 — the band placement
    per alignment, probed on the vertical axis where the boundary rows are
    integer-aligned (row y is at distance 40-y from the center)."""

    def _render(self, align: str):
        return rasterize_scene_frame(
            _frame(
                (
                    WHITE_CLEAR,
                    CircleNode(
                        60,
                        40,
                        20,
                        (255, 0, 0, 255),
                        stroke_rgba=(0, 0, 255, 255),
                        stroke_width=4.0,
                        stroke_align=align,
                    ),
                )
            )
        )

    def test_inside_stroke_anchors_to_the_fill_edge(self) -> None:
        render = self._render("INSIDE")
        self.assertEqual(_px(render, 60, 16), (255, 255, 255), "outside the circle stays clear")
        self.assertEqual(_px(render, 60, 20), (0, 0, 255), "the band's outer edge is the radius")
        self.assertEqual(_px(render, 60, 23), (0, 0, 255), "the band runs inward")
        self.assertEqual(_px(render, 60, 25), (255, 0, 0), "inside the band the fill stays")

    def test_center_stroke_straddles_the_radius(self) -> None:
        render = self._render("CENTER")
        self.assertEqual(_px(render, 60, 17), (255, 255, 255), "beyond the band stays clear")
        self.assertEqual(_px(render, 60, 18), (0, 0, 255), "half the band outside")
        self.assertEqual(_px(render, 60, 20), (0, 0, 255), "the boundary row is stroke")
        self.assertEqual(_px(render, 60, 22), (255, 0, 0), "past the inside half the fill stays")

    def test_outside_stroke_keeps_the_legacy_circle_band(self) -> None:
        render = self._render("OUTSIDE")
        self.assertEqual(_px(render, 60, 16), (0, 0, 255), "the band starts at the radius")
        self.assertEqual(_px(render, 60, 19), (0, 0, 255), "the band runs outward")
        self.assertEqual(_px(render, 60, 21), (255, 0, 0), "the fill stays untouched")

    def test_unstroked_circle_default_renders_the_inside_band(self) -> None:
        """CircleNode without an explicit alignment is INSIDE (Figma's
        default), so the legacy outside placement is gone."""
        render = rasterize_scene_frame(
            _frame(
                (
                    WHITE_CLEAR,
                    CircleNode(
                        60, 40, 20, (255, 0, 0, 255), (0, 0, 255, 255), 4.0
                    ),
                )
            )
        )
        self.assertEqual(_px(render, 60, 20), (0, 0, 255), "the band's outer edge is the radius")
        self.assertEqual(_px(render, 60, 25), (255, 0, 0), "inside the band the fill stays")


# ── hairlines: 0.5pt strokes at DPR 1, 2 and 3 ─────────────────────────────


class HairlineStrokeTests(unittest.TestCase):
    """A 0.5px inside stroke at display scales 1/2/3 paints the boundary
    band on the CPU reference (boolean masks quantize the hairline to the
    boundary pixel — the SDF lanes keep the partial coverage; both
    differences ride the differential band)."""

    def test_half_point_hairline_paints_at_every_dpr(self) -> None:
        for scale in (1, 2, 3):
            frame = SceneFrame(
                1,
                100,
                100,
                100 * scale,
                100 * scale,
                1,
                (
                    WHITE_CLEAR,
                    RoundedRectNode(
                        10, 10, 80, 80, 0.0, (255, 0, 0, 255),
                        stroke_rgba=(0, 0, 255, 255),
                        stroke_width=0.5,
                    ),
                ),
            )
            render = rasterize_scene_frame(frame)
            boundary = _px(render, 50 * scale, 10 * scale)
            self.assertNotEqual(
                boundary, (255, 255, 255), f"the hairline must paint at scale {scale}"
            )
            self.assertNotEqual(boundary, (255, 0, 0), f"the hairline must cover the fill at scale {scale}")
            self.assertGreater(boundary[2], 100, f"the band must read as stroke blue at scale {scale}")

    def test_radius_zero_inside_stroke_paints(self) -> None:
        """The sidebar-divider shape: a radius-0 rect with an inside stroke
        must paint its border (the inset mask must not swallow the band)."""
        render = rasterize_scene_frame(
            _frame(
                (
                    WHITE_CLEAR,
                    RoundedRectNode(
                        20, 20, 80, 40, 0.0, (255, 0, 0, 255),
                        stroke_rgba=(0, 0, 255, 255),
                        stroke_width=1.0,
                    ),
                )
            )
        )
        self.assertEqual(_px(render, 60, 20), (0, 0, 255), "the boundary row is stroke")
        self.assertEqual(_px(render, 60, 59), (0, 0, 255), "the bottom boundary row is stroke")
        self.assertEqual(_px(render, 60, 22), (255, 0, 0), "past the band the fill stays")


# ── scene format v0: stroke_align round-trips ──────────────────────────────


class StrokeAlignFormatTests(unittest.TestCase):
    def _dumped(self, node):
        return document_to_dict(_frame((WHITE_CLEAR, node)))

    def test_stroke_align_round_trips_through_scene_v0(self) -> None:
        for align in ("INSIDE", "CENTER", "OUTSIDE"):
            dumped = self._dumped(
                RoundedRectNode(
                    0, 0, 10, 10, 2, (1, 2, 3, 4), stroke_width=1.5, stroke_align=align
                )
            )
            rounded = dumped["frame"]["nodes"][1]
            self.assertEqual(rounded["stroke_align"], align, "dump must carry the alignment")
            loaded = document_from_dict(dumped)
            self.assertEqual(
                loaded.nodes[1].stroke_align, align, "load must keep the alignment"
            )

    def test_absent_stroke_align_loads_as_figma_default(self) -> None:
        dumped = self._dumped(CircleNode(5, 5, 4, (9, 8, 7, 6), (0, 0, 255, 255), 2.0))
        del dumped["frame"]["nodes"][1]["stroke_align"]
        loaded = document_from_dict(dumped)
        self.assertEqual(loaded.nodes[1].stroke_align, "INSIDE")

    def test_invalid_stroke_align_is_rejected_on_load(self) -> None:
        dumped = self._dumped(CircleNode(5, 5, 4, (9, 8, 7, 6), (0, 0, 255, 255), 2.0))
        dumped["frame"]["nodes"][1]["stroke_align"] = "SIDEWAYS"
        with self.assertRaises(ValueError):
            document_from_dict(dumped)


# ── Figma mapping: strokeAlign rides the mapping ───────────────────────────


def _solid(hex_color: str) -> dict:
    h = hex_color.lstrip("#")
    return {
        "type": "SOLID",
        "visible": True,
        "color": {
            "r": int(h[0:2], 16) / 255.0,
            "g": int(h[2:4], 16) / 255.0,
            "b": int(h[4:6], 16) / 255.0,
            "a": 1.0,
        },
    }


def _document_with(stroke_align, *, kind="FRAME", **extra):
    node = {
        "id": "2:2",
        "name": "Card",
        "type": kind,
        "absoluteBoundingBox": {"x": 8, "y": 8, "width": 32, "height": 24},
        "relativeTransform": [[1, 0, 8], [0, 1, 8]],
        "fills": [_solid("#ff0000")],
        "strokes": [_solid("#0000ff")],
        "strokeWeight": 0.5,
    }
    if stroke_align is not None:
        node["strokeAlign"] = stroke_align
    node.update(extra)
    return {
        "name": "Stroke fixture",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "1:1",
                    "name": "Canvas",
                    "type": "CANVAS",
                    "background": [_solid("#101418")],
                    "children": [
                        {
                            "id": "2:1",
                            "name": "Gate frame",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 64, "height": 64},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "fills": [_solid("#101418")],
                            "children": [node],
                        }
                    ],
                }
            ],
        },
    }


class StrokeMappingTests(unittest.TestCase):
    def test_figma_stroke_align_maps_into_the_scene_node(self) -> None:
        for figma_align, expected in (
            ("INSIDE", "INSIDE"),
            ("CENTER", "CENTER"),
            ("OUTSIDE", "OUTSIDE"),
            (None, "INSIDE"),
        ):
            parsed = parse_figma_document(_document_with(figma_align))
            mapping = map_figma_frame_to_scene(parsed.find_by_id("2:1"))
            stroked = [
                n
                for n in mapping.frame.nodes
                if isinstance(n, RoundedRectNode) and n.stroke_width > 0
            ]
            self.assertEqual(len(stroked), 1, f"one stroked rect for {figma_align!r}")
            self.assertEqual(stroked[0].stroke_align, expected)

    def test_ellipse_stroke_maps_into_the_circle_node(self) -> None:
        parsed = parse_figma_document(
            _document_with(
                "OUTSIDE",
                kind="ELLIPSE",
                absoluteBoundingBox={"x": 8, "y": 8, "width": 24, "height": 24},
            )
        )
        mapping = map_figma_frame_to_scene(parsed.find_by_id("2:1"))
        circles = [n for n in mapping.frame.nodes if isinstance(n, CircleNode)]
        self.assertEqual(len(circles), 1, "the ellipse must map to one circle")
        circle = circles[0]
        self.assertEqual(circle.stroke_width, 0.5, "the ellipse stroke weight must map")
        self.assertEqual(circle.stroke_rgba, (0, 0, 255, 255), "the ellipse stroke color must map")
        self.assertEqual(circle.stroke_align, "OUTSIDE", "the ellipse strokeAlign must map")


if __name__ == "__main__":
    unittest.main()