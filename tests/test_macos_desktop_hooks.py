from __future__ import annotations

import importlib
import sys
import unittest
from unittest.mock import patch

from luvatrix_core.platform.macos.desktop_hooks import (
    CAPABILITY_DESKTOP_NOTIFICATIONS,
    CAPABILITY_DESKTOP_TRAY,
    DesktopEvent,
    MacOSDesktopHooks,
    MacOSNotificationBackend,
    MacOSNotificationsAdapter,
    MacOSTrayAdapter,
    MacOSTrayBackend,
    NotificationBackend,
    NotificationRequest,
    NotificationResult,
    NullNotificationBackend,
    NullTrayBackend,
    TrayBackend,
    TrayConfig,
    TrayMenuItem,
    TrayResult,
)


class _RecordingNotificationBackend:
    """Injectable NotificationBackend double for headless unit tests."""

    backend_name = "recording"

    def __init__(self, *, available: bool = True, fail_send: bool = False) -> None:
        self.available = available
        self.fail_send = fail_send
        self.sent: list[NotificationRequest] = []
        self.cancelled: list[str] = []
        self.click_handler = None

    def is_available(self) -> bool:
        return self.available

    def send(self, request: NotificationRequest) -> NotificationResult:
        if not self.available:
            return NotificationResult(
                status="UNAVAILABLE",
                notification_id=request.notification_id,
                backend=self.backend_name,
                reason="recording backend disabled",
            )
        if self.fail_send:
            raise RuntimeError("simulated backend error")
        self.sent.append(request)
        return NotificationResult(
            status="OK",
            notification_id=request.notification_id,
            backend=self.backend_name,
        )

    def cancel(self, notification_id: str) -> NotificationResult:
        if not self.available:
            return NotificationResult(
                status="UNAVAILABLE",
                notification_id=notification_id,
                backend=self.backend_name,
                reason="recording backend disabled",
            )
        self.cancelled.append(notification_id)
        return NotificationResult(
            status="OK",
            notification_id=notification_id,
            backend=self.backend_name,
        )

    def set_click_handler(self, callback) -> None:
        self.click_handler = callback

    def simulate_click(self, notification_id: str, metadata: dict[str, object] | None = None) -> None:
        if self.click_handler is not None:
            self.click_handler(notification_id, dict(metadata or {}))


class _RecordingTrayBackend:
    """Injectable TrayBackend double for headless unit tests."""

    backend_name = "recording"

    def __init__(self, *, available: bool = True) -> None:
        self.available = available
        self.configured: list[TrayConfig] = []
        self.menus: list[tuple[TrayMenuItem, ...]] = []
        self.background_modes: list[bool] = []
        self.removed_count = 0
        self.active = False
        self.background_mode = False
        self._on_action = None
        self._on_tray_click = None

    def is_available(self) -> bool:
        return self.available

    def configure(self, config: TrayConfig, on_action, on_tray_click=None) -> TrayResult:
        if not self.available:
            return TrayResult(
                status="UNAVAILABLE",
                backend=self.backend_name,
                reason="recording tray unavailable",
                active=False,
                background_mode=False,
            )
        self.configured.append(config)
        self._on_action = on_action
        self._on_tray_click = on_tray_click
        self.active = True
        self.background_mode = bool(config.background_mode)
        self.menus.append(config.menu_items)
        return TrayResult(
            status="OK",
            backend=self.backend_name,
            active=True,
            background_mode=self.background_mode,
        )

    def set_menu(self, items: tuple[TrayMenuItem, ...], on_action) -> TrayResult:
        if not self.available:
            return TrayResult(
                status="UNAVAILABLE",
                backend=self.backend_name,
                reason="recording tray unavailable",
                active=self.active,
                background_mode=self.background_mode,
            )
        self._on_action = on_action
        self.menus.append(items)
        return TrayResult(
            status="OK",
            backend=self.backend_name,
            active=self.active,
            background_mode=self.background_mode,
        )

    def set_background_mode(self, enabled: bool) -> TrayResult:
        if not self.available:
            return TrayResult(
                status="UNAVAILABLE",
                backend=self.backend_name,
                reason="recording tray unavailable",
                active=self.active,
                background_mode=self.background_mode,
            )
        self.background_mode = bool(enabled)
        self.background_modes.append(self.background_mode)
        return TrayResult(
            status="OK",
            backend=self.backend_name,
            active=self.active,
            background_mode=self.background_mode,
        )

    def remove(self) -> TrayResult:
        self.removed_count += 1
        self.active = False
        self.background_mode = False
        return TrayResult(
            status="OK",
            backend=self.backend_name,
            active=False,
            background_mode=False,
        )

    def trigger_menu_item(self, item_id: str) -> None:
        if self._on_action is not None:
            self._on_action(item_id)

    def trigger_tray_click(self) -> None:
        if self._on_tray_click is not None:
            self._on_tray_click()


