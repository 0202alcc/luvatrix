"""Linux platform windowing and HDI integrations (lazy exports)."""

from __future__ import annotations

__all__ = [
    "HeadlessLinuxWindowSystem",
    "LinuxBackendKind",
    "LinuxDependencyError",
    "LinuxPresentedFrame",
    "LinuxRawInputEvent",
    "LinuxWindowConfig",
    "LinuxWindowHDISource",
    "LinuxWindowHandle",
    "LinuxWindowSystem",
    "NativeLinuxWindowSystem",
    "check_linux_window_dependencies",
    "detect_linux_display_server",
]

_MODULE_MAP: dict[str, str] = {
    "HeadlessLinuxWindowSystem": ".window_system",
    "LinuxBackendKind": ".window_system",
    "LinuxDependencyError": ".window_system",
    "LinuxPresentedFrame": ".window_system",
    "LinuxRawInputEvent": ".window_system",
    "LinuxWindowConfig": ".window_system",
    "LinuxWindowHDISource": ".window_system",
    "LinuxWindowHandle": ".window_system",
    "LinuxWindowSystem": ".window_system",
    "NativeLinuxWindowSystem": ".window_system",
    "check_linux_window_dependencies": ".window_system",
    "detect_linux_display_server": ".window_system",
}


def __getattr__(name: str):  # noqa: N807
    module_path = _MODULE_MAP.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    mod = importlib.import_module(module_path, __name__)
    obj = getattr(mod, name)
    globals()[name] = obj
    return obj
