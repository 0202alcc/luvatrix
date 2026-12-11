"""Scene-path behavior of the macOS GUI smoke app (examples/app_protocol/input_sensor_logger).

The smoke app must draw through the scene path (begin_scene_frame/draw_*), not
only ctx.submit_write_batch, so the gated macOS GUI smoke presents real scene
frames on the Metal scene target — while keeping its sensor/HDI coverage and
staying platform-neutral and headless-valid. These tests pin that behavior on
every platform; nothing here needs Metal.

Frame counts are asserted through the recording scene target rather than
UnifiedRunResult fields, so the pin holds regardless of how the run result
dataclass splits matrix vs scene frame counters.
"""
from __future__ import annotations

from pathlib import Path
import types
import unittest

from luvatrix_core.core.hdi_thread import HDIEvent, HDIThread
from luvatrix_core.core.scene_graph import ClearNode, SceneFrame
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.unified_runtime import UnifiedRuntime
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.targets.base import RenderTarget

SMOKE_APP_DIR = Path(__file__).resolve().parents[1] / "examples" / "app_protocol" / "input_sensor_logger"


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


class _FakeSceneCtx:
    """Minimal scene-API context to drive the app's loop deterministically."""

    supports_scene_graph = True

    def __init__(self) -> None:
        self.frames: list[list[tuple]] = []
        self._current: list[tuple] | None = None

    def read_matrix_snapshot(self):
        return types.SimpleNamespace(shape=(64, 64, 4))

    def poll_hdi_events(self, max_events: int = 128) -> list:
        return []

    def read_sensor(self, sensor: str):
        return types.SimpleNamespace(
            sensor_type=sensor,
            status="UNAVAILABLE",
            value=None,
            unit=None,
        )

    def begin_scene_frame(self) -> None:
        self._current = []

    def clear_scene(self, color_rgba) -> None:
        assert self._current is not None
        self._current.append(("clear", tuple(color_rgba)))

    def draw_rect(self, *, x: float, y: float, width: float, height: float, color_rgba) -> None:
        assert self._current is not None
        self._current.append(("rect", float(x), float(y), float(width), float(height), tuple(color_rgba)))

    def finalize_scene_frame(self) -> None:
        assert self._current is not None
        self.frames.append(self._current)
        self._current = None

    def submit_write_batch(self, batch) -> None:
        pass


class InputSensorLoggerSceneSmokeTests(unittest.TestCase):
    def test_run_presents_frames_through_the_scene_path(self) -> None:
        scene_target = _RecordingSceneTarget()
        runtime = UnifiedRuntime(
            matrix=WindowMatrix(height=64, width=64),
            target=_RecordingMatrixTarget(),
            scene_target=scene_target,
            render_mode="auto",
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=_FakeSensorManager(),
            capability_decider=lambda _cap: True,
        )
        result = runtime.run_app(SMOKE_APP_DIR, max_ticks=3, target_fps=1000)
        self.assertEqual(result.ticks_run, 3, "sensor/HDI tick coverage must keep flowing")
        self.assertGreaterEqual(
            len(scene_target.presented),
            1,
            "the smoke app must draw through the scene path so the gated smoke presents real frames",
        )
        nodes = scene_target.presented[-1].nodes
        self.assertTrue(
            any(isinstance(node, ClearNode) for node in nodes),
            "the smoke app's scene frame must be cleared and painted",
        )
        self.assertTrue(
            any(
                getattr(node, "width", 0) > 0 and getattr(node, "height", 0) > 0
                for node in nodes
                if not isinstance(node, ClearNode)
            ),
            "the smoke app's scene frame must paint real content, not just a clear",
        )
        self.assertGreaterEqual(scene_target.pumped, 3, "event pumping must continue alongside scene draws")
        if len(scene_target.presented) >= 2:
            self.assertNotEqual(
                scene_target.presented[0].nodes,
                scene_target.presented[-1].nodes,
                "scene content must vary so presents keep flowing (no dedup stall)",
            )

    def test_scene_draws_vary_every_tick(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "input_sensor_logger_app_main", SMOKE_APP_DIR / "app_main.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        app = module.create()
        ctx = _FakeSceneCtx()
        app.init(ctx)
        app.loop(ctx, 0.016)
        app.loop(ctx, 0.016)
        self.assertEqual(len(ctx.frames), 2, "every tick must finalize a scene frame")
        rects_first = [op for op in ctx.frames[0] if op[0] == "rect"]
        rects_second = [op for op in ctx.frames[1] if op[0] == "rect"]
        self.assertGreaterEqual(len(rects_first), 1, "each scene frame must paint content")
        self.assertNotEqual(
            [op[1:] for op in rects_first],
            [op[1:] for op in rects_second],
            "frame content must change across ticks (animation drives presents and checksum variation)",
        )

    def test_headless_matrix_run_still_completes(self) -> None:
        runtime = UnifiedRuntime(
            matrix=WindowMatrix(height=64, width=64),
            target=_RecordingMatrixTarget(),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=_FakeSensorManager(),
            capability_decider=lambda _cap: True,
        )
        result = runtime.run_app(SMOKE_APP_DIR, max_ticks=2, target_fps=1000)
        self.assertEqual(result.ticks_run, 2)
        self.assertFalse(result.stopped_by_energy_safety)


if __name__ == "__main__":
    unittest.main()