class LazyImportTests(unittest.TestCase):
    def test_module_imports_without_pyobjc_or_appkit_on_linux(self) -> None:
        blocked = {
            "AppKit": None,
            "Foundation": None,
            "UserNotifications": None,
            "Quartz": None,
            "objc": None,
        }
        mod_name = "luvatrix_core.platform.macos.desktop_hooks"
        with patch.dict("sys.modules", blocked):
            sys.modules.pop(mod_name, None)
            mod = importlib.import_module(mod_name)
            self.assertTrue(hasattr(mod, "MacOSNotificationsAdapter"))
            self.assertTrue(hasattr(mod, "MacOSTrayAdapter"))
            self.assertTrue(hasattr(mod, "MacOSDesktopHooks"))
            # Instantiating default adapters on non-macOS must not touch PyObjC.
            hooks = mod.MacOSDesktopHooks(
                capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS, CAPABILITY_DESKTOP_TRAY},
                platform_name="linux",
            )
            self.assertFalse(hooks.notifications.is_available)
            self.assertFalse(hooks.tray.is_available)

    def test_macos_package_lazy_exports_desktop_hooks(self) -> None:
        import luvatrix_core.platform.macos as macos_pkg

        self.assertIs(macos_pkg.MacOSNotificationsAdapter, MacOSNotificationsAdapter)
        self.assertIs(macos_pkg.MacOSTrayAdapter, MacOSTrayAdapter)
        self.assertIs(macos_pkg.MacOSDesktopHooks, MacOSDesktopHooks)


