"""Baked fallback image payloads: stdlib PNG decoding and asset loading.

The baked fallback assets are SVG-first with PNG@2x raster twins
(``tools/figma_export.py``), and the native paint surface paints an image
only when the draw carries an HxWx4 uint8 rgba payload
(``SceneFrame.image(rgba=...)`` — a node without a payload is geometry-only
and targets skip it). This module supplies that payload path with **zero
new dependencies**: a pure-stdlib PNG decoder (zlib + struct) returning
numpy HxWx4 uint8 arrays (numpy is a base dependency), the shared
``raster_twin_asset_id`` naming rule (the export tool writes the twins this
loader reads), and a directory loader that pairs emitted asset ids with
their payload files. Pillow and torch stay out of the required path.

Error contract: :func:`decode_png_rgba` rejects unsupported variants with
actionable errors (what to re-export and why); the loader degrades
instead — a missing or corrupt file skips with a note, matching the
established "targets skip unloaded assets" model, while path traversal
and non-asset ids reject outright.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path, PurePosixPath
from typing import Iterable

import numpy as np

__all__ = [
    "decode_png_rgba",
    "load_asset_payloads",
    "raster_twin_asset_id",
]

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {2: 3, 6: 4}
_COLOR_TYPE_NAMES = {0: "grayscale", 3: "palette-indexed", 4: "grayscale+alpha"}
_MAX_DIMENSION = 32768


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def raster_twin_asset_id(asset_id: str) -> str:
    """The PNG@2x raster-twin asset id for an SVG-first asset id.

    Single source of the twin naming shared with ``tools/figma_export.py``
    (the export writes ``<id>@2x.png`` twins; the loader reads them), so
    emitted references and exported payloads resolve byte-for-byte.
    """
    if not asset_id.endswith(".svg"):
        raise ValueError(f"baked asset id is not SVG-first: {asset_id}")
    return asset_id[: -len(".svg")] + "@2x.png"


def _read_chunk(data: bytes, offset: int) -> tuple[bytes, bytes, int]:
    """Read one chunk at ``offset``; return (kind, payload, next offset)."""
    if offset + 8 > len(data):
        raise ValueError("corrupt PNG: truncated chunk header; re-export the asset")
    (length,) = struct.unpack_from(">I", data, offset)
    kind = data[offset + 4 : offset + 8]
    chunk_end = offset + 8 + length + 4
    if chunk_end > len(data):
        raise ValueError("corrupt PNG: truncated chunk; re-export the asset")
    payload = data[offset + 8 : offset + 8 + length]
    (crc,) = struct.unpack_from(">I", data, offset + 8 + length)
    if zlib.crc32(kind + payload) & 0xFFFFFFFF != crc:
        raise ValueError(
            f"corrupt PNG: CRC mismatch on `{kind.decode('ascii', 'replace')}` chunk; re-export the asset"
        )
    return kind, payload, chunk_end


def _read_chunks(data: bytes) -> tuple[tuple[int, int, int, int, int, int, int], bytes]:
    """Walk PNG chunks; return the IHDR fields and the concatenated IDAT bytes."""
    if not data.startswith(_PNG_SIGNATURE):
        raise ValueError("not a PNG file (bad signature); re-export the asset as an 8-bit RGBA PNG")
    offset = len(_PNG_SIGNATURE)
    header: tuple[int, int, int, int, int, int, int] | None = None
    idat = bytearray()
    seen_iend = False
    while offset < len(data):
        kind, payload, offset = _read_chunk(data, offset)
        if kind == b"IHDR":
            if len(payload) != 13:
                raise ValueError("corrupt PNG: bad IHDR chunk; re-export the asset")
            header = struct.unpack(">IIBBBBB", payload)
        elif kind == b"IDAT":
            idat += payload
        elif kind == b"IEND":
            seen_iend = True
            break
    if header is None:
        raise ValueError("corrupt PNG: missing IHDR chunk; re-export the asset")
    if not idat:
        raise ValueError("corrupt PNG: no IDAT pixel data; re-export the asset")
    if not seen_iend:
        raise ValueError("corrupt PNG: stream ended before IEND; re-export the asset")
    return header, bytes(idat)


def _filter_sub(line: bytes, row: bytearray, prior: bytes, bpp: int) -> None:
    for index in range(len(line)):
        left = row[index - bpp] if index >= bpp else 0
        row[index] = (line[index] + left) & 0xFF


def _filter_up(line: bytes, row: bytearray, prior: bytes, bpp: int) -> None:
    for index in range(len(line)):
        row[index] = (line[index] + prior[index]) & 0xFF


def _filter_average(line: bytes, row: bytearray, prior: bytes, bpp: int) -> None:
    for index in range(len(line)):
        left = row[index - bpp] if index >= bpp else 0
        row[index] = (line[index] + ((left + prior[index]) // 2)) & 0xFF


def _filter_paeth(line: bytes, row: bytearray, prior: bytes, bpp: int) -> None:
    for index in range(len(line)):
        left = row[index - bpp] if index >= bpp else 0
        up_left = prior[index - bpp] if index >= bpp else 0
        row[index] = (line[index] + _paeth(left, prior[index], up_left)) & 0xFF


_FILTERS = {1: _filter_sub, 2: _filter_up, 3: _filter_average, 4: _filter_paeth}


def _reconstruct_scanline(filter_type: int, line: bytes, row: bytearray, prior: bytes, bpp: int) -> None:
    """Invert one PNG scanline filter in place into ``row`` (types 0-4)."""
    if filter_type == 0:
        row[:] = line
        return
    handler = _FILTERS.get(filter_type)
    if handler is None:
        raise ValueError(f"corrupt PNG: unknown row filter {filter_type}; re-export the asset")
    handler(line, row, prior, bpp)


def _unfilter(raw: bytes, width: int, height: int, channels: int) -> np.ndarray:
    """Invert PNG scanline filters (types 0-4) into an HxWx4 uint8 array."""
    bpp = channels
    stride = width * channels
    pixels = np.zeros((height, width, 4), dtype=np.uint8)
    if channels == 3:
        pixels[:, :, 3] = 255  # truecolor RGB gains an opaque alpha channel
    prior = bytearray(stride)
    for y in range(height):
        base = y * (stride + 1)
        row = bytearray(stride)
        _reconstruct_scanline(raw[base], raw[base + 1 : base + 1 + stride], row, prior, bpp)
        prior = row
        pixels[y, :, :channels] = np.frombuffer(bytes(row), dtype=np.uint8).reshape(width, channels)
    return pixels


def decode_png_rgba(data: bytes) -> np.ndarray:
    """Decode a PNG into an HxWx4 uint8 rgba payload.

    Supported: 8-bit, non-interlaced, truecolor RGB (color type 2) and
    RGBA (color type 6); RGB gains an opaque alpha channel. Everything
    else — other bit depths, grayscale, palette, interlacing, corrupt
    or truncated streams — rejects with an actionable message naming
    what to re-export.
    """
    (width, height, bit_depth, color_type, _compression, _filter_method, interlace), idat = _read_chunks(data)
    if bit_depth != 8:
        raise ValueError(
            f"unsupported PNG bit depth {bit_depth}: baked fallback assets decode 8-bit PNGs only; "
            f"re-export the asset at 8 bits"
        )
    if color_type not in _CHANNELS:
        raise ValueError(
            f"unsupported PNG color type {color_type} ({_COLOR_TYPE_NAMES.get(color_type, 'unknown')}): "
            f"decode 8-bit truecolor RGB or RGBA only; re-export the asset as RGB or RGBA"
        )
    if interlace != 0:
        raise ValueError("interlaced PNGs are not supported (Adam7); re-export the asset non-interlaced")
    if width < 1 or height < 1 or width > _MAX_DIMENSION or height > _MAX_DIMENSION:
        raise ValueError(f"unsupported PNG dimensions {width}x{height}; re-export the asset")
    channels = _CHANNELS[color_type]
    expected = (width * channels + 1) * height
    try:
        raw = zlib.decompress(idat)
    except zlib.error as exc:
        raise ValueError(f"truncated or corrupt PNG pixel data (zlib: {exc}); re-export the asset") from exc
    if len(raw) != expected:
        raise ValueError(
            f"truncated PNG pixel data: expected {expected} bytes, got {len(raw)}; re-export the asset"
        )
    return _unfilter(raw, width, height, channels)


def load_asset_payloads(
    assets_dir: str | Path,
    asset_ids: Iterable[str],
) -> tuple[dict[str, np.ndarray], tuple[str, ...]]:
    """Pair emitted asset ids with PNG payload files under ``assets_dir``.

    SVG-first ids resolve their PNG@2x raster twins
    (:func:`raster_twin_asset_id`); native PNG ids load directly. A
    missing file skips with a geometry-only note and a present-but-corrupt
    file skips with the decode error (targets skip unloaded assets by
    design, so the run stays honest); ids that would escape the assets
    directory reject. Returns ``(payloads, notes)`` with deterministic
    (sorted) order.
    """
    root = Path(assets_dir)
    payloads: dict[str, np.ndarray] = {}
    notes: list[str] = []
    for asset_id in sorted(set(asset_ids)):
        posix = PurePosixPath(asset_id)
        if posix.is_absolute() or ".." in posix.parts:
            raise ValueError(f"asset id `{asset_id}` resolves outside the assets directory")
        relative = raster_twin_asset_id(asset_id) if asset_id.endswith(".svg") else asset_id
        path = root / Path(relative)
        if not path.is_file():
            notes.append(f"asset `{asset_id}` has no payload file at `{relative}`; image draw stays geometry-only")
            continue
        try:
            payloads[asset_id] = decode_png_rgba(path.read_bytes())
        except ValueError as exc:
            notes.append(f"asset `{asset_id}` failed to decode ({exc}); image draw stays geometry-only")
    return payloads, tuple(notes)