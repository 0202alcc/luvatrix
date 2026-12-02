from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
import sys
import time
from typing import Protocol, runtime_checkable

from luvatrix_core.core.hdi_thread import HDIDevice, HDIEvent, HDIEventSource


VALID_PRESENTATION_MODES: frozenset[str] = frozenset(
    {"pixel_preserve", "preserve_aspect", "crop_fit", "stretch"}
)

_WINDOWS_BASE_DPI = 96
_WHEEL_DELTA = 120.0

# Subset of Win32 Virtual-Key codes mapped to canonical Luvatrix key names.
_VK_KEY_MAP: dict[int, str] = {
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x10: "Shift",
    0x11: "Control",
    0x12: "Alt",
    0x1B: "Escape",
    0x20: " ",
    0x21: "PageUp",
    0x22: "PageDown",
    0x23: "End",
    0x24: "Home",
    0x25: "ArrowLeft",
    0x26: "ArrowUp",
    0x27: "ArrowRight",
    0x28: "ArrowDown",
    0x2D: "Insert",
    0x2E: "Delete",
    0x5B: "Meta",
    0x5C: "Meta",
}
for _code in range(0x30, 0x3A):  # '0'-'9'
    _VK_KEY_MAP[_code] = chr(_code)
for _code in range(0x41, 0x5B):  # 'a'-'z'
    _VK_KEY_MAP[_code] = chr(_code).lower()
for _idx in range(1, 13):  # F1-F12
    _VK_KEY_MAP[0x6F + _idx] = f"F{_idx}"

# Numeric Win32 WM_* constants mapped to symbolic names for raw WndProc inputs.
_WM_NUMERIC_MAP: dict[int, str] = {
    0x0100: "WM_KEYDOWN",
    0x0101: "WM_KEYUP",
    0x0104: "WM_SYSKEYDOWN",
    0x0105: "WM_SYSKEYUP",
    0x0200: "WM_MOUSEMOVE",
    0x0201: "WM_LBUTTONDOWN",
    0x0202: "WM_LBUTTONUP",
    0x0204: "WM_RBUTTONDOWN",
    0x0205: "WM_RBUTTONUP",
    0x0207: "WM_MBUTTONDOWN",
    0x0208: "WM_MBUTTONUP",
    0x020A: "WM_MOUSEWHEEL",
    0x020E: "WM_MOUSEHWHEEL",
    0x0245: "WM_POINTERUPDATE",
    0x0246: "WM_POINTERDOWN",
    0x0247: "WM_POINTERUP",
    0x0249: "WM_POINTERCAPTURECHANGED",
}


class WindowsBackendUnavailableError(RuntimeError):
    """Raised when a native Windows windowing/rendering backend cannot run."""


def require_windows_platform(
    feature: str = "Windows native windowing",
    *,
    install_hint: str | None = None,
) -> None:
    """Guard native Win32/DXGI/Vulkan operations on non-Windows hosts."""
    if sys.platform == "win32":
        return
    hint = (
        install_hint
        or "On Linux/macOS, use --render headless or --render macos-metal, "
        "or inject a mock WindowsWindowSystem / WindowsSurfacePresenter backend for testing."
    )
    raise WindowsBackendUnavailableError(
        f"{feature} requires Windows (sys.platform == 'win32'; current platform: {sys.platform!r}). {hint}"
    )


def normalize_windows_presentation_mode(mode: object) -> str:
    raw = str(getattr(mode, "value", mode)).strip().lower()
    if raw not in VALID_PRESENTATION_MODES:
        allowed = ", ".join(sorted(VALID_PRESENTATION_MODES))
        raise ValueError(f"unsupported presentation_mode {mode!r}; expected one of: {allowed}")
    return raw


def dpi_to_backing_scale(dpi: int | float) -> float:
    try:
        value = float(dpi)
    except (TypeError, ValueError):
        return 1.0
    if value <= 0.0:
        return 1.0
    return max(0.25, value / float(_WINDOWS_BASE_DPI))


@dataclass(frozen=True)
class WindowsDisplayMetrics:
    logical_width: int
    logical_height: int
    physical_width: int
    physical_height: int
    dpi: int = _WINDOWS_BASE_DPI
    backing_scale: float = 1.0
    left: float = 0.0
    top: float = 0.0