class NotificationsCapabilityAndDispatchTests(unittest.TestCase):
    def test_protocols_are_runtime_checkable(self) -> None:
        self.assertIsInstance(_RecordingNotificationBackend(), NotificationBackend)
        self.assertIsInstance(NullNotificationBackend(), NotificationBackend)
        self.assertIsInstance(MacOSNotificationBackend(platform_name="linux"), NotificationBackend)

    def test_send_denied_when_capability_checker_is_none(self) -> None:
        backend = _RecordingNotificationBackend()
        adapter = MacOSNotificationsAdapter(backend=backend)
        result = adapter.send(title="Default Deny")
        self.assertEqual(result.status, "DENIED")
        self.assertEqual(backend.sent, [])

    def test_send_denied_when_capability_ungranted(self) -> None:
        backend = _RecordingNotificationBackend()
        audit_events: list[dict[str, object]] = []
        adapter = MacOSNotificationsAdapter(
            capability_checker=set(),
            backend=backend,
            audit_logger=audit_events.append,
        )

        result = adapter.send(title="Build Finished", body="All tests passed")
        self.assertEqual(result.status, "DENIED")
        self.assertEqual(result.backend, "denied")
        self.assertIn(CAPABILITY_DESKTOP_NOTIFICATIONS, result.reason or "")
        self.assertEqual(backend.sent, [])
        self.assertEqual(len(audit_events), 1)
        self.assertEqual(audit_events[0]["action"], "desktop_notification_denied")

    def test_cancel_denied_when_capability_ungranted(self) -> None:
        backend = _RecordingNotificationBackend()
        adapter = MacOSNotificationsAdapter(
            capability_checker={CAPABILITY_DESKTOP_TRAY},  # wrong capability
            backend=backend,
        )
        result = adapter.cancel("notif-1")
        self.assertEqual(result.status, "DENIED")
        self.assertEqual(backend.cancelled, [])

    def test_send_and_cancel_succeed_when_capability_granted(self) -> None:
        backend = _RecordingNotificationBackend()
        audit_events: list[dict[str, object]] = []
        adapter = MacOSNotificationsAdapter(
            capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS},
            backend=backend,
            audit_logger=audit_events.append,
        )

        result = adapter.send(
            title="Deploy Ready",
            body="Preview is live",
            subtitle="Luvatrix",
            notification_id="deploy-42",
            sound=False,
            badge=3,
            action_url="lvx://open/42",
            metadata={"run_id": 42},
        )
        self.assertEqual(result.status, "OK")
        self.assertEqual(result.notification_id, "deploy-42")
        self.assertEqual(result.backend, "recording")
        self.assertEqual(len(backend.sent), 1)
        req = backend.sent[0]
        self.assertEqual(req.title, "Deploy Ready")
        self.assertEqual(req.body, "Preview is live")
        self.assertEqual(req.subtitle, "Luvatrix")
        self.assertFalse(req.sound)
        self.assertEqual(req.badge, 3)
        self.assertEqual(req.action_url, "lvx://open/42")
        self.assertEqual(req.metadata, {"run_id": 42})

        cancel_result = adapter.cancel("deploy-42")
        self.assertEqual(cancel_result.status, "OK")
        self.assertEqual(backend.cancelled, ["deploy-42"])
        self.assertEqual(audit_events[0]["action"], "desktop_notification_sent")
        self.assertEqual(audit_events[1]["action"], "desktop_notification_cancelled")

    def test_dynamic_capability_revocation_denies_subsequent_calls(self) -> None:
        granted = True
        backend = _RecordingNotificationBackend()
        adapter = MacOSNotificationsAdapter(
            capability_checker=lambda cap: granted and cap == CAPABILITY_DESKTOP_NOTIFICATIONS,
            backend=backend,
        )
        self.assertEqual(adapter.send(title="First").status, "OK")
        granted = False
        denied = adapter.send(title="Second")
        self.assertEqual(denied.status, "DENIED")
        self.assertEqual(len(backend.sent), 1)

    def test_blank_title_raises_value_error_when_granted(self) -> None:
        backend = _RecordingNotificationBackend()
        adapter = MacOSNotificationsAdapter(
            capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS},
            backend=backend,
        )
        with self.assertRaises(ValueError):
            adapter.send(title="   ")

    def test_backend_exception_returns_error_status(self) -> None:
        backend = _RecordingNotificationBackend(fail_send=True)
        adapter = MacOSNotificationsAdapter(
            capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS},
            backend=backend,
        )
        result = adapter.send(title="Oops")
        self.assertEqual(result.status, "ERROR")
        self.assertIn("simulated backend error", result.reason or "")

    def test_notification_click_emits_desktop_event_and_invokes_callback(self) -> None:
        backend = _RecordingNotificationBackend()
        clicked: list[tuple[str, dict[str, object]]] = []
        adapter = MacOSNotificationsAdapter(
            capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS},
            backend=backend,
            on_click=lambda nid, meta: clicked.append((nid, meta)),
        )
        adapter.send(title="Ping", notification_id="n-99")
        backend.simulate_click("n-99", {"route": "/inbox"})

        self.assertEqual(clicked, [("n-99", {"route": "/inbox"})])
        events = adapter.drain_events()
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], DesktopEvent)
        self.assertEqual(events[0].event_type, "notification.click")
        self.assertEqual(events[0].payload["notification_id"], "n-99")
        self.assertEqual(events[0].payload["metadata"], {"route": "/inbox"})
        self.assertEqual(adapter.drain_events(), [])

    def test_send_request_and_to_dict_serialization(self) -> None:
        backend = _RecordingNotificationBackend()
        adapter = MacOSNotificationsAdapter(
            capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS},
            backend=backend,
        )
        res = adapter.send_request(NotificationRequest(title="Sync", body="Done"))
        self.assertEqual(res.status, "OK")
        self.assertTrue(bool(res.notification_id))
        payload = res.to_dict()
        self.assertEqual(payload["status"], "OK")
        self.assertEqual(payload["backend"], "recording")
        self.assertEqual(payload["notification_id"], res.notification_id)

    def test_headless_degradation_on_non_macos(self) -> None:
        adapter = MacOSNotificationsAdapter(
            capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS},
            platform_name="linux",
        )
        self.assertFalse(adapter.is_available)
        result = adapter.send(title="Hello from Linux")
        self.assertEqual(result.status, "UNAVAILABLE")
        self.assertEqual(result.backend, "headless")
        cancel_res = adapter.cancel("any-id")
        self.assertEqual(cancel_res.status, "UNAVAILABLE")


