"""Derive the RUST-04 text placement goldens from the Python reference model.

Regenerate with:
    uv run --extra desktop --with pillow --with numpy --with fonttools \
        python rust/luvatrix-runtime/tests/text_probe_derivation.py

This script builds the same synthetic probe fonts the Rust test builder
emits (identical upem, hhea, hmtx, cmap, and glyf rect outlines), places
them in an isolated LUVATRIX_FONT_DIRS directory, runs the #411 placement
model (`scene_rasterizer._text_mask_for_node` + `font_fallback` chain
policy), and prints the golden table that `text_probes.rs` pins as
constants.

The probe fonts are project-authored synthetic test data (plain rectangle
outlines, no third-party typeface bytes), so the FFL boundary holds: no
font file is ever committed to the repo, and the Rust runtime only ever
loads fonts handed to it through explicit sources.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
import sys  # noqa: E402

sys.path.insert(0, str(REPO_ROOT))

from fontTools.fontBuilder import FontBuilder  # noqa: E402
from fontTools.pens.ttGlyphPen import TTGlyphPen  # noqa: E402

# --- probe font spec (must match build_probe_ttf in text_probes.rs) ---------

PRIMARY_SPEC = {
    "family": "ProbeFamily",
    "upem": 1000,
    "ascent": 960,
    "descent": -250,
    "line_gap": 110,
    "weight": 400,
    "glyphs": {
        "W": {"advance": 600, "box": (50, 550, 100, 750)},
        "A": {"advance": 520, "box": (0, 500, 0, 700)},
        " ": {"advance": 250, "box": None},
    },
}

FALLBACK_SPEC = {
    "family": "ProbeDejaVuSans",
    "upem": 1000,
    "ascent": 850,
    "descent": -300,
    "line_gap": 0,
    "weight": 400,
    "glyphs": {
        "あ": {"advance": 1000, "box": (50, 950, 50, 850)},
        " ": {"advance": 250, "box": None},
    },
}


def build_font(spec: dict, path: Path) -> None:
    upem = spec["upem"]
    glyph_names = ["space", ".notdef"] + [name for name in spec["glyphs"] if name != " "]
    cmap = {}
    for ch, meta in spec["glyphs"].items():
        cmap[ord(ch)] = "space" if ch == " " else ch

    fb = FontBuilder(upem, isTTF=True)
    fb.setupGlyphOrder(glyph_names)
    fb.setupCharacterMap(cmap)

    glyphs = {}
    metrics = {}
    pen = TTGlyphPen(None)
    glyphs["space"] = pen.glyph()
    metrics["space"] = (250, 0)
    for ch, meta in spec["glyphs"].items():
        if ch == " ":
            continue
        box = meta["box"]
        x0, x1, y0, y1 = box
        pen = TTGlyphPen(None)
        pen.moveTo((x0, y0))
        pen.lineTo((x1, y0))
        pen.lineTo((x1, y1))
        pen.lineTo((x0, y1))
        pen.closePath()
        glyphs[ch] = pen.glyph()
        metrics[ch] = (meta["advance"], x0)
    glyphs[".notdef"] = TTGlyphPen(None).glyph()
    metrics[".notdef"] = (600, 0)

    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(
        ascent=spec["ascent"], descent=spec["descent"], lineGap=spec["line_gap"]
    )
    fb.setupNameTable({"familyName": spec["family"], "styleName": "Regular"})
    fb.setupOS2(
        sWeightClass=spec["weight"],
        usWinAscent=spec["ascent"],
        usWinDescent=-spec["descent"],
    )
    fb.setupMaxp()
    fb.setupPost(keepGlyphNames=False)
    fb.save(str(path))


def main() -> None:
    from luvatrix_core.core import font_fallback as ff
    from luvatrix_core.core import scene_rasterizer as sr
    from luvatrix_core.core.scene_graph import TextNode

    out: dict = {"probe_fonts": [PRIMARY_SPEC, FALLBACK_SPEC], "cases": {}}

    with tempfile.TemporaryDirectory() as raw:
        font_dir = Path(raw)
        build_font(PRIMARY_SPEC, font_dir / "ProbeFamily-Regular.ttf")
        build_font(PRIMARY_SPEC, font_dir / "ProbeFamily-Bold.ttf")
        build_font(FALLBACK_SPEC, font_dir / "ProbeDejaVuSans.ttf")

        os.environ["LUVATRIX_FONT_DIRS"] = str(font_dir)
        ff._CHAIN_CACHE.clear()

        gold: dict = {}

        # -- chain composition + weight-hinted file selection ----------------
        chain400 = ff.get_font_chain("ProbeFamily", 24.0, weight=400)
        chain700 = ff.get_font_chain("ProbeFamily", 24.0, weight=700)
        gold["primary_path_weight400"] = Path(chain400.primary.pil.path).name
        gold["primary_path_weight700"] = Path(chain700.primary.pil.path).name
        gold["chain_files"] = sorted(
            Path(font.pil.path).name for font in chain700._fonts
        )
        # Chain membership may include host fallback fonts (mirroring the
        # font_fallback.py policy); what the goldens need is that every glyph
        # of the golden strings resolves to a probe font, so the recorded
        # numbers depend only on the synthetic fixtures.
        probe_text = "WW AあW"
        for ch in probe_text:
            if ch == " ":
                continue
            for chain in (chain400, chain700):
                picked = Path(chain.font_for(ch).pil.path).parent
                assert picked == font_dir, (
                    f"char {ch!r} resolved outside the probe dir ({picked}); "
                    "goldens would not be reproducible on the Rust side"
                )

        # -- PIL metrics (the reference rasterizer's ascent/descent rule) ----
        metrics = {}
        for label, path in (
            ("primary", font_dir / "ProbeFamily-Regular.ttf"),
            ("fallback", font_dir / "ProbeDejaVuSans.ttf"),
        ):
            entry = {}
            for size in (13.0, 24.0, 40.0):
                chain = ff.get_font_chain(
                    "ProbeFamily" if label == "primary" else "ProbeDejaVuSans",
                    size,
                    weight=400,
                )
                entry[str(size)] = list(chain.primary.getmetrics())
            metrics[label] = entry
        gold["pil_metrics"] = metrics

        # -- advances ---------------------------------------------------------
        chain = chain400
        gold["advances"] = {
            "W": chain.primary.getlength("W"),
            "WW": chain.primary.getlength("WW"),
            "W A": chain.primary.getlength("W A"),
        }

        # -- glyph ink offsets rendered by PIL at the text origin ------------
        from PIL import Image, ImageDraw, ImageFont

        ink = {}
        for label, path, chars in (
            ("primary", font_dir / "ProbeFamily-Regular.ttf", ["W", "A"]),
            ("fallback", font_dir / "ProbeDejaVuSans.ttf", ["あ"]),
        ):
            font = ImageFont.truetype(str(path), size=24)
            entry = {}
            ascent, _ = font.getmetrics()
            for ch in chars:
                image = Image.new("L", (200, 200), 0)
                ImageDraw.Draw(image).text((0, 0), ch, fill=255, font=font)
                bbox = image.getbbox()
                entry[ch] = {"bbox": bbox, "ascent": ascent}
            ink[label] = entry
        gold["pil_glyph_ink"] = ink

        # -- fallback run splitting + coverage policy ------------------------
        mixed = ff.split_runs(chain, "WあW")
        gold["split_runs"] = [
            [Path(font.pil.path).name, text] for font, text in mixed
        ]
        gold["covers"] = {
            "primary_W": chain.primary.covers("W"),
            "primary_cjk": chain.primary.covers("あ"),
            "fallback_cjk": next(
                font
                for font in chain._fonts
                if Path(font.pil.path).name == "ProbeDejaVuSans.ttf"
            ).covers("あ"),
            "primary_notdef": chain.primary.covers("￾"),
        }
        gold["default_ignorable"] = {
            repr(ch): ff._is_default_ignorable(ch)
            for ch in (
                "A",
                "­",
                "‍",
                "️",
                "󠄀",
                " ",
            )
        }

        # -- placement cases through the real #411 model ---------------------
        cases: dict[str, TextNode] = {
            "vertical_center": TextNode(
                "WW",
                x=20,
                y=40,
                font_family="ProbeFamily",
                font_size_px=24,
                line_height_px=32.0,
                align_vertical="CENTER",
                box_height_px=60.0,
            ),
            "horizontal_center": TextNode(
                "WW",
                x=20,
                y=40,
                font_family="ProbeFamily",
                font_size_px=24,
                align_horizontal="CENTER",
                box_width_px=300.0,
            ),
            "horizontal_right": TextNode(
                "WW",
                x=20,
                y=40,
                font_family="ProbeFamily",
                font_size_px=24,
                align_horizontal="RIGHT",
                box_width_px=300.0,
            ),
            "no_box": TextNode(
                "WW", x=20, y=40, font_family="ProbeFamily", font_size_px=24
            ),
            "wrapped": TextNode(
                "W A W A W",
                x=20,
                y=40,
                font_family="ProbeFamily",
                font_size_px=24,
                max_width_px=45.0,
                line_height_px=32.0,
            ),
            "letter_spacing": TextNode(
                "WW",
                x=20,
                y=40,
                font_family="ProbeFamily",
                font_size_px=24,
                letter_spacing_px=5.0,
            ),
            "fallback_mixed": TextNode(
                "WあW", x=20, y=40, font_family="ProbeFamily", font_size_px=24
            ),
        }
        for name, node in cases.items():
            mode, mask, x, y = sr._text_mask_for_node(node, 1.0, 1.0, 0.0, 0.0)
            assert mode == "blend", f"{name}: expected blend mode, got {mode}"
            gold.setdefault("cases", {})[name] = {
                "paste_x": x,
                "paste_y": y,
                "mask_width": int(mask.shape[1]),
                "mask_height": int(mask.shape[0]),
            }
            if node.max_width_px:
                fchain = ff.get_font_chain(
                    node.font_family, node.font_size_px, weight=node.font_weight
                )
                gold["cases"][name]["lines"] = sr._wrap_text_lines(
                    fchain, node.text, node.max_width_px
                )

        # -- formula components (what the Rust model must reproduce) --------
        font_h_ref = 1.32 * 24.0
        ascent_em, line_height_em = sr._font_line_metrics(
            str(font_dir / "ProbeFamily-Regular.ttf")
        )
        gold["font_line_metrics"] = {
            "ascent_em": ascent_em,
            "line_height_em": line_height_em,
        }
        # vertical_center: area_top = 40 + (60-32)/2, baseline0 = area_top +
        # (32 - 1.32*24)/2 + ascent_em*24
        area_top = 40 + (60 - 32) / 2
        gold["formula"] = {
            "vertical_center": {
                "area_top": area_top,
                "baseline0": area_top + (32 - font_h_ref) / 2 + ascent_em * 24,
            },
            "horizontal_center": {
                "origin_x": 20 + (300 - gold["advances"]["WW"]) / 2
            },
        }

        out["cases"] = gold
        print(json.dumps(out, indent=2, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()