@dataclass
class WindowsWindowHandle:
    hwnd: int | object
    window_id: str
    width: int
    height: int
    title: str
    dpi: int = _WINDOWS_BASE_DPI
    backing_scale: float = 1.0
    presentation_mode: str = "stretch"
    surface: object | None = None
    is_open: bool = True
    is_active: bool = True
    left: float = 0.0
    top: float = 0.0

    @property
    def physical_width(self) -> int:
        return max(1, int(round(float(self.width) * max(0.25, float(self.backing_scale)))))

    @property
    def physical_height(self) -> int:
        return max(1, int(round(float(self.height) * max(0.25, float(self.backing_scale)))))

    def metrics(self) -> WindowsDisplayMetrics:
        scale = max(0.25, float(self.backing_scale))
        return WindowsDisplayMetrics(
            logical_width=int(self.width),
            logical_height=int(self.height),
            physical_width=self.physical_width,
            physical_height=self.physical_height,
            dpi=int(self.dpi),
            backing_scale=scale,
            left=float(self.left),
            top=float(self.top),
        )

    def geometry(self) -> tuple[float, float, float, float]:
        return (0.0, 0.0, float(self.width), float(self.height))


@runtime_checkable
class WindowsWindowSystem(Protocol):
    def create_window(
        self,
        width: int,
        height: int,
        title: str,
        *,
        presentation_mode: object = "stretch",
        lock_window_size: bool = False,
        bar_color_rgba: tuple[int, int, int, int] | None = None,
        icon_path: str | Path | None = None,
        titlebar_style: str = "default",
    ) -> WindowsWindowHandle:
        ...

    def destroy_window(self, handle: WindowsWindowHandle) -> None:
        ...

    def pump_events(self) -> None:
        ...

    def is_window_open(self, handle: WindowsWindowHandle) -> bool:
        ...

    def is_window_active(self, handle: WindowsWindowHandle) -> bool:
        ...

    def get_window_dpi(self, handle: WindowsWindowHandle) -> int:
        ...

    def get_backing_scale(self, handle: WindowsWindowHandle) -> float:
        ...

    def get_client_size(self, handle: WindowsWindowHandle) -> tuple[int, int]:
        ...

    def drain_input_events(self, handle: WindowsWindowHandle) -> list[dict[str, object]]:
        ...


@runtime_checkable
class WindowsRawInputBackend(Protocol):
    def poll_raw_events(self, handle: WindowsWindowHandle) -> list[dict[str, object]]:
        ...

    def close(self) -> None:
        ...


