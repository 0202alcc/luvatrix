__all__ = [
    "DisplayFrame",
    "RenderTarget",
    "VulkanTarget",
    "WebTarget",
    "CpuSceneTarget",
    "SceneRenderTarget",
    "SceneTargetAdapter",
    "LinuxWindowTarget",
    "LinuxRuntimeBundle",
    "create_linux_window_target",
    "build_linux_runtime_bundle",
    "WindowsWindowTarget",
    "WindowsTargetBundle",
    "create_windows_target",
]

_MODULE_MAP = {
    "DisplayFrame": ".base",
    "RenderTarget": ".base",
    "VulkanTarget": ".vulkan_target",
    "WebTarget": ".web_target",
    "CpuSceneTarget": ".cpu_scene_target",
    "SceneRenderTarget": ".scene_target",
    "SceneTargetAdapter": ".scene_target",
    "LinuxWindowTarget": ".linux_target",
    "LinuxRuntimeBundle": ".linux_target",
    "create_linux_window_target": ".linux_target",
    "build_linux_runtime_bundle": ".linux_target",
    "WindowsWindowTarget": ".windows_target",
    "WindowsTargetBundle": ".windows_target",
    "create_windows_target": ".windows_target",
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
