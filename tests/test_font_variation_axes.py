"""Variable-font weight instancing (React font parity).

The React reference (`nomic-ai/drive-next`) loads ONE variable file per
family and asks for any weight through its `wght` axis:

    // apps/drive-next/src/app/layout.tsx
    const switzer = localFont({
      src: [{ path: '.../Switzer-Variable.woff2', weight: '100 900', style: 'normal' }],
      variable: '--font-switzer',
    });

Luvatrix resolved a font file by NAME per weight (`-Medium`, `-SemiBold`).
That works for a static family, but a variable face has no weight token in
its name, so every requested weight resolved to the same file and rendered
at the file's DEFAULT instance — a requested 600 drew exactly like a 400.
The chain must instance the axis instead, which is what the variable-font
goldens below pin.

FFL boundary: no font bytes are committed here. The variable-font tests use
a variable face already installed on the host (skipped when absent), and the
policy tests are pure over axis descriptors — the same shape PIL returns
from `FreeTypeFont.get_variation_axes()`.
"""
from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest

from luvatrix_core.core import font_fallback as ff

# A variable face that ships with the CI image (Cascadia Code is wght 200-700).
_VARIABLE_CANDIDATES = (
    "/usr/share/fonts/truetype/cascadia/CascadiaCode.ttf",
    "/usr/share/fonts/truetype/cascadia/CascadiaCodePL.ttf",
)

STATIC_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _variable_font() -> str:
    from PIL import ImageFont

    for path in _VARIABLE_CANDIDATES:
        if not os.path.exists(path):
            continue
        try:
            axes = ImageFont.truetype(path, 20).get_variation_axes()
        except Exception:
            continue
        if axes:
            return path
    return ""


VARIABLE_FONT = _variable_font()

needs_variable_font = pytest.mark.skipif(
    not VARIABLE_FONT, reason="no variable system font on this host"
)
needs_static_font = pytest.mark.skipif(
    not os.path.exists(STATIC_FONT), reason="DejaVuSans missing"
)


def _wght_axes(*, minimum: int = 100, default: int = 400, maximum: int = 900) -> list[dict]:
    """The axis descriptor PIL returns for a wght-only variable font."""
    return [{"minimum": minimum, "default": default, "maximum": maximum, "name": b"Weight"}]


class TestVariationAxisPolicy:
    """`variation_axis_values` is the pure decision the loader applies."""

    def test_no_axes_means_no_instancing(self):
        assert ff.variation_axis_values(None, 600) is None
        assert ff.variation_axis_values([], 600) is None

    def test_axes_without_a_weight_axis_mean_no_instancing(self):
        axes = [
            {"minimum": 8, "default": 14, "maximum": 144, "name": b"Optical Size"},
            {"minimum": -10, "default": 0, "maximum": 0, "name": b"Slant"},
        ]
        assert ff.variation_axis_values(axes, 600) is None

    def test_weight_axis_takes_the_requested_weight(self):
        assert ff.variation_axis_values(_wght_axes(), 600) == [600]
        assert ff.variation_axis_values(_wght_axes(), 500) == [500]

    def test_requested_weight_clamps_to_the_fonts_own_range(self):
        # A wght 200-700 face cannot render 900; the axis clamps to 700
        # rather than producing an invalid instance.
        axes = _wght_axes(minimum=200, default=400, maximum=700)
        assert ff.variation_axis_values(axes, 900) == [700]
        assert ff.variation_axis_values(axes, 100) == [200]

    def test_zero_weight_falls_back_to_the_axis_default(self):
        # `font_weight` defaults to 400 in the scene schema, but a 0 or
        # negative value must not instance the axis below its minimum.
        assert ff.variation_axis_values(_wght_axes(), 0) == [400]
        assert ff.variation_axis_values(_wght_axes(), -5) == [400]

    def test_other_axes_keep_their_defaults_in_declared_order(self):
        # Coordinates are positional, so every axis must contribute its
        # own value — the weight goes in the wght slot, not slot 0.
        axes = [
            {"minimum": 8, "default": 14, "maximum": 144, "name": b"Optical Size"},
            {"minimum": 100, "default": 400, "maximum": 900, "name": b"Weight"},
            {"minimum": -10, "default": 0, "maximum": 10, "name": b"Slant"},
        ]
        assert ff.variation_axis_values(axes, 600) == [14, 600, 0]

    def test_weight_axis_is_matched_by_name_not_position(self):
        axes = [
            {"minimum": 100, "default": 400, "maximum": 900, "name": b"Weight"},
            {"minimum": 8, "default": 14, "maximum": 144, "name": b"Optical Size"},
        ]
        assert ff.variation_axis_values(axes, 700) == [700, 14]


