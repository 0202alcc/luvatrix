"""RUST-07: the PyO3 transition bridge row — stage A acceptance tests.

The bridge crate ``rust/luvatrix-bridge`` exposes the Rust runtime behind the
opt-in ``--render rust`` path as ``luvatrix_core._runtime_bridge`` (built
with ``LUVATRIX_BUILD_RUST=1``, mirroring ``luvatrix_core._matrix_rs``).
The Python side is ``RustSceneTarget``, a ``SceneRenderTarget`` that emits
scene v0 JSON (``scene_format``), presents through the bridge, and forwards
the read-back frame to the wrapped target — the CpuSceneTarget contract
with the Rust runtime in place of the CPU rasterizer.

Acceptance (ledger row RUST-07, stage A):
- an app using ``App.frame(..., retained=True)`` renders identically
  through the bridge on a headless surface: bridge output equals the CPU
  rasterizer's on shared fixtures within the tolerance band fixed below;
- ``set_scene_content_offset`` maps to transform-only revisions (no
  re-serialization, geometry digest unchanged);
- freethreaded import smoke passes (the ``_matrix_rs`` precedent);
- Python-passed buffers are validated (bounds, contiguity) and hostile
  ids/payloads fail closed (stage F posture, exercised here as tests).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from luvatrix_core.core.scene_format import dumps_document
from luvatrix_core.core.scene_graph import (
    CircleNode,
    ClearNode,
    ImageNode,
    RectNode,
    RoundedRectNode,
    SceneFrame,
    ShadowNode,
    TextNode,
)
from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame

bridge = pytest.importorskip("luvatrix_core._runtime_bridge")

from luvatrix_core.targets.rust_scene_target import (  # noqa: E402
    BUILD_HINT,
    RustSceneTarget,
)

SIZE = 64

# Tolerance band for bridge-vs-CPU-rasterizer parity, fixed in stage A:
# mean absolute per-channel error (0-255 scale) over the whole frame,
# measured on the local lavapipe lane and pinned with margin for the Metal
# lane (RUST-08). Solid-axis fills and image blits are bit-exact (the
# rect-only and image fixtures measure MAE 0.0); the band absorbs the two
# legitimate model differences — SDF edge antialiasing on curved shapes
# (max observed 1.29 MAE on the shapes fixture) and gaussian-tail rounding
# on shadows (max diff 26 per channel on the blur-6/radius-4 fixture).
# Fixtures deliberately avoid the CPU rasterizer's pre-existing radius-0
# shadow bug (relayed to the figma-chain owners) and fractional content
# offsets, which shift every edge by a half pixel.
BRIDGE_PARITY_MAE_MAX = 1.75


def _frame(nodes, *, width: int = SIZE, height: int = SIZE, offset=(0.0, 0.0), retained: bool = False, display=(None, None)) -> SceneFrame:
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
        RoundedRectNode(x=32.0, y=8.0, width=24.0, height=24.0, radius=6.0, color_rgba=(255, 255, 255, 255)),
        CircleNode(cx=16.0, cy=48.0, radius=8.0, fill_rgba=(0, 128, 255, 255)),
    ]


def _image_payload() -> np.ndarray:
    data = np.zeros((8, 8, 4), dtype=np.uint8)
    for y in range(8):
        for x in range(8):
            data[y, x] = (x * 32, y * 32, 128, 255)
    return data


def _mae(left: np.ndarray, right: np.ndarray) -> float:
    return float(np.abs(left.astype(np.int32) - right.astype(np.int32)).mean())


def _bridge_bytes(renderer, size: int = SIZE) -> np.ndarray:
    raw = renderer.frame_rgba()
    return np.frombuffer(raw, dtype=np.uint8).reshape(size, size, 4)


class _RecordingMatrixTarget:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0
        self.presented = []

    def start(self) -> None:
        self.started += 1

    def present_frame(self, frame) -> None:
        self.presented.append(frame)

    def stop(self) -> None:
        self.stopped += 1

    def pump_events(self) -> None:
        pass

    def should_close(self) -> bool:
        return False


# ── module contract ─────────────────────────────────────────────────────────


def test_module_exposes_version():
    assert isinstance(bridge.__version__, str)
    assert bridge.__version__


# ── stroked shapes: capability + render parity ─────────────────────────────


def test_bridge_advertises_stroke_shape_support():
    """The capability surface the parity gate's conditional substitution
    probes: True on a stroke-capable runtime build."""
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    assert renderer.supports_stroke_shapes() is True


def test_bridge_renders_stroked_shapes_within_band():
    """A stroked rounded rect renders through the bridge (no UnsupportedNode
    error) and matches the CPU rasterizer's stroked output within the
    stage A band — the alignment semantics agree across the lanes. The
    square-corner fixture is near bit-exact (integer-aligned straight
    bands agree row-for-row); the rounded fixture rides the stroked band:
    the CPU reference samples pixel centers at integers while the shader
    samples half-integers, and a stroke band puts TWO ramped edges on the
    corner arcs where the fill-only fixtures have one (the same class of
    drift the 1.75 band absorbs for fills)."""
    from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame as _raster

    def rendered(radius: float) -> tuple["np.ndarray", "np.ndarray"]:
        frame = _frame(
            [
                ClearNode(color_rgba=(255, 255, 255, 255)),
                RoundedRectNode(
                    x=8.0,
                    y=8.0,
                    width=40.0,
                    height=24.0,
                    radius=radius,
                    color_rgba=(255, 0, 0, 255),
                    stroke_rgba=(0, 0, 255, 255),
                    stroke_width=2.0,
                ),
            ]
        )
        renderer = bridge.SceneRenderer(SIZE, SIZE)
        renderer.present_document(dumps_document(frame))
        return _bridge_bytes(renderer), _raster(frame)

    square, square_reference = rendered(0.0)
    assert square.shape == square_reference.shape
    assert _mae(square, square_reference) <= 0.75, "square stroked bands agree row-for-row"

    rounded, rounded_reference = rendered(6.0)
    assert rounded.shape == rounded_reference.shape
    assert _mae(rounded, rounded_reference) <= STROKED_BRIDGE_PARITY_MAE_MAX
    # The stroke band paints on the bridge lane: the boundary row reads
    # blue, not the clear white.
    edge = rounded[int(8), int(28), :3]
    assert edge[2] > edge[0], f"the stroke band must read blue, got {edge}"


# Stroked-fixture band: a stroke band adds a second ramped edge on top of
# the fill edge, and on rounded corners the CPU reference's integer pixel
# centers diverge from the shader's half-integer centers on BOTH edges
# (measured 3.02 on this fixture's arcs; the fill-only band 1.75 absorbs
# ONE such edge). Fixed here with margin; the fill-only band stays pinned
# at 1.75 for the RUST-07 fixtures.
STROKED_BRIDGE_PARITY_MAE_MAX = 3.5


# ── render parity on shared fixtures (the stage A band) ────────────────────


@pytest.mark.parametrize(
    "name,nodes",
    [
        ("shapes", _shapes_nodes()),
        (
            "image",
            [
                ClearNode(color_rgba=(0, 0, 0, 255)),
                ImageNode(image_id="img", x=8.0, y=8.0, width=8.0, height=8.0, rgba=_image_payload()),
            ],
        ),
        (
            "shadow",
            [
                ClearNode(color_rgba=(255, 255, 255, 255)),
                ShadowNode(
                    x=12.0,
                    y=20.0,
                    width=24.0,
                    height=16.0,
                    radius=4.0,
                    color_rgba=(0, 0, 0, 128),
                    offset_x=4.0,
                    offset_y=6.0,
                    blur_radius=6.0,
                    spread=2.0,
                ),
            ],
        ),
        (
            "z_order",
            [
                ClearNode(color_rgba=(0, 0, 0, 255)),
                ImageNode(image_id="img", x=24.0, y=24.0, width=8.0, height=8.0, rgba=_image_payload()),
                RectNode(x=20.0, y=20.0, width=16.0, height=16.0, color_rgba=(255, 255, 0, 255), z_index=5),
                ShadowNode(
                    x=36.0,
                    y=36.0,
                    width=16.0,
                    height=16.0,
                    radius=2.0,
                    color_rgba=(255, 0, 0, 64),
                    blur_radius=8.0,
                    spread=0.0,
                ),
            ],
        ),
    ],
)
def test_bridge_output_matches_cpu_rasterizer_within_band(name, nodes):
    frame = _frame(nodes)
    reference = rasterize_scene_frame(frame)

    renderer = bridge.SceneRenderer(SIZE, SIZE)
    if any(isinstance(node, ImageNode) for node in nodes):
        for node in nodes:
            if isinstance(node, ImageNode):
                renderer.set_asset(node.image_id, 8, 8, node.rgba)
    renderer.present_document(dumps_document(frame))

    out = _bridge_bytes(renderer)
    assert out.shape == reference.shape
    assert _mae(out, reference) <= BRIDGE_PARITY_MAE_MAX, f"{name}: MAE over band"
    # Non-blank sanity: the frame is not the clear color everywhere.
    assert renderer.checksum() != 0


def test_bridge_double_present_is_byte_identical():
    frame = _frame(_shapes_nodes())
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    renderer.present_document(dumps_document(frame))
    first = bytes(renderer.frame_rgba())
    renderer.present_document(dumps_document(frame))
    assert bytes(renderer.frame_rgba()) == first


def test_bridge_render_matches_cpu_rasterizer_with_content_offset():
    frame = _frame(_shapes_nodes(), offset=(6.0, 4.0))
    reference = rasterize_scene_frame(frame)
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    renderer.present_document(dumps_document(frame))
    assert _mae(_bridge_bytes(renderer), reference) <= BRIDGE_PARITY_MAE_MAX


def test_bridge_parity_holds_when_display_scale_differs():
    """Frames whose display dims differ from logical (``--render-scale``
    != 1) must scale like the CPU rasterizer. Bugbot pass finding: the
    shape pass wrote the renderer's display dims into the uniform's
    logical space, so shapes drew 1:1 at output pixels — occupying only a
    fraction of the frame (or overflowing it) — and diverged from the
    CPU reference. Transform-only revisions must keep honoring the
    retained frame's logical space at scale too."""
    scaled = _frame(_shapes_nodes(), offset=(6.0, 4.0), display=(32, 32))
    reference = rasterize_scene_frame(scaled)
    renderer = bridge.SceneRenderer(32, 32)
    renderer.present_document(dumps_document(scaled))
    # Edge-antialiasing error dominates the band and its relative weight
    # scales inversely with resolution (perimeter shrinks slower than
    # area: measured 1.287 at 64px vs 2.408 at 32px, x1.87 for a 2x
    # downscale), so the MAE normalizes by the min display/logical scale.
    # Axis-aligned fills stay bit-exact at any scale (rect fixture: 0.0).
    scale = min(32 / 64, 32 / 64)
    assert _mae(_bridge_bytes(renderer, 32), reference) * scale <= BRIDGE_PARITY_MAE_MAX

    renderer.set_content_offset(10.0, 8.0)
    baked = _frame(_shapes_nodes(), offset=(10.0, 8.0), display=(32, 32))
    fresh = bridge.SceneRenderer(32, 32)
    fresh.present_document(dumps_document(baked))
    assert bytes(renderer.frame_rgba()) == bytes(fresh.frame_rgba())