class MacOSNotificationBackendSelectionTests(unittest.TestCase):
    def test_uses_un_user_notification_center_when_available(self) -> None:
        delivered_requests: list[object] = []
        removed_ids: list[list[str]] = []

        class _FakeUNMutableNotificationContent:
            def __init__(self) -> None:
                self.title = None
                self.body = None
                self.subtitle = None
                self.sound = None
                self.badge = None
                self.user_info = None

            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

            def setTitle_(self, v):
                self.title = v

            def setBody_(self, v):
                self.body = v

            def setSubtitle_(self, v):
                self.subtitle = v

            def setSound_(self, v):
                self.sound = v

            def setBadge_(self, v):
                self.badge = v

            def setUserInfo_(self, v):
                self.user_info = v

        class _FakeUNNotificationRequest:
            def __init__(self, identifier, content, trigger) -> None:
                self.identifier = identifier
                self.content = content
                self.trigger = trigger

            @classmethod
            def requestWithIdentifier_content_trigger_(cls, identifier, content, trigger):
                return cls(identifier, content, trigger)

        class _FakeUNNotificationSound:
            @staticmethod
            def defaultSound():
                return "default-sound"

        class _FakeCenter:
            def requestAuthorizationWithOptions_completionHandler_(self, _opts, handler):
                if handler is not None:
                    handler(True, None)

            def addNotificationRequest_withCompletionHandler_(self, req, handler):
                delivered_requests.append(req)
                if handler is not None:
                    handler(None)

            def removeDeliveredNotificationsWithIdentifiers_(self, ids):
                removed_ids.append(list(ids))

            def removePendingNotificationRequestsWithIdentifiers_(self, ids):
                removed_ids.append(list(ids))

            def setDelegate_(self, _delegate):
                pass

        class _FakeUNUserNotificationCenter:
            _center = _FakeCenter()

            @classmethod
            def currentNotificationCenter(cls):
                return cls._center

        fake_un = type(
            "UserNotifications",
            (),
            {
                "UNUserNotificationCenter": _FakeUNUserNotificationCenter,
                "UNMutableNotificationContent": _FakeUNMutableNotificationContent,
                "UNNotificationRequest": _FakeUNNotificationRequest,
                "UNNotificationSound": _FakeUNNotificationSound,
                "UNAuthorizationOptionAlert": 1,
                "UNAuthorizationOptionSound": 2,
                "UNAuthorizationOptionBadge": 4,
            },
        )

        with patch.dict("sys.modules", {"UserNotifications": fake_un}):
            backend = MacOSNotificationBackend(platform_name="darwin")
            self.assertTrue(backend.is_available())
            res = backend.send(NotificationRequest(title="Hi", body="Body", notification_id="u-1"))
            self.assertEqual(res.status, "OK")
            self.assertEqual(res.backend, "un_user_notification_center")
            self.assertEqual(len(delivered_requests), 1)
            self.assertEqual(delivered_requests[0].identifier, "u-1")
            self.assertEqual(delivered_requests[0].content.title, "Hi")

            cancel_res = backend.cancel("u-1")
            self.assertEqual(cancel_res.status, "OK")
            self.assertIn(["u-1"], removed_ids)

    def test_falls_back_to_ns_user_notification_when_un_center_raises(self) -> None:
        delivered: list[object] = []

        class _BrokenUNCenter:
            @classmethod
            def currentNotificationCenter(cls):
                raise RuntimeError("bundleProxyForCurrentProcess is nil")

        fake_un = type("UserNotifications", (), {"UNUserNotificationCenter": _BrokenUNCenter})

        class _FakeNSUserNotification:
            def __init__(self) -> None:
                self.identifier = None
                self.title = None
                self.subtitle = None
                self.informative_text = None
                self.sound_name = None
                self.user_info = None

            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

            def setIdentifier_(self, v):
                self.identifier = v

            def setTitle_(self, v):
                self.title = v

            def setSubtitle_(self, v):
                self.subtitle = v

            def setInformativeText_(self, v):
                self.informative_text = v

            def setSoundName_(self, v):
                self.sound_name = v

            def setUserInfo_(self, v):
                self.user_info = v

        class _FakeNSCenter:
            def deliverNotification_(self, notif):
                delivered.append(notif)

            def deliveredNotifications(self):
                return list(delivered)

            def scheduledNotifications(self):
                return []

            def removeDeliveredNotification_(self, notif):
                if notif in delivered:
                    delivered.remove(notif)

            def removeScheduledNotification_(self, _notif):
                pass

            def setDelegate_(self, _delegate):
                pass

        class _FakeNSUserNotificationCenter:
            _center = _FakeNSCenter()

            @classmethod
            def defaultUserNotificationCenter(cls):
                return cls._center

        fake_foundation = type(
            "Foundation",
            (),
            {
                "NSUserNotification": _FakeNSUserNotification,
                "NSUserNotificationCenter": _FakeNSUserNotificationCenter,
                "NSUserNotificationDefaultSoundName": "NSUserNotificationDefaultSoundName",
            },
        )

        with patch.dict("sys.modules", {"UserNotifications": fake_un, "Foundation": fake_foundation}):
            backend = MacOSNotificationBackend(platform_name="darwin")
            self.assertTrue(backend.is_available())
            res = backend.send(NotificationRequest(title="Fallback", body="Works", notification_id="f-1"))
            self.assertEqual(res.status, "OK")
            self.assertEqual(res.backend, "ns_user_notification")
            self.assertEqual(len(delivered), 1)
            self.assertEqual(delivered[0].title, "Fallback")

            cancel_res = backend.cancel("f-1")
            self.assertEqual(cancel_res.status, "OK")
            self.assertEqual(delivered, [])

    def test_darwin_without_pyobjc_degrades_to_unavailable(self) -> None:
        with patch.dict("sys.modules", {"UserNotifications": None, "Foundation": None}):
            backend = MacOSNotificationBackend(platform_name="darwin")
            self.assertFalse(backend.is_available())
            res = backend.send(NotificationRequest(title="Missing PyObjC", notification_id="m-1"))
            self.assertEqual(res.status, "UNAVAILABLE")
            cancel_res = backend.cancel("m-1")
            self.assertEqual(cancel_res.status, "UNAVAILABLE")


