from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import importlib
import os
from pathlib import Path
import threading
import time
from typing import Callable, Iterable, Literal, Mapping, Protocol

from luvatrix_core.core.hdi_thread import HDIDevice, HDIEvent, HDIEventSource
from luvatrix_core.core.scene_graph import SceneFrame

LinuxBackendKind = Literal["auto", "sdl2", "x11", "wayland", "vulkan", "headless"]
LinuxDisplayServer = Literal["wayland", "x11", "headless"]

_VALID_BACKENDS = frozenset({"auto", "sdl2", "x11", "wayland", "vulkan", "headless"})
_VALID_PRESENTATION_MODES = frozenset({"pixel_preserve", "preserve_aspect", "crop_fit", "stretch"})


class LinuxDependencyError(RuntimeError):
    """Raised when a requested Linux native display/GPU dependency is unavailable."""

    def __init__(self, *, backend: str, missing_dependency: str, install_hint: str) -> None:
        self.backend = str(backend)
        self.missing_dependency = str(missing_dependency)
        self.install_hint = str(install_hint)
        super().__init__(
            f"Linux '{self.backend}' window backend unavailable ({self.missing_dependency}). "
            f"{self.install_hint}"
        )


def _normalize_presentation_mode_str(mode: object) -> str:
    raw = str(getattr(mode, "value", mode))
    if raw not in _VALID_PRESENTATION_MODES:
        raise ValueError(f"unsupported presentation_mode: {mode!r}")
    return raw


def detect_linux_display_server(env: Mapping[str, str] | None = None) -> LinuxDisplayServer:
    """Inspect environment variables to identify the active Linux display server."""
    source_env = os.environ if env is None else env
    wayland_display = str(source_env.get("WAYLAND_DISPLAY", "")).strip()
    session_type = str(source_env.get("XDG_SESSION_TYPE", "")).strip().lower()
    if wayland_display or session_type == "wayland":
        return "wayland"
    if str(source_env.get("DISPLAY", "")).strip():
        return "x11"
    return "headless"


@dataclass(frozen=True)
class LinuxWindowConfig:
    width: int
    height: int
    title: str = "Luvatrix"
    presentation_mode: str = "stretch"
    lock_window_size: bool = False
    resizable: bool = True
    bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255)
    icon_path: str | Path | None = None
    backing_scale: float = 1.0
    titlebar_style: str = "default"
    window_id: str = "linux.main"


@dataclass
class LinuxWindowHandle:
    window_id: str
    width: int
    height: int
    title: str
    backend_kind: str
    native_window: object | None = None
    native_surface: object | None = None
    backing_scale: float = 1.0
    is_open: bool = True
    is_active: bool = True
    x: float = 0.0
    y: float = 0.0


@dataclass(frozen=True)
class LinuxPresentedFrame:
    width: int
    height: int
    rgba: object
    dirty_rect: tuple[int, int, int, int] | None = None
    ts_ns: int = 0


@dataclass(frozen=True)
class LinuxRawInputEvent:
    kind: Literal[
        "key_down",
        "key_up",
        "pointer_move",
        "mouse_button",
        "scroll",
        "touch",
        "window_focus",
        "window_resize",
        "window_close",
    ]
    ts_ns: int = 0
    window_id: str = "linux.main"
    key: str = ""
    code: int | None = None
    x: float | None = None
    y: float | None = None
    button: int | None = None
    phase: str = ""
    click_count: int = 1
    delta_x: float = 0.0
    delta_y: float = 0.0
    precise: bool = False
    device: HDIDevice | None = None
    touch_id: int = 0
    buttons_mask: int = 0
    active: bool | None = None
    width: int | None = None
    height: int | None = None
    backing_scale: float | None = None
    force: float | None = None
    major_radius: float | None = None


class LinuxWindowSystem(Protocol):
    def create_window(
        self,
        width: int,
        height: int,
        title: str,
        *,
        presentation_mode: object = "stretch",
        lock_window_size: bool = False,
        bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255),
        icon_path: str | Path | None = None,
        backing_scale: float = 1.0,
    ) -> LinuxWindowHandle:
        ...

    def destroy_window(self, handle: LinuxWindowHandle) -> None:
        ...

    def pump_events(self) -> None:
        ...

    def is_window_open(self, handle: LinuxWindowHandle) -> bool:
        ...

    def is_window_active(self, handle: LinuxWindowHandle) -> bool:
        ...

    def window_geometry(self, handle: LinuxWindowHandle) -> tuple[float, float, float, float]:
        ...

    def backing_scale(self, handle: LinuxWindowHandle) -> float:
        ...

    def present_rgba(
        self,
        handle: LinuxWindowHandle,
        rgba: object,
        width: int,
        height: int,
        *,
        dirty_rect: tuple[int, int, int, int] | None = None,
    ) -> None:
        ...

    def drain_input_events(self, handle: LinuxWindowHandle) -> list[LinuxRawInputEvent]:
        ...


def _copy_rgba_buffer(rgba: object) -> object:
    copy_fn = getattr(rgba, "copy", None)
    if callable(copy_fn):
        return copy_fn()
    clone_fn = getattr(rgba, "clone", None)
    if callable(clone_fn):
        return clone_fn()
    return rgba