# ── transform-only revisions ───────────────────────────────────────────────


def test_set_content_offset_is_transform_only():
    frame = _frame(_shapes_nodes(), retained=True)
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    renderer.present_document(dumps_document(frame))
    digest = renderer.geometry_digest()

    renderer.set_content_offset(10.0, 8.0)
    assert renderer.geometry_digest() == digest

    # The transform-only revision must equal a fresh full present of the
    # same scene with the offset baked in.
    baked = _frame(_shapes_nodes(), offset=(10.0, 8.0), retained=True)
    fresh = bridge.SceneRenderer(SIZE, SIZE)
    fresh.present_document(dumps_document(baked))
    assert bytes(renderer.frame_rgba()) == bytes(fresh.frame_rgba())


# ── input validation (stage F posture as tests) ────────────────────────────


def test_present_document_rejects_invalid_json():
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    with pytest.raises(ValueError, match="scene"):
        renderer.present_document("{not json")


def test_frame_rgba_into_validates_destination():
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    renderer.present_document(dumps_document(_frame(_shapes_nodes())))
    expected = SIZE * SIZE * 4

    with pytest.raises(ValueError, match="writable"):
        renderer.frame_rgba_into(bytes(expected))  # readonly bytes buffer
    with pytest.raises(ValueError, match="[Cc]ontiguous"):
        strided = bytearray(expected * 2)
        view = memoryview(strided)[::2]
        renderer.frame_rgba_into(view)
    with pytest.raises(ValueError, match="length"):
        renderer.frame_rgba_into(bytearray(expected - 1))

    destination = bytearray(expected)
    renderer.frame_rgba_into(destination)
    assert bytes(destination) == bytes(renderer.frame_rgba())


