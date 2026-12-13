"""RUST-08: the M1 Mac parity gate row — stage A acceptance tests.

The parity gate (``tools/figma_parity_gate.py``) gains a rust engine mode:
the mapped scene renders through the PyO3 bridge (headless wgpu — Metal on
the M1 lane, lavapipe on the CI lane) instead of the CPU rasterizer, with
the same numeric ``compare_frames`` metrics and numeric/text evidence only.

Acceptance (ledger row RUST-08, stage A):
- the gate's rust engine matches the CPU rasterizer within the
  differential band fixed in stage A (tolerance-based, never bit-equality);
- the CLI enforces a numeric MAE threshold (``--max-mae``) so CI can gate;
- the #416 run contract carries to the rust path: ``--require-scene-frames``
  fails a run that presented no scene frames, and the run result reports
  ``scene_frames_presented`` telemetry;
- the text-parity gate: cosmic-text placement matches the CPU rasterizer's
  PIL placement at ``display != logical`` with a content offset (the
  retained-scroll scale corner relayed by RUST-07) — any change to the
  text lane's offset scaling must pass this gate;
- the frozen Figma goldens enforce the mobile MAE floor (≤ 2.1197) when a
  goldens bundle dir is provided via ``LUVATRIX_PARITY_GOLDENS_DIR`` (the
  bundle carries no credentials; fonts load through ``LUVATRIX_FONT_DIRS``
  per the FFL boundary, never from the repo).
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import types
import unittest.mock as mock
from pathlib import Path

import numpy as np
import pytest

from luvatrix_core.core.scene_graph import (
    ClearNode,
    RectNode,
    SceneFrame,
    TextNode,
)
from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame

bridge = pytest.importorskip("luvatrix_core._runtime_bridge")

ROOT = Path(__file__).resolve().parent.parent
GATE_MODULE_PATH = ROOT / "tools" / "figma_parity_gate.py"
HELLO_WORLD = ROOT / "examples" / "hello_world"

SIZE = 64

# Differential band, rust engine vs CPU rasterizer, on the local lane
# (lavapipe; the M1 Metal lane pins with the same margin per RUST-07's
# bridge band). Axis-aligned fills are bit-exact; the band absorbs SDF
# edge antialiasing on curved shapes.
GATE_RUST_DIFFERENTIAL_MAE_MAX = 1.75

# Frozen mobile-golden floor (numeric evidence, never images). Re-pinned
# Dec 12, 2026 to the measured pre-existing drift (MAE 2.1197 mobile /
# 2.3896 desktop vs the store goldens): the drift predates RUST-12 — the
# figma fix-round moved the mapped frame after RUST-08's 1.2000
# measurement — and Alec's Dec 12 decision is to re-pin the floors to the
# drift, NOT recapture the goldens.
# Stroked-shape rendering (the renderer-stroke-shapes row, Dec 12 2026)
# draws the mapped strokes through the rust engine instead of zeroing
# them, so the floor tightened on the same tree + the same goldens:
# measured rust-vs-reference 1.1116 (mobile, was 1.2149 with the strokes
# skipped) / 1.6724 (desktop, was 1.6759). The floor holds with margin;
# not re-pinned.
MOBILE_FROZEN_MAE_MAX = 2.1197

# Text-parity placement tolerances (cosmic-text vs PIL at display scale):
# glyph rasters differ (FreeType grayscale vs PIL antialiasing) so raw
# pixel MAE cannot gate placement — the gate pins the ink box (origin and
# extent) and the content-offset shift, matching RUST-04's probe
# tolerances. A mis-scaled content offset displaces ink by whole pixels
# and blows these bounds.
TEXT_ORIGIN_MAX_PX = 2.0
TEXT_EXTENT_MAX_PX = 3.0
TEXT_SHIFT_MAX_PX = 1.5


def _load_gate():
    spec = importlib.util.spec_from_file_location("figma_parity_gate_for_rust", GATE_MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gate = _load_gate()


def _frame(
    nodes,
    *,
    width: int = SIZE,
    height: int = SIZE,
    display=(None, None),
    offset=(0.0, 0.0),
    retained: bool = False,
) -> SceneFrame:
    return SceneFrame(
        1,
        width,
        height,
        int(display[0]) if display[0] is not None else width,
        int(display[1]) if display[1] is not None else height,
        1,
        tuple(nodes),
        content_offset_x=float(offset[0]),
        content_offset_y=float(offset[1]),
        retained=retained,
    )


def _shapes_nodes():
    return [
        ClearNode(color_rgba=(10, 20, 30, 255)),
        RectNode(x=4.0, y=4.0, width=24.0, height=16.0, color_rgba=(255, 0, 0, 255)),
    ]


def _mae(left: np.ndarray, right: np.ndarray) -> float:
    return float(np.abs(left.astype(np.int32) - right.astype(np.int32)).mean())


def _solid(hex_color: str) -> dict[str, object]:
    value = int(hex_color.lstrip("#"), 16)
    return {
        "type": "SOLID",
        "visible": True,
        "opacity": 1.0,
        "color": {
            "r": ((value >> 16) & 0xFF) / 255.0,
            "g": ((value >> 8) & 0xFF) / 255.0,
            "b": (value & 0xFF) / 255.0,
            "a": 1.0,
        },
    }


def _minimal_figma_document() -> dict[str, object]:
    """A one-frame Figma REST slice (red frame on a dark canvas fill)."""
    return {
        "name": "Gate fixture",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "1:1",
                    "name": "Fixture canvas",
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
                            "children": [
                                {
                                    "id": "2:2",
                                    "name": "Red box",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 8, "y": 8, "width": 32, "height": 24},
                                    "relativeTransform": [[1, 0, 8], [0, 1, 8]],
                                    "fills": [_solid("#ff0000")],
                                    "children": [],
                                }
                            ],
                        }
                    ],
                }
            ],
        },
    }


# ── gate rust engine: differential band + evidence ──────────────────────────


def test_gate_rust_engine_matches_cpu_within_differential_band():
    """The gate's rust engine renders the same frame within the band."""
    frame = _frame(_shapes_nodes())
    reference = rasterize_scene_frame(frame)
    result = gate.render_frame_rust(frame)
    assert _mae(result.rgba, reference) <= GATE_RUST_DIFFERENTIAL_MAE_MAX