class HeadlessLinuxWindowSystem:
    """In-memory injectable Linux window system for deterministic headless & CI testing."""

    def __init__(
        self,
        *,
        backing_scale: float = 1.0,
        supports_retained_scene: bool = True,
        window_id: str = "linux.main",
    ) -> None:
        self._lock = threading.RLock()
        self._default_backing_scale = max(0.05, float(backing_scale))
        self.supports_retained_scene = bool(supports_retained_scene)
        self._window_id = str(window_id)
        self._handles: dict[str, LinuxWindowHandle] = {}
        self._last_handle: LinuxWindowHandle | None = None
        self._input_queues: dict[str, deque[LinuxRawInputEvent]] = {}
        self.create_count: int = 0
        self.destroy_count: int = 0
        self.pump_count: int = 0
        self.presented_frames: list[LinuxPresentedFrame] = []
        self.retained_scenes: list[SceneFrame] = []
        self.transform_updates: list[tuple[int, float, float]] = []
        self.current_content_offset: tuple[float, float] = (0.0, 0.0)

    def create_window(
        self,
        width: int,
        height: int,
        title: str,
        *,
        presentation_mode: object = "stretch",
        lock_window_size: bool = False,
        bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255),
        icon_path: str | Path | None = None,
        backing_scale: float = 1.0,
    ) -> LinuxWindowHandle:
        _ = (lock_window_size, bar_color_rgba, icon_path)
        _normalize_presentation_mode_str(presentation_mode)
        if int(width) <= 0 or int(height) <= 0:
            raise ValueError("width and height must be > 0")
        effective_scale = self._default_backing_scale if float(backing_scale) == 1.0 else max(0.05, float(backing_scale))
        with self._lock:
            self.create_count += 1
            handle = LinuxWindowHandle(
                window_id=self._window_id,
                width=int(width),
                height=int(height),
                title=str(title),
                backend_kind="headless",
                backing_scale=effective_scale,
                is_open=True,
                is_active=True,
            )
            self._handles[handle.window_id] = handle
            self._last_handle = handle
            self._input_queues.setdefault(handle.window_id, deque())
            return handle

    def destroy_window(self, handle: LinuxWindowHandle) -> None:
        with self._lock:
            self.destroy_count += 1
            handle.is_open = False
            handle.is_active = False
            self._handles.pop(handle.window_id, None)
            if self._last_handle is handle:
                self._last_handle = None

    def pump_events(self) -> None:
        with self._lock:
            self.pump_count += 1

    def is_window_open(self, handle: LinuxWindowHandle) -> bool:
        with self._lock:
            return bool(handle.is_open)

    def is_window_active(self, handle: LinuxWindowHandle) -> bool:
        with self._lock:
            return bool(handle.is_open and handle.is_active)

    def window_geometry(self, handle: LinuxWindowHandle) -> tuple[float, float, float, float]:
        with self._lock:
            return (float(handle.x), float(handle.y), float(handle.width), float(handle.height))

    def backing_scale(self, handle: LinuxWindowHandle) -> float:
        with self._lock:
            return float(handle.backing_scale)

    def present_rgba(
        self,
        handle: LinuxWindowHandle,
        rgba: object,
        width: int,
        height: int,
        *,
        dirty_rect: tuple[int, int, int, int] | None = None,
    ) -> None:
        with self._lock:
            if not handle.is_open:
                raise RuntimeError("cannot present to a closed Linux window")
            self.presented_frames.append(
                LinuxPresentedFrame(
                    width=int(width),
                    height=int(height),
                    rgba=_copy_rgba_buffer(rgba),
                    dirty_rect=dirty_rect,
                    ts_ns=time.time_ns(),
                )
            )

    def present_scene_retained(self, handle: LinuxWindowHandle, frame: SceneFrame) -> bool:
        with self._lock:
            if not self.supports_retained_scene:
                return False
            if not handle.is_open:
                raise RuntimeError("cannot present scene to a closed Linux window")
            self.retained_scenes.append(frame)
            self.current_content_offset = (float(frame.content_offset_x), float(frame.content_offset_y))
            return True

    def present_scene_offset(
        self,
        handle: LinuxWindowHandle,
        revision: int,
        content_offset_x: float,
        content_offset_y: float,
    ) -> bool:
        with self._lock:
            if not self.supports_retained_scene or not self.retained_scenes:
                return False
            if not handle.is_open:
                raise RuntimeError("cannot update scene offset on a closed Linux window")
            self.transform_updates.append((int(revision), float(content_offset_x), float(content_offset_y)))
            self.current_content_offset = (float(content_offset_x), float(content_offset_y))
            return True

    def drain_input_events(self, handle: LinuxWindowHandle) -> list[LinuxRawInputEvent]:
        with self._lock:
            queue = self._input_queues.get(handle.window_id)
            if not queue:
                return []
            out = list(queue)
            queue.clear()
            return out

    # ── Test & headless injection helpers ────────────────────────────────────

    def _resolve_handle(self, handle: LinuxWindowHandle | None) -> LinuxWindowHandle:
        resolved = handle if handle is not None else self._last_handle
        if resolved is None:
            raise RuntimeError("no active LinuxWindowHandle registered on HeadlessLinuxWindowSystem")
        return resolved

    def inject_raw_event(
        self,
        event: LinuxRawInputEvent,
        handle: LinuxWindowHandle | None = None,
    ) -> None:
        with self._lock:
            target = handle if handle is not None else self._last_handle
            window_id = target.window_id if target is not None else event.window_id
            queue = self._input_queues.setdefault(window_id, deque())
            queue.append(event)

    def inject_key(
        self,
        key: str,
        *,
        phase: Literal["down", "up"],
        code: int | None = None,
        ts_ns: int | None = None,
        handle: LinuxWindowHandle | None = None,
    ) -> None:
        kind: Literal["key_down", "key_up"] = "key_up" if phase == "up" else "key_down"
        self.inject_raw_event(
            LinuxRawInputEvent(
                kind=kind,
                ts_ns=time.time_ns() if ts_ns is None else int(ts_ns),
                window_id=self._window_id,
                key=str(key),
                code=code,
                phase=phase,
                device="keyboard",
            ),
            handle=handle,
        )

    def inject_pointer_move(
        self,
        x: float,
        y: float,
        *,
        buttons_mask: int = 0,
        device: HDIDevice = "mouse",
        ts_ns: int | None = None,
        handle: LinuxWindowHandle | None = None,
    ) -> None:
        self.inject_raw_event(
            LinuxRawInputEvent(
                kind="pointer_move",
                ts_ns=time.time_ns() if ts_ns is None else int(ts_ns),
                window_id=self._window_id,
                x=float(x),
                y=float(y),
                buttons_mask=int(buttons_mask),
                device=device,
            ),
            handle=handle,
        )

    def inject_mouse_click(
        self,
        x: float,
        y: float,
        *,
        button: int = 0,
        phase: Literal["down", "up"] = "down",
        click_count: int = 1,
        device: HDIDevice = "mouse",
        ts_ns: int | None = None,
        handle: LinuxWindowHandle | None = None,
    ) -> None:
        self.inject_raw_event(
            LinuxRawInputEvent(
                kind="mouse_button",
                ts_ns=time.time_ns() if ts_ns is None else int(ts_ns),
                window_id=self._window_id,
                x=float(x),
                y=float(y),
                button=int(button),
                phase=phase,
                click_count=int(click_count),
                device=device,
            ),
            handle=handle,
        )

    def inject_scroll(
        self,
        x: float,
        y: float,
        *,
        delta_x: float,
        delta_y: float,
        precise: bool = False,
        phase: str = "changed",
        device: HDIDevice = "trackpad",
        ts_ns: int | None = None,
        handle: LinuxWindowHandle | None = None,
    ) -> None:
        self.inject_raw_event(
            LinuxRawInputEvent(
                kind="scroll",
                ts_ns=time.time_ns() if ts_ns is None else int(ts_ns),
                window_id=self._window_id,
                x=float(x),
                y=float(y),
                delta_x=float(delta_x),
                delta_y=float(delta_y),
                precise=bool(precise),
                phase=str(phase),
                device=device,
            ),
            handle=handle,
        )

    def inject_touch(
        self,
        touch_id: int,
        phase: str,
        x: float,
        y: float,
        *,
        force: float | None = None,
        major_radius: float | None = None,
        ts_ns: int | None = None,
        handle: LinuxWindowHandle | None = None,
    ) -> None:
        self.inject_raw_event(
            LinuxRawInputEvent(
                kind="touch",
                ts_ns=time.time_ns() if ts_ns is None else int(ts_ns),
                window_id=self._window_id,
                touch_id=int(touch_id),
                phase=str(phase),
                x=float(x),
                y=float(y),
                force=force,
                major_radius=major_radius,
                device="touch",
            ),
            handle=handle,
        )

    def request_close(self, handle: LinuxWindowHandle | None = None) -> None:
        with self._lock:
            target = self._resolve_handle(handle)
            target.is_open = False
            target.is_active = False

    def set_active(self, active: bool, handle: LinuxWindowHandle | None = None) -> None:
        with self._lock:
            target = self._resolve_handle(handle)
            target.is_active = bool(active)

    def set_geometry(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        *,
        backing_scale: float | None = None,
        handle: LinuxWindowHandle | None = None,
    ) -> None:
        with self._lock:
            target = self._resolve_handle(handle)
            target.x = float(x)
            target.y = float(y)
            target.width = max(1, int(round(width)))
            target.height = max(1, int(round(height)))
            if backing_scale is not None:
                target.backing_scale = max(0.05, float(backing_scale))