def test_set_asset_rejects_hostile_ids_and_payloads():
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    payload = bytes(_image_payload().tobytes())

    with pytest.raises(ValueError, match="invalid image id"):
        renderer.set_asset("../escape", 8, 8, payload)
    with pytest.raises(ValueError, match="length mismatch"):
        renderer.set_asset("img", 8, 8, payload[:-4])  # bytes/dims mismatch
    renderer.set_asset("img", 8, 8, payload)  # valid insert succeeds
    with pytest.raises(ValueError, match="must be > 0"):
        renderer.set_asset("img", 0, 8, payload)  # zero dimension


def test_missing_asset_errors_name_the_id():
    frame = _frame(
        [
            ClearNode(color_rgba=(0, 0, 0, 255)),
            ImageNode(image_id="not-in-table", x=0.0, y=0.0, width=8.0, height=8.0),
        ]
    )
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    with pytest.raises(ValueError, match="not-in-table"):
        renderer.present_document(dumps_document(frame))


def test_clear_assets_drops_ids_fail_closed():
    """Bugbot pass 2: the target's churn path clears the table between
    generations; a cleared id must fail closed (MissingAsset), never
    render stale bytes."""
    frame = _frame(
        [
            ClearNode(color_rgba=(0, 0, 0, 255)),
            ImageNode(image_id="img", x=8.0, y=8.0, width=8.0, height=8.0, rgba=_image_payload()),
        ]
    )
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    renderer.set_asset("img", 8, 8, _image_payload().tobytes())
    renderer.clear_assets()
    with pytest.raises(ValueError, match="img"):
        renderer.present_document(dumps_document(frame))