class TrayCapabilityMenuAndLifecycleTests(unittest.TestCase):
    def test_protocols_are_runtime_checkable(self) -> None:
        self.assertIsInstance(_RecordingTrayBackend(), TrayBackend)
        self.assertIsInstance(NullTrayBackend(), TrayBackend)
        self.assertIsInstance(MacOSTrayBackend(platform_name="linux"), TrayBackend)

    def test_tray_operations_denied_when_capability_ungranted(self) -> None:
        backend = _RecordingTrayBackend()
        audit_events: list[dict[str, object]] = []
        adapter = MacOSTrayAdapter(
            capability_checker=set(),
            backend=backend,
            audit_logger=audit_events.append,
        )
        cfg = TrayConfig(
            title="Luvatrix",
            menu_items=(TrayMenuItem(item_id="open", title="Open Window"),),
            background_mode=True,
        )

        self.assertEqual(adapter.configure(cfg).status, "DENIED")
        self.assertEqual(adapter.set_menu(cfg.menu_items).status, "DENIED")
        self.assertEqual(adapter.set_background_mode(True).status, "DENIED")
        self.assertEqual(adapter.dispatch_menu_action("open").status, "DENIED")
        self.assertEqual(adapter.dispatch_tray_click().status, "DENIED")
        self.assertFalse(adapter.is_active)
        self.assertFalse(adapter.should_keep_alive_when_windows_closed())
        self.assertEqual(backend.configured, [])
        self.assertTrue(any(ev["action"] == "desktop_tray_denied" for ev in audit_events))

    def test_tray_configure_menu_dispatch_and_nested_submenu(self) -> None:
        backend = _RecordingTrayBackend()
        global_actions: list[str] = []
        per_item_calls: list[str] = []
        adapter = MacOSTrayAdapter(
            capability_checker={CAPABILITY_DESKTOP_TRAY},
            backend=backend,
            on_action=global_actions.append,
        )
        adapter.register_action_callback("quit", lambda: per_item_calls.append("quit"))

        items = (
            TrayMenuItem(item_id="show", title="Show App"),
            TrayMenuItem(item_id="sep-1", title="", is_separator=True),
            TrayMenuItem(item_id="disabled_item", title="Disabled", enabled=False),
            TrayMenuItem(
                item_id="recent",
                title="Recent",
                submenu=(TrayMenuItem(item_id="recent.a", title="Project A"),),
            ),
            TrayMenuItem(item_id="quit", title="Quit", key_equivalent="q"),
        )
        res = adapter.configure(TrayConfig(title="LVX", tooltip="Luvatrix App", menu_items=items))
        self.assertEqual(res.status, "OK")
        self.assertTrue(adapter.is_active)

        # Dispatch via backend callback path (simulating AppKit NSMenuItem target)
        backend.trigger_menu_item("show")
        backend.trigger_menu_item("recent.a")
        backend.trigger_menu_item("quit")
        self.assertEqual(global_actions, ["show", "recent.a", "quit"])
        self.assertEqual(per_item_calls, ["quit"])

        # Disabled / unknown / separator items must not invoke callbacks
        self.assertEqual(adapter.dispatch_menu_action("disabled_item").status, "ERROR")
        self.assertEqual(adapter.dispatch_menu_action("sep-1").status, "ERROR")
        self.assertEqual(adapter.dispatch_menu_action("does_not_exist").status, "ERROR")
        self.assertEqual(global_actions, ["show", "recent.a", "quit"])

        events = adapter.drain_events()
        action_events = [e for e in events if e.event_type == "tray.menu_action"]
        self.assertEqual([e.payload["item_id"] for e in action_events], ["show", "recent.a", "quit"])

    def test_tray_click_dispatches_callback_and_event(self) -> None:
        backend = _RecordingTrayBackend()
        clicks = 0

        def _on_click() -> None:
            nonlocal clicks
            clicks += 1

        adapter = MacOSTrayAdapter(
            capability_checker={CAPABILITY_DESKTOP_TRAY},
            backend=backend,
            on_tray_click=_on_click,
        )
        adapter.configure(TrayConfig(title="LVX"))
        backend.trigger_tray_click()
        self.assertEqual(clicks, 1)
        events = adapter.drain_events()
        self.assertEqual([e.event_type for e in events], ["tray.click"])

    def test_background_mode_lifecycle_hook_and_revocation(self) -> None:
        backend = _RecordingTrayBackend()
        lifecycle_changes: list[bool] = []
        granted = True
        adapter = MacOSTrayAdapter(
            capability_checker=lambda cap: granted and cap == CAPABILITY_DESKTOP_TRAY,
            backend=backend,
            on_background_mode_change=lifecycle_changes.append,
        )

        res = adapter.configure(TrayConfig(title="Agent", background_mode=True))
        self.assertEqual(res.status, "OK")
        self.assertTrue(adapter.background_mode)
        self.assertTrue(adapter.should_keep_alive_when_windows_closed())
        self.assertEqual(lifecycle_changes, [True])

        # Toggle off
        off = adapter.set_background_mode(False)
        self.assertEqual(off.status, "OK")
        self.assertFalse(adapter.background_mode)
        self.assertFalse(adapter.should_keep_alive_when_windows_closed())
        self.assertEqual(lifecycle_changes, [True, False])

        # Toggle back on, then revoke capability: keep-alive must immediately drop to False
        adapter.set_background_mode(True)
        self.assertTrue(adapter.should_keep_alive_when_windows_closed())
        granted = False
        self.assertFalse(adapter.should_keep_alive_when_windows_closed())

        # Remove must still succeed even after revocation so tray icon is never orphaned
        rem = adapter.remove()
        self.assertEqual(rem.status, "OK")
        self.assertFalse(adapter.is_active)
        self.assertFalse(adapter.background_mode)
        self.assertEqual(backend.removed_count, 1)
        self.assertEqual(lifecycle_changes, [True, False, True, False])

    def test_tray_defaults_to_deny_when_capability_checker_is_none(self) -> None:
        backend = _RecordingTrayBackend()
        adapter = MacOSTrayAdapter(backend=backend)
        self.assertEqual(adapter.configure(TrayConfig(title="NoCap")).status, "DENIED")
        self.assertEqual(backend.configured, [])

    def test_duplicate_menu_item_ids_raise_value_error(self) -> None:
        backend = _RecordingTrayBackend()
        adapter = MacOSTrayAdapter(
            capability_checker={CAPABILITY_DESKTOP_TRAY},
            backend=backend,
        )
        dup_items = (
            TrayMenuItem(item_id="same", title="First"),
            TrayMenuItem(item_id="same", title="Second"),
        )
        with self.assertRaises(ValueError):
            adapter.configure(TrayConfig(title="Dup", menu_items=dup_items))

    def test_tray_result_and_event_to_dict(self) -> None:
        backend = _RecordingTrayBackend()
        adapter = MacOSTrayAdapter(
            capability_checker={CAPABILITY_DESKTOP_TRAY},
            backend=backend,
        )
        item = TrayMenuItem(item_id="open", title="Open")
        self.assertEqual(item.to_dict()["item_id"], "open")
        res = adapter.set_tray(title="App", menu_items=(item,), background_mode=True)
        self.assertEqual(res.status, "OK")
        self.assertTrue(res.to_dict()["active"])
        self.assertTrue(res.to_dict()["background_mode"])
        backend.trigger_menu_item("open")
        events = adapter.drain_events()
        self.assertEqual(events[-1].to_dict()["event_type"], "tray.menu_action")

    def test_headless_tray_graceful_degradation(self) -> None:
        adapter = MacOSTrayAdapter(
            capability_checker={CAPABILITY_DESKTOP_TRAY},
            platform_name="linux",
        )
        self.assertFalse(adapter.is_available)
        res = adapter.configure(TrayConfig(title="Linux", background_mode=True))
        self.assertEqual(res.status, "UNAVAILABLE")
        self.assertEqual(res.backend, "headless")
        self.assertFalse(adapter.is_active)
        self.assertFalse(adapter.should_keep_alive_when_windows_closed())
        # Teardown is always safe
        self.assertEqual(adapter.remove().status, "UNAVAILABLE")


