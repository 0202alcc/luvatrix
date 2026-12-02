from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from luvatrix_core.core.hdi_thread import HDIEventSource
from luvatrix_core.core.matrix_viewport import MatrixViewport
from luvatrix_core.core.native_controls import GatedHDIEventSource, NativeInputGate
from luvatrix_core.core.scene_graph import SceneFrame
from luvatrix_core.platform.windows.window_system import (
    Win32WindowSystem,
    WindowsBackendUnavailableError,
    WindowsRawInputBackend,
    WindowsWindowHandle,
    WindowsWindowHDISource,
    WindowsWindowSystem,
    dpi_to_backing_scale,
    normalize_windows_presentation_mode,
    require_windows_platform,
)
from luvatrix_core.targets.base import DisplayFrame, RenderTarget


WindowsBackendKind = Literal["dxgi", "vulkan"]


@runtime_checkable
class WindowsSurfacePresenter(Protocol):
    """Surface presenter protocol for Windows DXGI/Vulkan/mock presentation."""

    def initialize(self, handle: WindowsWindowHandle) -> None:
        ...

    def present_rgba(
        self,
        handle: WindowsWindowHandle,
        rgba: object | None,
        *,
        revision: int,
        width: int,
        height: int,
        backing_scale: float,
        dirty_rect: tuple[int, int, int, int] | None = None,
        viewport: MatrixViewport | None = None,
        content_offset: tuple[float, float] = (0.0, 0.0),
        retained_reuse: bool = False,
    ) -> None:
        ...

    def shutdown(self, handle: WindowsWindowHandle) -> None:
        ...


class Win32DXGIPresenter:
    """Lazy DXGI / D3D11 / GDI surface presenter for native Windows hosts.

    Defers all Win32/DXGI library loading until ``initialize()`` so importing or
    instantiating this presenter on Linux/macOS never fails.
    """

    def __init__(self) -> None:
        self._initialized = False
        self._gdi32: object | None = None
        self._user32: object | None = None
        self._dxgi: object | None = None
        self._last_rgba: object | None = None

    def supports_matrix_viewport(self) -> bool:
        return True

    def supports_retained_scene_offset(self) -> bool:
        return True

    def initialize(self, handle: WindowsWindowHandle) -> None:
        require_windows_platform(
            "Win32DXGIPresenter (DXGI surface presentation)",
            install_hint=(
                "DXGI presentation is only available on Windows. On Linux/macOS, "
                "use --render headless or --render macos-metal, or inject a mock WindowsSurfacePresenter."
            ),
        )
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if windll is None:
            raise WindowsBackendUnavailableError(
                "DXGI presenter requires ctypes.windll on Windows CPython."
            )
        try:
            self._user32 = windll.user32
            self._gdi32 = windll.gdi32
        except Exception as exc:  # noqa: BLE001
            raise WindowsBackendUnavailableError(
                "Failed to load Windows user32/gdi32 presentation libraries."
            ) from exc
        try:
            self._dxgi = ctypes.WinDLL("dxgi.dll")
        except Exception as exc:  # noqa: BLE001
            raise WindowsBackendUnavailableError(
                "Failed to load dxgi.dll for Windows DXGI presentation. "
                "Ensure DirectX/DXGI runtime components are installed on Windows."
            ) from exc
        handle.surface = self._dxgi
        self._initialized = True

    def present_rgba(
        self,
        handle: WindowsWindowHandle,
        rgba: object | None,
        *,
        revision: int,
        width: int,
        height: int,
        backing_scale: float,
        dirty_rect: tuple[int, int, int, int] | None = None,
        viewport: MatrixViewport | None = None,
        content_offset: tuple[float, float] = (0.0, 0.0),
        retained_reuse: bool = False,
    ) -> None:
        _ = (revision, dirty_rect, viewport, backing_scale)
        if not self._initialized:
            raise RuntimeError("Win32DXGIPresenter must be initialized before presenting frames")
        if rgba is not None:
            self._last_rgba = rgba
        source = self._last_rgba
        if source is None:
            return
        self._blit_to_hwnd_gdi(
            handle=handle,
            rgba=source,
            src_width=width,
            src_height=height,
            content_offset=content_offset,
        )

    def shutdown(self, handle: WindowsWindowHandle) -> None:
        handle.surface = None
        self._last_rgba = None
        self._initialized = False

    def _blit_to_hwnd_gdi(
        self,
        *,
        handle: WindowsWindowHandle,
        rgba: object,
        src_width: int,
        src_height: int,
        content_offset: tuple[float, float],
    ) -> None:
        if self._user32 is None or self._gdi32 is None or not handle.hwnd:
            return
        import ctypes
        from luvatrix_core import accel

        arr = accel.to_contiguous_numpy(rgba)
        # Convert RGBA -> BGRA for Windows BITMAPINFO DIB_RGB_COLORS blitting.
        bgra = arr[:, :, [2, 1, 0, 3]].copy()

        class _BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.c_uint32),
                ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32),
                ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16),
                ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32),
            ]

        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = int(src_width)
        bmi.biHeight = -int(src_height)  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        hdc = self._user32.GetDC(handle.hwnd)
        if not hdc:
            return
        try:
            scale = max(0.25, float(handle.backing_scale))
            dst_x = int(round(-float(content_offset[0]) * scale))
            dst_y = int(round(-float(content_offset[1]) * scale))
            self._gdi32.StretchDIBits(
                hdc,
                dst_x,
                dst_y,
                handle.physical_width,
                handle.physical_height,
                0,
                0,
                int(src_width),
                int(src_height),
                bgra.ctypes.data_as(ctypes.c_void_p),
                ctypes.byref(bmi),
                0,  # DIB_RGB_COLORS
                0x00CC0020,  # SRCCOPY
            )
        finally:
            self._user32.ReleaseDC(handle.hwnd, hdc)