class Win32WindowSystem:
    """Lazy Win32/ctypes windowing implementation with Per-Monitor DPI v2 support.

    All Win32 API loading is strictly deferred until window operations run so
    importing this module on Linux or macOS never fails or pulls OS bindings.
    """

    def __init__(self) -> None:
        self._handles: dict[int, WindowsWindowHandle] = {}
        self._event_queues: dict[int, deque[dict[str, object]]] = {}
        self._wndproc_refs: dict[int, object] = {}
        self._class_registered = False
        self._class_name = "LuvatrixWin32WindowClass"
        self._dpi_awareness_configured = False

    def _load_win32(self) -> tuple[object, object, object]:
        require_windows_platform("Win32WindowSystem")
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if windll is None:
            raise WindowsBackendUnavailableError(
                "ctypes.windll is unavailable in this Python runtime; Win32 windowing requires Windows CPython."
            )
        try:
            user32 = windll.user32
            kernel32 = windll.kernel32
        except Exception as exc:  # noqa: BLE001
            raise WindowsBackendUnavailableError(
                "Failed to load Win32 user32/kernel32 libraries."
            ) from exc
        shcore = None
        try:
            shcore = windll.shcore
        except Exception:
            shcore = None
        return user32, kernel32, shcore

    def _enable_per_monitor_dpi(self, user32: object, shcore: object | None) -> None:
        if self._dpi_awareness_configured:
            return
        self._dpi_awareness_configured = True
        try:
            import ctypes

            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
            if hasattr(user32, "SetProcessDpiAwarenessContext"):
                if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                    return
        except Exception:
            pass
        try:
            if shcore is not None and hasattr(shcore, "SetProcessDpiAwareness"):
                shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
                return
        except Exception:
            pass
        try:
            if hasattr(user32, "SetProcessDPIAware"):
                user32.SetProcessDPIAware()
        except Exception:
            pass

    def create_window(
        self,
        width: int,
        height: int,
        title: str,
        *,
        presentation_mode: object = "stretch",
        lock_window_size: bool = False,
        bar_color_rgba: tuple[int, int, int, int] | None = None,
        icon_path: str | Path | None = None,
        titlebar_style: str = "default",
    ) -> WindowsWindowHandle:
        _ = (bar_color_rgba, icon_path)
        if int(width) <= 0 or int(height) <= 0:
            raise ValueError("width and height must be > 0")
        mode = normalize_windows_presentation_mode(presentation_mode)
        user32, kernel32, shcore = self._load_win32()
        self._enable_per_monitor_dpi(user32, shcore)

        import ctypes
        from ctypes import wintypes

        WS_OVERLAPPEDWINDOW = 0x00CF0000
        WS_THICKFRAME = 0x00040000
        WS_MAXIMIZEBOX = 0x00010000
        WS_POPUP = 0x80000000
        WS_VISIBLE = 0x10000000
        CW_USEDEFAULT = 0x80000000
        SW_SHOW = 5

        WNDPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t,
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )

        class _WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            handle = self._handles.get(int(hwnd))
            if msg == 0x0010:  # WM_CLOSE
                if handle is not None:
                    handle.is_open = False
                user32.DestroyWindow(hwnd)
                return 0
            if msg == 0x0002:  # WM_DESTROY
                if handle is not None:
                    handle.is_open = False
                return 0
            if msg == 0x0006:  # WM_ACTIVATE
                if handle is not None:
                    handle.is_active = (int(wparam) & 0xFFFF) != 0
            elif msg == 0x02E0:  # WM_DPICHANGED
                if handle is not None:
                    new_dpi = int(wparam) & 0xFFFF
                    if new_dpi > 0:
                        handle.dpi = new_dpi
                        handle.backing_scale = dpi_to_backing_scale(new_dpi)
            elif msg == 0x0005:  # WM_SIZE
                if handle is not None:
                    phys_w = max(1, int(lparam) & 0xFFFF)
                    phys_h = max(1, (int(lparam) >> 16) & 0xFFFF)
                    scale = max(0.25, float(handle.backing_scale))
                    handle.width = max(1, int(round(phys_w / scale)))
                    handle.height = max(1, int(round(phys_h / scale)))
            elif msg in _WM_NUMERIC_MAP and handle is not None:
                queue = self._event_queues.get(int(hwnd))
                if queue is not None:
                    queue.append(_decode_win32_message(msg, wparam, lparam))
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        wndproc_cb = WNDPROC(_wnd_proc)
        hinstance = kernel32.GetModuleHandleW(None)
        if not self._class_registered:
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.style = 0x0003  # CS_HREDRAW | CS_VREDRAW
            wc.lpfnWndProc = wndproc_cb
            wc.hInstance = hinstance
            wc.lpszClassName = self._class_name
            user32.RegisterClassExW(ctypes.byref(wc))
            self._class_registered = True
            self._wndproc_refs[0] = wndproc_cb

        if titlebar_style == "frameless":
            style = WS_POPUP | WS_VISIBLE
        else:
            style = WS_OVERLAPPEDWINDOW | WS_VISIBLE
            if lock_window_size:
                style &= ~(WS_THICKFRAME | WS_MAXIMIZEBOX)

        hwnd = int(
            user32.CreateWindowExW(
                0,
                self._class_name,
                str(title),
                style,
                CW_USEDEFAULT,
                CW_USEDEFAULT,
                int(width),
                int(height),
                None,
                None,
                hinstance,
                None,
            )
        )
        if not hwnd:
            raise WindowsBackendUnavailableError("Win32 CreateWindowExW returned NULL handle.")

        dpi = _WINDOWS_BASE_DPI
        try:
            if hasattr(user32, "GetDpiForWindow"):
                queried = int(user32.GetDpiForWindow(hwnd))
                if queried > 0:
                    dpi = queried
        except Exception:
            dpi = _WINDOWS_BASE_DPI

        scale = dpi_to_backing_scale(dpi)
        handle = WindowsWindowHandle(
            hwnd=hwnd,
            window_id=f"win32:{hwnd}",
            width=int(width),
            height=int(height),
            title=str(title),
            dpi=dpi,
            backing_scale=scale,
            presentation_mode=mode,
            is_open=True,
            is_active=True,
        )
        self._handles[hwnd] = handle
        self._event_queues[hwnd] = deque(maxlen=4096)
        self._wndproc_refs[hwnd] = wndproc_cb
        user32.ShowWindow(hwnd, SW_SHOW)
        user32.UpdateWindow(hwnd)
        return handle

    def destroy_window(self, handle: WindowsWindowHandle) -> None:
        handle.is_open = False
        hwnd = handle.hwnd
        if isinstance(hwnd, int):
            self._handles.pop(hwnd, None)
            self._event_queues.pop(hwnd, None)
            self._wndproc_refs.pop(hwnd, None)
        if sys.platform != "win32":
            return
        try:
            user32, _, _ = self._load_win32()
            if hwnd and user32.IsWindow(hwnd):
                user32.DestroyWindow(hwnd)
        except Exception:
            return

    def pump_events(self) -> None:
        user32, _, _ = self._load_win32()
        import ctypes
        from ctypes import wintypes

        PM_REMOVE = 0x0001
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def is_window_open(self, handle: WindowsWindowHandle) -> bool:
        if not handle.is_open:
            return False
        if sys.platform != "win32":
            return bool(handle.is_open)
        try:
            user32, _, _ = self._load_win32()
            return bool(handle.hwnd and user32.IsWindow(handle.hwnd))
        except Exception:
            return False

    def is_window_active(self, handle: WindowsWindowHandle) -> bool:
        if not self.is_window_open(handle):
            return False
        if sys.platform != "win32":
            return bool(handle.is_active)
        try:
            user32, _, _ = self._load_win32()
            foreground = int(user32.GetForegroundWindow())
            return foreground == int(handle.hwnd)
        except Exception:
            return bool(handle.is_active)

    def get_window_dpi(self, handle: WindowsWindowHandle) -> int:
        if sys.platform != "win32":
            return int(handle.dpi)
        try:
            user32, _, _ = self._load_win32()
            if hasattr(user32, "GetDpiForWindow") and handle.hwnd:
                dpi = int(user32.GetDpiForWindow(handle.hwnd))
                if dpi > 0:
                    handle.dpi = dpi
                    handle.backing_scale = dpi_to_backing_scale(dpi)
                    return dpi
        except Exception:
            pass
        return int(handle.dpi)

    def get_backing_scale(self, handle: WindowsWindowHandle) -> float:
        return dpi_to_backing_scale(self.get_window_dpi(handle))

    def get_client_size(self, handle: WindowsWindowHandle) -> tuple[int, int]:
        if sys.platform != "win32":
            return (int(handle.width), int(handle.height))
        try:
            import ctypes
            from ctypes import wintypes

            user32, _, _ = self._load_win32()
            rect = wintypes.RECT()
            if handle.hwnd and user32.GetClientRect(handle.hwnd, ctypes.byref(rect)):
                scale = max(0.25, self.get_backing_scale(handle))
                w = max(1, int(round(float(rect.right - rect.left) / scale)))
                h = max(1, int(round(float(rect.bottom - rect.top) / scale)))
                handle.width = w
                handle.height = h
                return (w, h)
        except Exception:
            pass
        return (int(handle.width), int(handle.height))

    def drain_input_events(self, handle: WindowsWindowHandle) -> list[dict[str, object]]:
        hwnd = handle.hwnd
        if not isinstance(hwnd, int):
            return []
        queue = self._event_queues.get(hwnd)
        if not queue:
            return []
        out = list(queue)
        queue.clear()
        return out


