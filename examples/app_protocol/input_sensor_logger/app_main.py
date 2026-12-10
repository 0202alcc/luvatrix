from __future__ import annotations

import os
import time

from luvatrix_core import accel
from luvatrix_core.core.window_matrix import FullRewrite, WriteBatch


def _parse_sensors_from_env() -> list[str]:
    raw = os.getenv("LUVATRIX_LOGGER_SENSORS", "thermal.temperature,power.voltage_current")
    out = [s.strip() for s in raw.split(",") if s.strip()]
    if not out:
        return ["thermal.temperature", "power.voltage_current"]
    return out


class InputSensorLoggerApp:
    def __init__(self) -> None:
        self._sensors = _parse_sensors_from_env()
        self._sensor_interval_s = float(os.getenv("LUVATRIX_LOGGER_SENSOR_INTERVAL", "0.5"))
        self._last_sensor_log = 0.0
        self._ticks = 0
        self._pointer = (8.0, 8.0)
        self._sensor_status: dict[str, str] = {}
        self._size: tuple[float, float] | None = None

    def init(self, ctx) -> None:
        print("[logger-app] init")
        print(f"[logger-app] sensors={self._sensors}")
        snap = ctx.read_matrix_snapshot()
        h, w, _ = snap.shape
        ctx.submit_write_batch(WriteBatch([FullRewrite(accel.zeros((h, w, 4)))]))

    def loop(self, ctx, dt: float) -> None:
        events = ctx.poll_hdi_events(max_events=128)
        for event in events:
            print(
                "[hdi]",
                f"device={event.device}",
                f"type={event.event_type}",
                f"status={event.status}",
                f"payload={event.payload}",
            )
            payload = event.payload if isinstance(event.payload, dict) else {}
            if event.device == "mouse" and "x" in payload and "y" in payload:
                try:
                    self._pointer = (float(payload["x"]), float(payload["y"]))
                except (TypeError, ValueError):
                    pass
        now = time.perf_counter()
        if now - self._last_sensor_log >= self._sensor_interval_s:
            self._last_sensor_log = now
            for sensor in self._sensors:
                sample = ctx.read_sensor(sensor)
                self._sensor_status[sensor] = str(sample.status)
                print(
                    "[sensor]",
                    f"type={sample.sensor_type}",
                    f"status={sample.status}",
                    f"value={sample.value}",
                    f"unit={sample.unit}",
                )
        self._ticks += 1
        self._draw_frame(ctx)

    def stop(self, ctx) -> None:
        print("[logger-app] stop")

    def _draw_frame(self, ctx) -> None:
        # Scene path when the scene graph is available (Metal targets, CPU
        # scene target); matrix fallback otherwise (headless keeps working —
        # init already wrote the blank matrix frame). Platform-neutral: no
        # target-specific imports, no torch.
        if not ctx.supports_scene_graph:
            return
        if self._size is None:
            snap = ctx.read_matrix_snapshot()
            h, w, _ = snap.shape
            self._size = (float(w), float(h))
        width, height = self._size
        ctx.begin_scene_frame()
        ctx.clear_scene((16, 18, 24, 255))
        # Sensor status bars across the top: green for OK, red otherwise.
        # On runners the sensors read UNAVAILABLE, which still paints real
        # (non-blank) content driven by the sensor coverage.
        bar_width = max(8.0, width / max(1, len(self._sensors)) - 8.0)
        for index, sensor in enumerate(self._sensors):
            ok = self._sensor_status.get(sensor) == "OK"
            color = (46, 204, 113, 255) if ok else (231, 76, 60, 255)
            ctx.draw_rect(
                x=8.0 + index * (bar_width + 8.0),
                y=8.0,
                width=bar_width,
                height=24.0,
                color_rgba=color,
            )
        # Moving marker: varies every tick so scene presents keep flowing (no
        # dedup stall) and consecutive drawable checksums differ.
        marker_x = 8.0 + (self._ticks * 16) % max(32.0, width - 24.0)
        ctx.draw_rect(
            x=marker_x,
            y=height * 0.5,
            width=12.0,
            height=12.0,
            color_rgba=((self._ticks * 7) % 256, 180, 220, 255),
        )
        # HDI pointer marker: proof that pointer events reach the scene content.
        pointer_x = min(max(0.0, self._pointer[0]), max(0.0, width - 8.0))
        pointer_y = min(max(0.0, self._pointer[1]), max(0.0, height - 8.0))
        ctx.draw_rect(x=pointer_x, y=pointer_y, width=8.0, height=8.0, color_rgba=(240, 240, 240, 255))
        ctx.finalize_scene_frame()


def create():
    return InputSensorLoggerApp()