class Win32VulkanPresenter:
    """Lazy Vulkan surface presenter for Windows (`VK_KHR_win32_surface`).

    Defers ``import vulkan`` and Win32 surface setup until ``initialize()`` so
    missing Vulkan bindings fail only when selected, with an actionable hint.
    """

    def __init__(self) -> None:
        self._initialized = False
        self._vk: object | None = None

    def supports_matrix_viewport(self) -> bool:
        return True

    def supports_retained_scene_offset(self) -> bool:
        return True

    def initialize(self, handle: WindowsWindowHandle) -> None:
        require_windows_platform(
            "Win32VulkanPresenter (Windows Vulkan presentation)",
            install_hint=(
                "Windows Vulkan presentation requires Windows plus the Vulkan extra (`uv sync --extra vulkan`) "
                "and native Vulkan SDK/driver. On Linux/macOS, use --render headless or inject a mock presenter."
            ),
        )
        try:
            import vulkan as vk  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise WindowsBackendUnavailableError(
                "Python Vulkan bindings are not installed. Install with `uv sync --extra vulkan` "
                "and ensure the native Windows Vulkan runtime/SDK is available."
            ) from exc
        self._vk = vk
        handle.surface = {"backend": "vulkan", "hwnd": handle.hwnd}
        self._initialized = True

    def present_rgba(
        self,
        handle: WindowsWindowHandle,
        rgba: object | None,
        *,
        revision: int,
        width: int,
        height: int,
        backing_scale: float,
        dirty_rect: tuple[int, int, int, int] | None = None,
        viewport: MatrixViewport | None = None,
        content_offset: tuple[float, float] = (0.0, 0.0),
        retained_reuse: bool = False,
    ) -> None:
        _ = (handle, rgba, revision, width, height, backing_scale, dirty_rect, viewport, content_offset, retained_reuse)
        if not self._initialized:
            raise RuntimeError("Win32VulkanPresenter must be initialized before presenting frames")

    def shutdown(self, handle: WindowsWindowHandle) -> None:
        handle.surface = None
        self._vk = None
        self._initialized = False


