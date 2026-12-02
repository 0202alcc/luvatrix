from __future__ import annotations

from dataclasses import dataclass
import logging
import os
import threading
import time
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .window_matrix import CallBlitEvent, WindowMatrix

from .matrix_viewport import MatrixViewport
from luvatrix_core import accel
from luvatrix_core.perf.copy_telemetry import begin_copy_telemetry_frame, snapshot_copy_telemetry
from luvatrix_core.targets.base import DisplayFrame, RenderTarget

LOGGER = logging.getLogger(__name__)

try:
    # From-import of a missing extension submodule raises plain ImportError,
    # not ModuleNotFoundError; catch the broad form like window_matrix does.
    from luvatrix_core import _matrix_rs as _rs_present  # type: ignore[import-not-found]
except ImportError:
    _rs_present = None  # type: ignore[assignment]

_RS_DISABLE_ENV = "LUVATRIX_DISABLE_MATRIX_RS"


def _numpy():
    np = getattr(accel, "_np", None)
    if np is not None:
        return np
    try:
        import numpy as np  # type: ignore
    except Exception:
        return None
    return np


@dataclass(frozen=True)
class RenderTick:
    event: CallBlitEvent
    frame: DisplayFrame


class DisplayRuntime:
    """Consumes call_blit events and forwards committed frames to a render target."""

    def __init__(self, matrix: WindowMatrix, target: RenderTarget) -> None:
        self._matrix = matrix
        self._target = target
        self._running = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._target_started = False
        self._last_error: Exception | None = None
        self._last_copy_telemetry: dict[str, int] = {}
        self._last_presented_revision: int | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._target.start()
        self._target_started = True
        self._running.set()
        self._thread = threading.Thread(target=self._run_loop, name="luvatrix-display", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running.clear()
        if self._thread:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self._target_started:
            self._target.stop()
            self._target_started = False

    def run_main_thread(self, timeout: float = 0.0, idle_sleep: float = 1 / 240) -> None:
        """Run render loop on the caller thread, pumping target events and stopping on close."""
        if idle_sleep < 0:
            raise ValueError("idle_sleep must be >= 0")
        if self._target_started:
            raise RuntimeError("runtime target is already started")
        self._target.start()
        self._target_started = True
        self._running.set()
        try:
            while self._running.is_set():
                self._pump_target_events()
                if self._target_should_close():
                    self._running.clear()
                    break
                tick = self.run_once(timeout=timeout)
                if tick is None and idle_sleep > 0:
                    time.sleep(idle_sleep)
        finally:
            self.stop()

    def run_once(self, timeout: float | None = None) -> RenderTick | None:
        begin_copy_telemetry_frame()
        event = self._matrix.pop_call_blit(timeout=timeout)
        if event is None:
            self._last_copy_telemetry = snapshot_copy_telemetry()
            return None

        # Coalesce queued blits to newest revision so frame data and revision stay aligned.
        dirty_rect = event.dirty_rect
        requires_snapshot = not event.transform_only
        while True:
            newer = self._matrix.pop_call_blit(timeout=None)
            if newer is None:
                break
            if not newer.transform_only:
                dirty_rect = _union_dirty_rects(dirty_rect, newer.dirty_rect)
                requires_snapshot = True
            event = newer

        target_supports_viewport = bool(getattr(self._target, "supports_matrix_viewport", lambda: False)())
        if requires_snapshot or not target_supports_viewport:
            snapshot = self._matrix.read_revision_snapshot(event.revision)
            if snapshot is None:
                snapshot = self._matrix.read_snapshot()
            if event.viewport is not None and not target_supports_viewport:
                snapshot = _crop_viewport(snapshot, event.viewport)
                frame = _build_frame(snapshot=snapshot, revision=event.revision, dirty_rect=None)
            else:
                if self._last_presented_revision is None:
                    dirty_rect = None
                frame = _build_frame(
                    snapshot=snapshot,
                    revision=event.revision,
                    dirty_rect=dirty_rect,
                    viewport=event.viewport,
                )
        else:
            frame = DisplayFrame(
                revision=event.revision,
                width=self._matrix.width,
                height=self._matrix.height,
                rgba=None,
                dirty_rect=(0, 0, 0, 0),
                viewport=event.viewport,
            )
        self._target.present_frame(frame)
        self._last_presented_revision = event.revision
        self._last_copy_telemetry = snapshot_copy_telemetry()
        return RenderTick(event=event, frame=frame)

    def _run_loop(self) -> None:
        while self._running.is_set():
            try:
                self._pump_target_events()
                if self._target_should_close():
                    self._running.clear()
                    break
                self.run_once(timeout=0.1)
            except Exception as exc:  # noqa: BLE001
                self._last_error = exc
                LOGGER.exception("DisplayRuntime render loop failed: %s", exc)
                self._running.clear()
                break

    def _pump_target_events(self) -> None:
        self._target.pump_events()

    def _target_should_close(self) -> bool:
        return self._target.should_close()

    @property
    def last_error(self) -> Exception | None:
        return self._last_error

    @property
    def last_copy_telemetry(self) -> dict[str, int]:
        return dict(self._last_copy_telemetry)


def _build_frame(
    snapshot: object,
    revision: int,
    dirty_rect: tuple[int, int, int, int] | None = None,
    viewport: MatrixViewport | None = None,
) -> DisplayFrame:
    if snapshot.ndim != 3 or snapshot.shape[2] != 4:
        raise ValueError(f"invalid snapshot shape: {tuple(snapshot.shape)}")
    if not accel.is_uint8(snapshot):
        raise ValueError(f"invalid snapshot dtype: {snapshot.dtype}")
    height, width, _ = snapshot.shape
    return DisplayFrame(
        revision=revision,
        width=int(width),
        height=int(height),
        rgba=snapshot,
        dirty_rect=dirty_rect,
        viewport=viewport,
    )


def _crop_viewport(snapshot: object, viewport: MatrixViewport) -> object:
    """CPU fallback for targets without a retained Matrix texture."""
    if _rs_present is not None and os.environ.get(_RS_DISABLE_ENV, "0") != "1":
        cropped = _crop_viewport_rs(snapshot, viewport)
        if cropped is not None:
            return cropped
    output = accel.zeros((viewport.height, viewport.width, 4))
    for destination_y in range(viewport.height):
        source_y = (viewport.y + destination_y) % snapshot.shape[0] if viewport.wrap_y else viewport.y + destination_y
        for destination_x in range(viewport.width):
            source_x = (viewport.x + destination_x) % snapshot.shape[1] if viewport.wrap_x else viewport.x + destination_x
            output[destination_y, destination_x, :] = snapshot[source_y, source_x, :]
    return output


def _crop_viewport_rs(snapshot: object, viewport: MatrixViewport) -> object | None:
    """Rust viewport crop for numpy/torch uint8 frames; ``None`` means fall back.

    Returns the same backend type it receives (numpy in -> numpy out, torch in
    -> torch out) so downstream presenters see no type change.
    """
    np = _numpy()
    if np is None:
        return None
    restore_torch = False
    torch = accel._torch
    if torch is not None and torch.is_tensor(snapshot):
        if snapshot.dtype != torch.uint8 or not snapshot.is_cpu:
            return None
        try:
            view = snapshot.numpy()
        except Exception:
            return None
        restore_torch = True
    elif isinstance(snapshot, np.ndarray):
        view = snapshot
    else:
        return None
    if view.dtype != np.uint8 or view.ndim != 3 or int(view.shape[2]) != 4:
        return None
    cropped = np.empty((int(viewport.height), int(viewport.width), 4), dtype=np.uint8)
    _rs_present.crop_viewport_rgba_u8(
        view,
        int(viewport.x),
        int(viewport.y),
        int(viewport.width),
        int(viewport.height),
        bool(viewport.wrap_x),
        bool(viewport.wrap_y),
        cropped,
    )
    if restore_torch:
        return torch.from_numpy(cropped)
    return cropped


def _union_dirty_rects(
    first: tuple[int, int, int, int] | None,
    second: tuple[int, int, int, int] | None,
) -> tuple[int, int, int, int] | None:
    if first is None or second is None:
        return None
    left = min(first[0], second[0])
    top = min(first[1], second[1])
    right = max(first[0] + first[2], second[0] + second[2])
    bottom = max(first[1] + first[3], second[1] + second[3])
    return (left, top, right - left, bottom - top)
