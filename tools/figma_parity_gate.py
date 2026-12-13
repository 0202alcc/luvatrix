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
        --reference path/to/reference.png [--assets assets.json] \
        [--engine cpu|rust] [--max-mae 2.1197]

The fold-back engine-pair differential (RUST-09) replaces the reference
comparison with two engine lanes and gates the pairwise MAE:

    uv run python tools/figma_parity_gate.py \
        --document path/to/file.json --frame-id 2388:41817 \
        --differential rust,cpu [--max-mae 1.75]

``--engine rust`` renders the mapped scene through the PyO3 bridge
(``luvatrix_core._runtime_bridge``, headless wgpu — Metal on the M1 lane,
lavapipe on the CI lane) instead of the CPU rasterizer; the metrics and
evidence stay numeric/text only. ``--max-mae`` fails the run (nonzero
exit, metrics printed) when the MAE exceeds the threshold, so CI can
gate a lane on a fixed numeric floor.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Sequence


class RustRenderResult(NamedTuple):
    """Numeric/text evidence from one rust-engine render."""

    rgba: Any
    adapter: str
    checksum: int
    presents: int
    skipped_nodes: tuple[str, ...] = ()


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


def split_renderable_nodes(frame: Any, *, strokes_supported: bool) -> tuple[Any, tuple[str, ...]]:
    """Conditionally substitute strokes the runtime cannot draw.

    The rust runtime's stroke capability decides: on a stroke-capable build
    the frame passes through untouched so the gate COMPARES drawn strokes;
    on a fill-only build each stroked node keeps its fill, loses only the
    stroke, and is recorded as skipped evidence — fail-closed, never a
    silent drop and never an UnsupportedNode present.
    """
    from dataclasses import replace

    from luvatrix_core.core.scene_graph import CircleNode, RoundedRectNode

    if strokes_supported:
        return frame, ()
    skipped: list[str] = []
    renderable: list[Any] = []
    for node in frame.nodes:
        if isinstance(node, (RoundedRectNode, CircleNode)) and float(node.stroke_width) > 0.0:
            skipped.append(f"{type(node).__name__}(stroke)")
            renderable.append(replace(node, stroke_width=0.0))
            continue
        renderable.append(node)
    if skipped:
        frame = replace(frame, nodes=tuple(renderable))
    return frame, tuple(skipped)


def render_frame_rust(frame: Any) -> RustRenderResult:
    """Render one SceneFrame through the PyO3 bridge (headless wgpu).

    The same frame the CPU engine rasterizes goes through scene v0 and one
    GPU present; payload-backed image assets sync into the bridge's asset
    table (bytes never leave it) and payload-less image nodes stay
    geometry-only and are dropped from the emitted document — the
    ``RustSceneTarget`` contract. Fonts resolve through
    ``LUVATRIX_FONT_DIRS`` (the FFL boundary).

    Strokes are conditional on the runtime's advertised capability
    (``supports_stroke_shapes``): a stroke-capable build draws them and the
    gate compares them; a fill-only build gets the zeroing substitution
    with skipped-node evidence via :func:`split_renderable_nodes`.
    """
    import numpy as np

    try:
        import luvatrix_core._runtime_bridge as _bridge
    except ImportError as exc:  # pragma: no cover - depends on build state
        raise RuntimeError(
            "the rust engine requires the optional luvatrix_core._runtime_bridge "
            "extension; build it with: LUVATRIX_BUILD_RUST=1 uv run "
            "--with setuptools-rust python setup.py build_ext --inplace"
        ) from exc

    from luvatrix_core.core.scene_format import document_to_dict
    from luvatrix_core.core.scene_graph import ImageNode

    display_width = max(1, int(frame.display_width))
    display_height = max(1, int(frame.display_height))
    renderer = _bridge.SceneRenderer(display_width, display_height)
    renderer.configure_fonts_from_env()

    # Capability probe: an older bridge without the method reports no
    # stroke support, keeping the fail-closed substitution.
    capability = getattr(renderer, "supports_stroke_shapes", None)
    strokes_supported = bool(capability()) if callable(capability) else False
    frame, skipped = split_renderable_nodes(frame, strokes_supported=strokes_supported)

    # Bridge asset ids are opaque keys (fail-closed validation); manifest
    # values can be paths, so remap each distinct id to a synthetic key and
    # rewrite the emitted document to match.
    id_remap: dict[str, str] = {}
    for node in frame.nodes:
        if not isinstance(node, ImageNode) or node.rgba is None:
            continue
        view = np.ascontiguousarray(node.rgba)
        if view.dtype != np.uint8 or view.ndim != 3 or int(view.shape[2]) != 4:
            continue
        height, width = int(view.shape[0]), int(view.shape[1])
        if node.image_id not in id_remap:
            id_remap[node.image_id] = f"gate-asset-{len(id_remap)}"
        renderer.set_asset(id_remap[node.image_id], width, height, view.tobytes())

    payload = document_to_dict(frame)
    if any(isinstance(node, ImageNode) for node in frame.nodes):
        kept: list[Any] = []
        for node in payload["frame"]["nodes"]:
            if node.get("type") != "image":
                kept.append(node)
                continue
            remapped = id_remap.get(node.get("image_id"))
            if remapped is None:
                continue
            node["image_id"] = remapped
            kept.append(node)
        payload["frame"]["nodes"] = kept
    renderer.present_document(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False))
    raw = renderer.frame_rgba()
    rgba = np.frombuffer(raw, dtype=np.uint8).reshape(display_height, display_width, 4)
    return RustRenderResult(
        rgba=rgba,
        adapter=str(renderer.adapter_name()),
        checksum=int(renderer.checksum()),
        presents=1,
        skipped_nodes=skipped,
    )


