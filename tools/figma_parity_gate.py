"""Numeric parity gate for the Figma mapping renderer.

Renders a frame from a Figma REST document through the figma scene
mapping and the CPU rasterizer, then compares the pixels against a
reference image with numeric metrics only — no image artifacts are
produced or inspected. Metrics:

- ``mae``: mean absolute per-channel difference (0-255 scale).
- ``mismatch_rate``: share of pixels with any channel differing by more
  than ``tolerance``.
- ``mismatch_rate_text`` / ``mismatch_rate_non_text``: the same share
  inside and outside the mapped text boxes, so text anti-aliasing
  residue can be judged separately from structure drift.
- ``max_abs_diff``: worst per-channel difference.

The parity floor convention: structure (fills, radii, strokes, shadows,
assets) must keep ``mismatch_rate_non_text`` at ~0; residual differences
should be confined to text boxes at glyph anti-aliasing edges.

Usage:
    uv run python tools/figma_parity_gate.py \
        --document path/to/file.json --frame-id 2388:41817 \
        --reference path/to/reference.png [--assets assets.json]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence


def compare_frames(
    render: Any,
    reference: Any,
    *,
    text_boxes: Sequence[tuple[float, float, float, float]] = (),
    tolerance: int = 8,
) -> dict[str, float | int]:
    """Numeric diff between two HxWx4 uint8 renders (alpha ignored)."""
    import numpy as np

    render_rgb = np.asarray(render)[..., :3].astype(np.int16)
    reference_rgb = np.asarray(reference)[..., :3].astype(np.int16)
    if render_rgb.shape != reference_rgb.shape:
        raise ValueError(
            f"render/reference size mismatch: {render_rgb.shape[:2]} vs {reference_rgb.shape[:2]}"
        )
    diff = np.abs(render_rgb - reference_rgb)
    channel_max = diff.max(axis=2)
    mismatch = channel_max > tolerance
    height, width, _channels = render_rgb.shape
    total = float(height * width)

    text_mask = np.zeros((height, width), dtype=bool)
    for box_x, box_y, box_w, box_h in text_boxes:
        x0 = max(0, int(math.floor(box_x)))
        y0 = max(0, int(math.floor(box_y)))
        x1 = min(width, int(math.ceil(box_x + box_w)))
        y1 = min(height, int(math.ceil(box_y + box_h)))
        if x1 > x0 and y1 > y0:
            text_mask[y0:y1, x0:x1] = True

    text_pixels = int(text_mask.sum())
    non_text_pixels = int(total) - text_pixels
    return {
        "mae": float(diff.mean()),
        "mismatch_rate": float(mismatch.sum() / total),
        "mismatch_rate_text": float(mismatch[text_mask].sum() / text_pixels) if text_pixels else 0.0,
        "mismatch_rate_non_text": float(mismatch[~text_mask].sum() / non_text_pixels) if non_text_pixels else 0.0,
        "max_abs_diff": int(diff.max()),
    }


def load_asset_rgba(path: str | Path) -> Any:
    """Decode an image asset into an HxWx4 uint8 array for the CPU raster."""
    import numpy as np
    from PIL import Image

    return np.asarray(Image.open(path).convert("RGBA"), dtype=np.uint8)


def run_parity_gate(
    document: Mapping[str, Any],
    frame_id: str,
    reference_rgba: Any,
    *,
    assets: Mapping[str, str] | None = None,
    asset_loader: Callable[[str], Any] | None = None,
    tolerance: int = 8,
) -> dict[str, Any]:
    """Map + rasterize a frame and diff it against the reference pixels.

    ``asset_loader`` decodes manifest asset ids into HxWx4 uint8 arrays so
    ImageNode icons/logos actually paint in the CPU raster; without a
    loader, unmanifested/unloaded assets are skipped.
    """
    from dataclasses import asdict, replace

    from luvatrix_core.core.figma_document import parse_figma_document
    from luvatrix_core.core.figma_scene import map_figma_frame_to_scene
    from luvatrix_core.core.scene_graph import ImageNode
    from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame

    parsed = parse_figma_document(document)
    root = parsed.find_by_id(frame_id)
    if root is None:
        raise ValueError(f"frame `{frame_id}` not found in document")
    mapping = map_figma_frame_to_scene(root, assets=assets)
    frame = mapping.frame
    if asset_loader is not None:
        loaded_nodes: list[Any] = []
        changed = False
        for node in frame.nodes:
            if isinstance(node, ImageNode) and node.rgba is None:
                loaded_nodes.append(replace(node, rgba=asset_loader(node.image_id)))
                changed = True
            else:
                loaded_nodes.append(node)
        if changed:
            frame = replace(frame, nodes=tuple(loaded_nodes))
    render = rasterize_scene_frame(frame)
    metrics = compare_frames(render, reference_rgba, text_boxes=mapping.text_boxes, tolerance=tolerance)
    return {
        "frame_id": frame_id,
        "metrics": metrics,
        "scene_stats": asdict(mapping.stats),
        "warnings": list(mapping.warnings),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Figma mapping parity gate (numeric metrics only)")
    parser.add_argument("--document", required=True, help="path to the Figma REST document JSON")
    parser.add_argument("--frame-id", required=True, help="node id of the frame to render")
    parser.add_argument("--reference", required=True, help="path to the reference PNG")
    parser.add_argument("--assets", help="optional JSON map of node id -> image asset path")
    parser.add_argument("--assets-dir", help="optional directory resolving relative asset paths for raster painting")
    parser.add_argument("--tolerance", type=int, default=8)
    args = parser.parse_args(argv)

    import numpy as np
    from PIL import Image

    document = json.loads(Path(args.document).read_text(encoding="utf-8"))
    reference = np.asarray(Image.open(args.reference).convert("RGBA"))
    assets = json.loads(Path(args.assets).read_text(encoding="utf-8")) if args.assets else None
    assets_dir = Path(args.assets_dir) if args.assets_dir else None

    def asset_loader(asset: str):
        path = Path(asset)
        if not path.is_absolute() and assets_dir is not None:
            path = assets_dir / path
        return load_asset_rgba(path)

    result = run_parity_gate(
        document,
        args.frame_id,
        reference,
        assets=assets,
        asset_loader=asset_loader if args.assets_dir else None,
        tolerance=args.tolerance,
    )
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())