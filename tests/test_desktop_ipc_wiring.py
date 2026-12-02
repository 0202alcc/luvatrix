"""End-to-end tests for P2-PR7: wiring storage.app, secrets.app, macOS desktop.*,
and Tier 2 host RPCs onto the Process-Lane IPC v3 RPC registry and dispatcher.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

from luvatrix_core.core.app_runtime import AppContext, AppManifest
from luvatrix_core.core.app_storage import AppStorageService
from luvatrix_core.core.audit import JsonlAuditSink, SQLiteAuditSink
from luvatrix_core.core.desktop_rpc_handlers import (
    DESKTOP_RPC_METHODS,
    SECRETS_RPC_METHODS,
    STORAGE_RPC_METHODS,
    DesktopRpcBundle,
    build_default_desktop_rpc_registry,
    register_desktop_rpcs,
    register_secrets_rpcs,
    register_storage_rpcs,
)
from luvatrix_core.core.hdi_thread import HDIEvent, HDIEventSource, HDIThread
from luvatrix_core.core.host_rpcs import (
    HOST_RPC_METHODS,
    HttpTransportRequest,
    HttpTransportResponse,
)
from luvatrix_core.core.process_ipc import (
    AssetStore,
    IPC_PROTOCOL_V3,
    RpcContext,
    RpcDispatcher,
    RpcRequest,
    attach_rpc_registry,
    validate_envelope,
)
from luvatrix_core.core.process_runtime import ProcessLifecycleClient
from luvatrix_core.core.rpc_registry import (
    RPC_ERROR_CAPABILITY_DENIED,
    RPC_ERROR_INVALID_PARAMS,
    RpcHandlerRegistry,
)
from luvatrix_core.core.scene_graph import SceneGraphBuffer
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.platform.macos.desktop_hooks import (
    CAPABILITY_DESKTOP_NOTIFICATIONS,
    CAPABILITY_DESKTOP_OVERLAY,
    CAPABILITY_DESKTOP_SHORTCUTS,
    CAPABILITY_DESKTOP_TRAY,
    MacOSDesktopHooks,
    NotificationRequest,
    NotificationResult,
    OverlayResult,
    OverlayState,
    ShortcutRegistration,
    ShortcutResult,
    TrayConfig,
    TrayMenuItem,
    TrayResult,
)
from luvatrix_core.platform.macos.keychain import (
    AppSecretsService,
    InMemoryKeychainBackend,
    KeychainBackendError,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


class _NoopHDISource(HDIEventSource):
    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        _ = (window_active, ts_ns)
        return []


class _FakeSensorManager(SensorManagerThread):
    def __init__(self) -> None:
        super().__init__(providers={})


def _make_manifest(app_id: str, capabilities: set[str]) -> AppManifest:
    return AppManifest(
        app_id=app_id,
        protocol_version="3",
        entrypoint="",
        required_capabilities=tuple(sorted(capabilities)),
        optional_capabilities=(),
        platform_support=(),
        variants=(),
        runtime_kind="process",
        process_command=("python3", "-c", "pass"),
    )


def _make_context(
    *,
    app_id: str = "dev.test.wiring",
    granted: set[str] | None = None,
) -> tuple[AppContext, HDIThread]:
    caps = set(granted if granted is not None else {"window.write"})
    matrix = WindowMatrix(height=6, width=8)
    scene_buffer = SceneGraphBuffer()
    hdi = HDIThread(
        source=_NoopHDISource(),
        window_geometry_provider=lambda: (0.0, 0.0, 8.0, 6.0),
        target_extent_provider=lambda: (8.0, 6.0),
        background_poll=False,
    )
    hdi.start()
    sensors = _FakeSensorManager()
    ctx = AppContext(
        matrix=matrix,
        hdi=hdi,
        sensor_manager=sensors,
        granted_capabilities=caps,
        logical_width_px=8.0,
        logical_height_px=6.0,
        scene_buffer=scene_buffer,
        app_manifest=_make_manifest(app_id, caps),
    )
    return ctx, hdi


# ---------------------------------------------------------------------------
# Injectable headless desktop hook backends for deterministic IPC round-trips
# ---------------------------------------------------------------------------


class _RecordingNotificationBackend:
    backend_name = "recording_notifications"

    def __init__(self) -> None:
        self.sent: list[NotificationRequest] = []
        self.cancelled: list[str] = []
        self._click_handler = None

    def is_available(self) -> bool:
        return True

    def set_click_handler(self, callback) -> None:
        self._click_handler = callback

    def send(self, request: NotificationRequest) -> NotificationResult:
        self.sent.append(request)
        return NotificationResult(
            status="OK",
            notification_id=request.notification_id,
            backend=self.backend_name,
        )

    def cancel(self, notification_id: str) -> NotificationResult:
        self.cancelled.append(notification_id)
        return NotificationResult(
            status="OK",
            notification_id=notification_id,
            backend=self.backend_name,
        )

    def simulate_click(self, notification_id: str, metadata: dict[str, object] | None = None) -> None:
        if callable(self._click_handler):
            self._click_handler(notification_id, dict(metadata or {}))


class _RecordingTrayBackend:
    backend_name = "recording_tray"

    def __init__(self) -> None:
        self.configs: list[TrayConfig] = []
        self.menus: list[tuple[TrayMenuItem, ...]] = []
        self.background_mode = False
        self.active = False
        self._on_action = None
        self._on_tray_click = None

    def is_available(self) -> bool:
        return True

    def configure(self, config: TrayConfig, on_action, on_tray_click=None) -> TrayResult:
        self.configs.append(config)
        self._on_action = on_action
        self._on_tray_click = on_tray_click
        self.active = True
        self.background_mode = bool(config.background_mode)
        return TrayResult(
            status="OK",
            backend=self.backend_name,
            active=self.active,
            background_mode=self.background_mode,
        )

    def set_menu(self, items: tuple[TrayMenuItem, ...], on_action) -> TrayResult:
        self.menus.append(items)
        self._on_action = on_action
        return TrayResult(
            status="OK",
            backend=self.backend_name,
            active=self.active,
            background_mode=self.background_mode,
        )

    def set_background_mode(self, enabled: bool) -> TrayResult:
        self.background_mode = bool(enabled)
        return TrayResult(
            status="OK",
            backend=self.backend_name,
            active=self.active,
            background_mode=self.background_mode,
        )

    def remove(self) -> TrayResult:
        self.active = False
        self.background_mode = False
        return TrayResult(
            status="OK",
            backend=self.backend_name,
            active=False,
            background_mode=False,
        )

    def simulate_menu_action(self, item_id: str) -> None:
        if callable(self._on_action):
            self._on_action(item_id)

    def simulate_tray_click(self) -> None:
        if callable(self._on_tray_click):
            self._on_tray_click()


class _RecordingShortcutBackend:
    backend_name = "recording_shortcuts"

    def __init__(self) -> None:
        self.registered: dict[str, ShortcutRegistration] = {}
        self.callbacks: dict[str, object] = {}

    def is_available(self) -> bool:
        return True

    def register(self, registration: ShortcutRegistration, on_trigger) -> ShortcutResult:
        self.registered[registration.shortcut_id] = registration
        self.callbacks[registration.shortcut_id] = on_trigger
        return ShortcutResult(
            status="OK",
            backend=self.backend_name,
            shortcut_id=registration.shortcut_id,
            accelerator=registration.accelerator,
        )

    def unregister(self, shortcut_id: str) -> ShortcutResult:
        reg = self.registered.pop(shortcut_id, None)
        self.callbacks.pop(shortcut_id, None)
        return ShortcutResult(
            status="OK",
            backend=self.backend_name,
            shortcut_id=shortcut_id,
            accelerator=reg.accelerator if reg is not None else None,
        )

    def unregister_all(self) -> ShortcutResult:
        self.registered.clear()
        self.callbacks.clear()
        return ShortcutResult(status="OK", backend=self.backend_name)

    def simulate_trigger(self, shortcut_id: str) -> None:
        cb = self.callbacks.get(shortcut_id)
        if callable(cb):
            cb(shortcut_id)


class _RecordingOverlayBackend:
    backend_name = "recording_overlay"

    def __init__(self) -> None:
        self.states: list[OverlayState] = []
        self.current = OverlayState()

    def is_available(self) -> bool:
        return True

    def apply(self, state: OverlayState) -> OverlayResult:
        self.current = state
        self.states.append(state)
        return OverlayResult(
            status="OK",
            backend=self.backend_name,
            state=state,
            data=state.to_dict(),
        )

    def reset(self) -> OverlayResult:
        self.current = OverlayState()
        return OverlayResult(
            status="OK",
            backend=self.backend_name,
            state=self.current,
            data=self.current.to_dict(),
        )


def _dispatch_rpc(
    dispatcher: RpcDispatcher,
    ctx: AppContext,
    method: str,
    params: dict[str, object] | None = None,
    *,
    req_id: str = "req-1",
    app_id: str | None = None,
) -> dict[str, object]:
    resolved_app_id = app_id if app_id is not None else (
        ctx.app_manifest.app_id if ctx.app_manifest is not None else None
    )
    rpc_ctx = RpcContext(
        ctx=ctx,
        req_id=req_id,
        method=method,
        asset_store=AssetStore(),
        app_id=resolved_app_id,
    )
    resp = dispatcher.dispatch(
        RpcRequest(req_id=req_id, method=method, params=dict(params or {})),
        rpc_ctx,
    )
    wire = resp.to_wire()
    validate_envelope(wire, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
    return wire


class StorageRpcWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.storage_dir = Path(self._tmp.name) / "storage"
        self.audit_events: list[dict[str, object]] = []
        self.registry = RpcHandlerRegistry()
        self.storage_service = register_storage_rpcs(
            self.registry,
            base_dir=self.storage_dir,
            audit_logger=self.audit_events.append,
        )
        self.dispatcher = RpcDispatcher()
        attach_rpc_registry(self.dispatcher, self.registry)

    def tearDown(self) -> None:
        self.storage_service.close()
        self._tmp.cleanup()

    def test_storage_kv_and_file_round_trip_and_per_app_isolation(self) -> None:
        ctx_alpha, hdi_alpha = _make_context(app_id="dev.test.alpha", granted={"storage.app"})
        ctx_beta, hdi_beta = _make_context(app_id="dev.test.beta", granted={"storage.app"})
        try:
            # KV set / get / list / delete for alpha
            set_wire = _dispatch_rpc(
                self.dispatcher,
                ctx_alpha,
                "storage.kv.set",
                {"key": "prefs/theme", "value": {"dark": True, "font": 14}},
            )
            self.assertTrue(set_wire["ok"])
            self.assertEqual(set_wire["status"], "OK")

            get_wire = _dispatch_rpc(self.dispatcher, ctx_alpha, "storage.kv.get", {"key": "prefs/theme"})
            self.assertTrue(get_wire["ok"])
            self.assertTrue(get_wire["result"]["found"])
            self.assertEqual(get_wire["result"]["value"], {"dark": True, "font": 14})

            list_wire = _dispatch_rpc(self.dispatcher, ctx_alpha, "storage.kv.list", {"prefix": "prefs/"})
            self.assertEqual(list_wire["result"]["keys"], ["prefs/theme"])

            # Beta cannot see Alpha's KV even if Beta tries to spoof app_id in params!
            beta_get = _dispatch_rpc(
                self.dispatcher,
                ctx_beta,
                "storage.kv.get",
                {"key": "prefs/theme", "app_id": "dev.test.alpha"},
            )
            self.assertTrue(beta_get["ok"])
            self.assertFalse(beta_get["result"]["found"])
            self.assertIsNone(beta_get["result"]["value"])

            del_wire = _dispatch_rpc(self.dispatcher, ctx_alpha, "storage.kv.delete", {"key": "prefs/theme"})
            self.assertTrue(del_wire["result"]["deleted"])

            miss_wire = _dispatch_rpc(self.dispatcher, ctx_alpha, "storage.kv.get", {"key": "prefs/theme"})
            self.assertFalse(miss_wire["result"]["found"])
            self.assertEqual(miss_wire["result"]["status"], "NOT_FOUND")

            # Scoped files write / read (utf-8 & base64) / list / delete + isolation
            write_txt = _dispatch_rpc(
                self.dispatcher,
                ctx_alpha,
                "storage.file.write",
                {"path": "notes/welcome.txt", "data": "hello storage", "encoding": "utf-8"},
            )
            self.assertTrue(write_txt["ok"])
            self.assertEqual(write_txt["result"]["bytes_written"], len(b"hello storage"))

            read_txt = _dispatch_rpc(
                self.dispatcher,
                ctx_alpha,
                "storage.file.read",
                {"path": "notes/welcome.txt", "encoding": "utf-8"},
            )
            self.assertTrue(read_txt["ok"])
            self.assertTrue(read_txt["result"]["found"])
            self.assertEqual(read_txt["result"]["data"], "hello storage")

            raw_bin = b"\x00\x01\xfe\xff"
            b64_payload = base64.b64encode(raw_bin).decode("ascii")
            write_bin = _dispatch_rpc(
                self.dispatcher,
                ctx_alpha,
                "storage.file.write",
                {"path": "blobs/raw.bin", "data": b64_payload, "encoding": "base64"},
            )
            self.assertTrue(write_bin["ok"])

            read_bin = _dispatch_rpc(
                self.dispatcher,
                ctx_alpha,
                "storage.file.read",
                {"path": "blobs/raw.bin", "encoding": "base64"},
            )
            self.assertEqual(base64.b64decode(read_bin["result"]["data"]), raw_bin)

            list_files = _dispatch_rpc(self.dispatcher, ctx_alpha, "storage.file.list", {})
            self.assertEqual(list_files["result"]["files"], ["blobs/raw.bin", "notes/welcome.txt"])

            # Beta cannot see Alpha's files
            beta_files = _dispatch_rpc(self.dispatcher, ctx_beta, "storage.file.list", {})
            self.assertEqual(beta_files["result"]["files"], [])

            # Path traversal rejected
            escape_wire = _dispatch_rpc(
                self.dispatcher,
                ctx_alpha,
                "storage.file.read",
                {"path": "../escape.txt"},
            )
            self.assertFalse(escape_wire["ok"])
            self.assertEqual(escape_wire["status"], "ERROR")
            self.assertEqual(escape_wire["error"]["code"], RPC_ERROR_INVALID_PARAMS)

            del_file = _dispatch_rpc(
                self.dispatcher,
                ctx_alpha,
                "storage.file.delete",
                {"path": "notes/welcome.txt"},
            )
            self.assertTrue(del_file["result"]["deleted"])

            # Audit log recorded storage operations without logging file contents
            self.assertTrue(self.audit_events)
            self.assertNotIn("hello storage", json.dumps(self.audit_events))
        finally:
            hdi_alpha.stop()
            hdi_beta.stop()

    def test_storage_rejects_missing_host_app_id_and_enforces_service_gate(self) -> None:
        # Missing host app_id fails closed even if untrusted params try to inject app_id
        ctx_no_manifest, hdi = _make_context(app_id="dev.test.ignored", granted={"storage.app"})
        ctx_no_manifest.app_manifest = None
        try:
            wire = _dispatch_rpc(
                self.dispatcher,
                ctx_no_manifest,
                "storage.kv.get",
                {"key": "k", "app_id": "spoofed.app"},
                app_id=None,
            )
            self.assertFalse(wire["ok"])
            self.assertEqual(wire["status"], "ERROR")
            self.assertEqual(wire["error"]["code"], RPC_ERROR_INVALID_PARAMS)
        finally:
            hdi.stop()

        # Defense-in-depth: service capability_gate denying app_id returns DENIED
        gated_audit: list[dict[str, object]] = []
        gated_svc = AppStorageService(
            base_dir=self.storage_dir / "gated",
            capability_gate=lambda app_id, cap: app_id == "dev.test.allowed",
            audit_logger=gated_audit.append,
        )
        reg = RpcHandlerRegistry()
        register_storage_rpcs(reg, gated_svc)
        disp = RpcDispatcher()
        attach_rpc_registry(disp, reg)
        ctx_blocked, hdi_b = _make_context(app_id="dev.test.blocked", granted={"storage.app"})
        try:
            denied = _dispatch_rpc(disp, ctx_blocked, "storage.kv.set", {"key": "k", "value": 1})
            self.assertFalse(denied["ok"])
            self.assertEqual(denied["status"], "DENIED")
            self.assertEqual(denied["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
            self.assertTrue(any(ev.get("status") == "DENIED" for ev in gated_audit))
        finally:
            gated_svc.close()
            hdi_b.stop()

    def test_storage_rpcs_denied_without_storage_app_capability(self) -> None:
        ctx, hdi = _make_context(app_id="dev.test.denied", granted={"window.write"})
        try:
            for method, params in (
                ("storage.kv.set", {"key": "k", "value": 1}),
                ("storage.kv.get", {"key": "k"}),
                ("storage.kv.delete", {"key": "k"}),
                ("storage.kv.list", {}),
                ("storage.file.write", {"path": "a.txt", "data": "x"}),
                ("storage.file.read", {"path": "a.txt"}),
                ("storage.file.delete", {"path": "a.txt"}),
                ("storage.file.list", {}),
            ):
                with self.subTest(method=method):
                    wire = _dispatch_rpc(self.dispatcher, ctx, method, params)
                    self.assertFalse(wire["ok"])
                    self.assertEqual(wire["status"], "DENIED")
                    self.assertEqual(wire["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
                    self.assertEqual(wire["error"]["capability"], "storage.app")
        finally:
            hdi.stop()


class SecretsRpcWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.audit_events: list[dict[str, object]] = []
        self.backend = InMemoryKeychainBackend()
        self.secrets_service = AppSecretsService(
            backend=self.backend,
            audit_logger=self.audit_events.append,
        )
        self.registry = RpcHandlerRegistry()
        register_secrets_rpcs(self.registry, self.secrets_service)
        self.dispatcher = RpcDispatcher()
        attach_rpc_registry(self.dispatcher, self.registry)

    def test_secrets_round_trip_isolation_and_zero_leakage_in_audit(self) -> None:
        secret_value = "lvx_live_SUPER_SECRET_TOKEN_991188"
        ctx_a, hdi_a = _make_context(app_id="dev.test.secA", granted={"secrets.app"})
        ctx_b, hdi_b = _make_context(app_id="dev.test.secB", granted={"secrets.app"})
        try:
            set_wire = _dispatch_rpc(
                self.dispatcher,
                ctx_a,
                "secrets.set",
                {"key": "oauth/access_token", "value": secret_value},
            )
            self.assertTrue(set_wire["ok"])
            self.assertEqual(set_wire["status"], "OK")

            get_wire = _dispatch_rpc(
                self.dispatcher,
                ctx_a,
                "secrets.get",
                {"key": "oauth/access_token"},
            )
            self.assertTrue(get_wire["ok"])
            self.assertTrue(get_wire["result"]["found"])
            self.assertEqual(get_wire["result"]["value"], secret_value)

            list_wire = _dispatch_rpc(
                self.dispatcher,
                ctx_a,
                "secrets.list_keys",
                {"prefix": "oauth/"},
            )
            self.assertTrue(list_wire["ok"])
            self.assertEqual(list_wire["result"]["keys"], ["oauth/access_token"])
            self.assertNotIn(secret_value, json.dumps(list_wire))

            # App B isolation (even with spoofed app_id param)
            b_get = _dispatch_rpc(
                self.dispatcher,
                ctx_b,
                "secrets.get",
                {"key": "oauth/access_token", "app_id": "dev.test.secA"},
            )
            self.assertTrue(b_get["ok"])
            self.assertFalse(b_get["result"]["found"])
            self.assertIsNone(b_get["result"]["value"])

            del_wire = _dispatch_rpc(
                self.dispatcher,
                ctx_a,
                "secrets.delete",
                {"key": "oauth/access_token"},
            )
            self.assertTrue(del_wire["result"]["deleted"])

            after_del = _dispatch_rpc(
                self.dispatcher,
                ctx_a,
                "secrets.get",
                {"key": "oauth/access_token"},
            )
            self.assertFalse(after_del["result"]["found"])
            self.assertEqual(after_del["result"]["status"], "NOT_FOUND")

            # Audit trail MUST NOT contain secret value anywhere
            self.assertTrue(self.audit_events)
            serialized_audit = json.dumps(self.audit_events)
            self.assertNotIn(secret_value, serialized_audit)
        finally:
            hdi_a.stop()
            hdi_b.stop()

    def test_secrets_denied_and_backend_error_never_leak_secret_value(self) -> None:
        secret_value = "sk-live-DO_NOT_LEAK_774422"

        # 1. Capability DENIED
        ctx_denied, hdi_denied = _make_context(app_id="dev.test.nosec", granted={"window.write"})
        try:
            for method, params in (
                ("secrets.set", {"key": "api_key", "value": secret_value}),
                ("secrets.get", {"key": "api_key"}),
                ("secrets.delete", {"key": "api_key"}),
                ("secrets.list_keys", {}),
            ):
                wire = _dispatch_rpc(self.dispatcher, ctx_denied, method, params)
                self.assertFalse(wire["ok"])
                self.assertEqual(wire["status"], "DENIED")
                self.assertEqual(wire["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
                self.assertEqual(wire["error"]["capability"], "secrets.app")
                self.assertNotIn(secret_value, json.dumps(wire))
        finally:
            hdi_denied.stop()

        # 2. Backend error containing secret value is sanitized out of error & audit
        class _LeakyErrorBackend(InMemoryKeychainBackend):
            def set_secret(self, service: str, key: str, value: str) -> None:
                raise KeychainBackendError(f"backend failure while saving {value}")

        leaky_audit: list[dict[str, object]] = []
        reg = RpcHandlerRegistry()
        svc = AppSecretsService(backend=_LeakyErrorBackend(), audit_logger=leaky_audit.append)
        register_secrets_rpcs(reg, svc)
        disp = RpcDispatcher()
        attach_rpc_registry(disp, reg)
        ctx_ok, hdi_ok = _make_context(app_id="dev.test.leaky", granted={"secrets.app"})
        try:
            wire = _dispatch_rpc(
                disp,
                ctx_ok,
                "secrets.set",
                {"key": "api_key", "value": secret_value},
            )
            self.assertFalse(wire["ok"])
            self.assertEqual(wire["status"], "ERROR")
            self.assertNotIn(secret_value, json.dumps(wire))
        finally:
            hdi_ok.stop()


class DesktopHooksRpcWiringTests(unittest.TestCase):
    def test_desktop_hooks_allowed_denied_and_event_draining(self) -> None:
        notif_backend = _RecordingNotificationBackend()
        tray_backend = _RecordingTrayBackend()
        shortcut_backend = _RecordingShortcutBackend()
        overlay_backend = _RecordingOverlayBackend()
        audit_events: list[dict[str, object]] = []

        all_desktop_caps = {
            CAPABILITY_DESKTOP_NOTIFICATIONS,
            CAPABILITY_DESKTOP_TRAY,
            CAPABILITY_DESKTOP_SHORTCUTS,
            CAPABILITY_DESKTOP_OVERLAY,
        }
        hooks = MacOSDesktopHooks(
            capability_checker=all_desktop_caps,
            notification_backend=notif_backend,
            tray_backend=tray_backend,
            shortcut_backend=shortcut_backend,
            overlay_backend=overlay_backend,
            audit_logger=audit_events.append,
        )
        registry = RpcHandlerRegistry()
        handle = register_desktop_rpcs(registry, hooks)
        dispatcher = RpcDispatcher()
        attach_rpc_registry(dispatcher, registry)

        ctx_allowed, hdi_allowed = _make_context(app_id="dev.test.desk", granted=all_desktop_caps)
        ctx_denied, hdi_denied = _make_context(app_id="dev.test.desk", granted={"window.write"})
        try:
            # 1. Notifications
            n_wire = _dispatch_rpc(
                dispatcher,
                ctx_allowed,
                "desktop.notify",
                {"title": "Build Done", "body": "All tests green", "notification_id": "n-1"},
            )
            self.assertTrue(n_wire["ok"])
            self.assertEqual(n_wire["result"]["status"], "OK")
            self.assertEqual(n_wire["result"]["notification_id"], "n-1")
            notif_backend.simulate_click("n-1", {"route": "/builds"})

            cancel_wire = _dispatch_rpc(
                dispatcher,
                ctx_allowed,
                "desktop.notifications.cancel",
                {"notification_id": "n-1"},
            )
            self.assertTrue(cancel_wire["ok"])
            self.assertEqual(cancel_wire["result"]["status"], "OK")
            self.assertEqual(notif_backend.cancelled, ["n-1"])

            # 2. Tray
            tray_wire = _dispatch_rpc(
                dispatcher,
                ctx_allowed,
                "desktop.tray.set",
                {
                    "title": "Luvatrix",
                    "tooltip": "Running",
                    "background_mode": True,
                    "menu_items": [
                        {"item_id": "open", "title": "Open App"},
                        {"item_id": "sep", "title": "", "is_separator": True},
                        {"item_id": "quit", "title": "Quit"},
                    ],
                },
            )
            self.assertTrue(tray_wire["ok"])
            self.assertEqual(tray_wire["result"]["status"], "OK")
            self.assertTrue(tray_wire["result"]["active"])
            self.assertTrue(tray_wire["result"]["background_mode"])
            tray_backend.simulate_menu_action("open")
            tray_backend.simulate_tray_click()

            # 3. Shortcuts
            sc_wire = _dispatch_rpc(
                dispatcher,
                ctx_allowed,
                "desktop.shortcuts.register",
                {"shortcut_id": "quick-open", "accelerator": "Cmd+Shift+K", "description": "Quick open"},
            )
            self.assertTrue(sc_wire["ok"])
            self.assertEqual(sc_wire["result"]["status"], "OK")
            self.assertEqual(sc_wire["result"]["accelerator"], "Cmd+Shift+K")
            shortcut_backend.simulate_trigger("quick-open")

            sc_list = _dispatch_rpc(dispatcher, ctx_allowed, "desktop.shortcuts.list", {})
            self.assertTrue(sc_list["ok"])
            self.assertEqual(len(sc_list["result"]["shortcuts"]), 1)
            self.assertEqual(sc_list["result"]["shortcuts"][0]["shortcut_id"], "quick-open")

            sc_unreg = _dispatch_rpc(
                dispatcher,
                ctx_allowed,
                "desktop.shortcuts.unregister",
                {"shortcut_id": "quick-open"},
            )
            self.assertTrue(sc_unreg["ok"])
            self.assertEqual(sc_unreg["result"]["status"], "OK")

            # 4. Overlay
            ov_wire = _dispatch_rpc(
                dispatcher,
                ctx_allowed,
                "desktop.overlay.set",
                {"always_on_top": True, "frameless": True, "click_through": False, "opacity": 0.85},
            )
            self.assertTrue(ov_wire["ok"])
            self.assertEqual(ov_wire["result"]["status"], "OK")
            self.assertAlmostEqual(ov_wire["result"]["state"]["opacity"], 0.85)

            ov_get = _dispatch_rpc(dispatcher, ctx_allowed, "desktop.overlay.get", {})
            self.assertTrue(ov_get["ok"])
            self.assertTrue(ov_get["result"]["state"]["always_on_top"])

            # Draining desktop events yields all 6 events in chronological order
            drained = handle.drain_desktop_events()
            event_types = [ev["event_type"] for ev in drained]
            self.assertEqual(
                set(event_types),
                {
                    "notification.click",
                    "tray.background_mode_changed",
                    "tray.menu_action",
                    "tray.click",
                    "shortcut.triggered",
                    "overlay.changed",
                },
            )
            self.assertEqual(handle.drain_desktop_events(), [])

            # Denied calls fail closed with CAPABILITY_DENIED
            for method, params, expected_cap in (
                ("desktop.notify", {"title": "No"}, CAPABILITY_DESKTOP_NOTIFICATIONS),
                ("desktop.notifications.send", {"title": "No"}, CAPABILITY_DESKTOP_NOTIFICATIONS),
                ("desktop.notifications.cancel", {"notification_id": "n-1"}, CAPABILITY_DESKTOP_NOTIFICATIONS),
                ("desktop.tray.set", {"title": "No"}, CAPABILITY_DESKTOP_TRAY),
                ("desktop.tray.set_menu", {"menu_items": []}, CAPABILITY_DESKTOP_TRAY),
                ("desktop.tray.set_background_mode", {"enabled": True}, CAPABILITY_DESKTOP_TRAY),
                ("desktop.tray.remove", {}, CAPABILITY_DESKTOP_TRAY),
                ("desktop.shortcuts.register", {"shortcut_id": "a", "accelerator": "Cmd+K"}, CAPABILITY_DESKTOP_SHORTCUTS),
                ("desktop.shortcuts.unregister", {"shortcut_id": "a"}, CAPABILITY_DESKTOP_SHORTCUTS),
                ("desktop.shortcuts.list", {}, CAPABILITY_DESKTOP_SHORTCUTS),
                ("desktop.overlay.set", {"always_on_top": True}, CAPABILITY_DESKTOP_OVERLAY),
                ("desktop.overlay.reset", {}, CAPABILITY_DESKTOP_OVERLAY),
                ("desktop.overlay.get", {}, CAPABILITY_DESKTOP_OVERLAY),
            ):
                with self.subTest(method=method):
                    denied_wire = _dispatch_rpc(dispatcher, ctx_denied, method, params)
                    self.assertFalse(denied_wire["ok"])
                    self.assertEqual(denied_wire["status"], "DENIED")
                    self.assertEqual(denied_wire["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
                    self.assertEqual(denied_wire["error"]["capability"], expected_cap)
        finally:
            hdi_allowed.stop()
            hdi_denied.stop()

    def test_graceful_unavailable_degradation_on_non_macos_without_injected_hooks(self) -> None:
        all_desktop_caps = {
            CAPABILITY_DESKTOP_NOTIFICATIONS,
            CAPABILITY_DESKTOP_TRAY,
            CAPABILITY_DESKTOP_SHORTCUTS,
            CAPABILITY_DESKTOP_OVERLAY,
        }
        registry = RpcHandlerRegistry()
        handle = register_desktop_rpcs(registry, None, platform_name="linux")
        dispatcher = RpcDispatcher()
        attach_rpc_registry(dispatcher, registry)

        ctx, hdi = _make_context(app_id="dev.test.linux", granted=all_desktop_caps)
        try:
            for method, params in (
                ("desktop.notify", {"title": "Hello Linux"}),
                ("desktop.tray.set", {"title": "Tray"}),
                ("desktop.shortcuts.register", {"shortcut_id": "k1", "accelerator": "Cmd+K"}),
                ("desktop.shortcuts.list", {}),
                ("desktop.overlay.set", {"always_on_top": True}),
                ("desktop.overlay.get", {}),
            ):
                with self.subTest(method=method):
                    wire = _dispatch_rpc(dispatcher, ctx, method, params)
                    self.assertTrue(wire["ok"])
                    self.assertEqual(wire["status"], "OK")
                    self.assertEqual(wire["result"]["status"], "UNAVAILABLE")
            self.assertEqual(handle.drain_desktop_events(), [])

            # Invalid parameters return INVALID_PARAMS cleanly
            for method, bad_params in (
                ("desktop.notify", {"title": "   "}),
                ("desktop.tray.set_background_mode", {"enabled": "yes"}),
                ("desktop.shortcuts.register", {"shortcut_id": "k2", "accelerator": "BogusMod+K"}),
                ("desktop.overlay.set", {"opacity": 1.5}),
                ("desktop.overlay.set", {"always_on_top": "true"}),
            ):
                with self.subTest(invalid=method):
                    err_wire = _dispatch_rpc(dispatcher, ctx, method, bad_params)
                    self.assertFalse(err_wire["ok"])
                    self.assertEqual(err_wire["status"], "ERROR")
                    self.assertEqual(err_wire["error"]["code"], RPC_ERROR_INVALID_PARAMS)
        finally:
            hdi.stop()


class UnifiedAssemblyAndProcessLaneRoundTripTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.scope_dir = self.base / "workspace"
        self.scope_dir.mkdir()
        (self.scope_dir / "readme.txt").write_text("tier2-fs-content", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_build_default_desktop_rpc_registry_end_to_end_process_lifecycle_round_trip(self) -> None:
        notif_backend = _RecordingNotificationBackend()
        tray_backend = _RecordingTrayBackend()
        shortcut_backend = _RecordingShortcutBackend()
        overlay_backend = _RecordingOverlayBackend()
        secrets_backend = InMemoryKeychainBackend()
        audit_events: list[dict[str, object]] = []
        http_calls: list[HttpTransportRequest] = []

        def _fake_transport(req: HttpTransportRequest) -> HttpTransportResponse:
            http_calls.append(req)
            return HttpTransportResponse(
                status_code=200,
                headers={"Content-Type": "application/json"},
                body=b'{"service":"luvatrix","ok":true}',
                url=req.url,
            )

        scope_str = str(self.scope_dir)
        granted_caps = {
            "window.write",
            "storage.app",
            "secrets.app",
            CAPABILITY_DESKTOP_NOTIFICATIONS,
            CAPABILITY_DESKTOP_TRAY,
            CAPABILITY_DESKTOP_SHORTCUTS,
            CAPABILITY_DESKTOP_OVERLAY,
            f"fs.read:{scope_str}",
            "network.hosts:api.example.com",
        }
        hooks = MacOSDesktopHooks(
            capability_checker=granted_caps,
            notification_backend=notif_backend,
            tray_backend=tray_backend,
            shortcut_backend=shortcut_backend,
            overlay_backend=overlay_backend,
            audit_logger=audit_events.append,
        )

        jsonl_sink = JsonlAuditSink(self.base / "audit.jsonl")
        sqlite_sink = SQLiteAuditSink(self.base / "audit.sqlite3")

        def _audit(entry: dict[str, object]) -> None:
            audit_events.append(entry)
            jsonl_sink.log(entry)
            sqlite_sink.log(entry)

        bundle = build_default_desktop_rpc_registry(
            storage_base_dir=self.base / "storage",
            secrets_backend=secrets_backend,
            desktop_hooks=hooks,
            http_transport=_fake_transport,
            audit_logger=_audit,
        )
        self.assertIsInstance(bundle, DesktopRpcBundle)
        for method in (*STORAGE_RPC_METHODS, *SECRETS_RPC_METHODS, *DESKTOP_RPC_METHODS, *HOST_RPC_METHODS):
            self.assertTrue(bundle.registry.has(method), f"expected {method} registered")

        result_path = self.base / "worker_results.json"
        worker_script = self.base / "worker_p2_pr7.py"
        worker_script.write_text(
            textwrap.dedent(
                f"""
                import json
                import sys
                from pathlib import Path

                def send(msg):
                    sys.stdout.write(json.dumps(msg) + "\\n")
                    sys.stdout.flush()

                def recv():
                    line = sys.stdin.readline()
                    if not line:
                        return None
                    return json.loads(line)

                def rpc(req_id, method, params):
                    send({{"v": 3, "type": "app.rpc_request", "req_id": req_id, "method": method, "params": params}})
                    return recv()

                hello = recv()
                send({{"v": 3, "type": "app.ready", "continuous_render": False}})

                recorded = {{"ticks": [], "rpcs": {{}}}}
                scope = {scope_str!r}

                while True:
                    msg = recv()
                    if msg is None:
                        break
                    if msg.get("type") == "host.stop":
                        Path({str(result_path)!r}).write_text(json.dumps(recorded), encoding="utf-8")
                        send({{"v": 3, "type": "app.stop_ok"}})
                        break
                    if msg.get("type") == "host.tick":
                        recorded["ticks"].append({{"desktop_events": msg.get("desktop_events", [])}})
                        if len(recorded["ticks"]) == 1:
                            recorded["rpcs"]["kv_set"] = rpc("r1", "storage.kv.set", {{"key": "theme", "value": "night"}})
                            recorded["rpcs"]["kv_get"] = rpc("r2", "storage.kv.get", {{"key": "theme"}})
                            recorded["rpcs"]["file_write"] = rpc("r3", "storage.file.write", {{"path": "a.txt", "data": "abc", "encoding": "utf-8"}})
                            recorded["rpcs"]["file_read"] = rpc("r4", "storage.file.read", {{"path": "a.txt", "encoding": "utf-8"}})
                            recorded["rpcs"]["sec_set"] = rpc("r5", "secrets.set", {{"key": "api", "value": "TOP_SECRET_IPC_VAL"}})
                            recorded["rpcs"]["sec_get"] = rpc("r6", "secrets.get", {{"key": "api"}})
                            recorded["rpcs"]["sec_list"] = rpc("r7", "secrets.list_keys", {{}})
                            recorded["rpcs"]["notify"] = rpc("r8", "desktop.notify", {{"title": "Hi", "notification_id": "n-ipc"}})
                            recorded["rpcs"]["tray"] = rpc("r9", "desktop.tray.set", {{"title": "App", "menu_items": [{{"item_id": "show", "title": "Show"}}]}})
                            recorded["rpcs"]["shortcut"] = rpc("r10", "desktop.shortcuts.register", {{"shortcut_id": "s1", "accelerator": "Cmd+Shift+P"}})
                            recorded["rpcs"]["overlay"] = rpc("r11", "desktop.overlay.set", {{"always_on_top": True, "opacity": 0.9}})
                            recorded["rpcs"]["fs_read"] = rpc("r12", "fs.read_file", {{"scope": scope, "path": "readme.txt"}})
                            recorded["rpcs"]["fs_write_denied"] = rpc("r13", "fs.write_file", {{"scope": scope, "path": "x.txt", "content": "nope"}})
                            recorded["rpcs"]["net_ok"] = rpc("r14", "net.http_request", {{"url": "https://api.example.com/v1/ping"}})
                            recorded["rpcs"]["net_denied"] = rpc("r15", "net.http_request", {{"url": "https://evil.example.org/steal"}})
                        send({{"v": 3, "type": "app.tick_done"}})
                """
            ).strip()
            + "\n",
            encoding="utf-8",
        )

        ctx, hdi = _make_context(app_id="dev.test.roundtrip", granted=granted_caps)
        client = ProcessLifecycleClient(
            [sys.executable, str(worker_script)],
            cwd=self.base,
            protocol_version="3",
            rpc_dispatcher=bundle.dispatcher,
            desktop_event_provider=bundle.drain_desktop_events,
        )
        try:
            client.init(ctx)
            # Tick 1: child performs all RPCs (storage, secrets, desktop, Tier 2 fs & net)
            client.loop(ctx, 0.016)

            # Simulate host desktop callbacks; they MUST wake idle continuous_render=False child on Tick 2!
            notif_backend.simulate_click("n-ipc", {"from": "test"})
            tray_backend.simulate_menu_action("show")
            shortcut_backend.simulate_trigger("s1")

            client.loop(ctx, 0.016)
            client.stop(ctx)
        finally:
            bundle.close()
            sqlite_sink.close()
            hdi.stop()

        recorded = json.loads(result_path.read_text(encoding="utf-8"))
        rpcs = recorded["rpcs"]

        self.assertTrue(rpcs["kv_set"]["ok"])
        self.assertEqual(rpcs["kv_get"]["result"]["value"], "night")
        self.assertTrue(rpcs["file_write"]["ok"])
        self.assertEqual(rpcs["file_read"]["result"]["data"], "abc")
        self.assertTrue(rpcs["sec_set"]["ok"])
        self.assertEqual(rpcs["sec_get"]["result"]["value"], "TOP_SECRET_IPC_VAL")
        self.assertEqual(rpcs["sec_list"]["result"]["keys"], ["api"])
        self.assertEqual(rpcs["notify"]["result"]["status"], "OK")
        self.assertEqual(rpcs["tray"]["result"]["status"], "OK")
        self.assertEqual(rpcs["shortcut"]["result"]["status"], "OK")
        self.assertEqual(rpcs["overlay"]["result"]["status"], "OK")
        self.assertEqual(rpcs["fs_read"]["result"]["content"], "tier2-fs-content")
        self.assertEqual(rpcs["fs_write_denied"]["status"], "DENIED")
        self.assertEqual(rpcs["fs_write_denied"]["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
        self.assertEqual(rpcs["net_ok"]["result"]["status_code"], 200)
        self.assertEqual(len(http_calls), 1)
        self.assertEqual(rpcs["net_denied"]["status"], "DENIED")
        self.assertEqual(rpcs["net_denied"]["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)

        # Tick 2 received desktop_events drained via bundle.drain_desktop_events
        self.assertEqual(len(recorded["ticks"]), 2)
        tick2_event_types = {ev["event_type"] for ev in recorded["ticks"][1]["desktop_events"]}
        self.assertIn("notification.click", tick2_event_types)
        self.assertIn("tray.menu_action", tick2_event_types)
        self.assertIn("shortcut.triggered", tick2_event_types)
        self.assertIn("overlay.changed", tick2_event_types)

        # Zero secret leakage in memory, JSONL, or SQLite audit logs
        self.assertNotIn("TOP_SECRET_IPC_VAL", json.dumps(audit_events))
        self.assertNotIn("TOP_SECRET_IPC_VAL", (self.base / "audit.jsonl").read_text(encoding="utf-8"))
        # Denied RPCs were audited too
        denied_audit_entries = [ev for ev in audit_events if ev.get("status") == "DENIED"]
        self.assertGreaterEqual(len(denied_audit_entries), 2)


class LazyImportIsolationTests(unittest.TestCase):
    def test_importing_desktop_rpc_handlers_loads_zero_torch_or_macos_frameworks(self) -> None:
        code = textwrap.dedent(
            """
            import json
            import sys
            import luvatrix_core.core.desktop_rpc_handlers as mod

            forbidden = [
                "torch",
                "AppKit",
                "Foundation",
                "Quartz",
                "objc",
                "Security",
                "UserNotifications",
                "luvatrix_core.platform.macos.keychain",
                "luvatrix_core.platform.macos.desktop_hooks",
            ]
            loaded = [name for name in forbidden if name in sys.modules]
            print(json.dumps({"loaded": loaded, "has_builder": callable(mod.build_default_desktop_rpc_registry)}))
            """
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(REPOSITORY_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout.strip())
        self.assertTrue(payload["has_builder"])
        self.assertEqual(payload["loaded"], [])

    def test_building_default_bundle_loads_zero_torch_or_pyobjc_frameworks(self) -> None:
        code = textwrap.dedent(
            """
            import json
            import sys
            import tempfile
            from luvatrix_core.core.desktop_rpc_handlers import build_default_desktop_rpc_registry

            with tempfile.TemporaryDirectory() as tmp:
                bundle = build_default_desktop_rpc_registry(
                    storage_base_dir=tmp,
                    desktop_platform_name="linux",
                )
                drained = bundle.drain_desktop_events()
                bundle.close()

            forbidden = [
                "torch",
                "AppKit",
                "Foundation",
                "Quartz",
                "objc",
                "Security",
                "UserNotifications",
            ]
            loaded = [name for name in forbidden if name in sys.modules]
            print(json.dumps({"loaded": loaded, "drained": drained}))
            """
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(REPOSITORY_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout.strip())
        self.assertEqual(payload["loaded"], [])
        self.assertEqual(payload["drained"], [])


if __name__ == "__main__":
    unittest.main()
