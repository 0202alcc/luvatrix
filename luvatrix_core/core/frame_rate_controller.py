from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Callable


@dataclass
class FrameRateController:
    """Controls simulation cadence and optional present cadence."""

    target_fps: int
    present_fps: int | None = None
    precision_sleep_min_fps: int = 90
    precision_sleep_cushion_s: float = 0.001
    _next_present_at: float | None = None
    _next_tick_at: float | None = None
    _last_tick_interval: float | None = None

    def __post_init__(self) -> None:
        if self.target_fps <= 0:
            raise ValueError("target_fps must be > 0")
        if self.present_fps is not None and self.present_fps <= 0:
            raise ValueError("present_fps must be > 0 when provided")
        if self.present_fps is not None and self.present_fps > self.target_fps:
            self.present_fps = self.target_fps
        if self.precision_sleep_min_fps <= 0:
            raise ValueError("precision_sleep_min_fps must be > 0")
        if self.precision_sleep_cushion_s < 0.0:
            raise ValueError("precision_sleep_cushion_s must be >= 0")

    @property
    def target_dt(self) -> float:
        return 1.0 / float(self.target_fps)

    @property
    def present_dt(self) -> float:
        fps = self.target_fps if self.present_fps is None else self.present_fps
        return 1.0 / float(fps)

    def reset_deadline(self) -> None:
        """Clear the monotonic tick deadline after idle pauses or rate resets."""
        self._next_tick_at = None
        self._last_tick_interval = None

    def set_target_fps(self, target_fps: int, present_fps: int | None = None) -> None:
        if target_fps <= 0:
            raise ValueError("target_fps must be > 0")
        if present_fps is not None:
            if present_fps <= 0:
                raise ValueError("present_fps must be > 0 when provided")
            self.present_fps = min(int(present_fps), int(target_fps))
        elif self.present_fps is not None and self.present_fps > target_fps:
            self.present_fps = int(target_fps)
        self.target_fps = int(target_fps)
        self.reset_deadline()
        self._next_present_at = None

    def should_present(self, now: float) -> bool:
        if self._next_present_at is None:
            self._next_present_at = now
        if now < self._next_present_at:
            return False
        dt = self.present_dt
        while self._next_present_at <= now:
            self._next_present_at += dt
        return True

    def compute_sleep(
        self,
        loop_started_at: float,
        loop_finished_at: float,
        throttle_multiplier: float = 1.0,
    ) -> float:
        if self.target_fps <= 0:
            raise ValueError("target_fps must be > 0")
        if throttle_multiplier <= 0:
            raise ValueError("throttle_multiplier must be > 0")
        interval = self.target_dt * float(throttle_multiplier)
        started = float(loop_started_at)
        effective_now = max(started, float(loop_finished_at))

        if (
            self._next_tick_at is None
            or self._last_tick_interval is None
            or abs(interval - self._last_tick_interval) > 1e-12
            or effective_now <= self._next_tick_at - interval
        ):
            self._next_tick_at = started + interval
            self._last_tick_interval = interval
        else:
            self._next_tick_at += interval
            if effective_now - self._next_tick_at > interval:
                # Stalled more than one full frame behind: re-anchor cleanly to avoid catch-up bursts.
                self._next_tick_at = effective_now
                return 0.0

        return max(0.0, self._next_tick_at - effective_now)

    def _precision_cushion(self, interval: float, effective_fps: float) -> float:
        if self.precision_sleep_cushion_s <= 0.0:
            return 0.0
        if effective_fps < float(self.precision_sleep_min_fps):
            return 0.0
        return min(float(self.precision_sleep_cushion_s), interval * 0.25)

    def wait_for_next_tick(
        self,
        loop_started_at: float,
        loop_finished_at: float | None = None,
        throttle_multiplier: float = 1.0,
        *,
        allow_precision_spin: bool = True,
        clock: Callable[[], float] = time.perf_counter,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> float:
        finished = clock() if loop_finished_at is None else float(loop_finished_at)
        remaining = self.compute_sleep(
            loop_started_at=loop_started_at,
            loop_finished_at=finished,
            throttle_multiplier=throttle_multiplier,
        )
        if remaining <= 0.0:
            return 0.0

        deadline = self._next_tick_at
        interval = self.target_dt * float(throttle_multiplier)
        effective_fps = float(self.target_fps) / float(throttle_multiplier)
        cushion = (
            self._precision_cushion(interval, effective_fps)
            if allow_precision_spin
            else 0.0
        )
        if deadline is None or cushion <= 0.0:
            sleep_fn(remaining)
            return remaining

        coarse_sleep = remaining - cushion
        if coarse_sleep > 0.0:
            sleep_fn(coarse_sleep)

        now = clock()
        spin_limit_at = now + cushion
        stalled = 0
        while now < deadline and now < spin_limit_at:
            sleep_fn(0.0)
            next_now = clock()
            if next_now <= now:
                stalled += 1
                if stalled >= 64:
                    break
            else:
                stalled = 0
            now = next_now
        return remaining