def render_frame_metal(frame: Any) -> Any:
    """Render one SceneFrame through the #416 ctypes-Metal backend (macOS).

    The fold-back differential's metal lane: both render paths share the
    tree, so the gate can measure rust-vs-metal on any macOS host with a
    GPU. Fail-closed everywhere the lane cannot produce pixels: the #416
    present path is windowed and its drawable readback
    (``_log_drawable_checksum`` in ``metal_scene_target``) returns a
    digest, not pixels, so wiring the pixel-returning readback needs the
    #416 lane's surface plus a macOS host — the gate refuses to report
    unverifiable evidence instead of skipping silently.
    """
    raise RuntimeError(
        "the metal engine lane requires the #416 ctypes-Metal backend on macOS "
        "with a pixel-returning drawable readback (the existing checksum "
        "readback is digest-only); wire it on a macos host to run the "
        "rust-vs-metal differential band"
    )


def run_differential_gate(
    document: Mapping[str, Any],
    frame_id: str,
    *,
    engines: Sequence[str] = ("rust", "cpu"),
    assets: Mapping[str, str] | None = None,
    asset_loader: Callable[[str], Any] | None = None,
    tolerance: int = 8,
) -> dict[str, Any]:
    """Render one frame through two engine lanes and diff them against each other.

    The fold-back engine-pair differential (deferred from RUST-08's row):
    the same mapped frame renders through both lanes and the pairwise
    metrics carry the band. ``engines`` names any two registered lanes —
    ``cpu`` (the rasterizer) and ``rust`` (the PyO3 bridge, headless wgpu)
    run on the Linux CI lane and pin the differential band on in-repo
    fixtures; ``metal`` routes through :func:`render_frame_metal` and
    fails closed where it cannot produce pixels. Evidence is
    numeric/text only.
    """
    if len(engines) != 2:
        raise ValueError(
            f"the differential takes exactly two engines, got {list(engines)!r}"
        )
    for engine in engines:
        if engine not in ("cpu", "rust", "metal"):
            raise ValueError(
                f"unknown engine {engine!r}: expected 'cpu', 'rust', or 'metal'"
            )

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

    def render_lane(engine: str) -> Any:
        if engine == "rust":
            return render_frame_rust(frame)
        if engine == "cpu":
            return rasterize_scene_frame(frame)
        return render_frame_metal(frame)

    per_engine: dict[str, Any] = {}
    renders: list[Any] = []
    skipped_nodes: list[str] = []
    for engine in engines:
        output = render_lane(engine)
        if engine == "rust":
            per_engine[engine] = {
                "engine": "rust",
                "adapter": output.adapter,
                "checksum": output.checksum,
            }
            if not skipped_nodes:
                skipped_nodes = list(output.skipped_nodes)
            output = output.rgba
        elif engine == "cpu":
            per_engine[engine] = {"engine": "cpu"}
        else:
            per_engine[engine] = {"engine": engine}
        renders.append(output)

    metrics = compare_frames(
        renders[0],
        renders[1],
        text_boxes=mapping.text_boxes,
        tolerance=tolerance,
    )
    return {
        "frame_id": frame_id,
        "differential": True,
        "engines": list(engines),
        "metrics": metrics,
        "scene_stats": asdict(mapping.stats),
        "warnings": list(mapping.warnings),
        "skipped_nodes": skipped_nodes,
        "per_engine": per_engine,
    }


