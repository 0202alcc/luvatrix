from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

from luvatrix_core.core.hdi_thread import HDIEvent, HDIThread
from luvatrix_core.core.energy_safety import EnergySafetyDecision
from luvatrix_core.core.sensor_manager import SensorManagerThread, SensorSample
from luvatrix_core.core.unified_runtime import UnifiedRuntime
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.targets.base import DisplayFrame, RenderTarget


class _NoopHDISource:
    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        return []


class _FakeSensorManager(SensorManagerThread):
    def __init__(self) -> None:
        super().__init__(providers={})
        self.started = 0
        self.stopped = 0
        self.set_calls: list[tuple[str, bool, str]] = []

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    def read_sensor(self, sensor_type: str) -> SensorSample:
        return SensorSample(
            sample_id=1,
            ts_ns=1,
            sensor_type=sensor_type,
            status="UNAVAILABLE",
            value=None,
            unit=None,
        )

    def set_sensor_enabled(self, sensor_type: str, enabled: bool, actor: str = "runtime") -> bool:
        self.set_calls.append((sensor_type, enabled, actor))
        return True


class _RecordingTarget(RenderTarget):
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0
        self.presented: list[DisplayFrame] = []
        self.pumped = 0

    def start(self) -> None:
        self.started += 1

    def present_frame(self, frame: DisplayFrame) -> None:
        self.presented.append(frame)

    def stop(self) -> None:
        self.stopped += 1

    def pump_events(self) -> None:
        self.pumped += 1

    def should_close(self) -> bool:
        return False


class _RecordingHDI(HDIThread):
    def __init__(self, events: list[str]) -> None:
        super().__init__(source=_NoopHDISource())
        self._events = events

    def start(self) -> None:
        self._events.append("hdi-started")

    def stop(self) -> None:
        self._events.append("hdi-stopped")


class _CriticalEnergySafety:
    def __init__(self) -> None:
        self.calls = 0

    def evaluate(self) -> EnergySafetyDecision:
        self.calls += 1
        return EnergySafetyDecision(
            state="CRITICAL",
            throttle_multiplier=2.0,
            should_shutdown=True,
            reason="test",
            thermal_c=100.0,
            power_w=100.0,
        )