@dataclass
class WindowsWindowTarget(RenderTarget):
    """Windows windowed render target supporting both Matrix and Scene paths.

    Conforms to both ``RenderTarget`` (matrix ``DisplayFrame`` presentation) and
    ``SceneRenderTarget`` (retained ``SceneFrame`` presentation with DPI scale
    and transform-only ``content_offset`` reuse).
    """

    width: int
    height: int
    title: str = "Luvatrix App"
    backend: WindowsBackendKind = "dxgi"
    presentation_mode: object = "stretch"
    lock_window_size: bool = False
    bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255)
    icon_path: str | Path | None = None
    titlebar_style: str = "default"
    window_system: WindowsWindowSystem | None = None
    presenter: WindowsSurfacePresenter | None = None

    _started: bool = field(default=False, init=False, repr=False)
    _handle: WindowsWindowHandle | None = field(default=None, init=False, repr=False)
    _window_system_active: WindowsWindowSystem | None = field(default=None, init=False, repr=False)
    _presenter_active: WindowsSurfacePresenter | None = field(default=None, init=False, repr=False)
    _last_backing_scale: float = field(default=1.0, init=False, repr=False)
    _last_dpi: int = field(default=96, init=False, repr=False)
    _retained_signature: tuple[object, ...] | None = field(default=None, init=False, repr=False)
    _raster_buffer: object = field(default=None, init=False, repr=False)
    _present_commits: int = field(default=0, init=False, repr=False)
    _geometry_cache_hits: int = field(default=0, init=False, repr=False)
    _scene_uploads: int = field(default=0, init=False, repr=False)
    _matrix_presents: int = field(default=0, init=False, repr=False)
    _debug_menu_config: dict[str, object] | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if int(self.width) <= 0 or int(self.height) <= 0:
            raise ValueError("width and height must be > 0")
        if self.backend not in ("dxgi", "vulkan"):
            raise ValueError(f"unsupported Windows backend {self.backend!r}; expected 'dxgi' or 'vulkan'")
        self.presentation_mode = normalize_windows_presentation_mode(self.presentation_mode)

    @property
    def window_handle(self) -> WindowsWindowHandle | None:
        return self._handle

    def _resolve_window_system(self) -> WindowsWindowSystem:
        if self.window_system is not None:
            return self.window_system
        return Win32WindowSystem()

    def _resolve_presenter(self) -> WindowsSurfacePresenter:
        if self.presenter is not None:
            return self.presenter
        if self.backend == "vulkan":
            return Win32VulkanPresenter()
        return Win32DXGIPresenter()

    def start(self) -> None:
        if self._started:
            return
        ws = self._resolve_window_system()
        presenter = self._resolve_presenter()
        handle = ws.create_window(
            int(self.width),
            int(self.height),
            str(self.title),
            presentation_mode=self.presentation_mode,
            lock_window_size=bool(self.lock_window_size),
            bar_color_rgba=self.bar_color_rgba,
            icon_path=self.icon_path,
            titlebar_style=str(self.titlebar_style),
        )
        try:
            presenter.initialize(handle)
        except Exception:
            ws.destroy_window(handle)
            raise
        self._window_system_active = ws
        self._presenter_active = presenter
        self._handle = handle
        self._refresh_dpi_state()
        self._retained_signature = None
        self._started = True

    def stop(self) -> None:
        if not self._started:
            return
        handle = self._handle
        presenter = self._presenter_active
        ws = self._window_system_active
        try:
            if presenter is not None and handle is not None:
                presenter.shutdown(handle)
        finally:
            if ws is not None and handle is not None:
                ws.destroy_window(handle)
            self._handle = None
            self._presenter_active = None
            self._window_system_active = None
            self._retained_signature = None
            self._raster_buffer = None
            self._started = False

    def pump_events(self) -> None:
        if not self._started or self._window_system_active is None:
            return
        self._window_system_active.pump_events()
        self._refresh_dpi_state()

    def should_close(self) -> bool:
        if not self._started or self._window_system_active is None or self._handle is None:
            return False
        return not bool(self._window_system_active.is_window_open(self._handle))

    def is_active(self) -> bool:
        if not self._started or self._window_system_active is None or self._handle is None:
            return False
        return bool(self._window_system_active.is_window_active(self._handle))

    def backing_scale(self) -> float:
        """Device pixels per logical point (DPI / 96.0); 1.0 before start."""
        if self._started:
            self._refresh_dpi_state()
        return float(self._last_backing_scale)

    def window_geometry(self) -> tuple[float, float, float, float]:
        if self._started and self._window_system_active is not None and self._handle is not None:
            w, h = self._window_system_active.get_client_size(self._handle)
            return (0.0, 0.0, float(w), float(h))
        return (0.0, 0.0, float(self.width), float(self.height))

    def supports_matrix_viewport(self) -> bool:
        presenter = self._presenter_active or self.presenter
        if presenter is None:
            return True
        fn = getattr(presenter, "supports_matrix_viewport", None)
        return bool(fn()) if callable(fn) else False

    def _supports_retained_scene_offset(self) -> bool:
        presenter = self._presenter_active or self.presenter
        if presenter is None:
            return False
        fn = getattr(presenter, "supports_retained_scene_offset", None)
        return bool(fn()) if callable(fn) else False

    def present_frame(self, frame: DisplayFrame) -> None:
        if not self._started or self._handle is None or self._presenter_active is None:
            raise RuntimeError("WindowsWindowTarget must be started before presenting frames")
        if frame.rgba is None and not self.supports_matrix_viewport():
            raise ValueError("DisplayFrame.rgba cannot be None when presenter does not support matrix viewport")
        self._refresh_dpi_state()
        self._retained_signature = None
        self._presenter_active.present_rgba(
            self._handle,
            frame.rgba,
            revision=int(frame.revision),
            width=int(frame.width),
            height=int(frame.height),
            backing_scale=float(self._last_backing_scale),
            dirty_rect=frame.dirty_rect,
            viewport=frame.viewport,
            content_offset=(0.0, 0.0),
            retained_reuse=False,
        )
        self._present_commits += 1
        self._matrix_presents += 1

    def present_scene(self, frame: SceneFrame, target_present_time: float | None = None) -> None:
        _ = target_present_time
        if not self._started or self._handle is None or self._presenter_active is None:
            raise RuntimeError("WindowsWindowTarget must be started before presenting scenes")
        self._refresh_dpi_state()
        scale = float(self._last_backing_scale)
        content_offset = (float(frame.content_offset_x), float(frame.content_offset_y))
        can_reuse_offset = bool(frame.retained) and self._supports_retained_scene_offset()

        if can_reuse_offset:
            signature = _retained_scene_signature(frame, scale)
            if self._retained_signature is not None and _retained_signature_equal(self._retained_signature, signature):
                self._presenter_active.present_rgba(
                    self._handle,
                    None,
                    revision=int(frame.revision),
                    width=int(frame.display_width),
                    height=int(frame.display_height),
                    backing_scale=scale,
                    dirty_rect=None,
                    viewport=None,
                    content_offset=content_offset,
                    retained_reuse=True,
                )
                self._present_commits += 1
                self._geometry_cache_hits += 1
                return

            # Rasterize offset-free base content so subsequent transform-only
            # content_offset revisions never double-apply an initial offset.
            base_frame = _offset_free_scene_frame(frame)
            rgba = self._rasterize_scene(base_frame)
            self._retained_signature = signature
            self._presenter_active.present_rgba(
                self._handle,
                rgba,
                revision=int(frame.revision),
                width=int(frame.display_width),
                height=int(frame.display_height),
                backing_scale=scale,
                dirty_rect=None,
                viewport=None,
                content_offset=content_offset,
                retained_reuse=False,
            )
            self._present_commits += 1
            self._scene_uploads += 1
            return

        self._retained_signature = None
        rgba = self._rasterize_scene(frame)
        self._presenter_active.present_rgba(
            self._handle,
            rgba,
            revision=int(frame.revision),
            width=int(frame.display_width),
            height=int(frame.display_height),
            backing_scale=scale,
            dirty_rect=None,
            viewport=None,
            content_offset=content_offset,
            retained_reuse=False,
        )
        self._present_commits += 1
        self._scene_uploads += 1

    def consume_telemetry(self) -> dict[str, int]:
        payload = {
            "present_commits": int(self._present_commits),
            "geometry_cache_hits": int(self._geometry_cache_hits),
            "scene_uploads": int(self._scene_uploads),
            "matrix_presents": int(self._matrix_presents),
            "last_dpi": int(self._last_dpi),
            "last_scale_x100": int(round(float(self._last_backing_scale) * 100.0)),
        }
        self._present_commits = 0
        self._geometry_cache_hits = 0
        self._scene_uploads = 0
        self._matrix_presents = 0
        return payload

    def configure_debug_menu(
        self,
        *,
        app_id: str,
        profile: dict[str, object],
        artifact_dir: str | Path = "artifacts/debug_menu/runtime",
        runtime_origin_refs_state_setter=None,
    ) -> None:
        self._debug_menu_config = {
            "app_id": str(app_id),
            "profile": dict(profile),
            "artifact_dir": str(artifact_dir),
            "runtime_origin_refs_state_setter": runtime_origin_refs_state_setter,
        }

    def create_hdi_source(
        self,
        *,
        raw_backend: WindowsRawInputBackend | None = None,
        granted_capabilities: Collection[str] | Callable[[], Collection[str]] | None = None,
        native_input_gate: NativeInputGate | None = None,
    ) -> HDIEventSource:
        base = WindowsWindowHDISource(
            self._handle,
            window_system=self._window_system_active or self.window_system,
            raw_backend=raw_backend,
            granted_capabilities=granted_capabilities,
        )
        if native_input_gate is not None:
            return GatedHDIEventSource(base, native_input_gate)
        return base

    def _refresh_dpi_state(self) -> None:
        if self._window_system_active is None or self._handle is None:
            return
        dpi = int(self._window_system_active.get_window_dpi(self._handle))
        scale = float(self._window_system_active.get_backing_scale(self._handle))
        if scale <= 0.0:
            scale = dpi_to_backing_scale(dpi)
        self._last_dpi = dpi if dpi > 0 else 96
        self._last_backing_scale = max(0.25, scale)
        self._handle.dpi = self._last_dpi
        self._handle.backing_scale = self._last_backing_scale

    def _rasterize_scene(self, frame: SceneFrame) -> object:
        # Lazy import so importing windows_target never loads numpy/PIL/accel.
        from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame

        self._raster_buffer = rasterize_scene_frame(frame, out=self._raster_buffer)
        return self._raster_buffer