def test_unsupported_nodes_fail_actionably():
    from luvatrix_core.core.scene_graph import ShaderRectNode

    frame = _frame(
        [
            ClearNode(color_rgba=(0, 0, 0, 255)),
            ShaderRectNode(x=0.0, y=0.0, width=8.0, height=8.0),
        ]
    )
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    with pytest.raises(ValueError, match="shader_rect"):
        renderer.present_document(dumps_document(frame))


def test_text_without_font_library_is_actionable():
    frame = _frame(
        [
            ClearNode(color_rgba=(0, 0, 0, 255)),
            TextNode(text="hi", x=4.0, y=4.0, font_family="DejaVu Sans", font_size_px=16.0, color_rgba=(255, 255, 255, 255)),
        ]
    )
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    with pytest.raises(ValueError, match="font"):
        renderer.present_document(dumps_document(frame))


def test_text_renders_after_configuring_fonts_from_env(monkeypatch):
    dejavu = Path("/usr/share/fonts/truetype/dejavu")
    if not dejavu.is_dir():
        pytest.skip("DejaVu fonts not available on this platform (covered on the linux lanes)")
    monkeypatch.setenv("LUVATRIX_FONT_DIRS", str(dejavu))
    frame = _frame(
        [
            ClearNode(color_rgba=(0, 0, 0, 255)),
            TextNode(text="Ag", x=8.0, y=8.0, font_family="DejaVu Sans", font_size_px=24.0, color_rgba=(255, 255, 255, 255)),
        ]
    )
    renderer = bridge.SceneRenderer(SIZE, SIZE)
    renderer.configure_fonts_from_env()
    renderer.present_document(dumps_document(frame))
    out = _bridge_bytes(renderer)
    # Glyph coverage where the text was placed: some bright pixels.
    assert int(out[8:32, 8:32, 0].max()) > 128