def _default_load_cdll(name: str):
    import ctypes

    return ctypes.CDLL(name)


def _install_hint_sdl2() -> str:
    return (
        'Install PySDL2 and system SDL2: pip install pysdl2 (or uv add pysdl2) '
        'and install libSDL2 (Debian/Ubuntu: sudo apt install libsdl2-2.0-0; '
        'Fedora: sudo dnf install SDL2). For non-GUI runs use --render headless.'
    )


def _install_hint_x11() -> str:
    return (
        'Install X11 Python bindings: pip install python-xlib and ensure libX11 is installed '
        '(Debian/Ubuntu: sudo apt install libx11-6; Fedora: sudo dnf install libX11) '
        'with DISPLAY set. For non-GUI runs use --render headless.'
    )


def _install_hint_wayland() -> str:
    return (
        'Install Wayland Python bindings: pip install pywayland and ensure libwayland-client is installed '
        '(Debian/Ubuntu: sudo apt install libwayland-client0; Fedora: sudo dnf install wayland-client) '
        'with WAYLAND_DISPLAY set. For non-GUI runs use --render headless.'
    )


def _install_hint_vulkan() -> str:
    return (
        'Install Vulkan Python bindings with: pip install "luvatrix[vulkan]" and install the '
        'system Vulkan loader (Debian/Ubuntu: sudo apt install libvulkan1; Fedora: sudo dnf install vulkan-loader). '
        'For non-GUI runs use --render headless.'
    )


def _probe_linux_backend(
    backend: LinuxBackendKind,
    *,
    env: Mapping[str, str] | None = None,
    import_module: Callable[[str], object] = importlib.import_module,
    load_cdll: Callable[[str], object] = _default_load_cdll,
) -> tuple[str, object]:
    """Lazily verify and load a Linux native windowing backend.

    Returns ``(resolved_backend, imported_module)`` or raises ``LinuxDependencyError``
    with an actionable install hint.
    """
    if backend not in _VALID_BACKENDS:
        raise ValueError(f"unsupported Linux backend: {backend!r}")
    if backend == "headless":
        return ("headless", None)

    source_env = os.environ if env is None else env
    display_server = detect_linux_display_server(source_env)

    if backend == "auto":
        if display_server == "headless":
            raise LinuxDependencyError(
                backend="auto",
                missing_dependency="no active Wayland or X11 display server (WAYLAND_DISPLAY/DISPLAY unset)",
                install_hint=(
                    "Run inside a Wayland or X11 desktop session (or under xvfb-run), "
                    "or use --render headless for non-GUI runs."
                ),
            )
        candidates: tuple[LinuxBackendKind, ...] = (
            ("sdl2", "wayland", "x11") if display_server == "wayland" else ("sdl2", "x11")
        )
        errors: list[LinuxDependencyError] = []
        for candidate in candidates:
            try:
                return _probe_linux_backend(
                    candidate,
                    env=source_env,
                    import_module=import_module,
                    load_cdll=load_cdll,
                )
            except LinuxDependencyError as exc:
                errors.append(exc)
        summary = "; ".join(f"{err.backend}: {err.missing_dependency}" for err in errors)
        raise LinuxDependencyError(
            backend="auto",
            missing_dependency=summary or "no native Linux window backend installed",
            install_hint=_install_hint_sdl2(),
        )

    if backend == "sdl2":
        if display_server == "headless":
            raise LinuxDependencyError(
                backend="sdl2",
                missing_dependency="WAYLAND_DISPLAY and DISPLAY are both unset",
                install_hint=(
                    "Set WAYLAND_DISPLAY or DISPLAY (or run under xvfb-run), "
                    "or use --render headless."
                ),
            )
        try:
            sdl2_mod = import_module("sdl2")
        except Exception as exc:  # noqa: BLE001
            raise LinuxDependencyError(
                backend="sdl2",
                missing_dependency="Python package 'pysdl2' (module 'sdl2') not found",
                install_hint=_install_hint_sdl2(),
            ) from exc
        try:
            load_cdll("libSDL2-2.0.so.0")
        except OSError as exc:
            raise LinuxDependencyError(
                backend="sdl2",
                missing_dependency="native shared library 'libSDL2-2.0.so.0' not found",
                install_hint=_install_hint_sdl2(),
            ) from exc
        return ("sdl2", sdl2_mod)

    if backend == "x11":
        if not str(source_env.get("DISPLAY", "")).strip():
            raise LinuxDependencyError(
                backend="x11",
                missing_dependency="DISPLAY environment variable is unset",
                install_hint=(
                    "Set DISPLAY to an active X11 server (e.g. DISPLAY=:0 or run under xvfb-run), "
                    "or use --render headless."
                ),
            )
        try:
            xlib_mod = import_module("Xlib.display")
        except Exception as exc:  # noqa: BLE001
            raise LinuxDependencyError(
                backend="x11",
                missing_dependency="Python package 'python-xlib' (module 'Xlib.display') not found",
                install_hint=_install_hint_x11(),
            ) from exc
        try:
            load_cdll("libX11.so.6")
        except OSError as exc:
            raise LinuxDependencyError(
                backend="x11",
                missing_dependency="native shared library 'libX11.so.6' not found",
                install_hint=_install_hint_x11(),
            ) from exc
        return ("x11", xlib_mod)

    if backend == "wayland":
        if not str(source_env.get("WAYLAND_DISPLAY", "")).strip():
            raise LinuxDependencyError(
                backend="wayland",
                missing_dependency="WAYLAND_DISPLAY environment variable is unset",
                install_hint=(
                    "Run inside a Wayland compositor session with WAYLAND_DISPLAY set, "
                    "or use --render headless."
                ),
            )
        try:
            wl_mod = import_module("pywayland.client")
        except Exception as exc:  # noqa: BLE001
            raise LinuxDependencyError(
                backend="wayland",
                missing_dependency="Python package 'pywayland' (module 'pywayland.client') not found",
                install_hint=_install_hint_wayland(),
            ) from exc
        try:
            load_cdll("libwayland-client.so.0")
        except OSError as exc:
            raise LinuxDependencyError(
                backend="wayland",
                missing_dependency="native shared library 'libwayland-client.so.0' not found",
                install_hint=_install_hint_wayland(),
            ) from exc
        return ("wayland", wl_mod)

    # backend == "vulkan"
    try:
        vk_mod = import_module("vulkan")
    except Exception as exc:  # noqa: BLE001
        raise LinuxDependencyError(
            backend="vulkan",
            missing_dependency="Python package 'vulkan' not found",
            install_hint=_install_hint_vulkan(),
        ) from exc
    try:
        load_cdll("libvulkan.so.1")
    except OSError as exc:
        raise LinuxDependencyError(
            backend="vulkan",
            missing_dependency="native shared library 'libvulkan.so.1' not found",
            install_hint=_install_hint_vulkan(),
        ) from exc
    if display_server == "headless":
        raise LinuxDependencyError(
            backend="vulkan",
            missing_dependency="WAYLAND_DISPLAY and DISPLAY are both unset for Vulkan surface presentation",
            install_hint=(
                "Run inside an active Wayland/X11 session for Vulkan surface presentation, "
                "or use --render headless."
            ),
        )
    return ("vulkan", vk_mod)