class UnifiedRuntimeTests(unittest.TestCase):
    def test_manual_hdi_collection_happens_immediately_before_app_loop(self) -> None:
        events: list[str] = []

        class _ManualHDI(HDIThread):
            def __init__(self) -> None:
                super().__init__(source=_NoopHDISource(), background_poll=False)

            def start(self) -> None:
                events.append("hdi-started")

            def collect_once(self) -> None:
                events.append("hdi-collected")

            def mark_loop(self) -> None:
                events.append("app-loop")

            def stop(self) -> None:
                events.append("hdi-stopped")

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                'app_id = "test.manual-hdi"\nprotocol_version = "1"\nentrypoint = "app_main:create"\n'
                'required_capabilities = ["window.write"]\noptional_capabilities = []\n',
                encoding="utf-8",
            )
            (app_dir / "app_main.py").write_text(
                "class App:\n"
                "    def init(self, ctx): pass\n"
                "    def loop(self, ctx, dt): ctx.hdi.mark_loop()\n"
                "    def stop(self, ctx): pass\n"
                "def create(): return App()\n",
                encoding="utf-8",
            )
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(height=1, width=1),
                target=_RecordingTarget(),
                hdi=_ManualHDI(),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
            )

            runtime.run_app(app_dir, max_ticks=1, target_fps=1000)

        self.assertEqual(events[:3], ["hdi-started", "hdi-collected", "app-loop"])

    def test_required_hdi_polling_is_not_deferred_past_first_frame(self) -> None:
        events: list[str] = []

        class _OrderedTarget(_RecordingTarget):
            def present_frame(self, frame: DisplayFrame) -> None:
                events.append("frame-presented")
                super().present_frame(frame)

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                'app_id = "test.required-hdi"\nprotocol_version = "1"\nentrypoint = "app_main:create"\n'
                'required_capabilities = ["window.write", "hdi.touch"]\noptional_capabilities = []\n',
                encoding="utf-8",
            )
            (app_dir / "app_main.py").write_text(
                "from luvatrix_core import accel\n"
                "from luvatrix_core.core.window_matrix import FullRewrite, WriteBatch\n"
                "class App:\n"
                "    def init(self, ctx): pass\n"
                "    def loop(self, ctx, dt):\n"
                "        frame = accel.from_sequence([255, 255, 255, 255], (1, 1, 4))\n"
                "        ctx.submit_write_batch(WriteBatch([FullRewrite(frame)]))\n"
                "    def stop(self, ctx): pass\n"
                "def create(): return App()\n",
                encoding="utf-8",
            )
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(height=1, width=1),
                target=_OrderedTarget(),
                hdi=_RecordingHDI(events),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
            )

            runtime.run_app(
                app_dir,
                max_ticks=1,
                target_fps=1000,
                defer_hdi_polling_until_first_frame=True,
            )

        self.assertEqual(events[:2], ["hdi-started", "frame-presented"])

    def test_hdi_polling_starts_after_first_presented_frame_when_deferred(self) -> None:
        events: list[str] = []

        class _OrderedTarget(_RecordingTarget):
            def present_frame(self, frame: DisplayFrame) -> None:
                events.append("frame-presented")
                super().present_frame(frame)

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                'app_id = "test.deferred-hdi"\nprotocol_version = "1"\nentrypoint = "app_main:create"\n'
                'required_capabilities = ["window.write"]\noptional_capabilities = []\n',
                encoding="utf-8",
            )
            (app_dir / "app_main.py").write_text(
                "from luvatrix_core import accel\n"
                "from luvatrix_core.core.window_matrix import FullRewrite, WriteBatch\n"
                "class App:\n"
                "    def init(self, ctx): pass\n"
                "    def loop(self, ctx, dt):\n"
                "        frame = accel.from_sequence([255, 255, 255, 255], (1, 1, 4))\n"
                "        ctx.submit_write_batch(WriteBatch([FullRewrite(frame)]))\n"
                "    def stop(self, ctx): pass\n"
                "def create(): return App()\n",
                encoding="utf-8",
            )
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(height=1, width=1),
                target=_OrderedTarget(),
                hdi=_RecordingHDI(events),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
            )

            runtime.run_app(
                app_dir,
                max_ticks=2,
                target_fps=1000,
                defer_hdi_polling_until_first_frame=True,
            )

        self.assertEqual(events[:2], ["frame-presented", "hdi-started"])

    def test_optional_sensor_polling_starts_after_first_presented_frame_when_deferred(self) -> None:
        events: list[str] = []

        class _OrderedSensors(_FakeSensorManager):
            def start(self) -> None:
                events.append("sensors-started")
                super().start()

        class _OrderedTarget(_RecordingTarget):
            def present_frame(self, frame: DisplayFrame) -> None:
                events.append("frame-presented")
                super().present_frame(frame)

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.deferred-sensors"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write"]',
                        'optional_capabilities = ["sensor.thermal"]',
                    ]
                ),
                encoding="utf-8",
            )
            (app_dir / "app_main.py").write_text(
                "\n".join(
                    [
                        "from luvatrix_core import accel",
                        "from luvatrix_core.core.window_matrix import FullRewrite, WriteBatch",
                        "class App:",
                        "    def init(self, ctx): pass",
                        "    def loop(self, ctx, dt):",
                        "        frame = accel.from_sequence([255, 255, 255, 255], (1, 1, 4))",
                        "        ctx.submit_write_batch(WriteBatch([FullRewrite(frame)]))",
                        "    def stop(self, ctx): pass",
                        "def create(): return App()",
                    ]
                ),
                encoding="utf-8",
            )
            sensors = _OrderedSensors()
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(height=1, width=1),
                target=_OrderedTarget(),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=sensors,
                capability_decider=lambda _cap: True,
            )

            runtime.run_app(
                app_dir,
                max_ticks=2,
                target_fps=1000,
                defer_optional_sensor_polling_until_first_frame=True,
            )

        self.assertEqual(events[:2], ["frame-presented", "sensors-started"])
        self.assertEqual(sensors.started, 1)

    def test_required_sensor_polling_is_not_deferred_past_app_init(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.required-sensors"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write", "sensor.thermal"]',
                        "optional_capabilities = []",
                    ]
                ),
                encoding="utf-8",
            )
            (app_dir / "app_main.py").write_text(
                "\n".join(
                    [
                        "class App:",
                        "    def init(self, ctx):",
                        "        assert ctx.sensor_manager._thread_started_for_test()",
                        "    def loop(self, ctx, dt): pass",
                        "    def stop(self, ctx): pass",
                        "def create(): return App()",
                    ]
                ),
                encoding="utf-8",
            )

            class _RequiredSensors(_FakeSensorManager):
                def _thread_started_for_test(self) -> bool:
                    return self.started > 0

            sensors = _RequiredSensors()
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(height=1, width=1),
                target=_RecordingTarget(),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=sensors,
                capability_decider=lambda _cap: True,
            )

            runtime.run_app(
                app_dir,
                max_ticks=1,
                target_fps=1000,
                defer_optional_sensor_polling_until_first_frame=True,
            )

        self.assertEqual(sensors.started, 1)
    def test_origin_refs_toggle_setter_forces_full_invalidation(self) -> None:
        class _Lifecycle:
            def __init__(self) -> None:
                self.state = {"origin_refs_enabled": False}

        runtime = UnifiedRuntime(
            matrix=WindowMatrix(height=1, width=1),
            target=_RecordingTarget(),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=_FakeSensorManager(),
            capability_decider=lambda _cap: True,
        )
        lifecycle = _Lifecycle()
        setter = runtime._build_origin_refs_state_setter(lifecycle)  # type: ignore[attr-defined]
        self.assertIsNotNone(setter)
        assert setter is not None
        self.assertTrue(setter())
        self.assertTrue(bool(lifecycle.state["origin_refs_enabled"]))
        self.assertTrue(bool(lifecycle.state["force_full_invalidation"]))
        self.assertEqual(lifecycle.state["force_full_invalidation_reason"], "debug-menu-origin-refs-toggle")

    def test_unified_runtime_runs_app_and_presents_frames(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.unified"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write"]',
                        'optional_capabilities = ["sensor.thermal"]',
                    ]
                )
            )
            (app_dir / "app_main.py").write_text(
                "\n".join(
                    [
                        "import torch",
                        "from luvatrix_core.core.window_matrix import FullRewrite, WriteBatch",
                        "",
                        "class _App:",
                        "    def __init__(self):",
                        "        self._t = 0",
                        "",
                        "    def init(self, ctx):",
                        "        pass",
                        "",
                        "    def loop(self, ctx, dt):",
                        "        self._t += 1",
                        "        frame = torch.tensor([[[self._t % 255, 0, 0, 255]]], dtype=torch.uint8)",
                        "        ctx.submit_write_batch(WriteBatch([FullRewrite(frame)]))",
                        "",
                        "    def stop(self, ctx):",
                        "        pass",
                        "",
                        "def create():",
                        "    return _App()",
                    ]
                )
            )
            matrix = WindowMatrix(height=1, width=1)
            target = _RecordingTarget()
            hdi = HDIThread(source=_NoopHDISource())
            sensors = _FakeSensorManager()
            runtime = UnifiedRuntime(
                matrix=matrix,
                target=target,
                hdi=hdi,
                sensor_manager=sensors,
                capability_decider=lambda cap: True,
            )
            result = runtime.run_app(app_dir, max_ticks=5, target_fps=1000)
            self.assertEqual(result.ticks_run, 5)
            self.assertGreaterEqual(result.frames_presented, 1)
            self.assertFalse(result.stopped_by_energy_safety)
            self.assertEqual(target.started, 1)
            self.assertEqual(target.stopped, 1)
            self.assertGreaterEqual(len(target.presented), 1)
            self.assertEqual(runtime._runtime_telemetry()["frames_presented"], len(target.presented))
            self.assertEqual(sensors.started, 1)
            self.assertEqual(sensors.stopped, 1)
            self.assertEqual(matrix.revision, 5)
            self.assertIn(("thermal.temperature", True, "unified_runtime"), sensors.set_calls)

    def test_unified_runtime_uses_explicit_target_os_for_single_platform_app(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.unified.android"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'platform_support = ["android"]',
                        'required_capabilities = ["window.write"]',
                        "optional_capabilities = []",
                    ]
                )
            )
            (app_dir / "app_main.py").write_text(
                "\n".join(
                    [
                        "import torch",
                        "from luvatrix_core.core.window_matrix import FullRewrite, WriteBatch",
                        "",
                        "class _App:",
                        "    def init(self, ctx):",
                        "        pass",
                        "",
                        "    def loop(self, ctx, dt):",
                        "        frame = torch.tensor([[[1, 0, 0, 255]]], dtype=torch.uint8)",
                        "        ctx.submit_write_batch(WriteBatch([FullRewrite(frame)]))",
                        "",
                        "    def stop(self, ctx):",
                        "        pass",
                        "",
                        "def create():",
                        "    return _App()",
                    ]
                )
            )
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(height=1, width=1),
                target=_RecordingTarget(),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda cap: True,
                host_os="android",
                host_arch="arm64",
            )

            result = runtime.run_app(app_dir, max_ticks=1, target_fps=1000)

            self.assertEqual(result.ticks_run, 1)

    def test_on_targets_started_runs_after_target_start_before_app_init(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            marker = app_dir / "target_started"
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.unified.hook"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write"]',
                        "optional_capabilities = []",
                    ]
                )
            )
            (app_dir / "app_main.py").write_text(
                "\n".join(
                    [
                        "from pathlib import Path",
                        "",
                        "class _App:",
                        "    def init(self, ctx):",
                        f"        assert Path({str(marker)!r}).exists()",
                        "    def loop(self, ctx, dt):",
                        "        pass",
                        "    def stop(self, ctx):",
                        "        pass",
                        "",
                        "def create():",
                        "    return _App()",
                    ]
                )
            )
            target = _RecordingTarget()
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(height=1, width=1),
                target=target,
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
            )

            def on_targets_started() -> None:
                self.assertEqual(target.started, 1)
                marker.write_text("1", encoding="utf-8")

            runtime.run_app(app_dir, max_ticks=1, target_fps=1000, on_targets_started=on_targets_started)

    def test_unified_runtime_stops_when_energy_safety_requests_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.energy.stop"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write"]',
                        "optional_capabilities = []",
                    ]
                )
            )
            (app_dir / "app_main.py").write_text(
                "\n".join(
                    [
                        "class _App:",
                        "    def init(self, ctx):",
                        "        pass",
                        "    def loop(self, ctx, dt):",
                        "        raise AssertionError('loop should not execute when safety stops run')",
                        "    def stop(self, ctx):",
                        "        pass",
                        "def create():",
                        "    return _App()",
                    ]
                )
            )
            matrix = WindowMatrix(height=1, width=1)
            target = _RecordingTarget()
            hdi = HDIThread(source=_NoopHDISource())
            sensors = _FakeSensorManager()
            safety = _CriticalEnergySafety()
            runtime = UnifiedRuntime(
                matrix=matrix,
                target=target,
                hdi=hdi,
                sensor_manager=sensors,
                capability_decider=lambda cap: True,
                energy_safety=safety,
            )
            result = runtime.run_app(app_dir, max_ticks=5, target_fps=1000)
            self.assertEqual(result.ticks_run, 0)
            self.assertEqual(result.frames_presented, 0)
            self.assertTrue(result.stopped_by_energy_safety)
            self.assertEqual(safety.calls, 1)

    def test_unified_runtime_enables_new_av_sensor_capabilities(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.av.sensors"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write"]',
                        'optional_capabilities = ["sensor.camera", "sensor.display", "sensor.microphone", "sensor.speaker"]',
                    ]
                )
            )
            (app_dir / "app_main.py").write_text(
                "\n".join(
                    [
                        "class _App:",
                        "    def init(self, ctx):",
                        "        pass",
                        "    def loop(self, ctx, dt):",
                        "        pass",
                        "    def stop(self, ctx):",
                        "        pass",
                        "def create():",
                        "    return _App()",
                    ]
                )
            )
            matrix = WindowMatrix(height=1, width=1)
            target = _RecordingTarget()
            hdi = HDIThread(source=_NoopHDISource())
            sensors = _FakeSensorManager()
            runtime = UnifiedRuntime(
                matrix=matrix,
                target=target,
                hdi=hdi,
                sensor_manager=sensors,
                capability_decider=lambda cap: True,
            )
            runtime.run_app(app_dir, max_ticks=1, target_fps=1000)
            self.assertIn(("camera.permission", True, "unified_runtime"), sensors.set_calls)
            self.assertIn(("camera.device", True, "unified_runtime"), sensors.set_calls)
            self.assertIn(("display.refresh", True, "unified_runtime"), sensors.set_calls)
            self.assertIn(("microphone.device", True, "unified_runtime"), sensors.set_calls)
            self.assertIn(("speaker.device", True, "unified_runtime"), sensors.set_calls)

    def test_unified_runtime_can_cap_presentation_rate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.present.cap"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write"]',
                        "optional_capabilities = []",
                    ]
                )
            )
            (app_dir / "app_main.py").write_text(
                "\n".join(
                    [
                        "import torch",
                        "from luvatrix_core.core.window_matrix import FullRewrite, WriteBatch",
                        "",
                        "class _App:",
                        "    def __init__(self):",
                        "        self._t = 0",
                        "    def init(self, ctx):",
                        "        pass",
                        "    def loop(self, ctx, dt):",
                        "        self._t += 1",
                        "        frame = torch.tensor([[[self._t % 255, 0, 0, 255]]], dtype=torch.uint8)",
                        "        ctx.submit_write_batch(WriteBatch([FullRewrite(frame)]))",
                        "    def stop(self, ctx):",
                        "        pass",
                        "def create():",
                        "    return _App()",
                    ]
                )
            )
            matrix = WindowMatrix(height=1, width=1)
            target = _RecordingTarget()
            hdi = HDIThread(source=_NoopHDISource())
            sensors = _FakeSensorManager()
            runtime = UnifiedRuntime(
                matrix=matrix,
                target=target,
                hdi=hdi,
                sensor_manager=sensors,
                capability_decider=lambda cap: True,
            )
            result = runtime.run_app(app_dir, max_ticks=30, target_fps=120, present_fps=1)
            self.assertEqual(result.ticks_run, 30)
            # With a very low present cap, runtime should present far fewer frames than ticks.
            self.assertLessEqual(result.frames_presented, 2)

    def test_matrix_app_updates_at_target_rate_but_renders_at_present_rate(self) -> None:
        """High-rate input/update ticks must not force unused Matrix compositions."""
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            stats_path = app_dir / "stats.txt"
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.matrix.render-pacing"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write"]',
                        "optional_capabilities = []",
                        "",
                        "[render]",
                        'preferred = "matrix"',
                        'fallbacks = ["matrix"]',
                    ]
                ),
                encoding="utf-8",
            )
            (app_dir / "app_main.py").write_text(
                "\n".join(
                    [
                        "from pathlib import Path",
                        "from luvatrix.app import App",
                        "",
                        "class _App(App):",
                        "    def setup(self):",
                        "        self.updates = 0",
                        "        self.renders = 0",
                        "    def update(self, dt):",
                        "        self.updates += 1",
                        "    def render(self):",
                        "        self.renders += 1",
                        "    def teardown(self):",
                        f"        Path({str(stats_path)!r}).write_text(f'{{self.updates}},{{self.renders}}', encoding='utf-8')",
                        "def create():",
                        "    return _App()",
                    ]
                ),
                encoding="utf-8",
            )
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(height=1, width=1),
                target=_RecordingTarget(),
                hdi=HDIThread(source=_NoopHDISource()),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
            )

            result = runtime.run_app(app_dir, max_ticks=8, target_fps=120, present_fps=1)

            self.assertEqual(result.ticks_run, 8)
            self.assertEqual(stats_path.read_text(encoding="utf-8"), "8,1")

    def test_unified_runtime_supports_v2_python_process_lane(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            worker_cmd = [sys.executable, "-u", "worker.py"]
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.v2.process"',
                        'protocol_version = "2"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write"]',
                        "optional_capabilities = []",
                        "",
                        "[runtime]",
                        'kind = "process"',
                        'transport = "stdio_jsonl"',
                        f'command = ["{worker_cmd[0]}", "{worker_cmd[1]}", "{worker_cmd[2]}"]',
                    ]
                )
            )
            (app_dir / "app_main.py").write_text("def create():\n    return object()\n")
            (app_dir / "worker.py").write_text(
                "\n".join(
                    [
                        "from luvatrix_core.core.process_sdk import TickEvent, HostHello, run_stdio_jsonl",
                        "",
                        "class _Worker:",
                        "    def __init__(self):",
                        "        self._tick = 0",
                        "    def init(self, hello: HostHello) -> None:",
                        "        assert hello.width > 0 and hello.height > 0",
                        "    def tick(self, event: TickEvent):",
                        "        _ = event",
                        "        self._tick += 1",
                        "        return [{\"op\": \"solid_fill\", \"rgba\": [self._tick % 255, 0, 0, 255]}]",
                        "    def stop(self) -> None:",
                        "        pass",
                        "",
                        "if __name__ == \"__main__\":",
                        "    run_stdio_jsonl(_Worker())",
                    ]
                )
            )
            matrix = WindowMatrix(height=1, width=1)
            target = _RecordingTarget()
            hdi = HDIThread(source=_NoopHDISource())
            sensors = _FakeSensorManager()
            runtime = UnifiedRuntime(
                matrix=matrix,
                target=target,
                hdi=hdi,
                sensor_manager=sensors,
                capability_decider=lambda cap: True,
            )
            result = runtime.run_app(app_dir, max_ticks=3, target_fps=1000)
            self.assertEqual(result.ticks_run, 3)
            self.assertEqual(matrix.revision, 3)

    def test_unified_runtime_keyboard_interrupt_uses_graceful_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                "\n".join(
                    [
                        'app_id = "test.keyboard.interrupt"',
                        'protocol_version = "1"',
                        'entrypoint = "app_main:create"',
                        'required_capabilities = ["window.write"]',
                        "optional_capabilities = []",
                    ]
                )
            )
            (app_dir / "app_main.py").write_text(
                "\n".join(
                    [
                        "class _App:",
                        "    def init(self, ctx):",
                        "        pass",
                        "    def loop(self, ctx, dt):",
                        "        raise KeyboardInterrupt()",
                        "    def stop(self, ctx):",
                        "        pass",
                        "def create():",
                        "    return _App()",
                    ]
                )
            )
            matrix = WindowMatrix(height=1, width=1)
            target = _RecordingTarget()
            hdi = HDIThread(source=_NoopHDISource())
            sensors = _FakeSensorManager()
            runtime = UnifiedRuntime(
                matrix=matrix,
                target=target,
                hdi=hdi,
                sensor_manager=sensors,
                capability_decider=lambda cap: True,
            )
            result = runtime.run_app(app_dir, max_ticks=5, target_fps=1000)
            self.assertEqual(result.ticks_run, 0)
            self.assertEqual(result.frames_presented, 0)
            self.assertTrue(result.stopped_by_target_close)
            self.assertFalse(result.stopped_by_energy_safety)
            self.assertEqual(target.started, 1)
            self.assertEqual(target.stopped, 1)
            self.assertEqual(sensors.started, 1)
            self.assertEqual(sensors.stopped, 1)

    def test_unified_runtime_counts_pump_events_in_paced_tick_budget(self) -> None:
        import unittest.mock
        from luvatrix_core.core.frame_rate_controller import FrameRateController

        clock = [100.0]
        recorded_calls: list[tuple[float, float]] = []
        observed_dts: list[float] = []

        class _SlowPumpTarget(_RecordingTarget):
            def pump_events(self) -> None:
                super().pump_events()
                # Simulate 3ms spent inside AppKit pump_events().
                clock[0] += 0.003

        def fake_perf_counter() -> float:
            return clock[0]

        orig_wait = getattr(FrameRateController, "wait_for_next_tick", None)
        if orig_wait is None:
            self.fail("FrameRateController.wait_for_next_tick is not implemented")

        def spy_wait(self_ctrl, loop_started_at: float, loop_finished_at: float | None = None, throttle_multiplier: float = 1.0, **_kw) -> float:
            finished = clock[0] if loop_finished_at is None else loop_finished_at
            recorded_calls.append((loop_started_at, finished))
            sleep_for = self_ctrl.compute_sleep(
                loop_started_at=loop_started_at,
                loop_finished_at=finished,
                throttle_multiplier=throttle_multiplier,
            )
            clock[0] += sleep_for
            return sleep_for

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                'app_id = "test.pump.budget"\nprotocol_version = "1"\nentrypoint = "app_main:create"\n'
                'required_capabilities = ["window.write"]\noptional_capabilities = []\n',
                encoding="utf-8",
            )
            (app_dir / "app_main.py").write_text(
                "class _App:\n"
                "    def init(self, ctx): pass\n"
                "    def loop(self, ctx, dt): ctx._on_loop(dt)\n"
                "    def stop(self, ctx): pass\n"
                "def create(): return _App()\n",
                encoding="utf-8",
            )

            runtime = UnifiedRuntime(
                matrix=WindowMatrix(height=1, width=1),
                target=_SlowPumpTarget(),
                hdi=HDIThread(source=_NoopHDISource(), background_poll=False),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
            )
            orig_build = runtime._app_runtime.build_context

            def _build_with_hook(*args, **kwargs):
                ctx = orig_build(*args, **kwargs)

                def _on_loop(dt: float) -> None:
                    observed_dts.append(dt)
                    clock[0] += 0.001

                ctx._on_loop = _on_loop
                return ctx

            with (
                unittest.mock.patch.object(runtime._app_runtime, "build_context", side_effect=_build_with_hook),
                unittest.mock.patch("luvatrix_core.core.unified_runtime.time.perf_counter", side_effect=fake_perf_counter),
                unittest.mock.patch.object(FrameRateController, "wait_for_next_tick", spy_wait),
            ):
                result = runtime.run_app(app_dir, max_ticks=3, target_fps=120)

        self.assertEqual(result.ticks_run, 3)
        self.assertEqual(len(recorded_calls), 3)
        # Elapsed per tick passed to rate controller MUST include 3ms pump_events + 1ms loop = 4ms.
        for started, finished in recorded_calls:
            self.assertAlmostEqual(finished - started, 0.004, places=6)
        # Second and third ticks should observe accurate ~8.333ms dt.
        self.assertAlmostEqual(observed_dts[1], 1.0 / 120.0, places=5)
        self.assertAlmostEqual(observed_dts[2], 1.0 / 120.0, places=5)

    def test_unified_runtime_wires_scene_target_vsync_read_fd_and_tears_down_cleanly(self) -> None:
        import os
        import struct
        from luvatrix_core.core.scene_display_runtime import create_vsync_pipe, destroy_vsync_pipe

        pipe_fds = create_vsync_pipe()
        assert pipe_fds is not None
        read_fd, write_fd = pipe_fds
        lifecycle_order: list[str] = []
        presented_times: list[float | None] = []
        configured_fps: list[int] = []

        class _VsyncSceneTarget:
            def __init__(self) -> None:
                self._started = False

            def start(self) -> None:
                self._started = True
                lifecycle_order.append("target.start")

            def vsync_read_fd(self) -> int | None:
                return read_fd if self._started else None

            def set_vsync_preferred_fps(self, fps: int) -> None:
                configured_fps.append(int(fps))

            def present_scene(self, frame, target_present_time: float | None = None) -> None:
                presented_times.append(target_present_time)

            def pump_events(self) -> None:
                os.write(write_fd, struct.pack("<d", 42.25))

            def should_close(self) -> bool:
                return False

            def stop(self) -> None:
                lifecycle_order.append("target.stop")
                self._started = False
                destroy_vsync_pipe(read_fd, write_fd)

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.toml").write_text(
                'app_id = "test.vsync.wiring"\nprotocol_version = "1"\nentrypoint = "app_main:create"\n'
                'required_capabilities = ["window.write"]\noptional_capabilities = []\n',
                encoding="utf-8",
            )
            (app_dir / "app_main.py").write_text(
                "import time\n"
                "class _App:\n"
                "    def init(self, ctx): pass\n"
                "    def loop(self, ctx, dt):\n"
                "        ctx.begin_scene_frame()\n"
                "        ctx.clear_scene((0, 0, 0, 255))\n"
                "        ctx.finalize_scene_frame()\n"
                "        time.sleep(0.005)\n"
                "    def stop(self, ctx): pass\n"
                "def create(): return _App()\n",
                encoding="utf-8",
            )

            scene_target = _VsyncSceneTarget()
            runtime = UnifiedRuntime(
                matrix=WindowMatrix(height=2, width=2),
                target=_RecordingTarget(),
                scene_target=scene_target,
                render_mode="scene",
                hdi=HDIThread(source=_NoopHDISource(), background_poll=False),
                sensor_manager=_FakeSensorManager(),
                capability_decider=lambda _cap: True,
            )
            orig_stop_loop = runtime._scene_display_runtime.stop_present_loop

            def _tracked_stop_loop() -> None:
                lifecycle_order.append("scene_display.stop_present_loop")
                orig_stop_loop()

            runtime._scene_display_runtime.stop_present_loop = _tracked_stop_loop  # type: ignore[method-assign]
            result = runtime.run_app(app_dir, max_ticks=3, target_fps=120)

        self.assertEqual(result.ticks_run, 3)
        self.assertEqual(configured_fps, [120])
        self.assertIn(42.25, presented_times)
        self.assertLess(
            lifecycle_order.index("scene_display.stop_present_loop"),
            lifecycle_order.index("target.stop"),
        )