class Win32RawInputBackend:
    """Lazy Win32 Raw Input / WndProc bridge backend for native Windows runs."""

    def __init__(self, window_system: WindowsWindowSystem | None = None) -> None:
        self._window_system = window_system
        self._closed = False

    def poll_raw_events(self, handle: WindowsWindowHandle) -> list[dict[str, object]]:
        if self._closed:
            return []
        require_windows_platform("Win32RawInputBackend")
        if self._window_system is None:
            return []
        return list(self._window_system.drain_input_events(handle))

    def close(self) -> None:
        self._closed = True


class WindowsWindowHDISource(HDIEventSource):
    """Windows HDI event source conforming to Luvatrix's HDI & capability contract.

    Supports both:
    - Deferred or immediate handle binding (`window_handle` may start as ``None``
      and be attached via ``attach_handle`` once the target starts).
    - Injectable ``window_system`` and/or ``raw_backend`` so full input
      normalization, DPI scaling, scroll coalescing, inactive suppression, and
      capability gating are verifiable on Linux CI without Win32 DLLs.
    """

    def __init__(
        self,
        window_handle: WindowsWindowHandle | None = None,
        *,
        window_system: WindowsWindowSystem | None = None,
        raw_backend: WindowsRawInputBackend | None = None,
        granted_capabilities: Collection[str] | Callable[[], Collection[str]] | None = None,
        window_id: str | None = None,
    ) -> None:
        self._window_handle = window_handle
        self._window_system = window_system
        self._raw_backend = raw_backend
        self._granted_capabilities = granted_capabilities
        self._window_id_override = window_id
        self._next_id = 1
        self._manual_queue: deque[dict[str, object]] = deque(maxlen=4096)
        self._last_pointer_payload: dict[str, float | int] | None = None
        self._closed = False

    def attach_handle(
        self,
        handle: WindowsWindowHandle | None,
        *,
        window_system: WindowsWindowSystem | None = None,
    ) -> None:
        self._window_handle = handle
        if window_system is not None:
            self._window_system = window_system

    def set_granted_capabilities(
        self,
        granted_capabilities: Collection[str] | Callable[[], Collection[str]] | None,
    ) -> None:
        self._granted_capabilities = granted_capabilities

    def enqueue_raw_event(self, raw_event: dict[str, object]) -> None:
        self._manual_queue.append(dict(raw_event))

    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        if self._closed or self._window_handle is None:
            return []

        raw_events = self._collect_raw_events(self._window_handle)
        if not window_active:
            # Discard stale events captured while unfocused so background
            # keystrokes or pointer transitions never replay on reactivation.
            return []

        scale = self._resolve_backing_scale(self._window_handle)
        window_id = self._window_id_override or self._window_handle.window_id or "windows.main"

        out: list[HDIEvent] = []
        for raw in raw_events:
            event = self._normalize_raw_event(raw, ts_ns=ts_ns, window_id=window_id, backing_scale=scale)
            if event is None:
                continue
            event = self._apply_capability_gate(event)
            if event.event_type == "scroll" and event.status == "OK":
                scroll_idx = _find_last_scroll_index(out, event)
                if scroll_idx is not None:
                    out[scroll_idx] = _merge_scroll_events(out[scroll_idx], event)
                    continue
            out.append(event)
        return out

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._manual_queue.clear()
        if self._raw_backend is not None:
            close_fn = getattr(self._raw_backend, "close", None)
            if callable(close_fn):
                close_fn()

    def _collect_raw_events(self, handle: WindowsWindowHandle) -> list[dict[str, object]]:
        raw_events: list[dict[str, object]] = []
        if self._raw_backend is not None:
            raw_events.extend(self._raw_backend.poll_raw_events(handle))
        if self._window_system is not None:
            drain = getattr(self._window_system, "drain_input_events", None)
            if callable(drain):
                raw_events.extend(drain(handle))
        while self._manual_queue:
            raw_events.append(self._manual_queue.popleft())
        return raw_events

    def _resolve_backing_scale(self, handle: WindowsWindowHandle) -> float:
        if self._window_system is not None:
            getter = getattr(self._window_system, "get_backing_scale", None)
            if callable(getter):
                try:
                    return max(0.25, float(getter(handle)))
                except Exception:
                    pass
        return max(0.25, float(handle.backing_scale))

    def _next_event_id(self) -> int:
        event_id = self._next_id
        self._next_id += 1
        return event_id

    def _scale_xy(self, raw: dict[str, object], backing_scale: float) -> tuple[float, float]:
        x = _float_or_zero(raw.get("x", 0.0))
        y = _float_or_zero(raw.get("y", 0.0))
        coord_space = str(raw.get("coordinate_space", "physical")).strip().lower()
        if coord_space == "logical":
            return (x, y)
        return (x / backing_scale, y / backing_scale)

    def _normalize_raw_event(
        self,
        raw: dict[str, object],
        *,
        ts_ns: int,
        window_id: str,
        backing_scale: float,
    ) -> HDIEvent | None:
        if not isinstance(raw, dict):
            return None
        event_ts = int(raw.get("ts_ns", ts_ns) or ts_ns)
        msg_raw = raw.get("msg")
        if isinstance(msg_raw, int):
            msg = _WM_NUMERIC_MAP.get(msg_raw, "")
        else:
            msg = str(msg_raw or "").strip().upper()

        if msg in ("WM_KEYDOWN", "WM_SYSKEYDOWN", "WM_KEYUP", "WM_SYSKEYUP"):
            event_type = "key_down" if msg in ("WM_KEYDOWN", "WM_SYSKEYDOWN") else "key_up"
            vk_code = _int_or_zero(raw.get("vk_code", raw.get("code", 0)))
            key = str(raw.get("key") if raw.get("key") is not None else _vk_to_key_name(vk_code))
            payload: dict[str, object] = {"key": key, "code": vk_code, "vk_code": vk_code}
            if "scan_code" in raw:
                payload["scan_code"] = _int_or_zero(raw["scan_code"])
            return HDIEvent(
                event_id=self._next_event_id(),
                ts_ns=event_ts,
                window_id=window_id,
                device="keyboard",
                event_type=event_type,
                status="OK",
                payload=payload,
            )

        if msg == "WM_MOUSEMOVE":
            px, py = self._scale_xy(raw, backing_scale)
            pointer_payload: dict[str, float | int] = {
                "x": px,
                "y": py,
                "buttons_mask": _int_or_zero(raw.get("buttons_mask", 0)),
            }
            if self._last_pointer_payload == pointer_payload:
                return None
            self._last_pointer_payload = dict(pointer_payload)
            return HDIEvent(
                event_id=self._next_event_id(),
                ts_ns=event_ts,
                window_id=window_id,
                device="mouse",
                event_type="pointer_move",
                status="OK",
                payload=pointer_payload,
            )

        button_map: dict[str, tuple[int, str]] = {
            "WM_LBUTTONDOWN": (0, "down"),
            "WM_LBUTTONUP": (0, "up"),
            "WM_RBUTTONDOWN": (1, "down"),
            "WM_RBUTTONUP": (1, "up"),
            "WM_MBUTTONDOWN": (2, "down"),
            "WM_MBUTTONUP": (2, "up"),
        }
        if msg in button_map:
            button, phase = button_map[msg]
            px, py = self._scale_xy(raw, backing_scale)
            return HDIEvent(
                event_id=self._next_event_id(),
                ts_ns=event_ts,
                window_id=window_id,
                device="mouse",
                event_type="click",
                status="OK",
                payload={
                    "x": px,
                    "y": py,
                    "button": button,
                    "phase": phase,
                    "click_count": max(1, _int_or_zero(raw.get("click_count", 1))),
                },
            )

        if msg in ("WM_MOUSEWHEEL", "WM_MOUSEHWHEEL"):
            px, py = self._scale_xy(raw, backing_scale)
            precise = bool(raw.get("precise", False))
            device: HDIDevice = "trackpad" if (precise or str(raw.get("source", "")).lower() == "trackpad") else "mouse"
            wheel_scale = 48.0 if precise else 120.0
            if "delta_x" in raw or "delta_y" in raw:
                delta_x = _float_or_zero(raw.get("delta_x", 0.0))
                delta_y = _float_or_zero(raw.get("delta_y", 0.0))
            else:
                notches = _float_or_zero(raw.get("wheel_delta", 0.0)) / _WHEEL_DELTA
                if msg == "WM_MOUSEWHEEL":
                    delta_x, delta_y = 0.0, notches * wheel_scale
                else:
                    delta_x, delta_y = notches * wheel_scale, 0.0
            return HDIEvent(
                event_id=self._next_event_id(),
                ts_ns=event_ts,
                window_id=window_id,
                device=device,
                event_type="scroll",
                status="OK",
                payload={
                    "x": px,
                    "y": py,
                    "delta_x": delta_x,
                    "delta_y": delta_y,
                    "precise": precise,
                    "phase": str(raw.get("phase", "changed")),
                    "momentum_phase": str(raw.get("momentum_phase", "none")),
                },
            )

        touch_phase_map = {
            "WM_POINTERDOWN": "down",
            "WM_POINTERUPDATE": "move",
            "WM_POINTERUP": "up",
            "WM_POINTERCANCEL": "cancel",
            "WM_POINTERCAPTURECHANGED": "cancel",
        }
        if msg in touch_phase_map:
            px, py = self._scale_xy(raw, backing_scale)
            payload = {
                "touch_id": _int_or_zero(raw.get("touch_id", 0)),
                "phase": str(raw.get("phase", touch_phase_map[msg])).lower(),
                "x": px,
                "y": py,
            }
            if "pressure" in raw and "force" not in raw:
                payload["force"] = _float_or_zero(raw["pressure"])
            for optional_key in ("force", "major_radius", "tap_count"):
                if optional_key in raw and raw[optional_key] is not None:
                    payload[optional_key] = raw[optional_key]
            return HDIEvent(
                event_id=self._next_event_id(),
                ts_ns=event_ts,
                window_id=window_id,
                device="touch",
                event_type="touch",
                status="OK",
                payload=payload,
            )

        # Fallback for already-structured normalized dicts ({device, event_type, payload}).
        device_raw = str(raw.get("device", "")).strip().lower()
        event_type_raw = str(raw.get("event_type", "")).strip()
        if device_raw in ("keyboard", "mouse", "trackpad", "touch") and event_type_raw:
            payload_obj = raw.get("payload")
            payload_copy = dict(payload_obj) if isinstance(payload_obj, dict) else payload_obj
            return HDIEvent(
                event_id=self._next_event_id(),
                ts_ns=event_ts,
                window_id=window_id,
                device=device_raw,  # type: ignore[arg-type]
                event_type=event_type_raw,
                status="OK",
                payload=payload_copy,
            )
        return None

    def _apply_capability_gate(self, event: HDIEvent) -> HDIEvent:
        if self._granted_capabilities is None:
            return event
        granted = self._granted_capabilities() if callable(self._granted_capabilities) else self._granted_capabilities
        granted_set = set(granted)
        required = f"hdi.{event.device}"
        if required in granted_set or "hdi.*" in granted_set:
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