def check_linux_window_dependencies(
    backend: LinuxBackendKind = "auto",
    *,
    env: Mapping[str, str] | None = None,
    import_module: Callable[[str], object] = importlib.import_module,
    load_cdll: Callable[[str], object] = _default_load_cdll,
) -> tuple[bool, str | None]:
    """Check whether native Linux window dependencies are available without creating a window."""
    try:
        _probe_linux_backend(
            backend,
            env=env,
            import_module=import_module,
            load_cdll=load_cdll,
        )
    except LinuxDependencyError as exc:
        return (False, str(exc))
    return (True, None)


class NativeLinuxWindowSystem:
    """Lazy Linux native window system (SDL2 / X11 / Wayland / Vulkan).

    All native display and GPU imports are strictly deferred until
    ``create_window()`` is called so importing this module never pulls
    platform-heavy dependencies into headless or non-Linux runtimes.
    """

    def __init__(
        self,
        *,
        backend: LinuxBackendKind = "auto",
        env: Mapping[str, str] | None = None,
        import_module: Callable[[str], object] = importlib.import_module,
        load_cdll: Callable[[str], object] = _default_load_cdll,
    ) -> None:
        if backend not in _VALID_BACKENDS:
            raise ValueError(f"unsupported Linux backend: {backend!r}")
        self._backend: LinuxBackendKind = backend
        self._env = env
        self._import_module = import_module
        self._load_cdll = load_cdll
        self._resolved_backend: str | None = None
        self._native_module: object | None = None
        self._queues: dict[str, deque[LinuxRawInputEvent]] = {}
        self._handles: dict[str, LinuxWindowHandle] = {}

    @property
    def requested_backend(self) -> LinuxBackendKind:
        return self._backend

    @property
    def resolved_backend(self) -> str | None:
        return self._resolved_backend

    def create_window(
        self,
        width: int,
        height: int,
        title: str,
        *,
        presentation_mode: object = "stretch",
        lock_window_size: bool = False,
        bar_color_rgba: tuple[int, int, int, int] = (0, 0, 0, 255),
        icon_path: str | Path | None = None,
        backing_scale: float = 1.0,
    ) -> LinuxWindowHandle:
        _ = (bar_color_rgba, icon_path)
        _normalize_presentation_mode_str(presentation_mode)
        if int(width) <= 0 or int(height) <= 0:
            raise ValueError("width and height must be > 0")

        resolved, mod = _probe_linux_backend(
            self._backend,
            env=self._env,
            import_module=self._import_module,
            load_cdll=self._load_cdll,
        )
        self._resolved_backend = resolved
        self._native_module = mod

        if resolved == "sdl2":
            return self._create_sdl2_window(mod, int(width), int(height), str(title), lock_window_size=lock_window_size)
        if resolved == "x11":
            return self._create_x11_window(mod, int(width), int(height), str(title), lock_window_size=lock_window_size)
        if resolved == "wayland":
            return self._create_wayland_window(mod, int(width), int(height), str(title), backing_scale=backing_scale)
        if resolved == "vulkan":
            raise LinuxDependencyError(
                backend="vulkan",
                missing_dependency="Vulkan WSI surface host requires SDL2 or X11/Wayland windowing",
                install_hint=(
                    f"{_install_hint_vulkan()} Additionally install SDL2 for WSI window creation: "
                    f"{_install_hint_sdl2()}"
                ),
            )
        raise LinuxDependencyError(
            backend=str(resolved),
            missing_dependency="no native display surface available",
            install_hint="Use HeadlessLinuxWindowSystem or --render headless.",
        )

    def _create_sdl2_window(
        self,
        sdl2: object,
        width: int,
        height: int,
        title: str,
        *,
        lock_window_size: bool,
    ) -> LinuxWindowHandle:
        if sdl2.SDL_Init(sdl2.SDL_INIT_VIDEO) != 0:  # type: ignore[attr-defined]
            err = sdl2.SDL_GetError()  # type: ignore[attr-defined]
            raise RuntimeError(f"SDL_Init(SDL_INIT_VIDEO) failed: {err}")
        flags = sdl2.SDL_WINDOW_SHOWN | sdl2.SDL_WINDOW_ALLOW_HIGHDPI  # type: ignore[attr-defined]
        if not lock_window_size:
            flags |= sdl2.SDL_WINDOW_RESIZABLE  # type: ignore[attr-defined]
        window = sdl2.SDL_CreateWindow(  # type: ignore[attr-defined]
            title.encode("utf-8"),
            sdl2.SDL_WINDOWPOS_CENTERED,  # type: ignore[attr-defined]
            sdl2.SDL_WINDOWPOS_CENTERED,  # type: ignore[attr-defined]
            width,
            height,
            flags,
        )
        if not window:
            raise RuntimeError("SDL_CreateWindow returned NULL")
        renderer = sdl2.SDL_CreateRenderer(  # type: ignore[attr-defined]
            window,
            -1,
            sdl2.SDL_RENDERER_ACCELERATED | sdl2.SDL_RENDERER_PRESENTVSYNC,  # type: ignore[attr-defined]
        )
        if not renderer:
            renderer = sdl2.SDL_CreateRenderer(window, -1, sdl2.SDL_RENDERER_SOFTWARE)  # type: ignore[attr-defined]
        if not renderer:
            sdl2.SDL_DestroyWindow(window)  # type: ignore[attr-defined]
            raise RuntimeError("SDL_CreateRenderer returned NULL")
        scale = self._query_sdl2_scale(sdl2, window, renderer, width)
        handle = LinuxWindowHandle(
            window_id="linux.sdl2",
            width=width,
            height=height,
            title=title,
            backend_kind="sdl2",
            native_window=window,
            native_surface={"renderer": renderer, "texture": None, "tex_w": 0, "tex_h": 0},
            backing_scale=scale,
            is_open=True,
            is_active=True,
        )
        self._handles[handle.window_id] = handle
        self._queues[handle.window_id] = deque()
        return handle

    def _query_sdl2_scale(self, sdl2: object, window: object, renderer: object, logical_w: int) -> float:
        import ctypes

        out_w = ctypes.c_int(logical_w)
        out_h = ctypes.c_int(0)
        try:
            sdl2.SDL_GetRendererOutputSize(renderer, ctypes.byref(out_w), ctypes.byref(out_h))  # type: ignore[attr-defined]
            if logical_w > 0 and out_w.value > 0:
                return max(0.5, float(out_w.value) / float(logical_w))
        except Exception:
            pass
        _ = window
        return 1.0

    def _create_x11_window(
        self,
        xlib_display: object,
        width: int,
        height: int,
        title: str,
        *,
        lock_window_size: bool,
    ) -> LinuxWindowHandle:
        x_const = self._import_module("Xlib.X")
        display = xlib_display.Display()  # type: ignore[attr-defined]
        screen = display.screen()
        event_mask = (
            x_const.ExposureMask  # type: ignore[attr-defined]
            | x_const.KeyPressMask  # type: ignore[attr-defined]
            | x_const.KeyReleaseMask  # type: ignore[attr-defined]
            | x_const.ButtonPressMask  # type: ignore[attr-defined]
            | x_const.ButtonReleaseMask  # type: ignore[attr-defined]
            | x_const.PointerMotionMask  # type: ignore[attr-defined]
            | x_const.FocusChangeMask  # type: ignore[attr-defined]
            | x_const.StructureNotifyMask  # type: ignore[attr-defined]
        )
        window = screen.root.create_window(
            0,
            0,
            width,
            height,
            0,
            screen.root_depth,
            x_const.InputOutput,  # type: ignore[attr-defined]
            x_const.CopyFromParent,  # type: ignore[attr-defined]
            background_pixel=screen.black_pixel,
            event_mask=event_mask,
        )
        window.set_wm_name(title)
        if lock_window_size:
            try:
                window.set_wm_normal_hints(min_width=width, min_height=height, max_width=width, max_height=height)
            except Exception:
                pass
        wm_delete = display.intern_atom("WM_DELETE_WINDOW")
        window.set_wm_protocols([wm_delete])
        gc = window.create_gc()
        window.map()
        display.flush()
        handle = LinuxWindowHandle(
            window_id="linux.x11",
            width=width,
            height=height,
            title=title,
            backend_kind="x11",
            native_window=window,
            native_surface={"display": display, "gc": gc, "wm_delete": wm_delete},
            backing_scale=1.0,
            is_open=True,
            is_active=True,
        )
        self._handles[handle.window_id] = handle
        self._queues[handle.window_id] = deque()
        return handle

    def _create_wayland_window(
        self,
        wl_client: object,
        width: int,
        height: int,
        title: str,
        *,
        backing_scale: float,
    ) -> LinuxWindowHandle:
        display = wl_client.Display()  # type: ignore[attr-defined]
        display.connect()
        handle = LinuxWindowHandle(
            window_id="linux.wayland",
            width=width,
            height=height,
            title=title,
            backend_kind="wayland",
            native_window=display,
            native_surface={"display": display},
            backing_scale=max(0.5, float(backing_scale)),
            is_open=True,
            is_active=True,
        )
        self._handles[handle.window_id] = handle
        self._queues[handle.window_id] = deque()
        return handle

    def destroy_window(self, handle: LinuxWindowHandle) -> None:
        handle.is_open = False
        handle.is_active = False
        self._handles.pop(handle.window_id, None)
        if handle.backend_kind == "sdl2" and self._native_module is not None:
            sdl2 = self._native_module
            surface = handle.native_surface if isinstance(handle.native_surface, dict) else {}
            try:
                if surface.get("texture") is not None:
                    sdl2.SDL_DestroyTexture(surface["texture"])  # type: ignore[attr-defined]
                if surface.get("renderer") is not None:
                    sdl2.SDL_DestroyRenderer(surface["renderer"])  # type: ignore[attr-defined]
                if handle.native_window is not None:
                    sdl2.SDL_DestroyWindow(handle.native_window)  # type: ignore[attr-defined]
            except Exception:
                pass
        elif handle.backend_kind == "x11":
            surface = handle.native_surface if isinstance(handle.native_surface, dict) else {}
            try:
                if handle.native_window is not None:
                    handle.native_window.destroy()  # type: ignore[attr-defined]
                if surface.get("display") is not None:
                    surface["display"].close()
            except Exception:
                pass
        elif handle.backend_kind == "wayland":
            surface = handle.native_surface if isinstance(handle.native_surface, dict) else {}
            try:
                if surface.get("display") is not None:
                    surface["display"].disconnect()
            except Exception:
                pass

    def pump_events(self) -> None:
        if self._resolved_backend == "sdl2" and self._native_module is not None:
            self._pump_sdl2_events(self._native_module)
        elif self._resolved_backend == "x11":
            self._pump_x11_events()
        elif self._resolved_backend == "wayland":
            for handle in list(self._handles.values()):
                surface = handle.native_surface if isinstance(handle.native_surface, dict) else {}
                display = surface.get("display")
                if display is not None:
                    try:
                        display.dispatch(block=False)
                    except Exception:
                        pass

    def _pump_sdl2_events(self, sdl2: object) -> None:
        import ctypes

        handle = self._handles.get("linux.sdl2")
        if handle is None:
            return
        queue = self._queues.setdefault(handle.window_id, deque())
        event = sdl2.SDL_Event()  # type: ignore[attr-defined]
        while sdl2.SDL_PollEvent(ctypes.byref(event)) != 0:  # type: ignore[attr-defined]
            now_ns = time.time_ns()
            etype = int(event.type)
            if etype == int(sdl2.SDL_QUIT):  # type: ignore[attr-defined]
                handle.is_open = False
                queue.append(LinuxRawInputEvent(kind="window_close", ts_ns=now_ns, window_id=handle.window_id))
            elif etype == int(sdl2.SDL_WINDOWEVENT):  # type: ignore[attr-defined]
                we = int(event.window.event)
                if we == int(sdl2.SDL_WINDOWEVENT_CLOSE):  # type: ignore[attr-defined]
                    handle.is_open = False
                    queue.append(LinuxRawInputEvent(kind="window_close", ts_ns=now_ns, window_id=handle.window_id))
                elif we == int(sdl2.SDL_WINDOWEVENT_FOCUS_GAINED):  # type: ignore[attr-defined]
                    handle.is_active = True
                elif we == int(sdl2.SDL_WINDOWEVENT_FOCUS_LOST):  # type: ignore[attr-defined]
                    handle.is_active = False
                elif we in (int(sdl2.SDL_WINDOWEVENT_RESIZED), int(sdl2.SDL_WINDOWEVENT_SIZE_CHANGED)):  # type: ignore[attr-defined]
                    handle.width = max(1, int(event.window.data1))
                    handle.height = max(1, int(event.window.data2))
            elif etype in (int(sdl2.SDL_KEYDOWN), int(sdl2.SDL_KEYUP)):  # type: ignore[attr-defined]
                raw_name = sdl2.SDL_GetKeyName(event.key.keysym.sym)  # type: ignore[attr-defined]
                key_name = raw_name.decode("utf-8", errors="ignore") if isinstance(raw_name, bytes) else str(raw_name)
                if len(key_name) == 1:
                    key_name = key_name.lower()
                is_up = etype == int(sdl2.SDL_KEYUP)  # type: ignore[attr-defined]
                queue.append(
                    LinuxRawInputEvent(
                        kind="key_up" if is_up else "key_down",
                        ts_ns=now_ns,
                        window_id=handle.window_id,
                        key=key_name,
                        code=int(event.key.keysym.scancode),
                        phase="up" if is_up else "down",
                        device="keyboard",
                    )
                )
            elif etype == int(sdl2.SDL_MOUSEMOTION):  # type: ignore[attr-defined]
                queue.append(
                    LinuxRawInputEvent(
                        kind="pointer_move",
                        ts_ns=now_ns,
                        window_id=handle.window_id,
                        x=float(event.motion.x),
                        y=float(event.motion.y),
                        buttons_mask=int(event.motion.state),
                        device="mouse",
                    )
                )
            elif etype in (int(sdl2.SDL_MOUSEBUTTONDOWN), int(sdl2.SDL_MOUSEBUTTONUP)):  # type: ignore[attr-defined]
                is_up = etype == int(sdl2.SDL_MOUSEBUTTONUP)  # type: ignore[attr-defined]
                button = max(0, int(event.button.button) - 1)
                queue.append(
                    LinuxRawInputEvent(
                        kind="mouse_button",
                        ts_ns=now_ns,
                        window_id=handle.window_id,
                        x=float(event.button.x),
                        y=float(event.button.y),
                        button=button,
                        phase="up" if is_up else "down",
                        click_count=max(1, int(event.button.clicks)),
                        device="mouse",
                    )
                )
            elif etype == int(sdl2.SDL_MOUSEWHEEL):  # type: ignore[attr-defined]
                queue.append(
                    LinuxRawInputEvent(
                        kind="scroll",
                        ts_ns=now_ns,
                        window_id=handle.window_id,
                        x=0.0,
                        y=0.0,
                        delta_x=float(event.wheel.x) * 48.0,
                        delta_y=float(event.wheel.y) * 48.0,
                        precise=False,
                        phase="changed",
                        device="trackpad",
                    )
                )

    def _pump_x11_events(self) -> None:
        handle = self._handles.get("linux.x11")
        if handle is None or not isinstance(handle.native_surface, dict):
            return
        display = handle.native_surface.get("display")
        wm_delete = handle.native_surface.get("wm_delete")
        if display is None:
            return
        x_const = self._import_module("Xlib.X")
        queue = self._queues.setdefault(handle.window_id, deque())
        while display.pending_events():
            ev = display.next_event()
            now_ns = time.time_ns()
            etype = ev.type
            if etype == x_const.ClientMessage:  # type: ignore[attr-defined]
                if wm_delete is not None and len(ev.data[1]) > 0 and ev.data[1][0] == wm_delete:
                    handle.is_open = False
                    queue.append(LinuxRawInputEvent(kind="window_close", ts_ns=now_ns, window_id=handle.window_id))
            elif etype == x_const.DestroyNotify:  # type: ignore[attr-defined]
                handle.is_open = False
            elif etype == x_const.FocusIn:  # type: ignore[attr-defined]
                handle.is_active = True
            elif etype == x_const.FocusOut:  # type: ignore[attr-defined]
                handle.is_active = False
            elif etype == x_const.ConfigureNotify:  # type: ignore[attr-defined]
                handle.x = float(ev.x)
                handle.y = float(ev.y)
                handle.width = max(1, int(ev.width))
                handle.height = max(1, int(ev.height))
            elif etype in (x_const.KeyPress, x_const.KeyRelease):  # type: ignore[attr-defined]
                keysym = display.keycode_to_keysym(ev.detail, 0)
                key_name = chr(keysym) if 32 <= keysym <= 126 else str(keysym)
                is_up = etype == x_const.KeyRelease  # type: ignore[attr-defined]
                queue.append(
                    LinuxRawInputEvent(
                        kind="key_up" if is_up else "key_down",
                        ts_ns=now_ns,
                        window_id=handle.window_id,
                        key=key_name,
                        code=int(ev.detail),
                        phase="up" if is_up else "down",
                        device="keyboard",
                    )
                )
            elif etype == x_const.MotionNotify:  # type: ignore[attr-defined]
                queue.append(
                    LinuxRawInputEvent(
                        kind="pointer_move",
                        ts_ns=now_ns,
                        window_id=handle.window_id,
                        x=float(ev.event_x),
                        y=float(ev.event_y),
                        buttons_mask=int(ev.state),
                        device="mouse",
                    )
                )
            elif etype in (x_const.ButtonPress, x_const.ButtonRelease):  # type: ignore[attr-defined]
                is_up = etype == x_const.ButtonRelease  # type: ignore[attr-defined]
                if ev.detail in (4, 5, 6, 7) and not is_up:
                    dx = 48.0 if ev.detail == 6 else (-48.0 if ev.detail == 7 else 0.0)
                    dy = 48.0 if ev.detail == 4 else (-48.0 if ev.detail == 5 else 0.0)
                    queue.append(
                        LinuxRawInputEvent(
                            kind="scroll",
                            ts_ns=now_ns,
                            window_id=handle.window_id,
                            x=float(ev.event_x),
                            y=float(ev.event_y),
                            delta_x=dx,
                            delta_y=dy,
                            precise=False,
                            phase="changed",
                            device="trackpad",
                        )
                    )
                else:
                    queue.append(
                        LinuxRawInputEvent(
                            kind="mouse_button",
                            ts_ns=now_ns,
                            window_id=handle.window_id,
                            x=float(ev.event_x),
                            y=float(ev.event_y),
                            button=max(0, int(ev.detail) - 1),
                            phase="up" if is_up else "down",
                            click_count=1,
                            device="mouse",
                        )
                    )

    def is_window_open(self, handle: LinuxWindowHandle) -> bool:
        return bool(handle.is_open)

    def is_window_active(self, handle: LinuxWindowHandle) -> bool:
        return bool(handle.is_open and handle.is_active)

    def window_geometry(self, handle: LinuxWindowHandle) -> tuple[float, float, float, float]:
        return (float(handle.x), float(handle.y), float(handle.width), float(handle.height))

    def backing_scale(self, handle: LinuxWindowHandle) -> float:
        return float(handle.backing_scale)

    def present_rgba(
        self,
        handle: LinuxWindowHandle,
        rgba: object,
        width: int,
        height: int,
        *,
        dirty_rect: tuple[int, int, int, int] | None = None,
    ) -> None:
        if not handle.is_open:
            return
        if handle.backend_kind == "sdl2" and self._native_module is not None:
            self._present_sdl2_rgba(self._native_module, handle, rgba, int(width), int(height), dirty_rect=dirty_rect)
        elif handle.backend_kind == "x11":
            self._present_x11_rgba(handle, rgba, int(width), int(height), dirty_rect=dirty_rect)

    def _present_sdl2_rgba(
        self,
        sdl2: object,
        handle: LinuxWindowHandle,
        rgba: object,
        width: int,
        height: int,
        *,
        dirty_rect: tuple[int, int, int, int] | None,
    ) -> None:
        import ctypes
        from luvatrix_core import accel

        surface = handle.native_surface
        if not isinstance(surface, dict):
            return
        renderer = surface["renderer"]
        texture = surface.get("texture")
        if texture is None or surface.get("tex_w") != width or surface.get("tex_h") != height:
            if texture is not None:
                sdl2.SDL_DestroyTexture(texture)  # type: ignore[attr-defined]
            texture = sdl2.SDL_CreateTexture(  # type: ignore[attr-defined]
                renderer,
                sdl2.SDL_PIXELFORMAT_ABGR8888,  # type: ignore[attr-defined]
                sdl2.SDL_TEXTUREACCESS_STREAMING,  # type: ignore[attr-defined]
                width,
                height,
            )
            surface["texture"] = texture
            surface["tex_w"] = width
            surface["tex_h"] = height
        arr = accel.to_contiguous_numpy(rgba)
        if dirty_rect is not None:
            dx, dy, dw, dh = dirty_rect
            sub = arr[dy : dy + dh, dx : dx + dw, :].copy()
            rect = sdl2.SDL_Rect(dx, dy, dw, dh)  # type: ignore[attr-defined]
            sdl2.SDL_UpdateTexture(  # type: ignore[attr-defined]
                texture,
                ctypes.byref(rect),
                sub.ctypes.data_as(ctypes.c_void_p),
                dw * 4,
            )
        else:
            sdl2.SDL_UpdateTexture(  # type: ignore[attr-defined]
                texture,
                None,
                arr.ctypes.data_as(ctypes.c_void_p),
                width * 4,
            )
        sdl2.SDL_RenderClear(renderer)  # type: ignore[attr-defined]
        sdl2.SDL_RenderCopy(renderer, texture, None, None)  # type: ignore[attr-defined]
        sdl2.SDL_RenderPresent(renderer)  # type: ignore[attr-defined]

    def _present_x11_rgba(
        self,
        handle: LinuxWindowHandle,
        rgba: object,
        width: int,
        height: int,
        *,
        dirty_rect: tuple[int, int, int, int] | None,
    ) -> None:
        from luvatrix_core import accel

        surface = handle.native_surface
        if not isinstance(surface, dict) or handle.native_window is None:
            return
        display = surface.get("display")
        gc = surface.get("gc")
        if display is None or gc is None:
            return
        x_const = self._import_module("Xlib.X")
        arr = accel.to_contiguous_numpy(rgba)
        # X11 ZPixmap expects BGRX byte order on little-endian 24-bit visuals.
        bgra = arr[:, :, [2, 1, 0, 3]].copy()
        if dirty_rect is not None:
            dx, dy, dw, dh = dirty_rect
            region = bgra[dy : dy + dh, dx : dx + dw, :].tobytes()
            handle.native_window.put_image(gc, dx, dy, dw, dh, x_const.ZPixmap, 24, 0, region)  # type: ignore[attr-defined]
        else:
            handle.native_window.put_image(gc, 0, 0, width, height, x_const.ZPixmap, 24, 0, bgra.tobytes())  # type: ignore[attr-defined]
        display.flush()

    def drain_input_events(self, handle: LinuxWindowHandle) -> list[LinuxRawInputEvent]:
        queue = self._queues.get(handle.window_id)
        if not queue:
            return []
        out = list(queue)
        queue.clear()
        return out


