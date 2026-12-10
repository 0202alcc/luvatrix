"""PNG payload decoding for the baked fallback image path (NATIVE-04 delegation).

The baked fallback assets are SVG-first with PNG@2x raster twins
(``tools/figma_export.py``); the native paint surface paints an image
only when the draw carries an HxWx4 uint8 rgba payload
(``SceneFrame.image(rgba=...)``). These tests pin the stdlib decoder
(zlib + struct, zero new dependencies — Pillow and torch stay out of the
required path) and the integration: payloads registered on the app
context resolve into the generated image draws, so the committed baked
frame paints real pixels wherever the asset twins exist while unloaded
assets stay geometry-only (targets skip them by design).

All PNGs here are synthesized in-test via zlib — no binary fixtures are
committed (D3). Unittest-style with no pytest imports so the module
stays deterministic-lane eligible.
"""
from __future__ import annotations

import importlib.util
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIR = ROOT / "examples" / "assistant_native"

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_BAKED_ASSET_ID = "assets/baked/unmanifested_logo-6492_42190.svg"
_BAKED_TWIN_REL = "assets/baked/unmanifested_logo-6492_42190@2x.png"


def _figma_assets():
    from luvatrix_core.core import figma_assets

    return figma_assets


# ── in-test PNG synthesis (zlib only — no binary fixtures, D3) ──────────────


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    )


