"""NATIVE-05-C1 (figma-native plan): anchored font weight resolution.

`_resolve_system_font_path` picks faces by weight using `_WEIGHT_FILE_HINTS`.
The goldens here pin the stage-A contract:

- weight hints match ANCHORED stem tokens, not substrings — a `bold` hint
  must not match SemiBold or ExtraBold, a `light` hint must not match
  ExtraLight;
- a requested weight with no matching file resolves to the NEAREST weight
  under an explicit policy (closest distance, ties to the lighter face,
  file name as the final order), never silently to the Regular face;
- `_pick_regular_face` is deterministic, independent of rglob order.

FFL boundary: these are file-name-only resolution tests. The fixture
"fonts" are empty placeholder files in a temp `LUVATRIX_FONT_DIRS` — no
font bytes are committed, generated, or loaded.
"""
from __future__ import annotations

import itertools
import os
from pathlib import Path
from unittest import mock

from luvatrix_core.core.ui_frame_renderer import (
    _pick_regular_face,
    _resolve_system_font_path,
)

_FAMILY = "WeightFixture"

# The golden fixture family: one cut per CSS grid weight.
_GRID_CUTS = {
    100: "Thin",
    200: "ExtraLight",
    300: "Light",
    400: "Regular",
    500: "Medium",
    600: "SemiBold",
    700: "Bold",
    800: "ExtraBold",
    900: "Black",
}


def _make_family(tmp_path: Path, cuts: list[str], *, family: str = _FAMILY, plain: bool = False) -> Path:
    dir_ = tmp_path / ("fonts-" + "-".join(cuts).lower() + ("-plain" if plain else ""))
    dir_.mkdir()
    if plain:
        # The real-world layout (DejaVu, Arial): the regular cut is the bare
        # family file, and style twins hang off a hyphen — which sorts BEFORE
        # the bare name, so name order alone would pick the twin.
        (dir_ / f"{family}.ttf").touch()
    for cut in cuts:
        (dir_ / f"{family}-{cut}.ttf").touch()
    return dir_


def _resolve(font_dir: Path, weight: int, *, family: str = _FAMILY) -> str:
    with mock.patch.dict(os.environ, {"LUVATRIX_FONT_DIRS": str(font_dir)}):
        path = _resolve_system_font_path(family, weight)
    return Path(path).name


class TestAnchoredWeightGoldens:
    """Each requested weight resolves to its intended face."""

    def test_full_fixture_family_resolves_each_requested_weight(self, tmp_path):
        font_dir = _make_family(tmp_path, list(_GRID_CUTS.values()))
        for weight, cut in _GRID_CUTS.items():
            assert _resolve(font_dir, weight) == f"{_FAMILY}-{cut}.ttf", (
                f"requested weight {weight} must resolve to the {cut} cut"
            )

    def test_bold_hint_is_anchored_not_a_substring(self, tmp_path):
        # 'bold' must not match the SemiBold stem; the old substring match
        # picked SemiBold whenever it sorted first.
        font_dir = _make_family(tmp_path, ["Regular", "SemiBold", "Bold"])
        assert _resolve(font_dir, 700) == f"{_FAMILY}-Bold.ttf"

    def test_bold_hint_is_anchored_against_extrabold(self, tmp_path):
        font_dir = _make_family(tmp_path, ["Regular", "ExtraBold", "Bold"])
        assert _resolve(font_dir, 700) == f"{_FAMILY}-Bold.ttf"

    def test_light_hint_is_anchored_not_a_substring(self, tmp_path):
        # 'light' must not match the ExtraLight stem.
        font_dir = _make_family(tmp_path, ["Regular", "ExtraLight", "Light"])
        assert _resolve(font_dir, 300) == f"{_FAMILY}-Light.ttf"

    def test_extralight_hint_still_resolves_its_own_cut(self, tmp_path):
        font_dir = _make_family(tmp_path, ["Regular", "ExtraLight", "Light"])
        assert _resolve(font_dir, 200) == f"{_FAMILY}-ExtraLight.ttf"

    def test_hinted_selection_survives_rglob_order(self, tmp_path):
        # Whatever order the filesystem yields candidates in, weight 700
        # picks the Bold cut, not whichever bold-ish stem came first.
        font_dir = _make_family(tmp_path, ["Bold", "SemiBold", "Regular"])
        assert _resolve(font_dir, 700) == f"{_FAMILY}-Bold.ttf"
        font_dir_reversed = _make_family(tmp_path, ["Regular", "SemiBold", "Bold"])
        assert _resolve(font_dir_reversed, 700) == f"{_FAMILY}-Bold.ttf"


