__all__ = [
    "IOSMetalBackend",
    "IOSStorageSecretsBridge",
    "InMemoryIOSKeychainBackend",
    "NativeIOSKeychainBackend",
    "RubiconIOSKeychainBackend",
    "UIKitNativeControlBridge",
    "UIKitWindowSystem",
    "ios_keychain_service_name",
    "ios_storage_base_dir",
    "render_ios_storage_secrets_swift_bridge",
    "wire_ios_native_controls",
    "write_ios_storage_secrets_bridge",
]

_STORAGE_BRIDGE_EXPORTS = frozenset(
    {
        "IOSStorageSecretsBridge",
        "InMemoryIOSKeychainBackend",
        "NativeIOSKeychainBackend",
        "RubiconIOSKeychainBackend",
        "ios_keychain_service_name",
        "ios_storage_base_dir",
        "render_ios_storage_secrets_swift_bridge",
        "write_ios_storage_secrets_bridge",
    }
)


def __getattr__(name: str):  # noqa: N807
    if name in ("IOSMetalBackend",):
        from .metal_backend import IOSMetalBackend  # noqa: PLC0415
        globals()["IOSMetalBackend"] = IOSMetalBackend
        return globals()[name]
    if name in ("UIKitWindowSystem",):
        from .window_system import UIKitWindowSystem  # noqa: PLC0415
        globals()["UIKitWindowSystem"] = UIKitWindowSystem
        return globals()[name]
    if name in ("UIKitNativeControlBridge", "wire_ios_native_controls"):
        from importlib import import_module  # noqa: PLC0415

        module = import_module(f"{__name__}.native_controls")
        value = getattr(module, name)
        globals()[name] = value
        return value
    if name in _STORAGE_BRIDGE_EXPORTS:
        from importlib import import_module  # noqa: PLC0415

        module = import_module(f"{__name__}.storage_secrets_bridge")
        value = getattr(module, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
