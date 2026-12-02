"""Android platform integration for the native Luvatrix runtime."""

from __future__ import annotations

__all__ = [
    "AndroidHDISource",
    "AndroidStorageSecretsBridge",
    "InMemoryAndroidKeystoreBackend",
    "NativeAndroidKeystoreBackend",
    "android_input_telemetry",
    "android_keystore_alias",
    "android_secrets_prefs_name",
    "android_storage_base_dir",
    "enqueue_native_key_event",
    "enqueue_native_touch_event",
    "render_android_storage_secrets_kotlin_bridge",
    "write_android_storage_secrets_bridge",
]

_MODULE_MAP = {
    "AndroidHDISource": ".hdi_source",
    "android_input_telemetry": ".hdi_source",
    "enqueue_native_key_event": ".hdi_source",
    "enqueue_native_touch_event": ".hdi_source",
    "AndroidStorageSecretsBridge": ".storage_secrets_bridge",
    "InMemoryAndroidKeystoreBackend": ".storage_secrets_bridge",
    "NativeAndroidKeystoreBackend": ".storage_secrets_bridge",
    "android_keystore_alias": ".storage_secrets_bridge",
    "android_secrets_prefs_name": ".storage_secrets_bridge",
    "android_storage_base_dir": ".storage_secrets_bridge",
    "render_android_storage_secrets_kotlin_bridge": ".storage_secrets_bridge",
    "write_android_storage_secrets_bridge": ".storage_secrets_bridge",
}


def __getattr__(name: str):
    if name not in _MODULE_MAP:
        raise AttributeError(name)
    from importlib import import_module

    module = import_module(f"{__name__}{_MODULE_MAP[name]}")
    value = getattr(module, name)
    globals()[name] = value
    return value
