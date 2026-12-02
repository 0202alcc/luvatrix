"""Windows platform windowing, DPI, and HDI integrations (strictly lazy imports)."""

__all__ = [
    "Win32RawInputBackend",
    "Win32WindowSystem",
    "WindowsBackendUnavailableError",
    "WindowsDisplayMetrics",
    "WindowsRawInputBackend",
    "WindowsWindowHandle",
    "WindowsWindowHDISource",
    "WindowsWindowSystem",
    "require_windows_platform",
]

_MODULE_MAP: dict[str, str] = {
    "Win32RawInputBackend": ".window_system",
    "Win32WindowSystem": ".window_system",
    "WindowsBackendUnavailableError": ".window_system",
    "WindowsDisplayMetrics": ".window_system",
    "WindowsRawInputBackend": ".window_system",
    "WindowsWindowHandle": ".window_system",
    "WindowsWindowHDISource": ".window_system",
    "WindowsWindowSystem": ".window_system",
    "require_windows_platform": ".window_system",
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