def test_gate_rust_engine_evidence_is_numeric_text():
    """Evidence fields are numeric/text: adapter name, checksum, dims."""
    frame = _frame(_shapes_nodes())
    result = gate.render_frame_rust(frame)
    assert isinstance(result.adapter, str) and result.adapter
    assert isinstance(result.checksum, int)
    assert result.rgba.shape == (SIZE, SIZE, 4)
    # Stable under an identical re-present: same input, same checksum.
    again = gate.render_frame_rust(frame)
    assert again.checksum == result.checksum


def _mapped_frame(document, frame_id):
    from luvatrix_core.core.figma_document import parse_figma_document
    from luvatrix_core.core.figma_scene import map_figma_frame_to_scene

    parsed = parse_figma_document(document)
    root = parsed.find_by_id(frame_id)
    assert root is not None
    return map_figma_frame_to_scene(root).frame


def test_run_parity_gate_rust_engine_uses_compare_frames():
    """End to end through the figma mapping with engine='rust'."""
    document = _minimal_figma_document()
    reference = rasterize_scene_frame(_mapped_frame(document, "2:1"))
    result = gate.run_parity_gate(document, "2:1", reference, engine="rust")
    assert result["metrics"]["mae"] <= GATE_RUST_DIFFERENTIAL_MAE_MAX