class TestNearestWeightFallback:
    """No matching file resolves to the nearest weight under the explicit
    policy: closest distance, ties to the lighter face — not the Regular
    fallback."""

    def test_missing_cut_resolves_to_nearest_not_regular(self, tmp_path):
        # 800 with no ExtraBold: nearest is Bold (distance 100), not the
        # Regular face the old fallback silently picked.
        font_dir = _make_family(tmp_path, ["Regular", "Medium", "SemiBold", "Bold"])
        assert _resolve(font_dir, 800) == f"{_FAMILY}-Bold.ttf"

    def test_lighter_face_wins_exact_ties(self, tmp_path):
        font_dir = _make_family(tmp_path, ["Regular", "Medium", "SemiBold", "Bold"])
        # 550 is equidistant from Medium (500) and SemiBold (600): lighter wins.
        assert _resolve(font_dir, 550) == f"{_FAMILY}-Medium.ttf"
        # 650 is equidistant from SemiBold (600) and Bold (700): lighter wins.
        assert _resolve(font_dir, 650) == f"{_FAMILY}-SemiBold.ttf"
        # 450 is equidistant from Regular (400) and Medium (500): lighter wins.
        assert _resolve(font_dir, 450) == f"{_FAMILY}-Regular.ttf"

    def test_off_grid_request_falls_back_to_nearest(self, tmp_path):
        # 350 has no hint token at all; nearest (Regular, distance 50) beats
        # the old behavior of falling straight to the regular face by accident
        # of there being one.
        font_dir = _make_family(tmp_path, ["Regular", "Medium", "SemiBold", "Bold"])
        assert _resolve(font_dir, 350) == f"{_FAMILY}-Regular.ttf"

    def test_zero_weight_resolves_the_regular_cut(self, tmp_path):
        font_dir = _make_family(tmp_path, ["Regular", "Medium", "SemiBold", "Bold"])
        assert _resolve(font_dir, 0) == f"{_FAMILY}-Regular.ttf"

    def test_unknown_weight_below_all_cuts_rounds_up_to_nearest(self, tmp_path):
        # 100 with nothing lighter than Regular: nearest is Regular.
        font_dir = _make_family(tmp_path, ["Regular", "Medium", "SemiBold", "Bold"])
        assert _resolve(font_dir, 100) == f"{_FAMILY}-Regular.ttf"

    def test_unlabeled_cut_counts_as_regular_weight(self, tmp_path):
        # A family file with no weight token defaults to Regular (400):
        # nearest for 300 is the unlabeled cut (distance 100 vs Medium's 200).
        font_dir = _make_family(tmp_path, ["Plain", "Medium"])
        assert _resolve(font_dir, 300) == f"{_FAMILY}-Plain.ttf"


class TestDeterministicRegularFace:
    """`_pick_regular_face` is deterministic, independent of input order."""

    def test_upright_bold_wins_over_italic_regardless_of_order(self, tmp_path):
        bold = tmp_path / f"{_FAMILY}-Bold.ttf"
        bold_italic = tmp_path / f"{_FAMILY}-BoldItalic.ttf"
        for order in itertools.permutations([bold, bold_italic]):
            assert _pick_regular_face(list(order)) == bold

    def test_upright_semibold_wins_over_semibold_italic(self, tmp_path):
        semibold = tmp_path / f"{_FAMILY}-SemiBold.ttf"
        semibold_italic = tmp_path / f"{_FAMILY}-SemiBoldItalic.ttf"
        for order in itertools.permutations([semibold, semibold_italic]):
            assert _pick_regular_face(list(order)) == semibold

    def test_plain_face_preferred_over_display_cuts(self, tmp_path):
        regular = tmp_path / f"{_FAMILY}-Regular.ttf"
        thin = tmp_path / f"{_FAMILY}-Thin.ttf"
        black_italic = tmp_path / f"{_FAMILY}-BlackItalic.ttf"
        for order in itertools.permutations([thin, regular, black_italic]):
            assert _pick_regular_face(list(order)) == regular

    def test_all_display_cuts_fall_back_deterministically(self, tmp_path):
        bold = tmp_path / f"{_FAMILY}-Bold.ttf"
        bold_italic = tmp_path / f"{_FAMILY}-BoldItalic.ttf"
        # No upright face exists: the lower-cased name orders the pick, so
        # both permutations agree instead of following rglob order.
        for order in itertools.permutations([bold_italic, bold]):
            assert _pick_regular_face(list(order)) == bold

    def test_same_weight_hinted_faces_pick_upright_deterministically(self, tmp_path):
        # Through the resolver: weight 600 with a joined-compound italic stem
        # still prefers the upright SemiBold file.
        font_dir = _make_family(tmp_path, ["SemiBoldItalic", "SemiBold"])
        assert _resolve(font_dir, 600) == f"{_FAMILY}-SemiBold.ttf"