def run_parity_gate(
    document: Mapping[str, Any],
    frame_id: str,
    reference_rgba: Any,
    *,
    assets: Mapping[str, str] | None = None,
    asset_loader: Callable[[str], Any] | None = None,
    tolerance: int = 8,
    engine: str = "cpu",
) -> dict[str, Any]:
    """Map + render a frame and diff it against the reference pixels.

    ``asset_loader`` decodes manifest asset ids into HxWx4 uint8 arrays so
    ImageNode icons/logos actually paint in the CPU raster; without a
    loader, unmanifested/unloaded assets are skipped.

    ``engine`` picks the render lane: ``cpu`` (the rasterizer, default) or
    ``rust`` (the PyO3 bridge, headless wgpu — the M1 Metal lane / CI
    lavapipe). Both lanes render the same mapped frame and report the
    same numeric metrics; the rust lane adds adapter/checksum evidence.
    """
    if engine not in ("cpu", "rust"):
        raise ValueError(f"unknown engine {engine!r}: expected 'cpu' or 'rust'")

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
    if engine == "rust":
        rust = render_frame_rust(frame)
        render = rust.rgba
        evidence = {
            "engine": "rust",
            "adapter": rust.adapter,
            "checksum": rust.checksum,
            "skipped_nodes": list(rust.skipped_nodes),
        }
    else:
        render = rasterize_scene_frame(frame)
        evidence = {"engine": "cpu"}
    metrics = compare_frames(render, reference_rgba, text_boxes=mapping.text_boxes, tolerance=tolerance)
    return {
        "frame_id": frame_id,
        "metrics": metrics,
        "scene_stats": asdict(mapping.stats),
        "warnings": list(mapping.warnings),
        **evidence,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Figma mapping parity gate (numeric metrics only)")
    parser.add_argument("--document", required=True, help="path to the Figma REST document JSON")
    parser.add_argument("--frame-id", required=True, help="node id of the frame to render")
    parser.add_argument(
        "--reference",
        default=None,
        help="path to the reference PNG (required without --differential)",
    )
    parser.add_argument("--assets", help="optional JSON map of node id -> image asset path")
    parser.add_argument("--assets-dir", help="optional directory resolving relative asset paths for raster painting")
    parser.add_argument("--tolerance", type=int, default=8)
    parser.add_argument(
        "--engine",
        choices=["cpu", "rust"],
        default="cpu",
        help="render lane: cpu rasterizer (default) or the rust bridge (headless wgpu).",
    )
    parser.add_argument(
        "--differential",
        default=None,
        help=(
            "engine-pair differential (fold-back): render the frame through two "
            "engines and gate the pairwise MAE, e.g. --differential rust,cpu. "
            "Replaces the reference comparison; --max-mae carries the band."
        ),
    )
    parser.add_argument(
        "--max-mae",
        type=float,
        default=None,
        help="fail the run (nonzero exit, metrics printed) when mae exceeds this threshold.",
    )
    args = parser.parse_args(argv)

    import numpy as np

    document = json.loads(Path(args.document).read_text(encoding="utf-8"))
    assets = json.loads(Path(args.assets).read_text(encoding="utf-8")) if args.assets else None
    assets_dir = Path(args.assets_dir) if args.assets_dir else None

    def asset_loader(asset: str):
        from PIL import Image

        path = Path(asset)
        if not path.is_absolute() and assets_dir is not None:
            path = assets_dir / path
        return load_asset_rgba(path)

    if args.differential is not None:
        engines = [engine.strip() for engine in args.differential.split(",") if engine.strip()]
        if not args.reference and not engines:
            parser.error("--differential takes a comma-separated engine pair")
        result = run_differential_gate(
            document,
            args.frame_id,
            engines=engines,
            assets=assets,
            asset_loader=asset_loader if args.assets_dir else None,
            tolerance=args.tolerance,
        )
    else:
        if not args.reference:
            parser.error("--reference is required without --differential")
        from PIL import Image

        reference = np.asarray(Image.open(args.reference).convert("RGBA"))
        result = run_parity_gate(
            document,
            args.frame_id,
            reference,
            assets=assets,
            asset_loader=asset_loader if args.assets_dir else None,
            tolerance=args.tolerance,
            engine=args.engine,
        )
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    if args.max_mae is not None and result["metrics"]["mae"] > float(args.max_mae):
        sys.stderr.write(
            f"parity gate failed: mae {result['metrics']['mae']:.4f} exceeds "
            f"--max-mae {float(args.max_mae):.4f}\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())