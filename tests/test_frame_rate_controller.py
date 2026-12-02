from __future__ import annotations

import unittest

from luvatrix_core.core.frame_rate_controller import FrameRateController


class FrameRateControllerTests(unittest.TestCase):
    def test_rejects_invalid_target_fps(self) -> None:
        with self.assertRaises(ValueError):
            FrameRateController(target_fps=0)

    def test_rejects_invalid_present_fps(self) -> None:
        with self.assertRaises(ValueError):
            FrameRateController(target_fps=60, present_fps=0)

    def test_present_fps_is_clamped_to_target_fps(self) -> None:
        rate = FrameRateController(target_fps=60, present_fps=240)
        self.assertEqual(rate.present_fps, 60)

    def test_present_fps_allows_scene_default_120_when_target_matches(self) -> None:
        rate = FrameRateController(target_fps=120, present_fps=120)
        self.assertEqual(rate.present_fps, 120)

    def test_should_present_tracks_cadence(self) -> None:
        rate = FrameRateController(target_fps=120, present_fps=30)
        dt = 1.0 / 120.0
        now = 0.0
        presented = 0
        for _ in range(120):
            if rate.should_present(now):
                presented += 1
            now += dt
        self.assertEqual(presented, 30)

    def test_should_present_recovers_after_stall(self) -> None:
        rate = FrameRateController(target_fps=60, present_fps=20)
        self.assertTrue(rate.should_present(0.0))
        # Long pause should not force multiple immediate presents on resume.
        self.assertTrue(rate.should_present(1.0))
        self.assertFalse(rate.should_present(1.0))

    def test_compute_sleep_handles_negative_elapsed(self) -> None:
        rate = FrameRateController(target_fps=100)
        sleep_for = rate.compute_sleep(loop_started_at=10.0, loop_finished_at=9.0)
        self.assertAlmostEqual(sleep_for, 0.01, places=6)

    def test_compute_sleep_rejects_invalid_throttle(self) -> None:
        rate = FrameRateController(target_fps=60)
        with self.assertRaises(ValueError):
            rate.compute_sleep(loop_started_at=0.0, loop_finished_at=0.0, throttle_multiplier=0.0)

    def test_deadline_pacing_compensates_for_sleep_overshoot_without_drift(self) -> None:
        rate = FrameRateController(target_fps=120)
        now = 100.0
        work_s = 0.002
        os_sleep_overshoot_s = 0.0009  # Typical macOS timer coalescing overshoot.

        start = now
        for _ in range(120):
            tick_start = now
            now += work_s
            sleep_for = rate.compute_sleep(loop_started_at=tick_start, loop_finished_at=now)
            if sleep_for > 0.0:
                now += sleep_for + os_sleep_overshoot_s
        elapsed = now - start
        measured_fps = 120.0 / elapsed
        # Relative sleep loses ~0.9ms/tick (~107 FPS); monotonic deadline holds ~120 FPS.
        self.assertGreaterEqual(measured_fps, 119.0)
        self.assertLessEqual(measured_fps, 121.0)

    def test_deadline_resets_after_stall_without_burst_catchup(self) -> None:
        rate = FrameRateController(target_fps=120)
        dt = rate.target_dt

        first_sleep = rate.compute_sleep(loop_started_at=10.0, loop_finished_at=10.002)
        self.assertAlmostEqual(first_sleep, dt - 0.002, places=6)

        # Simulate a 100ms stall (> 1 frame behind).
        stall_sleep = rate.compute_sleep(loop_started_at=10.100, loop_finished_at=10.102)
        self.assertEqual(stall_sleep, 0.0)

        # Immediately following normal tick must resume normal pacing, NOT burst with 0.0 sleep.
        recovery_sleep = rate.compute_sleep(loop_started_at=10.102, loop_finished_at=10.104)
        self.assertAlmostEqual(recovery_sleep, dt - 0.002, places=6)

    def test_dynamic_fps_change_reanchors_deadline_cleanly(self) -> None:
        rate = FrameRateController(target_fps=60)
        s1 = rate.compute_sleep(loop_started_at=1.0, loop_finished_at=1.002)
        self.assertAlmostEqual(s1, (1.0 / 60.0) - 0.002, places=6)

        # Switch dynamically to 120 FPS via helper.
        rate.set_target_fps(120)
        s2 = rate.compute_sleep(loop_started_at=1.017, loop_finished_at=1.019)
        self.assertAlmostEqual(s2, (1.0 / 120.0) - 0.002, places=6)

        # Direct attribute mutation must also re-anchor cleanly.
        rate.target_fps = 30
        s3 = rate.compute_sleep(loop_started_at=1.026, loop_finished_at=1.028)
        self.assertAlmostEqual(s3, (1.0 / 30.0) - 0.002, places=6)

        # Throttle multiplier change must re-anchor cleanly.
        s4 = rate.compute_sleep(loop_started_at=1.060, loop_finished_at=1.062, throttle_multiplier=2.0)
        self.assertAlmostEqual(s4, (2.0 / 30.0) - 0.002, places=6)

    def test_wait_for_next_tick_uses_bounded_precision_cushion_at_high_fps(self) -> None:
        rate = FrameRateController(target_fps=120)
        clock_now = [50.002]
        sleep_calls: list[float] = []

        def fake_clock() -> float:
            return clock_now[0]

        def fake_sleep(duration: float) -> None:
            sleep_calls.append(duration)
            if duration > 0.0:
                # Simulate macOS +0.6ms timer overshoot on coarse sleep.
                clock_now[0] += duration + 0.0006
            else:
                clock_now[0] += 0.0001

        rate.wait_for_next_tick(
            loop_started_at=50.0,
            loop_finished_at=50.002,
            clock=fake_clock,
            sleep_fn=fake_sleep,
        )

        # Coarse sleep should be reduced by the cushion, followed by bounded yield(0.0).
        self.assertGreaterEqual(len(sleep_calls), 2)
        self.assertGreater(sleep_calls[0], 0.0)
        self.assertLess(sleep_calls[0], rate.target_dt - 0.002)
        self.assertTrue(all(call == 0.0 for call in sleep_calls[1:]))
        # Landed right on the 8.333ms deadline without a full +0.6ms overshoot.
        self.assertAlmostEqual(clock_now[0], 50.0 + rate.target_dt, delta=0.00015)

    def test_wait_for_next_tick_does_not_spin_at_low_fps_or_throttled(self) -> None:
        for target_fps, throttle in ((30, 1.0), (60, 1.0), (120, 2.0)):
            rate = FrameRateController(target_fps=target_fps)
            clock_now = [10.002]
            sleep_calls: list[float] = []

            def fake_sleep(duration: float, _calls=sleep_calls, _clk=clock_now) -> None:
                _calls.append(duration)
                _clk[0] += duration

            rate.wait_for_next_tick(
                loop_started_at=10.0,
                loop_finished_at=10.002,
                throttle_multiplier=throttle,
                clock=lambda _clk=clock_now: _clk[0],
                sleep_fn=fake_sleep,
            )
            self.assertEqual(len(sleep_calls), 1, f"unexpected spin for fps={target_fps} throttle={throttle}")
            self.assertGreater(sleep_calls[0], 0.0)

    def test_reset_deadline_clears_stale_schedule(self) -> None:
        rate = FrameRateController(target_fps=120)
        rate.compute_sleep(loop_started_at=1.0, loop_finished_at=1.002)
        rate.reset_deadline()
        s = rate.compute_sleep(loop_started_at=2.0, loop_finished_at=2.002)
        self.assertAlmostEqual(s, rate.target_dt - 0.002, places=6)


if __name__ == "__main__":
    unittest.main()