@dataclass(frozen=True)
class WindowsTargetBundle:
    """Target + HDI wiring bundle ready for CLI/UnifiedRuntime integration."""

    target: WindowsWindowTarget
    scene_target: WindowsWindowTarget
    hdi_source: HDIEventSource
    window_geometry_provider: Callable[[], tuple[float, float, float, float]]
    active_provider: Callable[[], bool]
    on_targets_started: Callable[[], None]


def create_windows_target(
    *,
    width: int,
    height: int,
    title: str = "Luvatrix App",
    backend: WindowsBackendKind = "dxgi",
    presentation_mode: object = "stretch",
    lock_window_size: bool = False,
    bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255),
    icon_path: str | Path | None = None,
    titlebar_style: str = "default",
    window_system: WindowsWindowSystem | None = None,
    presenter: WindowsSurfacePresenter | None = None,
    raw_input_backend: WindowsRawInputBackend | None = None,
    granted_capabilities: Collection[str] | Callable[[], Collection[str]] | None = None,
    native_input_gate: NativeInputGate | None = None,
) -> WindowsTargetBundle:
    """Create a Windows windowed target and matched HDI source bundle for CLI wiring."""
    target = WindowsWindowTarget(
        width=width,
        height=height,
        title=title,
        backend=backend,
        presentation_mode=presentation_mode,
        lock_window_size=lock_window_size,
        bar_color_rgba=bar_color_rgba,
        icon_path=icon_path,
        titlebar_style=titlebar_style,
        window_system=window_system,
        presenter=presenter,
    )
    raw_hdi = WindowsWindowHDISource(
        window_handle=None,
        window_system=window_system,
        raw_backend=raw_input_backend,
        granted_capabilities=granted_capabilities,
    )
    hdi_source: HDIEventSource = (
        GatedHDIEventSource(raw_hdi, native_input_gate) if native_input_gate is not None else raw_hdi
    )

    def _on_targets_started() -> None:
        raw_hdi.attach_handle(
            target.window_handle,
            window_system=target._window_system_active or window_system,
        )

    return WindowsTargetBundle(
        target=target,
        scene_target=target,
        hdi_source=hdi_source,
        window_geometry_provider=target.window_geometry,
        active_provider=target.is_active,
        on_targets_started=_on_targets_started,
    )


