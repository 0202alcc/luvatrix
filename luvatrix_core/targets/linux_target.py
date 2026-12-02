from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import threading
import time
from typing import Callable, Iterable

from luvatrix_core.core.matrix_viewport import MatrixViewport
from luvatrix_core.core.scene_graph import SceneFrame
from luvatrix_core.platform.linux.window_system import (
    HeadlessLinuxWindowSystem,
    LinuxBackendKind,
    LinuxWindowHDISource,
    LinuxWindowHandle,
    LinuxWindowSystem,
    NativeLinuxWindowSystem,
)
from luvatrix_core.targets.base import DisplayFrame, RenderTarget


@dataclass
class LinuxWindowTarget(RenderTarget):
    """Linux windowed render target conforming to both RenderTarget and SceneRenderTarget.

    Supports:
    - Matrix DisplayFrame presentation with dirty-rect forwarding and resident
      matrix viewport cropping (``supports_matrix_viewport() == True``).
    - Retained SceneFrame presentation with transform-only ``content_offset``
      fast-path when the underlying window system supports retained scene
      offsets, and pixel-accurate raster fallback otherwise.
    - Invalidation-driven presentation skipping clean duplicate revisions until
      content, offset, viewport, geometry, or an explicit ``invalidate()`` marks
      the surface dirty.
    """

    width: int
    height: int
    title: str = "Luvatrix"
    window_system: LinuxWindowSystem | None = None
    backend: LinuxBackendKind = "auto"
    presentation_mode: object = "stretch"
    lock_window_size: bool = False
    bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255)
    icon_path: str | Path | None = None
    initial_backing_scale: float = 1.0
    invalidation_driven: bool = True
    max_dimension: int = 16384

    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)
    _started: bool = field(default=False, init=False, repr=False)
    _window_handle: LinuxWindowHandle | None = field(default=None, init=False, repr=False)
    _last_backing_scale: float = field(default=1.0, init=False, repr=False)
    _last_geometry: tuple[float, float, float, float] | None = field(default=None, init=False, repr=False)
    _invalidated: bool = field(default=True, init=False, repr=False)
    _last_scene_frame: SceneFrame | None = field(default=None, init=False, repr=False)
    _last_matrix_key: tuple[object, ...] | None = field(default=None, init=False, repr=False)
    _resident_matrix_rgba: object | None = field(default=None, init=False, repr=False)
    _raster_buffer: object | None = field(default=None, init=False, repr=False)
    _telemetry: dict[str, int] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self._validate_dimensions(self.width, self.height)
        if self.window_system is None:
            if self.backend == "headless":
                self.window_system = HeadlessLinuxWindowSystem(backing_scale=self.initial_backing_scale)
            else:
                self.window_system = NativeLinuxWindowSystem(backend=self.backend)
        self._last_backing_scale = max(0.05, float(self.initial_backing_scale))

    @property
    def window_handle(self) -> LinuxWindowHandle | None:
        with self._lock:
            return self._window_handle

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            assert self.window_system is not None
            handle = self.window_system.create_window(
                self.width,
                self.height,
                self.title,
                presentation_mode=self.presentation_mode,
                lock_window_size=self.lock_window_size,
                bar_color_rgba=self.bar_color_rgba,
                icon_path=self.icon_path,
                backing_scale=self.initial_backing_scale,
            )
            self._window_handle = handle
            self._last_backing_scale = max(0.05, float(self.window_system.backing_scale(handle)))
            self._last_geometry = self.window_system.window_geometry(handle)
            self._invalidated = True
            self._last_scene_frame = None
            self._last_matrix_key = None
            self._started = True

    def stop(self) -> None:
        with self._lock:
            if not self._started:
                return
            assert self.window_system is not None
            handle = self._window_handle
            try:
                if handle is not None:
                    self.window_system.destroy_window(handle)
            finally:
                self._window_handle = None
                self._started = False
                self._last_scene_frame = None
                self._last_matrix_key = None
                self._resident_matrix_rgba = None
                self._raster_buffer = None
                self._invalidated = True

    def pump_events(self) -> None:
        with self._lock:
            if not self._started or self._window_handle is None or self.window_system is None:
                return
            self.window_system.pump_events()
            geom = self.window_system.window_geometry(self._window_handle)
            scale = max(0.05, float(self.window_system.backing_scale(self._window_handle)))
            if self._last_geometry is not None and (geom != self._last_geometry or scale != self._last_backing_scale):
                self._invalidated = True
                self._telemetry["invalidation_count"] = int(self._telemetry.get("invalidation_count", 0)) + 1
            self._last_geometry = geom
            self._last_backing_scale = scale

    def should_close(self) -> bool:
        with self._lock:
            if not self._started or self._window_handle is None or self.window_system is None:
                return False
            return not bool(self.window_system.is_window_open(self._window_handle))

    def is_active(self) -> bool:
        with self._lock:
            if not self._started or self._window_handle is None or self.window_system is None:
                return False
            return bool(self.window_system.is_window_active(self._window_handle))

    def window_geometry(self) -> tuple[float, float, float, float]:
        with self._lock:
            if not self._started or self._window_handle is None or self.window_system is None:
                return (0.0, 0.0, float(self.width), float(self.height))
            return self.window_system.window_geometry(self._window_handle)

    def backing_scale(self) -> float:
        with self._lock:
            if self._started and self._window_handle is not None and self.window_system is not None:
                self._last_backing_scale = max(0.05, float(self.window_system.backing_scale(self._window_handle)))
            return float(self._last_backing_scale)

    def supports_matrix_viewport(self) -> bool:
        return True

    def invalidate(self, reason: str = "explicit") -> None:
        _ = reason
        with self._lock:
            self._invalidated = True
            self._telemetry["invalidation_count"] = int(self._telemetry.get("invalidation_count", 0)) + 1

    def needs_present(self) -> bool:
        with self._lock:
            return bool(self._invalidated)

    def present_frame(self, frame: DisplayFrame) -> None:
        with self._lock:
            if not self._started or self._window_handle is None or self.window_system is None:
                raise RuntimeError("LinuxWindowTarget must be started before presenting frames")

            matrix_key = (
                int(frame.revision),
                int(frame.width),
                int(frame.height),
                frame.dirty_rect,
                frame.viewport,
                frame.rgba is None,
            )
            if self.invalidation_driven and not self._invalidated and self._last_matrix_key == matrix_key:
                self._telemetry["skipped_clean_presents"] = int(self._telemetry.get("skipped_clean_presents", 0)) + 1
                return

            started = time.perf_counter_ns()
            if frame.rgba is None:
                if self._resident_matrix_rgba is None:
                    raise ValueError("DisplayFrame.rgba is None without a resident matrix buffer")
                source = self._resident_matrix_rgba
                viewport_only = True
            else:
                self._validate_rgba(frame.rgba)
                from luvatrix_core import accel  # noqa: PLC0415

                source = accel.to_contiguous_numpy(frame.rgba)
                self._resident_matrix_rgba = source
                viewport_only = False

            if frame.viewport is not None:
                to_present = _crop_matrix_viewport(source, frame.viewport)
                out_w = int(frame.viewport.width)
                out_h = int(frame.viewport.height)
                effective_dirty = None
            else:
                to_present = source
                out_h, out_w = int(source.shape[0]), int(source.shape[1])
                effective_dirty = frame.dirty_rect

            self.window_system.present_rgba(
                self._window_handle,
                to_present,
                out_w,
                out_h,
                dirty_rect=effective_dirty,
            )
            elapsed_ns = time.perf_counter_ns() - started
            self._last_matrix_key = matrix_key
            self._invalidated = False
            self._telemetry["present_commits"] = int(self._telemetry.get("present_commits", 0)) + 1
            if viewport_only:
                self._telemetry["viewport_only_presents"] = int(self._telemetry.get("viewport_only_presents", 0)) + 1
            self._telemetry["last_cmt_ms_x10"] = int(elapsed_ns / 100_000)

    def present_scene(self, frame: SceneFrame, target_present_time: float | None = None) -> None:
        _ = target_present_time
        with self._lock:
            if not self._started or self._window_handle is None or self.window_system is None:
                raise RuntimeError("LinuxWindowTarget must be started before presenting scenes")

            if (
                self.invalidation_driven
                and not self._invalidated
                and self._last_scene_frame is not None
                and _is_identical_scene_revision(self._last_scene_frame, frame)
            ):
                self._telemetry["skipped_clean_presents"] = int(self._telemetry.get("skipped_clean_presents", 0)) + 1
                return

            started = time.perf_counter_ns()
            logical = max(1, int(frame.logical_width))
            self._last_backing_scale = max(0.05, float(frame.display_width) / float(logical))

            transform_method = getattr(self.window_system, "present_scene_offset", None)
            retained_method = getattr(self.window_system, "present_scene_retained", None)

            transform_only = (
                not self._invalidated
                and callable(transform_method)
                and _is_content_offset_only(self._last_scene_frame, frame)
            )
            presented_as_transform = False
            encode_ns = 0

            if transform_only:
                assert callable(transform_method)
                presented_as_transform = bool(
                    transform_method(
                        self._window_handle,
                        int(frame.revision),
                        float(frame.content_offset_x),
                        float(frame.content_offset_y),
                    )
                )

            if not presented_as_transform:
                handled_retained = False
                if callable(retained_method):
                    handled_retained = bool(retained_method(self._window_handle, frame))
                if not handled_retained:
                    from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame  # noqa: PLC0415

                    self._raster_buffer = rasterize_scene_frame(frame, out=self._raster_buffer)
                    encode_ns = time.perf_counter_ns() - started
                    self.window_system.present_rgba(
                        self._window_handle,
                        self._raster_buffer,
                        int(frame.display_width),
                        int(frame.display_height),
                        dirty_rect=None,
                    )
                else:
                    encode_ns = time.perf_counter_ns() - started

            present_ns = time.perf_counter_ns() - started
            self._last_scene_frame = frame
            self._invalidated = False
            self._telemetry["present_commits"] = int(self._telemetry.get("present_commits", 0)) + 1
            if presented_as_transform:
                self._telemetry["transform_commits"] = int(self._telemetry.get("transform_commits", 0)) + 1
                self._telemetry["geometry_cache_hits"] = int(self._telemetry.get("geometry_cache_hits", 0)) + 1
            else:
                self._telemetry["full_commits"] = int(self._telemetry.get("full_commits", 0)) + 1
            self._telemetry["last_enc_ms_x10"] = int(encode_ns / 100_000)
            self._telemetry["last_cmt_ms_x10"] = int(present_ns / 100_000)

    def consume_telemetry(self) -> dict[str, int]:
        with self._lock:
            return dict(self._telemetry)

    def _validate_dimensions(self, width: int, height: int) -> None:
        if int(width) <= 0 or int(height) <= 0:
            raise ValueError("width and height must be > 0")
        if int(width) > self.max_dimension or int(height) > self.max_dimension:
            raise ValueError(
                f"width/height exceed max_dimension={self.max_dimension}: got {width}x{height}"
            )

    def _validate_rgba(self, rgba: object) -> None:
        if not (hasattr(rgba, "shape") and hasattr(rgba, "ndim")):
            raise ValueError("rgba frame must be an array with .shape and .ndim")
        if int(getattr(rgba, "ndim")) != 3 or int(getattr(rgba, "shape")[2]) != 4:
            raise ValueError(f"rgba frame must have shape (H, W, 4), got {tuple(getattr(rgba, 'shape'))}")