class SceneBackingScaleWiringTests(unittest.TestCase):
    class _Ctx:
        def __init__(self) -> None:
            self.provider = None

        def set_backing_scale_provider(self, provider) -> None:
            self.provider = provider

    def test_wire_connects_target_backing_scale(self) -> None:
        from luvatrix_core.core.unified_runtime import _wire_scene_backing_scale

        class _Target:
            def backing_scale(self) -> float:
                return 2.0

        ctx = self._Ctx()
        _wire_scene_backing_scale(ctx, _Target())
        self.assertIsNotNone(ctx.provider)
        self.assertEqual(ctx.provider(), 2.0)

    def test_wire_ignores_targets_without_scale(self) -> None:
        from luvatrix_core.core.unified_runtime import _wire_scene_backing_scale

        ctx = self._Ctx()
        _wire_scene_backing_scale(ctx, object())
        _wire_scene_backing_scale(ctx, None)
        self.assertIsNone(ctx.provider)

    def test_cpu_scene_target_reports_frame_display_ratio(self) -> None:
        from luvatrix_core.core.scene_graph import ClearNode, SceneFrame
        from luvatrix_core.targets.cpu_scene_target import CpuSceneTarget

        target = CpuSceneTarget(_RecordingTarget())
        target.start()
        try:
            self.assertEqual(target.backing_scale(), 1.0)
            target.present_scene(SceneFrame(0, 100, 100, 200, 200, 1, (ClearNode((0, 0, 0, 255)),)))
            self.assertEqual(target.backing_scale(), 2.0)
        finally:
            target.stop()


if __name__ == "__main__":
    unittest.main()