def _decode_win32_message(msg: int, wparam: int, lparam: int) -> dict[str, object]:
    name = _WM_NUMERIC_MAP.get(msg, "")
    ts_ns = time.time_ns()
    if name in ("WM_KEYDOWN", "WM_KEYUP", "WM_SYSKEYDOWN", "WM_SYSKEYUP"):
        scan_code = (int(lparam) >> 16) & 0xFF
        return {"msg": name, "vk_code": int(wparam) & 0xFFFF, "scan_code": scan_code, "ts_ns": ts_ns}
    x = _signed_low16(lparam)
    y = _signed_high16(lparam)
    if name in ("WM_MOUSEWHEEL", "WM_MOUSEHWHEEL"):
        wheel_delta = _signed_high16(wparam)
        return {"msg": name, "x": float(x), "y": float(y), "wheel_delta": float(wheel_delta), "ts_ns": ts_ns}
    if name == "WM_MOUSEMOVE":
        mk = int(wparam)
        buttons_mask = (1 if (mk & 0x0001) else 0) | (2 if (mk & 0x0002) else 0) | (4 if (mk & 0x0010) else 0)
        return {"msg": name, "x": float(x), "y": float(y), "buttons_mask": buttons_mask, "ts_ns": ts_ns}
    if name.startswith("WM_POINTER"):
        pointer_id = int(wparam) & 0xFFFF
        return {"msg": name, "touch_id": pointer_id, "x": float(x), "y": float(y), "ts_ns": ts_ns}
    return {"msg": name, "x": float(x), "y": float(y), "ts_ns": ts_ns}