@dataclass(frozen=True)
class LinuxRuntimeBundle:
    """Wired Linux target + HDI source + providers ready for UnifiedRuntime / CLI registration."""

    target: LinuxWindowTarget
    scene_target: LinuxWindowTarget
    hdi_source: LinuxWindowHDISource
    window_system: LinuxWindowSystem
    window_geometry_provider: Callable[[], tuple[float, float, float, float]]
    active_provider: Callable[[], bool]
    target_extent_provider: Callable[[], tuple[float, float]]
    on_targets_started: Callable[[], None]


def create_linux_window_target(
    *,
    width: int,
    height: int,
    title: str = "Luvatrix",
    backend: LinuxBackendKind = "auto",
    window_system: LinuxWindowSystem | None = None,
    presentation_mode: object = "stretch",
    lock_window_size: bool = False,
    bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255),
    icon_path: str | Path | None = None,
    backing_scale: float = 1.0,
    invalidation_driven: bool = True,
) -> LinuxWindowTarget:
    """Create a LinuxWindowTarget with lazy native backend resolution."""
    return LinuxWindowTarget(
        width=int(width),
        height=int(height),
        title=str(title),
        window_system=window_system,
        backend=backend,
        presentation_mode=presentation_mode,
        lock_window_size=lock_window_size,
        bar_color_rgba=bar_color_rgba,
        icon_path=icon_path,
        initial_backing_scale=float(backing_scale),
        invalidation_driven=bool(invalidation_driven),
    )