def test_freethreaded_import_smoke():
    env = dict(os.environ)
    result = subprocess.run(
        [sys.executable, "-W", "error::RuntimeWarning", "-c", "import luvatrix_core._runtime_bridge"],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr


# ── the Python scene target ────────────────────────────────────────────────


def test_rust_scene_target_presents_frame_into_wrapped_target():
    matrix_target = _RecordingMatrixTarget()
    target = RustSceneTarget(matrix_target)
    target.start()
    try:
        frame = _frame(_shapes_nodes(), retained=True)
        target.present_scene(frame)
    finally:
        target.stop()

    assert matrix_target.started == 1
    assert matrix_target.stopped == 1
    assert len(matrix_target.presented) == 1
    presented = matrix_target.presented[0]
    assert presented.revision == 1
    assert presented.width == SIZE
    assert presented.height == SIZE
    reference = rasterize_scene_frame(_frame(_shapes_nodes(), retained=True))
    assert _mae(np.asarray(presented.rgba), reference) <= BRIDGE_PARITY_MAE_MAX


def test_rust_scene_target_transform_only_revision_skips_serialization():
    matrix_target = _RecordingMatrixTarget()
    target = RustSceneTarget(matrix_target)
    target.start()
    try:
        first = _frame(_shapes_nodes(), retained=True)
        target.present_scene(first)
        baseline = target.serialized_presents
        assert target.offset_revisions == 0

        # The SceneGraphBuffer transform-only path reuses the previous
        # nodes object; the target must route it through set_content_offset.
        transformed = _frame(first.nodes, offset=(12.0, 6.0), retained=True)
        target.present_scene(transformed)
        assert target.serialized_presents == baseline
        assert target.offset_revisions == 1

        offset_frame = matrix_target.presented[-1]
        full = _frame(first.nodes, offset=(12.0, 6.0), retained=True)
        assert _mae(np.asarray(offset_frame.rgba), rasterize_scene_frame(full)) <= BRIDGE_PARITY_MAE_MAX
    finally:
        target.stop()


def test_rust_scene_target_skips_payloadless_image_nodes():
    matrix_target = _RecordingMatrixTarget()
    target = RustSceneTarget(matrix_target)
    target.start()
    try:
        frame = _frame(
            [
                ClearNode(color_rgba=(0, 0, 0, 255)),
                RectNode(x=2.0, y=2.0, width=8.0, height=8.0, color_rgba=(0, 255, 0, 255)),
                ImageNode(image_id="geometry-only", x=40.0, y=40.0, width=8.0, height=8.0),
            ],
            retained=True,
        )
        target.present_scene(frame)
    finally:
        target.stop()
    reference = rasterize_scene_frame(frame)
    assert _mae(np.asarray(matrix_target.presented[-1].rgba), reference) <= BRIDGE_PARITY_MAE_MAX


def test_rust_scene_target_prunes_retired_asset_ids():
    """Bugbot pass 2 (medium, in-diff): image ids that drop out of the
    scene must release their payloads — the Python mirror and the Rust
    table never evict, so churning distinct ids accumulates dead payloads
    and eventually wedges the present loop at the table byte bound."""
    matrix_target = _RecordingMatrixTarget()
    target = RustSceneTarget(matrix_target)
    target.start()
    try:
        for index in range(4):
            payload = np.full((8, 8, 4), 40 + index, dtype=np.uint8)
            payload[:, :, 3] = 255
            frame = _frame(
                [
                    ClearNode(color_rgba=(0, 0, 0, 255)),
                    ImageNode(image_id=f"churn-{index}", x=0.0, y=0.0, width=8.0, height=8.0, rgba=payload),
                ],
                retained=True,
            )
            target.present_scene(frame)
            assert target.asset_ids == {f"churn-{index}"}
        assert len(matrix_target.presented) == 4
    finally:
        target.stop()


def test_rust_scene_target_resyncs_only_changed_payloads():
    """The per-frame sync must skip re-inserting unchanged payloads (the
    insert path re-hashes and re-copies the whole payload), so a static
    asset costs nothing after its first present."""
    matrix_target = _RecordingMatrixTarget()
    target = RustSceneTarget(matrix_target)
    target.start()
    try:
        payload = _image_payload()
        frame = _frame(
            [
                ClearNode(color_rgba=(0, 0, 0, 255)),
                ImageNode(image_id="img", x=8.0, y=8.0, width=8.0, height=8.0, rgba=payload),
            ],
            retained=True,
        )
        target.present_scene(frame)
        target.present_scene(frame)
        assert target.asset_sync_inserts == 1
    finally:
        target.stop()


def test_rust_scene_target_reports_build_hint_when_extension_missing(monkeypatch):
    import luvatrix_core.targets.rust_scene_target as module

    def _fail():
        raise ImportError("luvatrix_core._runtime_bridge")

    monkeypatch.setattr(module, "_load_bridge", _fail)
    with pytest.raises(RuntimeError, match="LUVATRIX_BUILD_RUST"):
        module.RustSceneTarget(_RecordingMatrixTarget())
    assert "LUVATRIX_BUILD_RUST" in BUILD_HINT


def test_rust_scene_target_reports_adapter():
    target = RustSceneTarget(_RecordingMatrixTarget())
    assert target.adapter_name


# ── the app runtime render-path routing ─────────────────────────────────────


def test_render_rust_is_a_known_target(tmp_path: Path):
    from luvatrix.app import check_app_install

    app_dir = tmp_path
    (app_dir / "app.toml").write_text(
        "\n".join(
            [
                'app_id = "test.render.rust"',
                'protocol_version = "1"',
                'entrypoint = "app_main:create"',
                'required_capabilities = ["window.write"]',
                "optional_capabilities = []",
            ]
        ),
        encoding="utf-8",
    )
    (app_dir / "app_main.py").write_text(
        "class App:\n"
        "    def init(self, ctx): pass\n"
        "    def loop(self, ctx, dt): pass\n"
        "    def stop(self, ctx): pass\n"
        "def create(): return App()\n",
        encoding="utf-8",
    )
    validation = check_app_install(app_dir, render="rust")
    assert validation.ok
    assert validation.render == "rust"


def test_app_retained_frame_renders_through_bridge_end_to_end(tmp_path: Path):
    import tempfile

    from luvatrix_core.core.hdi_thread import HDIEvent, HDIThread
    from luvatrix_core.core.sensor_manager import SensorManagerThread
    from luvatrix_core.core.unified_runtime import UnifiedRuntime
    from luvatrix_core.core.window_matrix import WindowMatrix

    class _NoopHDISource:
        def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
            return []

    with tempfile.TemporaryDirectory() as td:
        app_dir = Path(td)
        (app_dir / "app.toml").write_text(
            "\n".join(
                [
                    'app_id = "test.bridge.e2e"',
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
            "        assert ctx.supports_scene_graph\n"
            "        ctx.begin_scene_frame(retained=True)\n"
            "        ctx.clear_scene((10, 20, 30, 255))\n"
            "        ctx.draw_rect(x=4, y=4, width=24, height=16, color_rgba=(255, 0, 0, 255))\n"
            "        ctx.draw_image(asset='img', x=32, y=8, width=8, height=8, rgba=self._payload)\n"
            "        ctx.finalize_scene_frame()\n"
            "    def init(self, ctx):\n"
            "        import numpy as np\n"
            "        self._payload = np.zeros((8, 8, 4), dtype=np.uint8)\n"
            "        self._payload[:, :, 0] = 200\n"
            "        self._payload[:, :, 3] = 255\n"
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

    # #416's run contract (the fold-back union): the scene path owns
    # presentation, so the matrix-path frame count stays 0 and the scene
    # frames ride their own telemetry field.
    assert result.frames_presented == 0
    assert result.scene_frames_presented >= 1
    assert matrix_target.started == 1
    assert len(matrix_target.presented) >= 1

    presented = matrix_target.presented[-1]
    assert presented.width == SIZE and presented.height == SIZE

    payload = np.zeros((8, 8, 4), dtype=np.uint8)
    payload[:, :, 0] = 200
    payload[:, :, 3] = 255
    equivalent = SceneFrame(
        presented.revision,
        SIZE,
        SIZE,
        presented.width,
        presented.height,
        1,
        (
            ClearNode(color_rgba=(10, 20, 30, 255)),
            RectNode(x=4.0, y=4.0, width=24.0, height=16.0, color_rgba=(255, 0, 0, 255)),
            ImageNode(image_id="img", x=32.0, y=8.0, width=8.0, height=8.0, rgba=payload),
        ),
    )
    reference = rasterize_scene_frame(equivalent)
    got = np.asarray(presented.rgba)
    if got.shape != reference.shape:
        got = got.reshape(reference.shape)
    assert _mae(got, reference) <= BRIDGE_PARITY_MAE_MAX