class LinuxWindowHDISource(HDIEventSource):
    """Collects and normalizes Linux window input events into Luvatrix HDIEvent records.

    Matches Luvatrix's HDIEventSource contract:
    - Keyboard transitions emit ``key_down``/``key_up`` with ``key`` and optional ``code``.
    - Pointer motion deduplicates unchanged ``(x, y, buttons_mask)`` payloads.
    - Scroll bursts coalesce deltas per ``(window_id, device, phase, momentum_phase)``.
    - Touch events preserve ``touch_id``, ``phase``, ``x``, ``y``, and optional metadata.
    - Optional ``granted_capabilities`` enforces capability gating directly at source level
      (producing ``status="DENIED", payload=None`` for ungranted ``hdi.<device>``); when
      omitted, ``AppContext._gate_hdi_event`` applies capability gating downstream.
    """

    def __init__(
        self,
        window_system: LinuxWindowSystem,
        window_handle: LinuxWindowHandle | None = None,
        *,
        window_handle_provider: Callable[[], LinuxWindowHandle | None] | None = None,
        granted_capabilities: Iterable[str] | Callable[[], Iterable[str]] | None = None,
        window_id: str | None = None,
    ) -> None:
        self._window_system = window_system
        self._window_handle = window_handle
        self._window_handle_provider = window_handle_provider
        self._granted_capabilities = granted_capabilities
        self._window_id_override = window_id
        self._next_id = 1
        self._last_pointer_payload: dict[str, float | int] | None = None

    def attach_window_handle(self, handle: LinuxWindowHandle | None) -> None:
        self._window_handle = handle
        self._last_pointer_payload = None

    def _resolve_handle(self) -> LinuxWindowHandle | None:
        if self._window_handle is not None:
            return self._window_handle
        if self._window_handle_provider is not None:
            return self._window_handle_provider()
        return None

    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        handle = self._resolve_handle()
        if handle is None:
            return []
        raw_events = self._window_system.drain_input_events(handle)
        if not window_active:
            return []

        window_id = self._window_id_override or handle.window_id
        out: list[HDIEvent] = []
        for raw in raw_events:
            converted = self._convert_raw_event(raw, window_id=window_id, fallback_ts_ns=ts_ns)
            if converted is None:
                continue
            gated = self._apply_capability_gate(converted)
            if gated.event_type == "scroll" and gated.status == "OK":
                scroll_idx = _find_last_scroll_index(out, gated)
                if scroll_idx is not None:
                    out[scroll_idx] = _merge_scroll_events(out[scroll_idx], gated)
                    continue
            out.append(gated)
        return out

    def close(self) -> None:
        self._window_handle = None
        self._last_pointer_payload = None

    def _convert_raw_event(
        self,
        raw: LinuxRawInputEvent,
        *,
        window_id: str,
        fallback_ts_ns: int,
    ) -> HDIEvent | None:
        ev_ts = int(raw.ts_ns) if raw.ts_ns > 0 else int(fallback_ts_ns)
        if raw.kind in ("key_down", "key_up"):
            payload: dict[str, object] = {"key": str(raw.key)}
            if raw.code is not None:
                payload["code"] = int(raw.code)
            return self._make_event(ev_ts, window_id, "keyboard", raw.kind, payload)

        if raw.kind == "pointer_move":
            if raw.x is None or raw.y is None:
                return None
            pointer_payload: dict[str, float | int] = {
                "x": float(raw.x),
                "y": float(raw.y),
                "buttons_mask": int(raw.buttons_mask),
            }
            if self._last_pointer_payload == pointer_payload:
                return None
            self._last_pointer_payload = dict(pointer_payload)
            device: HDIDevice = raw.device if raw.device in ("mouse", "trackpad") else "mouse"
            return self._make_event(ev_ts, window_id, device, "pointer_move", pointer_payload)

        if raw.kind == "mouse_button":
            if raw.x is None or raw.y is None:
                return None
            device = raw.device if raw.device in ("mouse", "trackpad") else "mouse"
            payload = {
                "x": float(raw.x),
                "y": float(raw.y),
                "button": 0 if raw.button is None else int(raw.button),
                "phase": str(raw.phase or "down"),
                "click_count": max(1, int(raw.click_count)),
            }
            return self._make_event(ev_ts, window_id, device, "click", payload)

        if raw.kind == "scroll":
            device = raw.device if raw.device in ("mouse", "trackpad") else "trackpad"
            payload = {
                "x": 0.0 if raw.x is None else float(raw.x),
                "y": 0.0 if raw.y is None else float(raw.y),
                "delta_x": float(raw.delta_x),
                "delta_y": float(raw.delta_y),
                "precise": bool(raw.precise),
                "phase": str(raw.phase or "changed"),
                "momentum_phase": "none",
            }
            return self._make_event(ev_ts, window_id, device, "scroll", payload)

        if raw.kind == "touch":
            if raw.x is None or raw.y is None:
                return None
            payload = {
                "touch_id": int(raw.touch_id),
                "phase": str(raw.phase or "move"),
                "x": float(raw.x),
                "y": float(raw.y),
            }
            if raw.force is not None:
                payload["force"] = float(raw.force)
            if raw.major_radius is not None:
                payload["major_radius"] = float(raw.major_radius)
            return self._make_event(ev_ts, window_id, "touch", "touch", payload)

        return None

    def _make_event(
        self,
        ts_ns: int,
        window_id: str,
        device: HDIDevice,
        event_type: str,
        payload: dict[str, object],
    ) -> HDIEvent:
        event_id = self._next_id
        self._next_id += 1
        return HDIEvent(
            event_id=event_id,
            ts_ns=ts_ns,
            window_id=window_id,
            device=device,
            event_type=event_type,
            status="OK",
            payload=payload,
        )

    def _apply_capability_gate(self, event: HDIEvent) -> HDIEvent:
        if self._granted_capabilities is None:
            return event
        raw_caps = (
            self._granted_capabilities()
            if callable(self._granted_capabilities)
            else self._granted_capabilities
        )
        granted = set(raw_caps)
        required = f"hdi.{event.device}"
        if required in granted or "hdi.*" in granted:
            return event
        return HDIEvent(
            event_id=event.event_id,
            ts_ns=event.ts_ns,
            window_id=event.window_id,
            device=event.device,
            event_type=event.event_type,
            status="DENIED",
            payload=None,
        )