def build_linux_runtime_bundle(
    *,
    width: int,
    height: int,
    title: str = "Luvatrix",
    backend: LinuxBackendKind = "auto",
    window_system: LinuxWindowSystem | None = None,
    presentation_mode: object = "stretch",
    lock_window_size: bool = False,
    bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255),
    icon_path: str | Path | None = None,
    backing_scale: float = 1.0,
    invalidation_driven: bool = True,
    granted_capabilities: Iterable[str] | Callable[[], Iterable[str]] | None = None,
) -> LinuxRuntimeBundle:
    """Build a complete Linux target + HDI bundle ready for UnifiedRuntime and CLI wiring."""
    target = create_linux_window_target(
        width=width,
        height=height,
        title=title,
        backend=backend,
        window_system=window_system,
        presentation_mode=presentation_mode,
        lock_window_size=lock_window_size,
        bar_color_rgba=bar_color_rgba,
        icon_path=icon_path,
        backing_scale=backing_scale,
        invalidation_driven=invalidation_driven,
    )
    assert target.window_system is not None
    hdi_source = LinuxWindowHDISource(
        target.window_system,
        window_handle_provider=lambda: target.window_handle,
        granted_capabilities=granted_capabilities,
    )

    def _on_targets_started() -> None:
        hdi_source.attach_window_handle(target.window_handle)

    def _target_extent() -> tuple[float, float]:
        _, _, gw, gh = target.window_geometry()
        return (float(gw), float(gh))

    return LinuxRuntimeBundle(
        target=target,
        scene_target=target,
        hdi_source=hdi_source,
        window_system=target.window_system,
        window_geometry_provider=target.window_geometry,
        active_provider=target.is_active,
        target_extent_provider=_target_extent,
        on_targets_started=_on_targets_started,
    )