def test_gate_cli_enforces_max_mae_threshold(tmp_path):
    """The gate CLI exits nonzero when MAE exceeds --max-mae."""
    from PIL import Image

    document = _minimal_figma_document()
    document_path = tmp_path / "document.json"
    document_path.write_text(json.dumps(document), encoding="utf-8")
    reference = rasterize_scene_frame(_mapped_frame(document, "2:1"))
    reference_path = tmp_path / "reference.png"
    Image.fromarray(reference, mode="RGBA").save(reference_path)

    def run_cli(*extra):
        return subprocess_run(
            [
                sys.executable,
                str(GATE_MODULE_PATH),
                "--document",
                str(document_path),
                "--frame-id",
                "2:1",
                "--reference",
                str(reference_path),
                *extra,
            ]
        )

    # A drifted (inverted) reference breaches any tight threshold; the
    # failure prints the numeric metrics it gated on.
    drifted = np.asarray(reference).copy()
    drifted[..., :3] = 255 - drifted[..., :3]
    Image.fromarray(drifted, mode="RGBA").save(reference_path)
    tight = run_cli("--engine", "rust", "--max-mae", "1.0")
    assert tight.returncode != 0, tight.stdout + tight.stderr
    assert "mae" in tight.stdout
    # The intact reference with the stage-A band threshold passes.
    Image.fromarray(reference, mode="RGBA").save(reference_path)
    loose = run_cli("--engine", "rust", "--max-mae", str(GATE_RUST_DIFFERENTIAL_MAE_MAX))
    assert loose.returncode == 0, loose.stdout + loose.stderr


def subprocess_run(argv, **kwargs):
    import subprocess

    return subprocess.run(argv, capture_output=True, text=True, timeout=300, **kwargs)


# ── stroked shapes: the gate's conditional stroke substitution ─────────────


def _stroked_nodes():
    from luvatrix_core.core.scene_graph import RoundedRectNode

    return [
        ClearNode(color_rgba=(255, 255, 255, 255)),
        RoundedRectNode(
            x=8.0,
            y=8.0,
            width=40.0,
            height=24.0,
            radius=6.0,
            color_rgba=(255, 0, 0, 255),
            stroke_rgba=(0, 0, 255, 255),
            stroke_width=2.0,
        ),
    ]


def test_stroke_substitution_is_conditional_on_runtime_support():
    """Without runtime stroke support the gate zeroes strokes and records
    them as skipped (the fail-closed contract); with support the strokes
    stay in the frame and are compared, never skipped."""
    frame = _frame(_stroked_nodes())
    zeroed, skipped = gate.split_renderable_nodes(frame, strokes_supported=False)
    assert skipped == ("RoundedRectNode(stroke)",)
    assert all(float(node.stroke_width) == 0.0 for node in zeroed.nodes if hasattr(node, "stroke_width"))
    kept, skipped = gate.split_renderable_nodes(frame, strokes_supported=True)
    assert skipped == ()
    assert kept.nodes == frame.nodes


def test_gate_keeps_strokes_when_the_bridge_draws_them():
    """The bridge advertises stroke support, so the rendered frame keeps the
    stroke (the blue band paints at the boundary) and no node is recorded
    as skipped — drawn strokes are compared instead of skipped."""
    frame = _frame(_stroked_nodes())
    result = gate.render_frame_rust(frame)
    assert result.skipped_nodes == ()
    edge = result.rgba[int(8), int(28)]
    assert edge[2] > edge[0], f"the stroke band must read blue, got {edge}"


def test_gate_zeroes_strokes_against_a_stroke_less_bridge(monkeypatch):
    """A bridge build without the stroke capability (the method absent)
    still gets the fail-closed substitution: strokes zeroed, skipped
    evidence recorded."""
    import types as _types

    class _StrokeLessRenderer:
        def __init__(self, width, height):
            self._size = (width, height)

        def configure_fonts_from_env(self):
            return None

        def set_asset(self, *_args):
            return None

        def present_document(self, _document_json):
            return None

        def frame_rgba(self):
            import numpy as np

            return np.full((self._size[1], self._size[0], 4), 255, dtype=np.uint8)

        def adapter_name(self):
            return "stroke-less stub"

        def checksum(self):
            return 0

    stub = _types.ModuleType("luvatrix_core._runtime_bridge")
    stub.SceneRenderer = _StrokeLessRenderer
    import luvatrix_core as _luvatrix_core

    monkeypatch.setattr(_luvatrix_core, "_runtime_bridge", stub)
    frame = _frame(_stroked_nodes())
    result = gate.render_frame_rust(frame)
    assert result.skipped_nodes == ("RoundedRectNode(stroke)",)
    assert result.adapter == "stroke-less stub"