def _scroll_coalesce_key(event: HDIEvent) -> tuple[str, str, str, str]:
    payload = event.payload if isinstance(event.payload, dict) else {}
    return (
        event.window_id,
        event.device,
        str(payload.get("phase", "")),
        str(payload.get("momentum_phase", "")),
    )


def _find_last_scroll_index(events: list[HDIEvent], incoming: HDIEvent) -> int | None:
    key = _scroll_coalesce_key(incoming)
    for idx in range(len(events) - 1, -1, -1):
        candidate = events[idx]
        if candidate.event_type != "scroll" or candidate.status != "OK":
            continue
        if _scroll_coalesce_key(candidate) == key:
            return idx
    return None


def _float_or_zero(value: object) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _merge_scroll_events(existing: HDIEvent, incoming: HDIEvent) -> HDIEvent:
    existing_payload = existing.payload if isinstance(existing.payload, dict) else {}
    incoming_payload = incoming.payload if isinstance(incoming.payload, dict) else {}
    merged = dict(existing_payload)
    merged.update(incoming_payload)
    merged["delta_x"] = _float_or_zero(existing_payload.get("delta_x")) + _float_or_zero(
        incoming_payload.get("delta_x")
    )
    merged["delta_y"] = _float_or_zero(existing_payload.get("delta_y")) + _float_or_zero(
        incoming_payload.get("delta_y")
    )
    merged["coalesced_count"] = int(existing_payload.get("coalesced_count", 1)) + 1
    merged["coalesce_mode"] = "sum"
    return HDIEvent(
        event_id=incoming.event_id,
        ts_ns=incoming.ts_ns,
        window_id=incoming.window_id,
        device=incoming.device,
        event_type=incoming.event_type,
        status=incoming.status,
        payload=merged,
    )
