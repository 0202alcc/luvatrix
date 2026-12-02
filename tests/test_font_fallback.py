"""Per-glyph font fallback (round 9).

Live Mac bug (Alec's library): playlist names with emoji/special chars render
as empty boxes — "[][]shamu[][]" — because the PIL/FreeType text paths load
ONE font file and FreeType draws .notdef for anything outside its coverage.
The fix is a font-file cascade (the PIL equivalent of a Core Text cascade
list): pick the first font that actually covers each glyph, and only render
.notdef when NO font in the chain covers it.
"""
from __future__ import annotations

import os

import pytest

from luvatrix_core.core import font_fallback as ff

DEJAVU_MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
WQY_CJK = "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"
NOTO_EMOJI = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"

needs_dejavu = pytest.mark.skipif(not os.path.exists(DEJAVU_MONO), reason="DejaVuSansMono missing")
needs_wqy = pytest.mark.skipif(not os.path.exists(WQY_CJK), reason="wqy-microhei missing")
needs_noto_emoji = pytest.mark.skipif(not os.path.exists(NOTO_EMOJI), reason="NotoColorEmoji missing")


DEJAVU_SANS = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
needs_dejavu_sans = pytest.mark.skipif(not os.path.exists(DEJAVU_SANS), reason="DejaVuSans missing")


class TestFamilyResolution:
    """Round 15 (found via measure_text on Linux): `_resolve_system_font_path`
    ran a legacy all-mono fallback chain for ANY unmatched family, so a
    proportional request like Helvetica Neue resolved to
    DejaVuSansMono-BoldOblique — every string measured and rendered at a
    fixed advance, and in a display face at that."""

    @needs_dejavu_sans
    def test_proportional_family_never_resolves_to_mono(self):
        from luvatrix_core.core.ui_frame_renderer import _resolve_system_font_path

        path = _resolve_system_font_path("Helvetica Neue")
        name = os.path.basename(path).lower()
        assert "mono" not in name, f"proportional request resolved to a mono font: {path}"
        assert "bold" not in name and "oblique" not in name and "italic" not in name, \
            f"regular face must be preferred over display variants: {path}"

    @needs_dejavu
    def test_mono_family_still_resolves_to_mono_regular(self):
        from luvatrix_core.core.ui_frame_renderer import _resolve_system_font_path

        path = _resolve_system_font_path("Menlo")
        name = os.path.basename(path).lower()
        assert "mono" in name or "comic" in name, f"mono request lost its mono fallback: {path}"
        assert "bold" not in name and "oblique" not in name and "italic" not in name, \
            f"regular face must be preferred over display variants: {path}"

    @needs_dejavu
    def test_empty_family_keeps_legacy_mono_default(self):
        from luvatrix_core.core.ui_frame_renderer import _resolve_system_font_path

        name = os.path.basename(_resolve_system_font_path("")).lower()
        assert "mono" in name or "comic" in name, f"default family drifted off mono: {name}"


@needs_dejavu
@needs_wqy
class TestFontChainSelection:
    def _chain(self, size: float = 26.0) -> ff.FontChain:
        primary = ff._load_chain_font(DEJAVU_MONO, size)
        cjk = ff._load_chain_font(WQY_CJK, size)
        assert primary is not None and cjk is not None
        return ff.FontChain(primary, [cjk])

    def test_primary_wins_for_covered_ascii(self):
        chain = self._chain()
        assert chain.font_for("A") is chain.primary
        assert chain.font_for(" ") is chain.primary  # whitespace never falls back

    def test_cjk_char_falls_back_to_covering_font(self):
        """The '[][]shamu[][]' case: DejaVuSansMono has no CJK, wqy does."""
        chain = self._chain()
        pick = chain.font_for("中")
        assert pick is not chain.primary
        assert pick.getlength("中") > 0

    def test_notdef_policy_when_nothing_covers(self):
        """A char no font in the chain covers renders the PRIMARY's .notdef —
        a visible tofu box beats a silent gap (and matches the old behavior
        as a last resort)."""
        chain = self._chain()
        assert chain.font_for("\U0010FFFE") is chain.primary

    def test_split_runs_groups_consecutive_chars_by_font(self):
        chain = self._chain()
        runs = ff.split_runs(chain, "ab中cd")
        assert [text for _, text in runs] == ["ab", "中", "cd"]
        assert runs[0][0] is chain.primary and runs[2][0] is chain.primary
        assert runs[1][0] is not chain.primary

    def test_default_ignorables_are_dropped_not_tofu(self):
        """Alec's live library on ae7fcc2: "🌶️[]beepboop" — the box after the
        pepper is U+FE0F VARIATION SELECTOR-16. Default-ignorable format
        chars (category Cf + variation selectors) have no visible glyph in
        any chain font, so the .notdef policy drew a box. They must render
        INVISIBLE (zero-width), never tofu."""
        chain = self._chain()
        runs = ff.split_runs(chain, "ab\ufe0fcd")
        assert [text for _, text in runs] == ["abcd"], "VS16 drops out of the runs"
        runs_zwj = ff.split_runs(chain, "a\u200db")
        assert [text for _, text in runs_zwj] == ["ab"], "ZWJ drops out of the runs"
        width_with = sum(font.getlength(text) for font, text in runs)
        width_without = chain.primary.getlength("abcd")
        assert width_with == width_without, "dropped chars contribute zero advance"

    def test_raster_ignores_variation_selectors(self):
        from luvatrix_core.core.scene_graph import TextNode
        from luvatrix_core.platform.macos import metal_scene_target as mst

        plain = TextNode("中", x=0, y=0, font_family="DejaVu Sans Mono",
                         font_size_px=26, color_rgba=(255, 255, 255, 255))
        with_vs = TextNode("中\ufe0f", x=0, y=0, font_family="DejaVu Sans Mono",
                           font_size_px=26, color_rgba=(255, 255, 255, 255))
        img_plain = mst._rasterize_text_node(plain, scale=1.0)
        img_vs = mst._rasterize_text_node(with_vs, scale=1.0)
        assert img_plain is not None and img_vs is not None
        assert img_vs.tobytes() == img_plain.tobytes(), \
            "a trailing variation selector must not add a tofu box"


