"""Export baked fallback assets for a Figma frame via the REST image endpoint.

NATIVE-04 store-side asset pipeline. Computes the fallback bake list —
every vector the native paint surface cannot express that the #411 icon
manifest does not already carry — with
``luvatrix_core.core.figma_codegen.compute_bake_assets``, then exports
each node through the Figma REST images endpoint: SVG first, plus a
PNG@2x raster twin (the #411 export conventions). Outputs land in an
``--out`` directory outside the repo (store-side): the baked assets
under their emitted asset ids plus a deterministic ``manifest.json``
mapping node id -> {svg, raster}.

Token boundary: the read-only Figma token is read from the
``FIGMA_TOKEN`` environment variable only. It is never accepted as a
command-line argument, never written to any output file, and never
logged; it travels exclusively in the ``X-FIGMA-TOKEN`` request header.

Usage:
    FIGMA_TOKEN=... uv run python tools/figma_export.py \
        --document path/to/snapshot.json --frame-id 6492:42089 \
        --file-key <figma-file-key> --out /path/to/baked-assets \
        [--assets path/to/icon-manifest.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from luvatrix_core.core.figma_assets import raster_twin_asset_id
from luvatrix_core.core.figma_codegen import compute_bake_assets
from luvatrix_core.core.figma_document import parse_figma_document

__all__ = [
    "bake_export_plan",
    "export_bake_assets",
    "main",
]

_API_ROOT = "https://api.figma.com/v1"
_TOKEN_ENV = "FIGMA_TOKEN"

Transport = Callable[..., bytes]


def bake_export_plan(
    document_data: Mapping[str, Any],
    *,
    frame_id: str,
    assets: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The bake list for a frame: node id -> emitted baked asset id."""
    document = parse_figma_document(document_data)
    return compute_bake_assets(document, frame_id=frame_id, assets=dict(assets or {}))


def _urllib_transport(method: str, url: str, *, headers: Mapping[str, str], data=None) -> bytes:
    request = Request(url, data=data, method=method)
    for key, value in headers.items():
        request.add_header(key, value)
    try:
        with urlopen(request, timeout=60) as response:
            return response.read()
    except HTTPError as exc:
        raise RuntimeError(f"Figma REST request failed: HTTP {exc.code} for {url}") from exc
    except URLError as exc:
        raise RuntimeError(f"Figma REST request failed: {exc.reason} for {url}") from exc


def _api_images_url(file_key: str, node_ids: list[str], *, fmt: str, scale: int | None = None) -> str:
    params: dict[str, Any] = {"ids": ",".join(node_ids), "format": fmt}
    if scale is not None:
        params["scale"] = scale
    return f"{_API_ROOT}/images/{file_key}?{urlencode(params)}"


def _image_urls(
    file_key: str,
    node_ids: list[str],
    *,
    fmt: str,
    scale: int | None,
    token: str,
    transport,
) -> dict[str, str]:
    url = _api_images_url(file_key, sorted(node_ids), fmt=fmt, scale=scale)
    raw = transport("GET", url, headers={"X-FIGMA-TOKEN": token})
    payload = json.loads(raw.decode("utf-8"))
    images = payload.get("images")
    if not isinstance(images, dict):
        raise RuntimeError(f"Figma images endpoint returned no image map for format `{fmt}`")
    missing = [node_id for node_id in sorted(node_ids) if not images.get(node_id)]
    if missing:
        raise RuntimeError(f"Figma images endpoint returned no URL for: {', '.join(missing)}")
    return {node_id: str(images[node_id]) for node_id in sorted(node_ids)}


def _raster_twin(asset_id: str) -> str:
    # Shared naming rule (luvatrix_core.core.figma_assets) keeps the
    # exported twins and the emitted asset ids byte-compatible.
    return raster_twin_asset_id(asset_id)


def export_bake_assets(
    document_data: Mapping[str, Any],
    *,
    frame_id: str,
    file_key: str,
    out_dir: str | Path,
    token: str,
    assets: Mapping[str, str] | None = None,
    transport: Transport | None = None,
) -> dict[str, dict[str, str]]:
    """Export the bake list as SVG + PNG@2x twins into ``out_dir``.

    Returns (and writes as ``manifest.json``) the mapping
    ``node_id -> {"svg": asset_id, "raster": raster_asset_id}``. Nothing
    is written until every byte is in hand, so a failed request leaves
    no partial outputs. The token is never written anywhere.
    """
    if not token:
        raise SystemExit(
            f"{_TOKEN_ENV} is not set; the export needs the read-only Figma token "
            f"(environment only — it is never accepted as an argument)"
        )
    send = transport if transport is not None else _urllib_transport
    plan = bake_export_plan(document_data, frame_id=frame_id, assets=assets)
    if not plan:
        return {}
    node_ids = sorted(plan)
    svg_urls = _image_urls(file_key, node_ids, fmt="svg", scale=None, token=token, transport=send)
    png_urls = _image_urls(file_key, node_ids, fmt="png", scale=2, token=token, transport=send)

    manifest: dict[str, dict[str, str]] = {}
    payloads: list[tuple[Path, bytes]] = []
    out_root = Path(out_dir)
    for node_id in node_ids:
        asset_id = plan[node_id]
        raster_id = _raster_twin(asset_id)
        svg_bytes = send("GET", svg_urls[node_id], headers={"X-FIGMA-TOKEN": token})
        png_bytes = send("GET", png_urls[node_id], headers={"X-FIGMA-TOKEN": token})
        payloads.append((out_root / asset_id, svg_bytes))
        payloads.append((out_root / raster_id, png_bytes))
        manifest[node_id] = {"svg": asset_id, "raster": raster_id}

    for target, blob in payloads:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
    manifest_text = json.dumps(
        {
            "svg": {node_id: entry["svg"] for node_id, entry in sorted(manifest.items())},
            "raster": {node_id: entry["raster"] for node_id, entry in sorted(manifest.items())},
        },
        indent=1,
        sort_keys=True,
    )
    (out_root / "manifest.json").write_text(manifest_text + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    import os

    parser = argparse.ArgumentParser(description="Export baked fallback assets for a Figma frame.")
    parser.add_argument("--document", required=True, help="Path to the Figma REST document snapshot JSON.")
    parser.add_argument("--frame-id", required=True, help="Figma node id of the frame to bake.")
    parser.add_argument("--file-key", required=True, help="Figma file key for the REST images endpoint.")
    parser.add_argument("--out", required=True, help="Output directory (store-side; never inside the repo).")
    parser.add_argument(
        "--assets",
        default=None,
        help="Optional #411 icon manifest JSON (node id -> asset id) to exclude already-carried assets.",
    )
    args = parser.parse_args(argv)

    document_data = json.loads(Path(args.document).read_text(encoding="utf-8"))
    assets: dict[str, str] | None = None
    if args.assets:
        assets = dict(json.loads(Path(args.assets).read_text(encoding="utf-8")))
    token = os.environ.get(_TOKEN_ENV, "")
    manifest = export_bake_assets(
        document_data,
        frame_id=args.frame_id,
        file_key=args.file_key,
        out_dir=args.out,
        token=token,
        assets=assets,
    )
    if not manifest:
        print("bake list is empty; nothing to export")
        return 0
    print(f"exported {len(manifest)} baked asset(s) to {args.out}")
    for node_id, entry in sorted(manifest.items()):
        print(f"  {node_id}: {entry['svg']} + {entry['raster']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())