class MacOSTrayAppKitBackendTests(unittest.TestCase):
    def test_appkit_tray_builds_status_item_menu_and_activation_policy(self) -> None:
        dispatched: list[str] = []

        class _FakeNSObject:
            @classmethod
            def alloc(cls):
                return cls()

        class _FakeButton:
            def __init__(self) -> None:
                self.title = None
                self.tooltip = None
                self.image = None
                self.target = None
                self.action = None

            def setTitle_(self, v):
                self.title = v

            def setToolTip_(self, v):
                self.tooltip = v

            def setImage_(self, v):
                self.image = v

            def setTarget_(self, t):
                self.target = t

            def setAction_(self, a):
                self.action = a

        class _FakeStatusItem:
            def __init__(self) -> None:
                self._button = _FakeButton()
                self.menu = None

            def button(self):
                return self._button

            def setMenu_(self, m):
                self.menu = m

        class _FakeStatusBar:
            def __init__(self) -> None:
                self.created: list[_FakeStatusItem] = []
                self.removed: list[_FakeStatusItem] = []

            def statusItemWithLength_(self, _length):
                item = _FakeStatusItem()
                self.created.append(item)
                return item

            def removeStatusItem_(self, item):
                self.removed.append(item)

        fake_bar = _FakeStatusBar()

        class _FakeNSStatusBar:
            @staticmethod
            def systemStatusBar():
                return fake_bar

        class _FakeNSMenuItem:
            def __init__(self, *, separator: bool = False) -> None:
                self.separator = separator
                self.title = ""
                self.action = None
                self.key_equivalent = ""
                self.enabled = True
                self.state = 0
                self.target = None
                self.submenu = None

            @classmethod
            def alloc(cls):
                return cls()

            @classmethod
            def separatorItem(cls):
                return cls(separator=True)

            def initWithTitle_action_keyEquivalent_(self, title, action, key_equivalent):
                self.title = title
                self.action = action
                self.key_equivalent = key_equivalent
                return self

            def setEnabled_(self, enabled):
                self.enabled = enabled

            def setState_(self, state):
                self.state = state

            def setTarget_(self, target):
                self.target = target

            def setSubmenu_(self, submenu):
                self.submenu = submenu

        class _FakeNSMenu:
            def __init__(self) -> None:
                self.title = ""
                self.items: list[_FakeNSMenuItem] = []

            @classmethod
            def alloc(cls):
                return cls()

            def initWithTitle_(self, title):
                self.title = title
                return self

            def addItem_(self, item):
                self.items.append(item)

        class _FakeApp:
            def __init__(self) -> None:
                self.policies: list[int] = []

            def setActivationPolicy_(self, policy):
                self.policies.append(policy)

        fake_app = _FakeApp()
        fake_appkit = type(
            "AppKit",
            (),
            {
                "NSStatusBar": _FakeNSStatusBar,
                "NSVariableStatusItemLength": -1.0,
                "NSMenu": _FakeNSMenu,
                "NSMenuItem": _FakeNSMenuItem,
                "NSApp": lambda: fake_app,
                "NSApplication": type("NSApplication", (), {"sharedApplication": staticmethod(lambda: fake_app)}),
                "NSApplicationActivationPolicyRegular": 0,
                "NSApplicationActivationPolicyAccessory": 1,
            },
        )
        fake_foundation = type("Foundation", (), {"NSObject": _FakeNSObject})

        with patch.dict("sys.modules", {"AppKit": fake_appkit, "Foundation": fake_foundation, "objc": None}):
            backend = MacOSTrayBackend(platform_name="darwin")
            self.assertTrue(backend.is_available())
            cfg = TrayConfig(
                title="LVX",
                tooltip="Luvatrix Tray",
                background_mode=True,
                menu_items=(
                    TrayMenuItem(item_id="open", title="Open", checked=True),
                    TrayMenuItem(item_id="sep", title="", is_separator=True),
                    TrayMenuItem(item_id="quit", title="Quit", key_equivalent="q"),
                ),
            )
            res = backend.configure(cfg, on_action=dispatched.append)
            self.assertEqual(res.status, "OK")
            self.assertEqual(res.backend, "ns_status_item")
            self.assertEqual(len(fake_bar.created), 1)
            status_item = fake_bar.created[0]
            self.assertEqual(status_item.button().title, "LVX")
            self.assertEqual(status_item.button().tooltip, "Luvatrix Tray")
            self.assertEqual(fake_app.policies, [1])  # Accessory policy for background mode
            self.assertEqual(len(status_item.menu.items), 3)
            self.assertTrue(status_item.menu.items[1].separator)

            # Simulate AppKit clicking "Open" menu item
            open_item = status_item.menu.items[0]
            self.assertEqual(open_item.state, 1)
            open_item.target.onTrayAction_(open_item)
            self.assertEqual(dispatched, ["open"])

            # Switch out of background mode -> Regular policy
            backend.set_background_mode(False)
            self.assertEqual(fake_app.policies, [1, 0])

            # Remove status item
            rem = backend.remove()
            self.assertEqual(rem.status, "OK")
            self.assertEqual(len(fake_bar.removed), 1)

    def test_appkit_tray_icon_and_direct_click_when_menu_empty(self) -> None:
        clicks: list[str] = []

        class _FakeNSObject:
            @classmethod
            def alloc(cls):
                return cls()

        class _FakeNSImage:
            def __init__(self, path: str) -> None:
                self.path = path
                self.template = False
                self.size_val = (32.0, 32.0)

            @classmethod
            def alloc(cls):
                return cls("")

            def initWithContentsOfFile_(self, path: str):
                self.path = path
                return self

            def setTemplate_(self, flag: bool):
                self.template = bool(flag)

            def setSize_(self, size):
                self.size_val = size

            def size(self):
                return type("S", (), {"width": self.size_val[0], "height": self.size_val[1]})()

        class _FakeButton:
            def __init__(self) -> None:
                self.title = None
                self.tooltip = None
                self.image = None
                self.target = None
                self.action = None

            def setTitle_(self, v):
                self.title = v

            def setToolTip_(self, v):
                self.tooltip = v

            def setImage_(self, v):
                self.image = v

            def setTarget_(self, t):
                self.target = t

            def setAction_(self, a):
                self.action = a

        class _FakeStatusItem:
            def __init__(self) -> None:
                self._button = _FakeButton()
                self.menu = None

            def button(self):
                return self._button

            def setMenu_(self, m):
                self.menu = m

        class _FakeStatusBar:
            def __init__(self) -> None:
                self.created: list[_FakeStatusItem] = []

            def statusItemWithLength_(self, _length):
                item = _FakeStatusItem()
                self.created.append(item)
                return item

            def removeStatusItem_(self, _item):
                pass

        fake_bar = _FakeStatusBar()
        fake_appkit = type(
            "AppKit",
            (),
            {
                "NSStatusBar": type("NSStatusBar", (), {"systemStatusBar": staticmethod(lambda: fake_bar)}),
                "NSVariableStatusItemLength": -1.0,
                "NSMenu": object,
                "NSMenuItem": object,
                "NSImage": _FakeNSImage,
                "NSApp": lambda: None,
                "NSApplication": type("NSApplication", (), {"sharedApplication": staticmethod(lambda: None)}),
                "NSApplicationActivationPolicyRegular": 0,
                "NSApplicationActivationPolicyAccessory": 1,
            },
        )
        fake_foundation = type("Foundation", (), {"NSObject": _FakeNSObject})

        with patch.dict("sys.modules", {"AppKit": fake_appkit, "Foundation": fake_foundation, "objc": None}):
            backend = MacOSTrayBackend(platform_name="darwin")
            res = backend.configure(
                TrayConfig(title="", icon_path="/tmp/tray.png", template_icon=True),
                on_action=lambda _id: None,
                on_tray_click=lambda: clicks.append("clicked"),
            )
            self.assertEqual(res.status, "OK")
            status_item = fake_bar.created[0]
            self.assertIsNotNone(status_item.button().image)
            self.assertTrue(status_item.button().image.template)
            status_item.button().target.onTrayClick_(status_item.button())
            self.assertEqual(clicks, ["clicked"])

    def test_darwin_tray_without_appkit_degrades_to_unavailable(self) -> None:
        with patch.dict("sys.modules", {"AppKit": None, "Foundation": None}):
            backend = MacOSTrayBackend(platform_name="darwin")
            self.assertFalse(backend.is_available())
            res = backend.configure(TrayConfig(title="NoAppKit"), on_action=lambda _id: None)
            self.assertEqual(res.status, "UNAVAILABLE")