# ── #416 run contract: --require-scene-frames + scene_frames telemetry ──────


def test_run_result_reports_scene_frames_presented():
    from luvatrix_core.core.unified_runtime import UnifiedRunResult

    assert "scene_frames_presented" in UnifiedRunResult.__dataclass_fields__


def test_scene_mode_result_fields_keep_canonical_meaning(tmp_path):
    """The #416 canonical result mapping, pinned on the rust lane: in
    scene mode ``frames_presented`` keeps its matrix-count meaning (zero
    there — the matrix present loop is disabled) and scene frames live on
    ``scene_frames_presented``. The RUST-09 fold-back union found this
    branch's ``run_app`` overwriting ``frames_presented`` with the scene
    count whenever the scene present loop ran, silently redefining the
    field; the rust-lane test fakes carried the two fields independently
    so nothing caught it — this test would have.
    """
    import tempfile

    from luvatrix_core.core.hdi_thread import HDIEvent, HDIThread
    from luvatrix_core.core.sensor_manager import SensorManagerThread
    from luvatrix_core.core.unified_runtime import UnifiedRuntime
    from luvatrix_core.core.window_matrix import WindowMatrix
    from luvatrix_core.targets.rust_scene_target import RustSceneTarget

    class _NoopHDISource:
        def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
            return []

    class _RecordingMatrixTarget:
        def __init__(self) -> None:
            self.presented = []

        def start(self) -> None:
            pass

        def present_frame(self, frame) -> None:
            self.presented.append(frame)

        def stop(self) -> None:
            pass

        def pump_events(self) -> None:
            pass

        def should_close(self) -> bool:
            return False

    with tempfile.TemporaryDirectory() as td:
        app_dir = Path(td)
        (app_dir / "app.toml").write_text(
            "\n".join(
                [
                    'app_id = "test.gate.fieldmapping"',
                    'protocol_version = "1"',
                    'entrypoint = "app_main:create"',
                    'required_capabilities = ["window.write"]',
                    "optional_capabilities = []",
                ]
            ),
            encoding="utf-8",
        )
        (app_dir / "app_main.py").write_text(
            "class _App:\n"
            "    def loop(self, ctx, dt):\n"
            "        ctx.begin_scene_frame(retained=True)\n"
            "        ctx.clear_scene((10, 20, 30, 255))\n"
            "        ctx.draw_rect(x=4, y=4, width=24, height=16, color_rgba=(255, 0, 0, 255))\n"
            "        ctx.finalize_scene_frame()\n"
            "    def init(self, ctx):\n"
            "        pass\n"
            "    def stop(self, ctx):\n"
            "        pass\n"
            "def create():\n"
            "    return _App()\n",
            encoding="utf-8",
        )

        matrix_target = _RecordingMatrixTarget()
        scene_target = RustSceneTarget(matrix_target)
        runtime = UnifiedRuntime(
            matrix=WindowMatrix(height=SIZE, width=SIZE),
            target=matrix_target,
            scene_target=scene_target,
            render_mode="scene",
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
            capability_decider=lambda _cap: True,
            logical_width_px=float(SIZE),
            logical_height_px=float(SIZE),
        )
        result = runtime.run_app(app_dir, max_ticks=2, target_fps=1000)

    assert result.scene_frames_presented >= 1, "the scene lane presented"
    assert result.frames_presented == 0, (
        "frames_presented keeps its canonical matrix-count meaning; scene "
        "frames live on scene_frames_presented"
    )


