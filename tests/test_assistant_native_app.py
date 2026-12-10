"""Scene-path behavior of the baked Figma frame app (examples/assistant_native).

NATIVE-04 end-to-end lane guard: the committed codegen output for the
frozen Assistant fixture must present a real, non-blank scene frame
through the retained scene path — the same stream the macOS GUI smoke
encodes on Metal (``--render macos --render-mode scene
--require-scene-frames``). The drawable checksum on the Metal target is
NATIVE-02's (#416) surface; here the non-blank proof is content-level:
the presented frame's census, geometry coverage, and baked-asset
references, which is exactly what the Metal present consumes. Nothing
here needs Metal, torch, or pytest — it runs in the deterministic lane.
"""
from __future__ import annotations

from pathlib import Path
import unittest

from luvatrix_core.core.hdi_thread import HDIEvent, HDIThread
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
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.unified_runtime import UnifiedRuntime
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.targets.base import RenderTarget

APP_DIR = Path(__file__).resolve().parents[1] / "examples" / "assistant_native"

FIXTURE_CLEAR_COLOR = (250, 250, 249, 255)
MANIFEST_ASSET = "assets/icons/list-checks.svg"
BAKED_ASSET = "assets/baked/unmanifested_logo-6492_42190.svg"
BLUR_BAKED_ASSET = "assets/baked/glass_blur-6492_42132.svg"


class _NoopHDISource:
    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        return []


class _RecordingMatrixTarget(RenderTarget):
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0

    def start(self) -> None:
        self.started += 1

    def present_frame(self, frame) -> None:
        pass

    def stop(self) -> None:
        self.stopped += 1


class _RecordingSceneTarget:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0
        self.presented: list[SceneFrame] = []
        self.pumped = 0

    def start(self) -> None:
        self.started += 1

    def present_scene(self, frame: SceneFrame, target_present_time: float | None = None) -> None:
        self.presented.append(frame)

    def stop(self) -> None:
        self.stopped += 1

    def pump_events(self) -> None:
        self.pumped += 1

    def should_close(self) -> bool:
        return False


class _FakeSensorManager(SensorManagerThread):
    def __init__(self) -> None:
        super().__init__(providers={})
        self.started = 0
        self.stopped = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1


def _run_app() -> tuple:
    """Run the committed baked-frame app for a few ticks, capture presents."""
    scene_target = _RecordingSceneTarget()
    runtime = UnifiedRuntime(
        matrix=WindowMatrix(height=64, width=64),
        target=_RecordingMatrixTarget(),
        scene_target=scene_target,
        render_mode="scene",
        hdi=HDIThread(source=_NoopHDISource()),
        sensor_manager=_FakeSensorManager(),
        capability_decider=lambda _cap: True,
    )
    result = runtime.run_app(APP_DIR, max_ticks=3, target_fps=1000)
    return result, scene_target


class AssistantNativeSceneTests(unittest.TestCase):
    def test_run_presents_baked_frame_through_the_scene_path(self) -> None:
        result, scene_target = _run_app()
        self.assertEqual(result.ticks_run, 3)
        # The --require-scene-frames gate condition, proven locally: the
        # retained scene must present at least one real frame.
        self.assertGreaterEqual(
            result.scene_frames_presented,
            1,
            "the baked Figma frame must present through the scene path so the gated smoke passes honestly",
        )
        self.assertGreaterEqual(len(scene_target.presented), 1)
        self.assertGreaterEqual(scene_target.pumped, 3)

    def test_presented_baked_frame_content_is_non_blank(self) -> None:
        _result, scene_target = _run_app()
        self.assertTrue(scene_target.presented)
        nodes = scene_target.presented[-1].nodes
        by_kind: dict[type, list] = {}
        for node in nodes:
            by_kind.setdefault(type(node), []).append(node)

        clear_nodes = by_kind.get(ClearNode, [])
        self.assertTrue(clear_nodes, "the baked frame must clear with the fixture background")
        self.assertEqual(clear_nodes[0].color_rgba, FIXTURE_CLEAR_COLOR)

        # Census: every paint kind of the fixture slice must be present —
        # this is the content the Metal encoder consumes, so a blank or
        # partial frame cannot pass as "rendered".
        for node_type, minimum in (
            (RectNode, 6),
            (RoundedRectNode, 6),
            (TextNode, 9),
            (ShadowNode, 2),
            (ImageNode, 2),
            (CircleNode, 1),
        ):
            self.assertGreaterEqual(
                len(by_kind.get(node_type, [])),
                minimum,
                f"baked frame must paint at least {minimum} {node_type.__name__} nodes",
            )

        texts = {node.text for node in by_kind[TextNode]}
        self.assertIn("Assistant", texts)

        image_ids = {node.image_id for node in by_kind[ImageNode]}
        self.assertEqual(image_ids, {MANIFEST_ASSET, BAKED_ASSET, BLUR_BAKED_ASSET})

        # Geometry coverage: the painted surfaces must cover real area,
        # not degenerate zero-size boxes (a blank-frame guard).
        coverage = sum(
            float(node.width) * float(node.height)
            for node_type in (RectNode, RoundedRectNode)
            for node in by_kind.get(node_type, [])
        )
        self.assertGreater(coverage, 20000.0, "baked frame paints must cover real area")


if __name__ == "__main__":
    unittest.main()