class DesktopHooksFacadeTests(unittest.TestCase):
    def test_facade_aggregates_events_and_closes_cleanly(self) -> None:
        notif_backend = _RecordingNotificationBackend()
        tray_backend = _RecordingTrayBackend()
        hooks = MacOSDesktopHooks(
            capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS, CAPABILITY_DESKTOP_TRAY},
            notification_backend=notif_backend,
            tray_backend=tray_backend,
        )
        hooks.notifications.send(title="Hi", notification_id="n1")
        hooks.tray.configure(
            TrayConfig(
                title="App",
                background_mode=True,
                menu_items=(TrayMenuItem(item_id="ping", title="Ping"),),
            )
        )
        self.assertTrue(hooks.should_keep_alive_when_windows_closed())

        notif_backend.simulate_click("n1", {"ok": True})
        tray_backend.trigger_menu_item("ping")

        events = hooks.drain_events()
        types = [e.event_type for e in events]
        self.assertIn("notification.click", types)
        self.assertIn("tray.menu_action", types)
        self.assertEqual(hooks.drain_events(), [])

        hooks.close()
        self.assertFalse(hooks.should_keep_alive_when_windows_closed())
        self.assertEqual(tray_backend.removed_count, 1)


if __name__ == "__main__":
    unittest.main()