def test_require_scene_frames_flag_fails_when_scene_path_presented_nothing():
    class _FakeRuntime:
        def __init__(self, **kwargs) -> None:
            pass

        def run_app(self, app_dir, **kwargs):
            return types.SimpleNamespace(
                ticks_run=3,
                frames_presented=0,
                scene_frames_presented=0,
                stopped_by_target_close=False,
                stopped_by_energy_safety=False,
            )

    with mock.patch.object(sys, "argv", ["luvatrix", "run-app", str(HELLO_WORLD), "--render", "rust", "--require-scene-frames"]), \
         mock.patch("main.validate_app_install"), \
         mock.patch("main.UnifiedRuntime", _FakeRuntime):
        import main

        with pytest.raises(SystemExit) as exit_info:
            main.main()
    assert "0 scene frames presented" in str(exit_info.value)


def test_require_scene_frames_passes_on_real_rust_run():
    """Real run-app through the rust path: scene frames presented and the
    run-complete line reports them."""
    result = subprocess_run(
        [
            sys.executable,
            str(ROOT / "main.py"),
            "run-app",
            str(HELLO_WORLD),
            "--render",
            "rust",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
            "--require-scene-frames",
        ]
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "scene_frames=" in result.stdout
    reported = int(result.stdout.split("scene_frames=")[1].split()[0])
    assert reported > 0


# ── text-parity gate: cosmic-text vs PIL at display != logical ─────────────


def _ink_box(rgba: np.ndarray, threshold: int = 40) -> tuple[float, float, float, float] | None:
    """Bounding box of text ink (max channel above threshold)."""
    mask = rgba[..., :3].max(axis=2) > threshold
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    return (float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()))


@pytest.mark.parametrize("dejavu", ["/usr/share/fonts/truetype/dejavu"])
def test_text_content_offset_parity_at_display_scale(monkeypatch, dejavu):
    """Retained-scroll text must shift by the *display-scaled* offset.

    Glyph rasters differ between cosmic-text and the CPU rasterizer's PIL
    path (FreeType grayscale vs PIL antialiasing), so this gate pins
    placement, not pixels: the ink box origin/extent must match at
    ``display != logical``, and the content-offset shift must equal the
    CPU lane's subtract-in-logical-units-before-scaling semantics (the
    RUST-07 relay's under-shift corner — a mis-scaled offset displaces
    ink by whole pixels).
    """
    if not Path(dejavu).is_dir():
        pytest.skip("DejaVu fonts not available")
    monkeypatch.setenv("LUVATRIX_FONT_DIRS", dejavu)

    def make_frame(offset):
        return _frame(
            [
                ClearNode(color_rgba=(0, 0, 0, 255)),
                TextNode(
                    text="Hg",
                    x=8.0,
                    y=8.0,
                    font_family="DejaVu Sans",
                    font_size_px=16.0,
                    color_rgba=(255, 255, 255, 255),
                ),
            ],
            width=64,
            height=64,
            display=(128, 128),
            offset=offset,
            retained=True,
        )

    scale = 2.0
    boxes = {}
    for offset in [(0.0, 0.0), (4.0, 2.0)]:
        frame = make_frame(offset)
        cpu_box = _ink_box(rasterize_scene_frame(frame))
        rust_box = _ink_box(gate.render_frame_rust(frame).rgba)
        assert cpu_box is not None and rust_box is not None, f"ink missing at offset={offset}"
        assert abs(rust_box[0] - cpu_box[0]) <= TEXT_ORIGIN_MAX_PX, f"ink origin x at offset={offset}"
        assert abs(rust_box[1] - cpu_box[1]) <= TEXT_ORIGIN_MAX_PX, f"ink origin y at offset={offset}"
        assert (
            abs((rust_box[2] - rust_box[0]) - (cpu_box[2] - cpu_box[0])) <= TEXT_EXTENT_MAX_PX
        ), f"ink extent x at offset={offset}"
        assert (
            abs((rust_box[3] - rust_box[1]) - (cpu_box[3] - cpu_box[1])) <= TEXT_EXTENT_MAX_PX
        ), f"ink extent y at offset={offset}"
        boxes[offset] = (cpu_box, rust_box)

    # The scale corner itself: both lanes shift by the logical offset
    # times the display/logical scale (display px), within tolerance.
    for lane_index, lane in enumerate(("cpu", "rust")):
        zero_box, offset_box = boxes[(0.0, 0.0)][lane_index], boxes[(4.0, 2.0)][lane_index]
        shift = (zero_box[0] - offset_box[0], zero_box[1] - offset_box[1])
        assert abs(shift[0] - 4.0 * scale) <= TEXT_SHIFT_MAX_PX, f"{lane} shift x"
        assert abs(shift[1] - 2.0 * scale) <= TEXT_SHIFT_MAX_PX, f"{lane} shift y"