def _crop_matrix_viewport(rgba: object, viewport: MatrixViewport):
    from luvatrix_core import accel  # noqa: PLC0415

    arr = accel.to_contiguous_numpy(rgba)
    src_h, src_w = int(arr.shape[0]), int(arr.shape[1])
    if (
        not viewport.wrap_x
        and not viewport.wrap_y
        and 0 <= viewport.x
        and 0 <= viewport.y
        and viewport.x + viewport.width <= src_w
        and viewport.y + viewport.height <= src_h
    ):
        return arr[
            viewport.y : viewport.y + viewport.height,
            viewport.x : viewport.x + viewport.width,
            :,
        ].copy()
    import numpy as np

    ys = (np.arange(viewport.height) + viewport.y) % src_h if viewport.wrap_y else (np.arange(viewport.height) + viewport.y)
    xs = (np.arange(viewport.width) + viewport.x) % src_w if viewport.wrap_x else (np.arange(viewport.width) + viewport.x)
    return arr[np.ix_(ys, xs)].copy()


def _is_identical_scene_revision(previous: SceneFrame, incoming: SceneFrame) -> bool:
    if int(previous.revision) != int(incoming.revision):
        return False
    if (
        int(previous.logical_width) != int(incoming.logical_width)
        or int(previous.logical_height) != int(incoming.logical_height)
        or int(previous.display_width) != int(incoming.display_width)
        or int(previous.display_height) != int(incoming.display_height)
        or str(previous.presentation_mode or "") != str(incoming.presentation_mode or "")
        or bool(previous.retained) != bool(incoming.retained)
    ):
        return False
    if (
        abs(float(previous.content_offset_x) - float(incoming.content_offset_x)) > 1e-4
        or abs(float(previous.content_offset_y) - float(incoming.content_offset_y)) > 1e-4
    ):
        return False
    if previous.nodes is incoming.nodes:
        return True
    try:
        equal = previous.nodes == incoming.nodes
        return equal if isinstance(equal, bool) else bool(equal)
    except (TypeError, ValueError, RuntimeError):
        return False


def _is_content_offset_only(previous: SceneFrame | None, incoming: SceneFrame) -> bool:
    if previous is None or not previous.retained or not incoming.retained:
        return False
    if (
        int(previous.logical_width) != int(incoming.logical_width)
        or int(previous.logical_height) != int(incoming.logical_height)
        or int(previous.display_width) != int(incoming.display_width)
        or int(previous.display_height) != int(incoming.display_height)
        or str(previous.presentation_mode or "") != str(incoming.presentation_mode or "")
    ):
        return False
    if (
        abs(float(previous.content_offset_x) - float(incoming.content_offset_x)) <= 1e-6
        and abs(float(previous.content_offset_y) - float(incoming.content_offset_y)) <= 1e-6
    ):
        return False
    if previous.nodes is incoming.nodes:
        return True
    try:
        equal = previous.nodes == incoming.nodes
        return equal if isinstance(equal, bool) else bool(equal)
    except (TypeError, ValueError, RuntimeError):
        return False