class TestUprightPreferenceWithinNearest:
    """The nearest-weight policy must still prefer upright faces: an italic
    or oblique twin of the same declared weight never wins (the name
    tie-break alone ranks '-oblique' before the plain file)."""

    def test_oblique_sibling_never_wins_the_regular_weight(self, tmp_path):
        font_dir = _make_family(tmp_path, ["Oblique"], plain=True)
        assert _resolve(font_dir, 400) == f"{_FAMILY}.ttf"

    def test_italic_sibling_never_wins_the_regular_weight(self, tmp_path):
        font_dir = _make_family(tmp_path, ["Italic"], plain=True)
        assert _resolve(font_dir, 400) == f"{_FAMILY}.ttf"

    def test_bold_twin_pair_prefers_upright_by_flag_not_name(self, tmp_path):
        # Bare-file layout at weight 700: the Bold twin must beat its italic
        # sibling even though the bare-ish upright name sorts first anyway —
        # pinned through the resolver, which only ever sees one winner.
        font_dir = _make_family(tmp_path, ["BoldItalic", "Bold"])
        assert _resolve(font_dir, 700) == f"{_FAMILY}-Bold.ttf"


class TestBareFamilyFacePreference:
    """The bare family file (stem == family, no style token) is the regular
    face: it wins over same-weight stylistic siblings such as a -Fill twin
    (the bundled Phosphor layout — name order alone ranks the twin first)."""

    def test_bare_family_file_wins_over_stylistic_sibling(self, tmp_path):
        font_dir = tmp_path / "fonts-bare-sibling"
        font_dir.mkdir()
        (font_dir / f"{_FAMILY}.ttf").touch()
        (font_dir / f"{_FAMILY}-Fill.ttf").touch()
        assert _resolve(font_dir, 400) == f"{_FAMILY}.ttf"

    def test_bare_family_file_wins_regardless_of_creation_order(self, tmp_path):
        font_dir = tmp_path / "fonts-bare-sibling-rev"
        font_dir.mkdir()
        (font_dir / f"{_FAMILY}-Fill.ttf").touch()
        (font_dir / f"{_FAMILY}.ttf").touch()
        assert _resolve(font_dir, 400) == f"{_FAMILY}.ttf"

    def test_hyphenated_family_request_bare_face_wins(self, tmp_path):
        # A hyphenated family request must still rank its bare family file
        # ahead of a style twin: `wanted` keeps the hyphen while
        # `_normalized_stem` strips it, so the family stem handed to the
        # pickers must be normalized the same way.
        font_dir = tmp_path / "fonts-hyphen-family"
        font_dir.mkdir()
        (font_dir / "Weight-Fixture.ttf").touch()
        (font_dir / "Weight-Fixture-Fill.ttf").touch()
        assert _resolve(font_dir, 400, family="Weight-Fixture") == "Weight-Fixture.ttf"

    def test_underscore_family_request_bare_face_wins(self, tmp_path):
        font_dir = tmp_path / "fonts-underscore-family"
        font_dir.mkdir()
        (font_dir / "Weight_Fixture.ttf").touch()
        (font_dir / "Weight_Fixture-Fill.ttf").touch()
        assert _resolve(font_dir, 400, family="Weight_Fixture") == "Weight_Fixture.ttf"


class TestJoinedItalicCompounds:
    """Anchored matching keeps working for joined compound stems such as
    `BoldItalic` (one hyphen, one token)."""

    def test_bold_italic_compound_still_matches_the_bold_hint(self, tmp_path):
        font_dir = _make_family(tmp_path, ["Regular", "BoldItalic"])
        assert _resolve(font_dir, 700) == f"{_FAMILY}-BoldItalic.ttf"

    def test_compound_face_weight_feeds_the_nearest_policy(self, tmp_path):
        # BoldItalic parses as weight 700: nearest to 800 is the compound
        # (distance 100), not Regular (distance 400).
        font_dir = _make_family(tmp_path, ["Regular", "BoldItalic"])
        assert _resolve(font_dir, 800) == f"{_FAMILY}-BoldItalic.ttf"