# ── frozen goldens (env-gated; the bundle lives outside the repo) ───────────


def test_frozen_golden_mobile_parity_when_goldens_dir_set(monkeypatch, tmp_path):
    """The frozen mobile golden enforces the M1 MAE floor through the rust
    engine when ``LUVATRIX_PARITY_GOLDENS_DIR`` names a goldens bundle:

        document.json, reference.png, manifest.json (raster asset map),
        optional ``frame_id`` file (default ``6492:42089``).

    Skipped when the dir is unset (CI lanes without the bundle); numbers
    are the evidence, never images.
    """
    goldens = os.environ.get("LUVATRIX_PARITY_GOLDENS_DIR", "")
    if not goldens:
        pytest.skip("LUVATRIX_PARITY_GOLDENS_DIR not set")
    bundle = Path(goldens)
    frame_id_path = bundle / "frame_id"
    frame_id = (
        frame_id_path.read_text(encoding="utf-8").strip() if frame_id_path.exists() else "6492:42089"
    )
    document = json.loads((bundle / "document.json").read_text(encoding="utf-8"))
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    from PIL import Image

    reference = np.asarray(Image.open(bundle / "reference.png").convert("RGBA"))

    def load_asset(asset: str):
        candidate = bundle / asset
        if not candidate.exists():
            candidate = ROOT / asset
        return gate.load_asset_rgba(candidate)

    result = gate.run_parity_gate(
        document,
        frame_id,
        reference,
        assets=manifest["raster"],
        asset_loader=load_asset,
        engine="rust",
    )
    assert result["metrics"]["mae"] <= MOBILE_FROZEN_MAE_MAX, result["metrics"]

# ── RUST-09: the fold-back engine-pair differential (deferred from RUST-08) ──
# The #416 Metal differential runs when both render paths share a tree;
# the gate machinery is engine-pair-generic: rust-vs-cpu is the
# CI-enforceable band on in-repo fixtures (Alec's Dec 10 call: no golden
# bundle in-repo; CI keeps the gate machinery + the differential band on
# in-repo fixtures), and the metal lane routes through the #416 backend
# where a pixel-returning drawable readback exists (fail-closed with an
# actionable hint otherwise).


def _differential_document_and_reference(tmp_path):
    document_path = tmp_path / "document.json"
    document_path.write_text(json.dumps(_minimal_figma_document()), encoding="utf-8")
    from PIL import Image

    reference_path = tmp_path / "reference.png"
    frame = _frame(_shapes_nodes())
    Image.fromarray(rasterize_scene_frame(frame), mode="RGBA").save(reference_path)
    return document_path, reference_path


def _differential_aa_document() -> dict[str, object]:
    """A one-frame slice with SDF edges: the rust-vs-cpu pairwise MAE is
    nonzero (the band absorbs the AA difference) but inside the 1.75 band."""
    return {
        "name": "Differential AA fixture",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "1:1",
                    "name": "Fixture canvas",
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
                            "children": [
                                {
                                    "id": "2:2",
                                    "name": "Rounded card",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {
                                        "x": 8, "y": 8, "width": 32, "height": 24,
                                    },
                                    "relativeTransform": [[1, 0, 8], [0, 1, 8]],
                                    "fills": [_solid("#ff0000")],
                                    "cornerRadius": 6,
                                    "effects": [
                                        {
                                            "type": "DROP_SHADOW",
                                            "visible": True,
                                            "color": {
                                                "r": 0.0, "g": 0.0, "b": 0.0, "a": 0.35,
                                            },
                                            "offset": {"x": 0, "y": 4},
                                            "radius": 8,
                                            "spread": -4,
                                        }
                                    ],
                                    "children": [],
                                },
                                {
                                    "id": "2:3",
                                    "name": "Dot",
                                    "type": "ELLIPSE",
                                    "absoluteBoundingBox": {
                                        "x": 44, "y": 40, "width": 12, "height": 12,
                                    },
                                    "relativeTransform": [[1, 0, 44], [0, 1, 40]],
                                    "fills": [_solid("#48816d")],
                                },
                            ],
                        }
                    ],
                }
            ],
        },
    }