class TestVariableFaceRendering:
    """The chain renders a variable face at the requested weight."""

    @needs_variable_font
    def test_variable_face_renders_distinctly_per_requested_weight(self):
        # The defect: every weight resolved to the same file and drew the
        # file's default instance, so 300/400/700 were byte-identical.
        inks = {}
        for weight in (300, 400, 700):
            chain = ff.get_font_chain("Cascadia Code", 24.0, weight=weight)
            inks[weight] = bytes(chain.primary.pil.getmask("Hamburgefonstiv"))
        assert len(set(inks.values())) == 3, (
            "each requested weight must instance the wght axis; identical masks "
            f"mean the variable axis was ignored (got {len(set(inks.values()))} distinct)"
        )

    @needs_variable_font
    def test_requested_weight_matches_a_directly_instanced_face(self):
        from PIL import ImageFont

        chain = ff.get_font_chain("Cascadia Code", 24.0, weight=600)
        direct = ImageFont.truetype(VARIABLE_FONT, size=24)
        direct.set_variation_by_axes([600])
        assert bytes(chain.primary.pil.getmask("Hamburgefonstiv")) == bytes(
            direct.getmask("Hamburgefonstiv")
        )

    @needs_variable_font
    def test_instancing_does_not_move_vertical_metrics(self):
        # Placement math (half-leading, baselines) reads ascent/descent, so
        # the weight axis must not perturb them within one family.
        regular = ff.get_font_chain("Cascadia Code", 24.0, weight=400)
        bold = ff.get_font_chain("Cascadia Code", 24.0, weight=700)
        assert regular.primary.getmetrics() == bold.primary.getmetrics()

    @needs_static_font
    def test_static_family_keeps_name_based_weight_selection(self):
        # No axis to instance: the historical policy stands, so a heavier
        # request still resolves a different FILE (nearest weight) rather
        # than instancing anything.
        regular = ff.get_font_chain("DejaVu Sans", 24.0, weight=400)
        heavier = ff.get_font_chain("DejaVu Sans", 24.0, weight=700)
        assert regular.primary.pil.path != heavier.primary.pil.path, (
            "a static family must keep resolving per-weight files by name"
        )


class TestStaticWeightFilesStillWin:
    """A family that ships per-weight static files keeps name-based
    selection: instancing must not override the existing policy."""

    def test_static_per_weight_files_still_selected_by_name(self, tmp_path):
        font_dir = tmp_path / "fonts"
        font_dir.mkdir()
        for cut in ("Regular", "Medium", "SemiBold"):
            (font_dir / f"StaticFamily-{cut}.ttf").touch()
        with mock.patch.dict(os.environ, {"LUVATRIX_FONT_DIRS": str(font_dir)}):
            from luvatrix_core.core.ui_frame_renderer import _resolve_system_font_path

            assert Path(_resolve_system_font_path("StaticFamily", 600)).name == (
                "StaticFamily-SemiBold.ttf"
            )


class TestInstanceProbeIsBestEffort:
    """The axis probe must never sink a font load.

    A static face makes FreeType raise on `get_variation_axes` (no `fvar`
    table), and a malformed axis table could raise on
    `set_variation_by_axes`. Both are outside this module's control, so a
    face that cannot be instanced keeps the loaded file exactly as before.
    """

    def test_static_face_probe_failure_keeps_the_face_loadable(self):
        class StaticFace:
            def get_variation_axes(self):
                raise OSError("invalid argument")

            def set_variation_by_axes(self, axes):  # pragma: no cover - unreached
                raise AssertionError("must not instance a face that has no axes")

        # Must not raise: the face still renders at its file default.
        ff._instance_weight_axis(StaticFace(), 600)

    def test_instancing_failure_keeps_the_face_loadable(self):
        class HostileFace:
            def get_variation_axes(self):
                return _wght_axes(minimum=100, maximum=900)

            def set_variation_by_axes(self, axes):
                raise ValueError("bad axis table")

        ff._instance_weight_axis(HostileFace(), 600)

    def test_zero_weight_never_probes_the_face(self):
        class ProbedFace:
            probed = False

            def get_variation_axes(self):
                ProbedFace.probed = True
                return _wght_axes()

        ff._instance_weight_axis(ProbedFace(), 0)
        assert ProbedFace.probed is False, "weight 0 means the file default, no probe"

    def test_load_chain_font_with_a_static_file_is_unchanged(self):
        # End to end through the real loader: the weight argument on a
        # static file must produce the same metrics as no weight argument.
        if not os.path.exists(STATIC_FONT):
            pytest.skip("DejaVuSans missing")
        with_weight = ff._load_chain_font(STATIC_FONT, 24.0, weight=600)
        without_weight = ff._load_chain_font(STATIC_FONT, 24.0)
        assert with_weight is not None and without_weight is not None
        assert with_weight.getmetrics() == without_weight.getmetrics()
        assert bytes(with_weight.pil.getmask("Hamburgefonstiv")) == bytes(
            without_weight.pil.getmask("Hamburgefonstiv")
        )