def _ihdr(width: int, height: int, *, bit_depth: int = 8, color_type: int = 6, interlace: int = 0) -> bytes:
    return _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, interlace))


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _encode_filtered(row: bytes, prior: bytes, filter_type: int, bpp: int) -> bytes:
    out = bytearray()
    if filter_type == 0:
        out += row
    elif filter_type == 1:  # Sub
        for index, value in enumerate(row):
            left = row[index - bpp] if index >= bpp else 0
            out.append((value - left) & 0xFF)
    elif filter_type == 2:  # Up
        for index, value in enumerate(row):
            out.append((value - prior[index]) & 0xFF)
    elif filter_type == 3:  # Average
        for index, value in enumerate(row):
            left = row[index - bpp] if index >= bpp else 0
            out.append((value - ((left + prior[index]) // 2)) & 0xFF)
    elif filter_type == 4:  # Paeth
        for index, value in enumerate(row):
            left = row[index - bpp] if index >= bpp else 0
            up_left = prior[index - bpp] if index >= bpp else 0
            out.append((value - _paeth(left, prior[index], up_left)) & 0xFF)
    else:
        raise AssertionError(f"unknown filter type {filter_type}")
    return bytes(out)


def _png(
    width: int,
    height: int,
    rows: list[bytes],
    *,
    color_type: int = 6,
    bit_depth: int = 8,
    interlace: int = 0,
    row_filters: list[int] | None = None,
    idat_split: int = 1,
) -> bytes:
    """Assemble a PNG from unfiltered pixel rows (one bytes row per scanline)."""
    if row_filters is None:
        row_filters = [0] * height
    if len(row_filters) != height or len(rows) != height:
        raise AssertionError("rows and filters must cover every scanline")
    bpp = {2: 3, 6: 4}.get(color_type, 4)
    raw = bytearray()
    for index, row in enumerate(rows):
        prior = rows[index - 1] if index > 0 else bytes(len(row))
        raw += bytes([row_filters[index]])
        raw += _encode_filtered(row, prior, row_filters[index], bpp)
    compressed = zlib.compress(bytes(raw))
    idats = [
        _chunk(b"IDAT", compressed[start : start + idat_split])
        for start in range(0, len(compressed), idat_split)
    ] or [_chunk(b"IDAT", b"")]
    return _PNG_SIGNATURE + _ihdr(width, height, bit_depth=bit_depth, color_type=color_type, interlace=interlace) + b"".join(idats) + _chunk(b"IEND", b"")


def _rgba_row(*pixels: tuple[int, int, int, int]) -> bytes:
    return b"".join(struct.pack("BBBB", *pixel) for pixel in pixels)


# ── app-context scaffolding (same pattern as the codegen tests) ─────────────


class _NoopHDISource:
    def poll(self, window_active: bool, ts_ns: int) -> list:
        return []


def _build_ctx():
    from luvatrix_core.core.app_runtime import AppRuntime
    from luvatrix_core.core.hdi_thread import HDIThread
    from luvatrix_core.core.scene_graph import SceneGraphBuffer
    from luvatrix_core.core.sensor_manager import SensorManagerThread
    from luvatrix_core.core.window_matrix import WindowMatrix

    ctx = AppRuntime(
        matrix=WindowMatrix(390, 844),
        hdi=HDIThread(source=_NoopHDISource()),
        sensor_manager=SensorManagerThread(providers={}),
    ).build_context({"window.write"})
    ctx.scene_buffer = SceneGraphBuffer()
    return ctx


def _latest_image_nodes(ctx):
    from luvatrix_core.core.scene_graph import ImageNode

    latest = ctx.scene_buffer.latest_frame()
    assert latest is not None
    return [node for node in latest.nodes if isinstance(node, ImageNode)]


class PngDecoderTests(unittest.TestCase):
    def test_decode_rgba_png_pixels_exactly(self) -> None:
        decode = _figma_assets().decode_png_rgba
        png = _png(
            2,
            2,
            [
                _rgba_row((255, 0, 0, 255), (0, 255, 0, 128)),
                _rgba_row((0, 0, 255, 0), (10, 20, 30, 200)),
            ],
        )
        payload = decode(png)
        self.assertEqual(payload.shape, (2, 2, 4))
        self.assertEqual(str(payload.dtype), "uint8")
        self.assertEqual(payload[0, 0].tolist(), [255, 0, 0, 255])
        self.assertEqual(payload[0, 1].tolist(), [0, 255, 0, 128])
        self.assertEqual(payload[1, 0].tolist(), [0, 0, 255, 0])
        self.assertEqual(payload[1, 1].tolist(), [10, 20, 30, 200])

    def test_decode_rgb_png_gains_opaque_alpha(self) -> None:
        decode = _figma_assets().decode_png_rgba
        png = _png(
            2,
            1,
            [struct.pack("BBB", 250, 250, 249) + struct.pack("BBB", 38, 43, 39)],
            color_type=2,
        )
        payload = decode(png)
        self.assertEqual(payload.shape, (1, 2, 4))
        self.assertEqual(payload[0, 0].tolist(), [250, 250, 249, 255])
        self.assertEqual(payload[0, 1].tolist(), [38, 43, 39, 255])

    def test_decode_reverses_all_row_filters(self) -> None:
        decode = _figma_assets().decode_png_rgba
        rows = [
            _rgba_row((255, 128, 64, 255), (1, 2, 3, 4), (200, 100, 50, 25)),
            _rgba_row((10, 220, 30, 240), (99, 98, 97, 96), (0, 255, 127, 128)),
            _rgba_row((5, 6, 7, 8), (250, 251, 252, 253), (42, 42, 42, 42)),
        ]
        png = _png(3, 3, rows, row_filters=[0, 1, 2])
        payload = decode(png)
        for y, row in enumerate(rows):
            for x in range(3):
                self.assertEqual(payload[y, x].tolist(), list(row[x * 4 : x * 4 + 4]), f"pixel {x},{y}")
        # The Paeth/Average pair exercises the predictors against real
        # left/up/up-left data on a second scanline.
        png = _png(3, 2, [rows[0], rows[2]], row_filters=[3, 4])
        payload = decode(png)
        for y, row in enumerate([rows[0], rows[2]]):
            for x in range(3):
                self.assertEqual(payload[y, x].tolist(), list(row[x * 4 : x * 4 + 4]), f"pixel {x},{y}")

    def test_multi_idat_chunks_concatenate(self) -> None:
        decode = _figma_assets().decode_png_rgba
        rows = [_rgba_row((255, 0, 0, 255), (0, 255, 0, 255))]
        single = decode(_png(2, 1, rows))
        split = decode(_png(2, 1, rows, idat_split=3))
        self.assertEqual(single.tolist(), split.tolist())

    # ── rejections carry actionable errors ──────────────────────────────────

    def test_rejects_non_png_bytes(self) -> None:
        decode = _figma_assets().decode_png_rgba
        with self.assertRaises(ValueError) as ctx:
            decode(b"GIF89a not a png")
        self.assertIn("not a PNG", str(ctx.exception))
        self.assertIn("re-export", str(ctx.exception))

    def test_rejects_unsupported_bit_depth(self) -> None:
        decode = _figma_assets().decode_png_rgba
        png = _png(2, 1, [_rgba_row((255, 0, 0, 255), (0, 255, 0, 255))], bit_depth=16)
        with self.assertRaises(ValueError) as ctx:
            decode(png)
        self.assertIn("bit depth", str(ctx.exception))
        self.assertIn("re-export", str(ctx.exception))

    def test_rejects_palette_pngs(self) -> None:
        decode = _figma_assets().decode_png_rgba
        png = _png(2, 1, [_rgba_row((255, 0, 0, 255), (0, 255, 0, 255))], color_type=3)
        with self.assertRaises(ValueError) as ctx:
            decode(png)
        self.assertIn("color type", str(ctx.exception))
        self.assertIn("re-export", str(ctx.exception))

    def test_rejects_grayscale_pngs(self) -> None:
        decode = _figma_assets().decode_png_rgba
        png = _png(2, 1, [_rgba_row((255, 0, 0, 255), (0, 255, 0, 255))], color_type=0)
        with self.assertRaises(ValueError) as ctx:
            decode(png)
        self.assertIn("color type", str(ctx.exception))

    def test_rejects_interlaced_pngs(self) -> None:
        decode = _figma_assets().decode_png_rgba
        png = _png(2, 1, [_rgba_row((255, 0, 0, 255), (0, 255, 0, 255))], interlace=1)
        with self.assertRaises(ValueError) as ctx:
            decode(png)
        self.assertIn("interlac", str(ctx.exception))
        self.assertIn("re-export", str(ctx.exception))

    def test_rejects_truncated_pixel_data(self) -> None:
        decode = _figma_assets().decode_png_rgba
        broken = (
            _PNG_SIGNATURE
            + _ihdr(2, 1)
            + _chunk(b"IDAT", zlib.compress(b"\x00\x01\x02\x03\x04\x05\x06\x07\x08")[:-2])
            + _chunk(b"IEND", b"")
        )
        with self.assertRaises(ValueError) as ctx:
            decode(broken)
        self.assertTrue(
            "re-export" in str(ctx.exception) or "truncat" in str(ctx.exception).lower(),
            str(ctx.exception),
        )

    def test_rejects_corrupt_chunk_crc(self) -> None:
        decode = _figma_assets().decode_png_rgba
        good = _png(2, 1, [_rgba_row((255, 0, 0, 255), (0, 255, 0, 255))])
        broken = bytearray(good)
        broken[-5] ^= 0xFF  # flip a byte inside IEND's CRC
        with self.assertRaises(ValueError) as ctx:
            decode(bytes(broken))
        self.assertIn("CRC", str(ctx.exception))


class AssetPayloadLoaderTests(unittest.TestCase):
    def test_raster_twin_asset_id_maps_svg_to_png_twin(self) -> None:
        raster_twin = _figma_assets().raster_twin_asset_id
        self.assertEqual(raster_twin("assets/baked/logo.svg"), "assets/baked/logo@2x.png")
        with self.assertRaises(ValueError):
            raster_twin("assets/icons/icon.png")

    def test_load_asset_payloads_resolves_png_twins(self) -> None:
        load = _figma_assets().load_asset_payloads
        rows = [_rgba_row((250, 250, 249, 255), (38, 43, 39, 200))]
        png = _png(2, 1, rows)
        with tempfile.TemporaryDirectory() as tmp:
            twin = Path(tmp) / _BAKED_TWIN_REL
            twin.parent.mkdir(parents=True)
            twin.write_bytes(png)
            payloads, notes = load(Path(tmp), [_BAKED_ASSET_ID])
        self.assertEqual(notes, ())
        self.assertEqual(sorted(payloads), [_BAKED_ASSET_ID])
        self.assertEqual(payloads[_BAKED_ASSET_ID].shape, (1, 2, 4))
        self.assertEqual(payloads[_BAKED_ASSET_ID][0, 0].tolist(), [250, 250, 249, 255])

    def test_load_asset_payloads_loads_native_png_ids_directly(self) -> None:
        load = _figma_assets().load_asset_payloads
        png = _png(1, 1, [_rgba_row((9, 8, 7, 6))])
        with tempfile.TemporaryDirectory() as tmp:
            direct = Path(tmp) / "assets/icons/icon.png"
            direct.parent.mkdir(parents=True)
            direct.write_bytes(png)
            payloads, notes = load(Path(tmp), ["assets/icons/icon.png"])
        self.assertEqual(notes, ())
        self.assertEqual(payloads["assets/icons/icon.png"].shape, (1, 1, 4))

    def test_load_asset_payloads_skips_missing_files_with_notes(self) -> None:
        load = _figma_assets().load_asset_payloads
        with tempfile.TemporaryDirectory() as tmp:
            payloads, notes = load(Path(tmp), [_BAKED_ASSET_ID])
        self.assertEqual(payloads, {})
        self.assertEqual(len(notes), 1)
        self.assertIn(_BAKED_ASSET_ID, notes[0])
        self.assertIn("geometry-only", notes[0])

    def test_load_asset_payloads_skips_corrupt_files_with_notes(self) -> None:
        load = _figma_assets().load_asset_payloads
        with tempfile.TemporaryDirectory() as tmp:
            twin = Path(tmp) / _BAKED_TWIN_REL
            twin.parent.mkdir(parents=True)
            twin.write_bytes(b"not a png at all")
            payloads, notes = load(Path(tmp), [_BAKED_ASSET_ID])
        self.assertEqual(payloads, {})
        self.assertEqual(len(notes), 1)
        self.assertIn("failed to decode", notes[0])

    def test_load_asset_payloads_rejects_path_traversal(self) -> None:
        load = _figma_assets().load_asset_payloads
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as ctx:
                load(Path(tmp), ["../escape.png"])
        self.assertIn("outside the assets directory", str(ctx.exception))


class ImagePayloadRegistryTests(unittest.TestCase):
    def test_registered_payloads_resolve_into_image_draws(self) -> None:
        ctx = _build_ctx()
        from luvatrix.app import SceneFrame

        payload = _figma_assets().decode_png_rgba(_png(2, 1, [_rgba_row((1, 2, 3, 4), (5, 6, 7, 8))]))
        ctx.register_image_payloads({"a.png": payload})
        with SceneFrame(ctx, clear=(0, 0, 0, 255)) as frame:
            frame.image("a.png", x=0.0, y=0.0, width=2.0, height=1.0)
        nodes = _latest_image_nodes(ctx)
        self.assertEqual([node.image_id for node in nodes], ["a.png"])
        # opacity 1.0 aliases the registered buffer (no clone, per the
        # payload-ownership note) and the node carries real pixels.
        self.assertIs(nodes[0].rgba, payload)

    def test_unregistered_assets_stay_geometry_only(self) -> None:
        ctx = _build_ctx()
        from luvatrix.app import SceneFrame

        with SceneFrame(ctx, clear=(0, 0, 0, 255)) as frame:
            frame.image("missing.png", x=0.0, y=0.0, width=2.0, height=1.0)
        nodes = _latest_image_nodes(ctx)
        self.assertIsNone(nodes[0].rgba, "unloaded assets stay geometry-only and targets skip them")

    def test_explicit_rgba_wins_over_the_registry(self) -> None:
        ctx = _build_ctx()
        from luvatrix.app import SceneFrame

        registered = _figma_assets().decode_png_rgba(_png(1, 1, [_rgba_row((9, 9, 9, 9))]))
        explicit = _figma_assets().decode_png_rgba(_png(1, 1, [_rgba_row((1, 1, 1, 1))]))
        ctx.register_image_payloads({"a.png": registered})
        with SceneFrame(ctx, clear=(0, 0, 0, 255)) as frame:
            frame.image("a.png", x=0.0, y=0.0, width=1.0, height=1.0, rgba=explicit)
        nodes = _latest_image_nodes(ctx)
        self.assertIs(nodes[0].rgba, explicit)

    def test_register_rejects_mis_shaped_payloads_with_actionable_errors(self) -> None:
        import numpy as np

        ctx = _build_ctx()
        with self.assertRaises(ValueError) as caught:
            ctx.register_image_payloads({"a.png": np.zeros((4, 4, 3), dtype=np.uint8)})
        self.assertIn("HxWx4", str(caught.exception))
        self.assertIn("a.png", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            ctx.register_image_payloads({"": _figma_assets().decode_png_rgba(_png(1, 1, [_rgba_row((1, 1, 1, 1))]))})
        self.assertIn("non-empty", str(caught.exception))


class BakedFallbackHandSeamTests(unittest.TestCase):
    """End-to-end: PNG twin → decoder → registry → generated draw paints it."""

    def _load_app_main(self):
        spec = importlib.util.spec_from_file_location("assistant_native_assets_seam_test", EXAMPLE_DIR / "app_main.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.addCleanup(self._unload_generated)
        return module

    def _unload_generated(self) -> None:
        for name in [name for name in sys.modules if name == "generated" or name.startswith("generated.")]:
            del sys.modules[name]
        while str(EXAMPLE_DIR) in sys.path:
            sys.path.remove(str(EXAMPLE_DIR))
        import importlib

        importlib.invalidate_caches()

    def test_seam_registers_baked_twin_payloads_into_generated_draws(self) -> None:
        module = self._load_app_main()
        ctx = _build_ctx()
        rows = [_rgba_row((38, 43, 39, 255), (200, 100, 50, 128))]
        with tempfile.TemporaryDirectory() as tmp:
            twin = Path(tmp) / _BAKED_TWIN_REL
            twin.parent.mkdir(parents=True)
            twin.write_bytes(_png(2, 1, rows))
            module._register_image_payloads(ctx, Path(tmp))
        app = module.create()
        app.init(ctx)
        app.loop(ctx, 1.0 / 60.0)
        baked = [node for node in _latest_image_nodes(ctx) if node.image_id == _BAKED_ASSET_ID]
        self.assertEqual(len(baked), 1)
        self.assertIsNotNone(baked[0].rgba, "the baked fallback vector must paint real pixels when its twin exists")
        self.assertEqual(tuple(baked[0].rgba.shape), (1, 2, 4))

    def test_seam_without_assets_keeps_draws_geometry_only(self) -> None:
        module = self._load_app_main()
        ctx = _build_ctx()
        with tempfile.TemporaryDirectory() as tmp:
            module._register_image_payloads(ctx, Path(tmp))
        app = module.create()
        app.init(ctx)
        app.loop(ctx, 1.0 / 60.0)
        images = _latest_image_nodes(ctx)
        self.assertTrue(images)
        for node in images:
            self.assertIsNone(node.rgba, "without asset twins every image stays geometry-only")


if __name__ == "__main__":
    unittest.main()