@needs_noto_emoji
class TestBitmapStrikeFonts:
    def test_color_emoji_font_loads_at_native_strike_scaled_down(self):
        """NotoColorEmoji only offers a 109px strike — loading it at 13px
        raises 'invalid pixel size'. The chain must load the native strike
        and scale renders down, or emoji stay tofu on macOS too (Apple Color
        Emoji is likewise bitmap-only)."""
        cfont = ff._load_chain_font(NOTO_EMOJI, 13.0)
        assert cfont is not None
        assert cfont.scale_down > 1.0, "expected a strike-size font marked for downscaling"
        assert cfont.covers("\U0001F525")
        length = cfont.getlength("\U0001F525")
        assert 8.0 <= length <= 30.0, f"advance should be in requested-px units, got {length}"

    def test_bitmap_font_getmetrics_in_requested_units(self):
        cfont = ff._load_chain_font(NOTO_EMOJI, 13.0)
        assert cfont is not None
        ascent, descent = cfont.getmetrics()
        assert ascent <= 30.0, f"metrics must be scaled to requested px, got {ascent}"


@needs_dejavu
@needs_wqy
class TestRasterIntegration:
    """Integration through the real render paths (family resolution → chain →
    pixels). Pre-fix these render the sentinel's .notdef box for every char."""

    def test_metal_text_raster_uses_fallback_ink_for_cjk(self):
        from luvatrix_core.core.scene_graph import TextNode
        from luvatrix_core.platform.macos import metal_scene_target as mst

        node = TextNode("中", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        tofu = TextNode("\uFFFE", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        img = mst._rasterize_text_node(node, scale=1.0)
        box = mst._rasterize_text_node(tofu, scale=1.0)
        assert img is not None and box is not None
        assert img[:, :, 3].sum() > 0, "CJK glyph should have ink"
        assert img.tobytes() != box.tobytes(), "CJK glyph must not render as the .notdef box"

    def test_headless_rasterizer_uses_fallback_ink_for_cjk(self):
        from luvatrix_core.core.scene_graph import TextNode
        from luvatrix_core.core.scene_rasterizer import _text_mask_for_node

        node = TextNode("中", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        tofu = TextNode("\uFFFE", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        mode, mask, _, _ = _text_mask_for_node(node, 1.0, 1.0)
        t_mode, t_mask, _, _ = _text_mask_for_node(tofu, 1.0, 1.0)
        assert mode == "blend" and t_mode == "blend"
        assert mask.sum() > 0
        assert mask.tobytes() != t_mask.tobytes()


@needs_dejavu
@needs_noto_emoji
class TestEmojiRasterIntegration:
    def test_metal_text_raster_renders_emoji_not_tofu(self):
        from luvatrix_core.core.scene_graph import TextNode
        from luvatrix_core.platform.macos import metal_scene_target as mst

        node = TextNode("\U0001F525", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        tofu = TextNode("\uFFFE", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        img = mst._rasterize_text_node(node, scale=1.0)
        box = mst._rasterize_text_node(tofu, scale=1.0)
        assert img is not None and box is not None
        assert img[:, :, 3].sum() > 0, "emoji glyph should have ink"
        assert img.tobytes() != box.tobytes(), "emoji must not render as the .notdef box"


class TestFontDiscoveryCachingAndSansResolution:
    """Startup optimization: avoid repeated rglob walks per (family, size) and
    ensure generic 'sans' resolves to a real Latin UI sans font rather than
    substring-matching non-Latin script fonts like NotoSansLepcha-Regular.ttf."""

    def test_resolve_system_font_path_walks_directories_at_most_once(self, tmp_path, monkeypatch):
        from pathlib import Path
        from luvatrix_core.core import ui_frame_renderer as ufr

        font_dir = tmp_path / "fonts"
        font_dir.mkdir()
        (font_dir / "HelveticaNeue.ttc").write_bytes(b"fake")
        (font_dir / "DejaVuSans.ttf").write_bytes(b"fake")
        (font_dir / "DejaVuSansMono.ttf").write_bytes(b"fake")

        if hasattr(ufr, "_clear_font_discovery_cache"):
            ufr._clear_font_discovery_cache()

        monkeypatch.setenv("LUVATRIX_FONT_DIRS", str(font_dir))
        if hasattr(ufr, "_font_search_dirs"):
            monkeypatch.setattr(ufr, "_font_search_dirs", lambda: (font_dir,))

        rglob_calls = 0
        walk_calls = 0
        orig_rglob = Path.rglob
        orig_walk = os.walk

        def counted_rglob(self_path, pattern, *args, **kwargs):
            nonlocal rglob_calls
            if str(self_path).startswith(str(font_dir)):
                rglob_calls += 1
            return orig_rglob(self_path, pattern, *args, **kwargs)

        def counted_walk(top, *args, **kwargs):
            nonlocal walk_calls
            if str(top).startswith(str(font_dir)):
                walk_calls += 1
            return orig_walk(top, *args, **kwargs)

        monkeypatch.setattr(Path, "rglob", counted_rglob)
        monkeypatch.setattr(os, "walk", counted_walk)

        first = ufr._resolve_system_font_path("sans")
        second = ufr._resolve_system_font_path("Helvetica Neue")
        third = ufr._resolve_system_font_path("DejaVu Sans")
        fourth = ufr._resolve_system_font_path("sans")

        assert first and second and third and fourth
        assert first == fourth
        total_walks = rglob_calls + walk_calls
        assert total_walks <= 1, (
            f"expected at most 1 directory walk across repeated calls, got "
            f"{total_walks} (rglob={rglob_calls}, os.walk={walk_calls})"
        )

    def test_sans_never_matches_noto_sans_lepcha_macos_layout(self, tmp_path, monkeypatch):
        from luvatrix_core.core import ui_frame_renderer as ufr

        # Simulate macOS /System/Library/Fonts/Supplemental where
        # NotoSansLepcha-Regular.ttf can appear before HelveticaNeue.ttc / Arial.ttf.
        font_dir = tmp_path / "macos_fonts"
        font_dir.mkdir()
        (font_dir / "NotoSansLepcha-Regular.ttf").write_bytes(b"fake")
        (font_dir / "NotoSansAdlam-Regular.ttf").write_bytes(b"fake")
        (font_dir / "HelveticaNeue.ttc").write_bytes(b"fake")
        (font_dir / "SFNS.ttf").write_bytes(b"fake")
        (font_dir / "Arial.ttf").write_bytes(b"fake")

        if hasattr(ufr, "_clear_font_discovery_cache"):
            ufr._clear_font_discovery_cache()

        monkeypatch.setenv("LUVATRIX_FONT_DIRS", str(font_dir))
        if hasattr(ufr, "_font_search_dirs"):
            monkeypatch.setattr(ufr, "_font_search_dirs", lambda: (font_dir,))

        for alias in ("sans", "sans-serif", "Sans", "system-ui"):
            resolved = ufr._resolve_system_font_path(alias)
            name = os.path.basename(resolved)
            assert "lepcha" not in name.lower(), f"{alias!r} matched non-Latin script font: {resolved}"
            assert "adlam" not in name.lower(), f"{alias!r} matched non-Latin script font: {resolved}"
            assert name in {"HelveticaNeue.ttc", "SFNS.ttf", "Arial.ttf"}, (
                f"{alias!r} should resolve to a Latin UI sans font, got: {resolved}"
            )

    def test_sans_prefers_latin_noto_sans_over_script_specific_noto_sans(self, tmp_path, monkeypatch):
        from luvatrix_core.core import ui_frame_renderer as ufr

        dir_first = tmp_path / "noto_lepcha_first"
        dir_second = tmp_path / "noto_latin_second"
        dir_first.mkdir()
        dir_second.mkdir()
        (dir_first / "NotoSansLepcha-Regular.ttf").write_bytes(b"fake")
        (dir_second / "NotoSans-Regular.ttf").write_bytes(b"fake")

        if hasattr(ufr, "_clear_font_discovery_cache"):
            ufr._clear_font_discovery_cache()

        monkeypatch.setenv("LUVATRIX_FONT_DIRS", f"{dir_first}{os.pathsep}{dir_second}")
        if hasattr(ufr, "_font_search_dirs"):
            monkeypatch.setattr(ufr, "_font_search_dirs", lambda: (dir_first, dir_second))

        resolved = ufr._resolve_system_font_path("sans")
        assert os.path.basename(resolved) == "NotoSans-Regular.ttf", resolved


class TestFallbackDeduplicationAndLazyLoading:
    def test_fallback_font_paths_deduplicates_realpath_and_canonical_name(self, tmp_path, monkeypatch):
        dir_a = tmp_path / "dir_a"
        dir_b = tmp_path / "dir_b"
        dir_a.mkdir()
        dir_b.mkdir()

        # Put Arial Unicode in dir_a (scanned first) and Arial.ttf in dir_b so
        # naive substring matching for "arial" hits Arial Unicode a second time.
        arial_unicode = dir_a / "Arial Unicode.ttf"
        arial_unicode.write_bytes(b"fake")
        helvetica = dir_a / "Helvetica.ttc"
        helvetica.write_bytes(b"fake")
        emoji = dir_a / "Apple Color Emoji.ttc"
        emoji.write_bytes(b"fake")

        arial = dir_b / "Arial.ttf"
        arial.write_bytes(b"fake")
        # Duplicate via symlink and duplicate filename in second directory.
        (dir_b / "Arial Unicode.ttf").symlink_to(arial_unicode)
        (dir_b / "Helvetica.ttc").write_bytes(b"fake")

        monkeypatch.setattr(ff, "_font_dirs", lambda: [dir_a, dir_b])
        monkeypatch.setattr(ff.sys, "platform", "darwin")
        monkeypatch.setattr(ff, "_FALLBACK_PATHS_CACHE", None)

        paths = ff.fallback_font_paths()
        realpaths = [os.path.realpath(p) for p in paths]
        basenames = [os.path.basename(p).lower() for p in paths]

        assert len(realpaths) == len(set(realpaths)), f"duplicate realpaths in fallback list: {paths}"
        assert basenames.count("arial unicode.ttf") == 1, f"Arial Unicode duplicated: {paths}"
        assert "arial.ttf" in basenames, f"distinct Arial.ttf should still be included: {paths}"

    @needs_dejavu
    @needs_wqy
    @needs_noto_emoji
    def test_font_chain_loads_fallbacks_lazily_on_demand(self, monkeypatch):
        from luvatrix_core.core import ui_frame_renderer as ufr

        monkeypatch.setattr(ff, "_CHAIN_CACHE", {})
        monkeypatch.setattr(ff, "_FALLBACK_PATHS_CACHE", None)
        if hasattr(ufr, "_clear_font_discovery_cache"):
            ufr._clear_font_discovery_cache()

        loaded_paths: list[str] = []
        orig_load = ff._load_chain_font

        def spy_load(font_path: str, size_px: float):
            loaded_paths.append(font_path)
            return orig_load(font_path, size_px)

        monkeypatch.setattr(ff, "_load_chain_font", spy_load)

        chain = ff.get_font_chain("DejaVu Sans Mono", 20.0)
        assert len(loaded_paths) == 1, f"get_font_chain must only open primary font eagerly, loaded: {loaded_paths}"

        for ch in "Hello, World! 0123456789":
            assert chain.font_for(ch) is chain.primary
        assert len(loaded_paths) == 1, f"ASCII queries must not open fallback fonts, loaded: {loaded_paths}"

        # CJK miss loads fallbacks on demand until one covers '中', without opening emoji.
        cjk_font = chain.font_for("中")
        assert cjk_font is not chain.primary
        assert len(loaded_paths) > 1
        assert not any("emoji" in os.path.basename(p).lower() for p in loaded_paths), (
            f"emoji font should remain unopened for CJK query: {loaded_paths}"
        )

        # Emoji miss loads the emoji fallback on demand.
        emoji_font = chain.font_for("\U0001F525")
        assert emoji_font is not chain.primary
        assert any("emoji" in os.path.basename(p).lower() for p in loaded_paths)