def _retained_scene_signature(frame: SceneFrame, backing_scale: float) -> tuple[object, ...]:
    return (
        int(frame.logical_width),
        int(frame.logical_height),
        int(frame.display_width),
        int(frame.display_height),
        int(frame.adaptive_quality_tier),
        frame.presentation_mode,
        round(float(backing_scale), 4),
        frame.nodes,
    )


def _retained_signature_equal(previous: tuple[object, ...], current: tuple[object, ...]) -> bool:
    if previous[:-1] != current[:-1]:
        return False
    try:
        result = previous[-1] == current[-1]
        return result if isinstance(result, bool) else bool(result)
    except (TypeError, ValueError, RuntimeError):
        return False


def _offset_free_scene_frame(frame: SceneFrame) -> SceneFrame:
    if abs(float(frame.content_offset_x)) <= 1e-9 and abs(float(frame.content_offset_y)) <= 1e-9:
        return frame
    return SceneFrame(
        revision=frame.revision,
        logical_width=frame.logical_width,
        logical_height=frame.logical_height,
        display_width=frame.display_width,
        display_height=frame.display_height,
        ts_ns=frame.ts_ns,
        nodes=frame.nodes,
        telemetry=frame.telemetry,
        adaptive_quality_tier=frame.adaptive_quality_tier,
        animation_t=frame.animation_t,
        presentation_mode=frame.presentation_mode,
        content_offset_x=0.0,
        content_offset_y=0.0,
        retained=frame.retained,
    )


__all__ = [
    "Win32DXGIPresenter",
    "Win32VulkanPresenter",
    "WindowsBackendKind",
    "WindowsBackendUnavailableError",
    "WindowsSurfacePresenter",
    "WindowsTargetBundle",
    "WindowsWindowHDISource",
    "WindowsWindowTarget",
    "create_windows_target",
]