def _signed_low16(value: int) -> int:
    raw = int(value) & 0xFFFF
    return raw - 0x10000 if raw >= 0x8000 else raw


def _signed_high16(value: int) -> int:
    raw = (int(value) >> 16) & 0xFFFF
    return raw - 0x10000 if raw >= 0x8000 else raw


def _vk_to_key_name(vk_code: int) -> str:
    if vk_code in _VK_KEY_MAP:
        return _VK_KEY_MAP[vk_code]
    return f"VK_{vk_code:02X}" if vk_code > 0 else ""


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


def _merge_scroll_events(existing: HDIEvent, incoming: HDIEvent) -> HDIEvent:
    existing_payload = existing.payload if isinstance(existing.payload, dict) else {}
    incoming_payload = incoming.payload if isinstance(incoming.payload, dict) else {}
    merged = dict(existing_payload)
    merged.update(incoming_payload)
    merged["delta_x"] = _float_or_zero(existing_payload.get("delta_x", 0.0)) + _float_or_zero(
        incoming_payload.get("delta_x", 0.0)
    )
    merged["delta_y"] = _float_or_zero(existing_payload.get("delta_y", 0.0)) + _float_or_zero(
        incoming_payload.get("delta_y", 0.0)
    )
    merged["coalesced_count"] = _int_or_zero(existing_payload.get("coalesced_count", 1)) + 1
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


def _float_or_zero(value: object) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _int_or_zero(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