def test_differential_mode_reports_the_pairwise_band(tmp_path):
    """rust-vs-cpu on the in-repo fixture: the band the CI lane enforces."""
    document = _differential_aa_document()
    result = gate.run_differential_gate(document, "2:1", engines=("rust", "cpu"))
    assert result["differential"] is True
    assert result["engines"] == ["rust", "cpu"]
    assert result["metrics"]["mae"] <= GATE_RUST_DIFFERENTIAL_MAE_MAX, result["metrics"]
    assert result["metrics"]["mae"] > 0.0, "the AA fixture must exercise the band"
    evidence = result["per_engine"]
    assert evidence["rust"]["adapter"], "the rust lane carries adapter evidence"
    assert evidence["cpu"]["engine"] == "cpu"
    assert result["skipped_nodes"] == []


def test_differential_same_engine_pair_is_bit_exact():
    document = _minimal_figma_document()
    result = gate.run_differential_gate(document, "2:1", engines=("rust", "rust"))
    assert result["metrics"]["mae"] == 0.0
    assert result["metrics"]["max_abs_diff"] == 0


def test_differential_rejects_unknown_engines():
    document = _minimal_figma_document()
    with pytest.raises(ValueError, match="teleport"):
        gate.run_differential_gate(document, "2:1", engines=("rust", "teleport"))


def test_metal_lane_fails_closed_with_an_actionable_hint():
    """The #416 metal lane names exactly what it needs instead of skipping."""
    import platform

    document = _minimal_figma_document()
    with pytest.raises(RuntimeError, match="macOS") as excinfo:
        gate.run_differential_gate(document, "2:1", engines=("rust", "metal"))
    assert "metal" in str(excinfo.value)
    if platform.system() != "Darwin":
        assert "readback" in str(excinfo.value)


def test_differential_cli_enforces_the_band(tmp_path):
    """`--differential rust,cpu` gates the pairwise MAE via --max-mae."""
    document_path = tmp_path / "document.json"
    document_path.write_text(json.dumps(_differential_aa_document()), encoding="utf-8")

    def run(*extra):
        return subprocess_run(
            [
                sys.executable,
                str(GATE_MODULE_PATH),
                "--document",
                str(document_path),
                "--frame-id",
                "2:1",
                "--differential",
                "rust,cpu",
                *extra,
            ]
        )

    measured = run("--max-mae", "1.0e9")
    assert measured.returncode == 0, measured.stdout + measured.stderr
    pairwise = json.loads(measured.stdout)["metrics"]["mae"]
    assert 0.0 < pairwise <= GATE_RUST_DIFFERENTIAL_MAE_MAX, pairwise

    tight = run("--max-mae", repr(pairwise / 2.0))
    assert tight.returncode != 0, tight.stdout + tight.stderr
    assert "mae" in tight.stdout + tight.stderr

    loose = run("--max-mae", str(GATE_RUST_DIFFERENTIAL_MAE_MAX))
    assert loose.returncode == 0, loose.stdout + loose.stderr
    assert '"differential": true' in loose.stdout


def test_differential_cli_rejects_unknown_engine(tmp_path):
    document_path, _ = _differential_document_and_reference(tmp_path)
    bad = subprocess_run(
        [
            sys.executable,
            str(GATE_MODULE_PATH),
            "--document",
            str(document_path),
            "--frame-id",
            "2:1",
            "--differential",
            "rust,teleport",
        ]
    )
    assert bad.returncode != 0, bad.stdout + bad.stderr
    assert "teleport" in bad.stderr + bad.stdout
