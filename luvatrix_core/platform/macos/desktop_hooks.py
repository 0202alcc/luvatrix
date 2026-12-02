"""macOS desktop OS hooks: capability-gated notifications, tray, shortcuts, and overlay.

All PyObjC / AppKit / Foundation / UserNotifications imports are strictly lazy
inside backend methods so importing this module on Linux, Windows, or headless
environments never fails.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
import math
from pathlib import Path
import sys
import threading
import time
from typing import Callable, Literal, Protocol, runtime_checkable
import uuid

from .window_system import (
    TitlebarStyle,
    VALID_TITLEBAR_STYLES,
    normalize_titlebar_style,
)


CAPABILITY_DESKTOP_NOTIFICATIONS = "desktop.notifications"
CAPABILITY_DESKTOP_TRAY = "desktop.tray"
CAPABILITY_DESKTOP_SHORTCUTS = "desktop.shortcuts"
CAPABILITY_DESKTOP_OVERLAY = "desktop.overlay"

DesktopHookStatus = Literal["OK", "DENIED", "UNAVAILABLE", "ERROR"]
CapabilityCheck = Callable[[str], bool]
AuditLogger = Callable[[dict[str, object]], None]


def normalize_capability_checker(
    granted_capabilities: Iterable[str] | CapabilityCheck | None,
) -> CapabilityCheck:
    """Normalize a capability set or callable into a fail-closed checker."""
    if granted_capabilities is None:
        return lambda _cap: False
    if callable(granted_capabilities):
        return granted_capabilities
    granted_set = frozenset(str(cap) for cap in granted_capabilities)
    return lambda cap: cap in granted_set


def _emit_audit(audit_logger: AuditLogger | None, action: str, **fields: object) -> None:
    if audit_logger is None:
        return
    entry: dict[str, object] = {
        "ts_ns": time.time_ns(),
        "action": action,
        "actor": "macos_desktop_hooks",
    }
    entry.update(fields)
    audit_logger(entry)


@dataclass(frozen=True)
class DesktopHookResult:
    """Shared result envelope for desktop OS hook operations."""

    status: DesktopHookStatus
    backend: str = "none"
    reason: str | None = None
    data: dict[str, object] = field(default_factory=dict)
    ts_ns: int = field(default_factory=time.time_ns)

    @property
    def ok(self) -> bool:
        return self.status == "OK"

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "backend": self.backend,
            "reason": self.reason,
            "data": dict(self.data),
            "ts_ns": self.ts_ns,
        }


@dataclass(frozen=True)
class DesktopEvent:
    """Host-to-app desktop hook event (IPC v3 ``desktop_events`` payload)."""

    event_type: str
    ts_ns: int = field(default_factory=time.time_ns)
    payload: dict[str, object] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        return self.event_type

    def to_dict(self) -> dict[str, object]:
        return {
            "event_type": self.event_type,
            "ts_ns": self.ts_ns,
            "payload": dict(self.payload),
        }


# ---------------------------------------------------------------------------
# Notifications (desktop.notifications)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NotificationRequest:
    title: str
    body: str = ""
    subtitle: str = ""
    notification_id: str | None = None
    sound: bool = True
    badge: int | None = None
    action_url: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "body": self.body,
            "subtitle": self.subtitle,
            "notification_id": self.notification_id,
            "sound": self.sound,
            "badge": self.badge,
            "action_url": self.action_url,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class NotificationResult:
    status: DesktopHookStatus
    notification_id: str | None = None
    backend: str = "none"
    reason: str | None = None
    ts_ns: int = field(default_factory=time.time_ns)

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "notification_id": self.notification_id,
            "backend": self.backend,
            "reason": self.reason,
            "ts_ns": self.ts_ns,
        }


@runtime_checkable
class NotificationBackend(Protocol):
    """Pluggable OS notification backend (injectable for headless testing)."""

    backend_name: str

    def is_available(self) -> bool: ...

    def send(self, request: NotificationRequest) -> NotificationResult: ...

    def cancel(self, notification_id: str) -> NotificationResult: ...

    def set_click_handler(
        self, callback: Callable[[str, dict[str, object]], None] | None
    ) -> None: ...


class NullNotificationBackend:
    """Graceful degradation backend for headless or non-macOS hosts."""

    backend_name = "headless"

    def __init__(self, reason: str = "notifications unavailable in headless/non-macOS runtime") -> None:
        self._reason = reason
        self._click_handler: Callable[[str, dict[str, object]], None] | None = None

    def is_available(self) -> bool:
        return False

    def send(self, request: NotificationRequest) -> NotificationResult:
        return NotificationResult(
            status="UNAVAILABLE",
            notification_id=request.notification_id,
            backend=self.backend_name,
            reason=self._reason,
        )

    def cancel(self, notification_id: str) -> NotificationResult:
        return NotificationResult(
            status="UNAVAILABLE",
            notification_id=notification_id,
            backend=self.backend_name,
            reason=self._reason,
        )

    def set_click_handler(
        self, callback: Callable[[str, dict[str, object]], None] | None
    ) -> None:
        self._click_handler = callback


class MacOSNotificationBackend:
    """macOS notification backend: UNUserNotificationCenter with NSUserNotification fallback."""

    backend_name = "macos_notifications"

    def __init__(self, *, platform_name: str | None = None) -> None:
        self._platform_name = platform_name or sys.platform
        self._click_handler: Callable[[str, dict[str, object]], None] | None = None
        self._delegate: object | None = None
        self._un_authorized = False

    def _is_darwin(self) -> bool:
        return self._platform_name == "darwin"

    def _load_un_center(self) -> tuple[object, object] | None:
        if not self._is_darwin():
            return None
        try:
            import UserNotifications  # type: ignore

            center = UserNotifications.UNUserNotificationCenter.currentNotificationCenter()
            if center is None:
                return None
            return UserNotifications, center
        except Exception:  # noqa: BLE001
            return None

    def _load_ns_center(self) -> tuple[object, object] | None:
        if not self._is_darwin():
            return None
        try:
            import Foundation  # type: ignore

            center_cls = getattr(Foundation, "NSUserNotificationCenter", None)
            notif_cls = getattr(Foundation, "NSUserNotification", None)
            if center_cls is None or notif_cls is None:
                return None
            center = center_cls.defaultUserNotificationCenter()
            if center is None:
                return None
            return Foundation, center
        except Exception:  # noqa: BLE001
            return None

    def is_available(self) -> bool:
        if not self._is_darwin():
            return False
        return self._load_un_center() is not None or self._load_ns_center() is not None

    def set_click_handler(
        self, callback: Callable[[str, dict[str, object]], None] | None
    ) -> None:
        self._click_handler = callback

    def send(self, request: NotificationRequest) -> NotificationResult:
        if not self._is_darwin():
            return NotificationResult(
                status="UNAVAILABLE",
                notification_id=request.notification_id,
                backend="unavailable",
                reason=f"macOS notifications unsupported on platform {self._platform_name!r}",
            )

        notif_id = request.notification_id or f"lvx-notif-{uuid.uuid4().hex[:12]}"

        un_bundle = self._load_un_center()
        if un_bundle is not None:
            un_mod, center = un_bundle
            try:
                return self._send_via_un(un_mod, center, request, notif_id)
            except Exception:  # noqa: BLE001
                # Fall through to NSUserNotification when UNUserNotificationCenter fails
                # (e.g., unbundled CLI process without CFBundleIdentifier).
                pass

        ns_bundle = self._load_ns_center()
        if ns_bundle is not None:
            foundation_mod, center = ns_bundle
            try:
                return self._send_via_ns(foundation_mod, center, request, notif_id)
            except Exception as exc:  # noqa: BLE001
                return NotificationResult(
                    status="ERROR",
                    notification_id=notif_id,
                    backend="ns_user_notification",
                    reason=str(exc),
                )

        return NotificationResult(
            status="UNAVAILABLE",
            notification_id=notif_id,
            backend="unavailable",
            reason="macOS notification frameworks unavailable (install pyobjc-framework-UserNotifications or pyobjc-framework-Cocoa)",
        )

    def cancel(self, notification_id: str) -> NotificationResult:
        if not self._is_darwin():
            return NotificationResult(
                status="UNAVAILABLE",
                notification_id=notification_id,
                backend="unavailable",
                reason=f"macOS notifications unsupported on platform {self._platform_name!r}",
            )

        un_bundle = self._load_un_center()
        if un_bundle is not None:
            _un_mod, center = un_bundle
            try:
                center.removeDeliveredNotificationsWithIdentifiers_([notification_id])
                center.removePendingNotificationRequestsWithIdentifiers_([notification_id])
                return NotificationResult(
                    status="OK",
                    notification_id=notification_id,
                    backend="un_user_notification_center",
                )
            except Exception:  # noqa: BLE001
                pass

        ns_bundle = self._load_ns_center()
        if ns_bundle is not None:
            _foundation_mod, center = ns_bundle
            try:
                for notif in list(center.deliveredNotifications() or []):
                    if getattr(notif, "identifier", None) == notification_id or (
                        callable(getattr(notif, "identifier", None)) and notif.identifier() == notification_id
                    ):
                        center.removeDeliveredNotification_(notif)
                for notif in list(center.scheduledNotifications() or []):
                    if getattr(notif, "identifier", None) == notification_id or (
                        callable(getattr(notif, "identifier", None)) and notif.identifier() == notification_id
                    ):
                        center.removeScheduledNotification_(notif)
                return NotificationResult(
                    status="OK",
                    notification_id=notification_id,
                    backend="ns_user_notification",
                )
            except Exception as exc:  # noqa: BLE001
                return NotificationResult(
                    status="ERROR",
                    notification_id=notification_id,
                    backend="ns_user_notification",
                    reason=str(exc),
                )

        return NotificationResult(
            status="UNAVAILABLE",
            notification_id=notification_id,
            backend="unavailable",
            reason="macOS notification frameworks unavailable",
        )

    def _send_via_un(
        self,
        un_mod: object,
        center: object,
        request: NotificationRequest,
        notif_id: str,
    ) -> NotificationResult:
        if not self._un_authorized:
            opts = (
                int(getattr(un_mod, "UNAuthorizationOptionAlert", 1))
                | int(getattr(un_mod, "UNAuthorizationOptionSound", 2))
                | int(getattr(un_mod, "UNAuthorizationOptionBadge", 4))
            )
            try:
                center.requestAuthorizationWithOptions_completionHandler_(opts, None)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            self._un_authorized = True

        self._attach_un_delegate(center)
        content = un_mod.UNMutableNotificationContent.alloc().init()  # type: ignore[attr-defined]
        content.setTitle_(str(request.title))
        if request.body:
            content.setBody_(str(request.body))
        if request.subtitle:
            content.setSubtitle_(str(request.subtitle))
        if request.sound:
            sound_cls = getattr(un_mod, "UNNotificationSound", None)
            if sound_cls is not None:
                content.setSound_(sound_cls.defaultSound())
        if request.badge is not None:
            content.setBadge_(int(request.badge))

        user_info = _build_notification_user_info(notif_id, request)
        if user_info:
            content.setUserInfo_(user_info)

        un_req = un_mod.UNNotificationRequest.requestWithIdentifier_content_trigger_(  # type: ignore[attr-defined]
            notif_id, content, None
        )
        center.addNotificationRequest_withCompletionHandler_(un_req, None)  # type: ignore[attr-defined]
        return NotificationResult(
            status="OK",
            notification_id=notif_id,
            backend="un_user_notification_center",
        )

    def _send_via_ns(
        self,
        foundation_mod: object,
        center: object,
        request: NotificationRequest,
        notif_id: str,
    ) -> NotificationResult:
        notif = foundation_mod.NSUserNotification.alloc().init()  # type: ignore[attr-defined]
        if hasattr(notif, "setIdentifier_"):
            notif.setIdentifier_(notif_id)
        notif.setTitle_(str(request.title))
        if request.subtitle and hasattr(notif, "setSubtitle_"):
            notif.setSubtitle_(str(request.subtitle))
        if request.body and hasattr(notif, "setInformativeText_"):
            notif.setInformativeText_(str(request.body))
        if request.sound and hasattr(notif, "setSoundName_"):
            default_sound = getattr(
                foundation_mod,
                "NSUserNotificationDefaultSoundName",
                "NSUserNotificationDefaultSoundName",
            )
            notif.setSoundName_(default_sound)
        user_info = _build_notification_user_info(notif_id, request)
        if user_info and hasattr(notif, "setUserInfo_"):
            notif.setUserInfo_(user_info)
        center.deliverNotification_(notif)  # type: ignore[attr-defined]
        return NotificationResult(
            status="OK",
            notification_id=notif_id,
            backend="ns_user_notification",
        )

    def _attach_un_delegate(self, center: object) -> None:
        if self._click_handler is None or not hasattr(center, "setDelegate_"):
            return
        try:
            delegate = _NotificationDelegateTarget.alloc().initWithCallback_(self._dispatch_click)
            self._delegate = delegate
            center.setDelegate_(delegate)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return

    def _dispatch_click(self, notification_id: str, metadata: dict[str, object]) -> None:
        if self._click_handler is not None:
            self._click_handler(notification_id, metadata)


def _build_notification_user_info(
    notification_id: str, request: NotificationRequest
) -> dict[str, object]:
    info: dict[str, object] = {"notification_id": notification_id}
    if request.action_url is not None:
        info["action_url"] = request.action_url
    if request.metadata:
        info["metadata"] = dict(request.metadata)
    return info


class MacOSNotificationsAdapter:
    """Capability-gated adapter for ``desktop.notifications``."""

    capability = CAPABILITY_DESKTOP_NOTIFICATIONS

    def __init__(
        self,
        *,
        capability_checker: Iterable[str] | CapabilityCheck | None = None,
        backend: NotificationBackend | None = None,
        audit_logger: AuditLogger | None = None,
        on_click: Callable[[str, dict[str, object]], None] | None = None,
        platform_name: str | None = None,
    ) -> None:
        self._check_capability = normalize_capability_checker(capability_checker)
        self._audit_logger = audit_logger
        self._on_click = on_click
        self._platform_name = platform_name or sys.platform
        if backend is not None:
            self._backend: NotificationBackend = backend
        elif self._platform_name == "darwin":
            self._backend = MacOSNotificationBackend(platform_name=self._platform_name)
        else:
            self._backend = NullNotificationBackend(
                reason=f"notifications unavailable on platform {self._platform_name!r}"
            )
        self._events: list[DesktopEvent] = []
        self._lock = threading.Lock()
        self._backend.set_click_handler(self._handle_click)

    @property
    def is_granted(self) -> bool:
        return bool(self._check_capability(self.capability))

    @property
    def is_available(self) -> bool:
        return bool(self._backend.is_available())

    @property
    def backend(self) -> NotificationBackend:
        return self._backend

    def set_click_handler(
        self, callback: Callable[[str, dict[str, object]], None] | None
    ) -> None:
        self._on_click = callback

    def send(
        self,
        title: str,
        body: str = "",
        *,
        subtitle: str = "",
        notification_id: str | None = None,
        sound: bool = True,
        badge: int | None = None,
        action_url: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> NotificationResult:
        request = NotificationRequest(
            title=title,
            body=body,
            subtitle=subtitle,
            notification_id=notification_id,
            sound=sound,
            badge=badge,
            action_url=action_url,
            metadata=dict(metadata) if metadata is not None else {},
        )
        return self.send_request(request)

    def send_request(self, request: NotificationRequest) -> NotificationResult:
        if not self.is_granted:
            reason = f"missing capability: {self.capability}"
            _emit_audit(
                self._audit_logger,
                "desktop_notification_denied",
                capability=self.capability,
                notification_id=request.notification_id,
            )
            return NotificationResult(
                status="DENIED",
                notification_id=request.notification_id,
                backend="denied",
                reason=reason,
            )

        if not isinstance(request.title, str) or not request.title.strip():
            raise ValueError("notification title must be non-empty")

        notif_id = request.notification_id or f"lvx-notif-{uuid.uuid4().hex[:12]}"
        normalized = NotificationRequest(
            title=request.title,
            body=request.body,
            subtitle=request.subtitle,
            notification_id=notif_id,
            sound=request.sound,
            badge=request.badge,
            action_url=request.action_url,
            metadata=dict(request.metadata),
        )

        if not self._backend.is_available():
            result = self._backend.send(normalized)
            if result.status != "UNAVAILABLE":
                result = NotificationResult(
                    status="UNAVAILABLE",
                    notification_id=notif_id,
                    backend=self._backend.backend_name,
                    reason=result.reason or "notification backend unavailable",
                )
            _emit_audit(
                self._audit_logger,
                "desktop_notification_unavailable",
                capability=self.capability,
                notification_id=notif_id,
                backend=result.backend,
            )
            return result

        try:
            result = self._backend.send(normalized)
        except Exception as exc:  # noqa: BLE001
            _emit_audit(
                self._audit_logger,
                "desktop_notification_error",
                capability=self.capability,
                notification_id=notif_id,
                error=str(exc),
            )
            return NotificationResult(
                status="ERROR",
                notification_id=notif_id,
                backend=self._backend.backend_name,
                reason=str(exc),
            )

        action = (
            "desktop_notification_sent"
            if result.status == "OK"
            else f"desktop_notification_{result.status.lower()}"
        )
        _emit_audit(
            self._audit_logger,
            action,
            capability=self.capability,
            notification_id=result.notification_id or notif_id,
            backend=result.backend,
        )
        return result

    def cancel(self, notification_id: str) -> NotificationResult:
        if not self.is_granted:
            reason = f"missing capability: {self.capability}"
            _emit_audit(
                self._audit_logger,
                "desktop_notification_denied",
                capability=self.capability,
                notification_id=notification_id,
            )
            return NotificationResult(
                status="DENIED",
                notification_id=notification_id,
                backend="denied",
                reason=reason,
            )

        if not self._backend.is_available():
            result = self._backend.cancel(notification_id)
            _emit_audit(
                self._audit_logger,
                "desktop_notification_unavailable",
                capability=self.capability,
                notification_id=notification_id,
                backend=result.backend,
            )
            return result

        try:
            result = self._backend.cancel(notification_id)
        except Exception as exc:  # noqa: BLE001
            _emit_audit(
                self._audit_logger,
                "desktop_notification_error",
                capability=self.capability,
                notification_id=notification_id,
                error=str(exc),
            )
            return NotificationResult(
                status="ERROR",
                notification_id=notification_id,
                backend=self._backend.backend_name,
                reason=str(exc),
            )

        _emit_audit(
            self._audit_logger,
            "desktop_notification_cancelled" if result.status == "OK" else f"desktop_notification_{result.status.lower()}",
            capability=self.capability,
            notification_id=notification_id,
            backend=result.backend,
        )
        return result

    def drain_events(self) -> list[DesktopEvent]:
        with self._lock:
            out = list(self._events)
            self._events.clear()
        return out

    def _handle_click(self, notification_id: str, metadata: dict[str, object]) -> None:
        event = DesktopEvent(
            event_type="notification.click",
            ts_ns=time.time_ns(),
            payload={
                "notification_id": str(notification_id),
                "metadata": dict(metadata),
            },
        )
        with self._lock:
            self._events.append(event)
        if self._on_click is not None:
            self._on_click(str(notification_id), dict(metadata))


# ---------------------------------------------------------------------------
# System Tray (desktop.tray)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TrayMenuItem:
    item_id: str
    title: str
    enabled: bool = True
    checked: bool = False
    is_separator: bool = False
    key_equivalent: str = ""
    submenu: tuple["TrayMenuItem", ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "item_id": self.item_id,
            "title": self.title,
            "enabled": self.enabled,
            "checked": self.checked,
            "is_separator": self.is_separator,
            "key_equivalent": self.key_equivalent,
            "submenu": [child.to_dict() for child in self.submenu],
        }


@dataclass(frozen=True)
class TrayConfig:
    title: str = ""
    tooltip: str = ""
    icon_path: str | Path | None = None
    template_icon: bool = True
    menu_items: tuple[TrayMenuItem, ...] = ()
    background_mode: bool = False


@dataclass(frozen=True)
class TrayResult:
    status: DesktopHookStatus
    backend: str = "none"
    reason: str | None = None
    background_mode: bool = False
    active: bool = False
    ts_ns: int = field(default_factory=time.time_ns)

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "backend": self.backend,
            "reason": self.reason,
            "background_mode": self.background_mode,
            "active": self.active,
            "ts_ns": self.ts_ns,
        }


@runtime_checkable
class TrayBackend(Protocol):
    """Pluggable OS tray backend (injectable for headless testing)."""

    backend_name: str

    def is_available(self) -> bool: ...

    def configure(
        self,
        config: TrayConfig,
        on_action: Callable[[str], None],
        on_tray_click: Callable[[], None] | None = None,
    ) -> TrayResult: ...

    def set_menu(
        self,
        items: tuple[TrayMenuItem, ...],
        on_action: Callable[[str], None],
    ) -> TrayResult: ...

    def set_background_mode(self, enabled: bool) -> TrayResult: ...

    def remove(self) -> TrayResult: ...


class NullTrayBackend:
    """Graceful degradation tray backend for headless or non-macOS hosts."""

    backend_name = "headless"

    def __init__(self, reason: str = "tray unavailable in headless/non-macOS runtime") -> None:
        self._reason = reason

    def is_available(self) -> bool:
        return False

    def configure(
        self,
        config: TrayConfig,
        on_action: Callable[[str], None],
        on_tray_click: Callable[[], None] | None = None,
    ) -> TrayResult:
        _ = (config, on_action, on_tray_click)
        return TrayResult(
            status="UNAVAILABLE",
            backend=self.backend_name,
            reason=self._reason,
            active=False,
            background_mode=False,
        )

    def set_menu(
        self,
        items: tuple[TrayMenuItem, ...],
        on_action: Callable[[str], None],
    ) -> TrayResult:
        _ = (items, on_action)
        return TrayResult(
            status="UNAVAILABLE",
            backend=self.backend_name,
            reason=self._reason,
            active=False,
            background_mode=False,
        )

    def set_background_mode(self, enabled: bool) -> TrayResult:
        _ = enabled
        return TrayResult(
            status="UNAVAILABLE",
            backend=self.backend_name,
            reason=self._reason,
            active=False,
            background_mode=False,
        )

    def remove(self) -> TrayResult:
        return TrayResult(
            status="UNAVAILABLE",
            backend=self.backend_name,
            reason=self._reason,
            active=False,
            background_mode=False,
        )


class MacOSTrayBackend:
    """macOS NSStatusItem tray backend with strictly lazy AppKit/Foundation imports."""

    backend_name = "ns_status_item"

    def __init__(self, *, platform_name: str | None = None) -> None:
        self._platform_name = platform_name or sys.platform
        self._status_item: object | None = None
        self._menu_targets: list[object] = []
        self._button_target: object | None = None
        self._background_mode = False
        self._active = False

    def _is_darwin(self) -> bool:
        return self._platform_name == "darwin"

    def _load_appkit(self) -> dict[str, object] | None:
        if not self._is_darwin():
            return None
        try:
            import AppKit  # type: ignore

            required = ("NSStatusBar", "NSMenu", "NSMenuItem")
            for name in required:
                if getattr(AppKit, name, None) is None:
                    return None
            return {
                "NSStatusBar": AppKit.NSStatusBar,
                "NSVariableStatusItemLength": getattr(AppKit, "NSVariableStatusItemLength", -1.0),
                "NSMenu": AppKit.NSMenu,
                "NSMenuItem": AppKit.NSMenuItem,
                "NSImage": getattr(AppKit, "NSImage", None),
                "NSApp": getattr(AppKit, "NSApp", None),
                "NSApplication": getattr(AppKit, "NSApplication", None),
                "NSApplicationActivationPolicyRegular": getattr(
                    AppKit, "NSApplicationActivationPolicyRegular", 0
                ),
                "NSApplicationActivationPolicyAccessory": getattr(
                    AppKit, "NSApplicationActivationPolicyAccessory", 1
                ),
            }
        except Exception:  # noqa: BLE001
            return None

    def is_available(self) -> bool:
        return self._load_appkit() is not None

    def configure(
        self,
        config: TrayConfig,
        on_action: Callable[[str], None],
        on_tray_click: Callable[[], None] | None = None,
    ) -> TrayResult:
        ns = self._load_appkit()
        if ns is None:
            return TrayResult(
                status="UNAVAILABLE",
                backend="unavailable",
                reason="macOS NSStatusItem unavailable (requires macOS with PyObjC/AppKit)",
                active=False,
                background_mode=False,
            )

        try:
            status_bar = ns["NSStatusBar"].systemStatusBar()  # type: ignore[attr-defined]
            if self._status_item is None:
                self._status_item = status_bar.statusItemWithLength_(
                    ns["NSVariableStatusItemLength"]
                )

            button = self._status_item.button()  # type: ignore[attr-defined]
            if button is not None:
                button.setTitle_(str(config.title))
                if config.tooltip and hasattr(button, "setToolTip_"):
                    button.setToolTip_(str(config.tooltip))
                if config.icon_path is not None and ns["NSImage"] is not None:
                    image = self._load_tray_image(
                        ns["NSImage"],
                        Path(config.icon_path),
                        template=bool(config.template_icon),
                    )
                    if image is not None and hasattr(button, "setImage_"):
                        button.setImage_(image)

            if config.menu_items:
                self._apply_menu(ns, config.menu_items, on_action)
                if button is not None and hasattr(button, "setTarget_"):
                    button.setTarget_(None)
                    self._button_target = None
            else:
                if hasattr(self._status_item, "setMenu_"):
                    self._status_item.setMenu_(None)  # type: ignore[attr-defined]
                self._menu_targets = []
                if button is not None and on_tray_click is not None:
                    target = _TrayActionTarget.alloc().initWithCallback_actionId_(
                        lambda _action_id: on_tray_click(),
                        "__tray_click__",
                    )
                    self._button_target = target
                    button.setTarget_(target)
                    button.setAction_("onTrayClick:")

            self._active = True
            self._apply_activation_policy(ns, bool(config.background_mode))
            self._background_mode = bool(config.background_mode)
            return TrayResult(
                status="OK",
                backend=self.backend_name,
                active=True,
                background_mode=self._background_mode,
            )
        except Exception as exc:  # noqa: BLE001
            return TrayResult(
                status="ERROR",
                backend=self.backend_name,
                reason=str(exc),
                active=self._active,
                background_mode=self._background_mode,
            )

    def set_menu(
        self,
        items: tuple[TrayMenuItem, ...],
        on_action: Callable[[str], None],
    ) -> TrayResult:
        ns = self._load_appkit()
        if ns is None:
            return TrayResult(
                status="UNAVAILABLE",
                backend="unavailable",
                reason="macOS NSStatusItem unavailable",
                active=self._active,
                background_mode=self._background_mode,
            )
        if self._status_item is None:
            status_bar = ns["NSStatusBar"].systemStatusBar()  # type: ignore[attr-defined]
            self._status_item = status_bar.statusItemWithLength_(ns["NSVariableStatusItemLength"])
            self._active = True
        try:
            self._apply_menu(ns, items, on_action)
            return TrayResult(
                status="OK",
                backend=self.backend_name,
                active=self._active,
                background_mode=self._background_mode,
            )
        except Exception as exc:  # noqa: BLE001
            return TrayResult(
                status="ERROR",
                backend=self.backend_name,
                reason=str(exc),
                active=self._active,
                background_mode=self._background_mode,
            )

    def set_background_mode(self, enabled: bool) -> TrayResult:
        ns = self._load_appkit()
        if ns is None:
            return TrayResult(
                status="UNAVAILABLE",
                backend="unavailable",
                reason="macOS NSStatusItem unavailable",
                active=self._active,
                background_mode=self._background_mode,
            )
        try:
            self._apply_activation_policy(ns, bool(enabled))
            self._background_mode = bool(enabled)
            return TrayResult(
                status="OK",
                backend=self.backend_name,
                active=self._active,
                background_mode=self._background_mode,
            )
        except Exception as exc:  # noqa: BLE001
            return TrayResult(
                status="ERROR",
                backend=self.backend_name,
                reason=str(exc),
                active=self._active,
                background_mode=self._background_mode,
            )

    def remove(self) -> TrayResult:
        ns = self._load_appkit()
        if ns is None:
            self._status_item = None
            self._menu_targets = []
            self._button_target = None
            self._active = False
            self._background_mode = False
            return TrayResult(
                status="UNAVAILABLE",
                backend="unavailable",
                reason="macOS NSStatusItem unavailable",
                active=False,
                background_mode=False,
            )
        try:
            if self._status_item is not None:
                status_bar = ns["NSStatusBar"].systemStatusBar()  # type: ignore[attr-defined]
                status_bar.removeStatusItem_(self._status_item)
                self._status_item = None
            self._menu_targets = []
            self._button_target = None
            if self._background_mode:
                self._apply_activation_policy(ns, False)
            self._active = False
            self._background_mode = False
            return TrayResult(
                status="OK",
                backend=self.backend_name,
                active=False,
                background_mode=False,
            )
        except Exception as exc:  # noqa: BLE001
            return TrayResult(
                status="ERROR",
                backend=self.backend_name,
                reason=str(exc),
                active=self._active,
                background_mode=self._background_mode,
            )

    def _apply_menu(
        self,
        ns: dict[str, object],
        items: tuple[TrayMenuItem, ...],
        on_action: Callable[[str], None],
    ) -> None:
        self._menu_targets = []
        menu = self._build_ns_menu(ns, title="", items=items, on_action=on_action)
        self._status_item.setMenu_(menu)  # type: ignore[attr-defined]

    def _build_ns_menu(
        self,
        ns: dict[str, object],
        *,
        title: str,
        items: tuple[TrayMenuItem, ...],
        on_action: Callable[[str], None],
    ) -> object:
        ns_menu_cls = ns["NSMenu"]
        ns_item_cls = ns["NSMenuItem"]
        menu = ns_menu_cls.alloc().initWithTitle_(title)  # type: ignore[attr-defined]
        for entry in items:
            if entry.is_separator:
                menu.addItem_(ns_item_cls.separatorItem())  # type: ignore[attr-defined]
                continue
            if entry.submenu:
                parent_item = ns_item_cls.alloc().initWithTitle_action_keyEquivalent_(  # type: ignore[attr-defined]
                    str(entry.title), None, str(entry.key_equivalent)
                )
                parent_item.setEnabled_(bool(entry.enabled))
                submenu = self._build_ns_menu(
                    ns,
                    title=str(entry.title),
                    items=entry.submenu,
                    on_action=on_action,
                )
                parent_item.setSubmenu_(submenu)
                menu.addItem_(parent_item)
                continue

            target = _TrayActionTarget.alloc().initWithCallback_actionId_(on_action, entry.item_id)
            self._menu_targets.append(target)
            item = ns_item_cls.alloc().initWithTitle_action_keyEquivalent_(  # type: ignore[attr-defined]
                str(entry.title), "onTrayAction:", str(entry.key_equivalent)
            )
            item.setTarget_(target)
            item.setEnabled_(bool(entry.enabled))
            if hasattr(item, "setState_"):
                item.setState_(1 if entry.checked else 0)
            menu.addItem_(item)
        return menu

    def _load_tray_image(
        self, ns_image_cls: object, path: Path, *, template: bool
    ) -> object | None:
        try:
            image = ns_image_cls.alloc().initWithContentsOfFile_(str(path))  # type: ignore[attr-defined]
            if image is None:
                return None
            size = image.size()
            if size is None or size.width == 0 or size.height == 0:
                return None
            if hasattr(image, "setTemplate_"):
                image.setTemplate_(bool(template))
            if hasattr(image, "setSize_"):
                image.setSize_((18.0, 18.0))
            return image
        except Exception:  # noqa: BLE001
            return None

    def _apply_activation_policy(self, ns: dict[str, object], background_mode: bool) -> None:
        app = None
        ns_app = ns.get("NSApp")
        if callable(ns_app):
            app = ns_app()
        if app is None:
            ns_application = ns.get("NSApplication")
            if ns_application is not None and hasattr(ns_application, "sharedApplication"):
                app = ns_application.sharedApplication()  # type: ignore[attr-defined]
        if app is None or not hasattr(app, "setActivationPolicy_"):
            return
        policy = (
            ns["NSApplicationActivationPolicyAccessory"]
            if background_mode
            else ns["NSApplicationActivationPolicyRegular"]
        )
        app.setActivationPolicy_(policy)


def _index_menu_items(items: Sequence[TrayMenuItem]) -> dict[str, TrayMenuItem]:
    index: dict[str, TrayMenuItem] = {}

    def _walk(entries: Sequence[TrayMenuItem]) -> None:
        for entry in entries:
            if entry.is_separator:
                if entry.item_id:
                    index[entry.item_id] = entry
                continue
            item_id = entry.item_id.strip() if isinstance(entry.item_id, str) else ""
            if not item_id:
                raise ValueError("tray menu item must have a non-empty item_id")
            if item_id in index:
                raise ValueError(f"duplicate tray menu item_id: {item_id}")
            index[item_id] = entry
            if entry.submenu:
                _walk(entry.submenu)

    _walk(items)
    return index


class MacOSTrayAdapter:
    """Capability-gated adapter for ``desktop.tray`` with background-mode lifecycle."""

    capability = CAPABILITY_DESKTOP_TRAY

    def __init__(
        self,
        *,
        capability_checker: Iterable[str] | CapabilityCheck | None = None,
        backend: TrayBackend | None = None,
        audit_logger: AuditLogger | None = None,
        on_action: Callable[[str], None] | None = None,
        on_tray_click: Callable[[], None] | None = None,
        on_background_mode_change: Callable[[bool], None] | None = None,
        platform_name: str | None = None,
    ) -> None:
        self._check_capability = normalize_capability_checker(capability_checker)
        self._audit_logger = audit_logger
        self._on_action = on_action
        self._on_tray_click = on_tray_click
        self._on_background_mode_change = on_background_mode_change
        self._platform_name = platform_name or sys.platform
        if backend is not None:
            self._backend: TrayBackend = backend
        elif self._platform_name == "darwin":
            self._backend = MacOSTrayBackend(platform_name=self._platform_name)
        else:
            self._backend = NullTrayBackend(
                reason=f"tray unavailable on platform {self._platform_name!r}"
            )
        self._active = False
        self._background_mode = False
        self._menu_items: tuple[TrayMenuItem, ...] = ()
        self._item_index: dict[str, TrayMenuItem] = {}
        self._action_callbacks: dict[str, Callable[[], None]] = {}
        self._events: list[DesktopEvent] = []
        self._lock = threading.Lock()

    @property
    def is_granted(self) -> bool:
        return bool(self._check_capability(self.capability))

    @property
    def is_available(self) -> bool:
        return bool(self._backend.is_available())

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def background_mode(self) -> bool:
        return self._background_mode

    @property
    def menu_items(self) -> tuple[TrayMenuItem, ...]:
        return self._menu_items

    @property
    def backend(self) -> TrayBackend:
        return self._backend

    def register_action_callback(self, item_id: str, callback: Callable[[], None]) -> None:
        self._action_callbacks[str(item_id)] = callback

    def unregister_action_callback(self, item_id: str) -> None:
        self._action_callbacks.pop(str(item_id), None)

    def set_tray(
        self,
        *,
        title: str = "",
        tooltip: str = "",
        icon_path: str | Path | None = None,
        template_icon: bool = True,
        menu_items: Sequence[TrayMenuItem] = (),
        background_mode: bool = False,
    ) -> TrayResult:
        return self.configure(
            TrayConfig(
                title=title,
                tooltip=tooltip,
                icon_path=icon_path,
                template_icon=template_icon,
                menu_items=tuple(menu_items),
                background_mode=background_mode,
            )
        )

    def configure(self, config: TrayConfig) -> TrayResult:
        if not self.is_granted:
            return self._denied_result("configure")

        item_index = _index_menu_items(config.menu_items)

        if not self._backend.is_available():
            result = self._backend.configure(
                config,
                on_action=self._handle_backend_menu_action,
                on_tray_click=self._handle_backend_tray_click,
            )
            if result.status != "UNAVAILABLE":
                result = TrayResult(
                    status="UNAVAILABLE",
                    backend=self._backend.backend_name,
                    reason=result.reason or "tray backend unavailable",
                    active=False,
                    background_mode=False,
                )
            _emit_audit(
                self._audit_logger,
                "desktop_tray_unavailable",
                capability=self.capability,
                backend=result.backend,
            )
            return result

        try:
            result = self._backend.configure(
                config,
                on_action=self._handle_backend_menu_action,
                on_tray_click=self._handle_backend_tray_click,
            )
        except Exception as exc:  # noqa: BLE001
            _emit_audit(
                self._audit_logger,
                "desktop_tray_error",
                capability=self.capability,
                error=str(exc),
            )
            return TrayResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=str(exc),
                active=self._active,
                background_mode=self._background_mode,
            )

        if result.status == "OK":
            self._active = bool(result.active)
            self._menu_items = tuple(config.menu_items)
            self._item_index = item_index
            self._update_background_mode_state(bool(result.background_mode))
            _emit_audit(
                self._audit_logger,
                "desktop_tray_configured",
                capability=self.capability,
                backend=result.backend,
                background_mode=self._background_mode,
                menu_item_count=len(self._menu_items),
            )
        return result

    def set_menu(self, items: Sequence[TrayMenuItem]) -> TrayResult:
        if not self.is_granted:
            return self._denied_result("set_menu")

        items_tuple = tuple(items)
        item_index = _index_menu_items(items_tuple)

        if not self._backend.is_available():
            return self._backend.set_menu(items_tuple, on_action=self._handle_backend_menu_action)

        try:
            result = self._backend.set_menu(items_tuple, on_action=self._handle_backend_menu_action)
        except Exception as exc:  # noqa: BLE001
            return TrayResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=str(exc),
                active=self._active,
                background_mode=self._background_mode,
            )
        if result.status == "OK":
            self._menu_items = items_tuple
            self._item_index = item_index
            self._active = bool(result.active)
            _emit_audit(
                self._audit_logger,
                "desktop_tray_menu_updated",
                capability=self.capability,
                backend=result.backend,
                menu_item_count=len(self._menu_items),
            )
        return result

    def set_background_mode(self, enabled: bool) -> TrayResult:
        if not self.is_granted:
            return self._denied_result("set_background_mode")

        desired = bool(enabled)
        if not self._backend.is_available():
            return self._backend.set_background_mode(desired)

        try:
            result = self._backend.set_background_mode(desired)
        except Exception as exc:  # noqa: BLE001
            return TrayResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=str(exc),
                active=self._active,
                background_mode=self._background_mode,
            )
        if result.status == "OK":
            self._update_background_mode_state(bool(result.background_mode))
            _emit_audit(
                self._audit_logger,
                "desktop_tray_background_mode_changed",
                capability=self.capability,
                enabled=self._background_mode,
            )
        return result

    def should_keep_alive_when_windows_closed(self) -> bool:
        """Lifecycle hook: keep the app event loop alive when windows close in background mode."""
        return bool(self._active and self._background_mode and self.is_granted)

    def dispatch_menu_action(self, item_id: str) -> TrayResult:
        if not self.is_granted:
            return self._denied_result("dispatch_menu_action", item_id=item_id)

        entry = self._item_index.get(str(item_id))
        if entry is None:
            return TrayResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=f"unknown menu item: {item_id}",
                active=self._active,
                background_mode=self._background_mode,
            )
        if entry.is_separator:
            return TrayResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=f"cannot dispatch separator item: {item_id}",
                active=self._active,
                background_mode=self._background_mode,
            )
        if not entry.enabled:
            return TrayResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=f"menu item disabled: {item_id}",
                active=self._active,
                background_mode=self._background_mode,
            )

        event = DesktopEvent(
            event_type="tray.menu_action",
            ts_ns=time.time_ns(),
            payload={"item_id": entry.item_id, "title": entry.title},
        )
        with self._lock:
            self._events.append(event)

        if self._on_action is not None:
            self._on_action(entry.item_id)
        per_item = self._action_callbacks.get(entry.item_id)
        if per_item is not None:
            per_item()

        _emit_audit(
            self._audit_logger,
            "desktop_tray_menu_action",
            capability=self.capability,
            item_id=entry.item_id,
        )
        return TrayResult(
            status="OK",
            backend=self._backend.backend_name,
            active=self._active,
            background_mode=self._background_mode,
        )

    def dispatch_tray_click(self) -> TrayResult:
        if not self.is_granted:
            return self._denied_result("dispatch_tray_click")

        event = DesktopEvent(
            event_type="tray.click",
            ts_ns=time.time_ns(),
            payload={},
        )
        with self._lock:
            self._events.append(event)

        if self._on_tray_click is not None:
            self._on_tray_click()

        _emit_audit(
            self._audit_logger,
            "desktop_tray_clicked",
            capability=self.capability,
        )
        return TrayResult(
            status="OK",
            backend=self._backend.backend_name,
            active=self._active,
            background_mode=self._background_mode,
        )

    def remove(self) -> TrayResult:
        """Remove tray item and exit background mode (always permitted for teardown/revocation)."""
        result = self._backend.remove()
        self._active = False
        self._menu_items = ()
        self._item_index = {}
        self._update_background_mode_state(False)
        _emit_audit(
            self._audit_logger,
            "desktop_tray_removed",
            capability=self.capability,
            backend=result.backend,
        )
        return result

    def drain_events(self) -> list[DesktopEvent]:
        with self._lock:
            out = list(self._events)
            self._events.clear()
        return out

    def _denied_result(self, operation: str, **extra: object) -> TrayResult:
        reason = f"missing capability: {self.capability}"
        _emit_audit(
            self._audit_logger,
            "desktop_tray_denied",
            capability=self.capability,
            operation=operation,
            **extra,
        )
        return TrayResult(
            status="DENIED",
            backend="denied",
            reason=reason,
            active=self._active,
            background_mode=self._background_mode,
        )

    def _update_background_mode_state(self, enabled: bool) -> None:
        if self._background_mode == enabled:
            return
        self._background_mode = enabled
        event = DesktopEvent(
            event_type="tray.background_mode_changed",
            ts_ns=time.time_ns(),
            payload={"enabled": enabled},
        )
        with self._lock:
            self._events.append(event)
        if self._on_background_mode_change is not None:
            self._on_background_mode_change(enabled)

    def _handle_backend_menu_action(self, item_id: str) -> None:
        self.dispatch_menu_action(item_id)

    def _handle_backend_tray_click(self) -> None:
        self.dispatch_tray_click()


# ---------------------------------------------------------------------------
# Global Shortcuts (desktop.shortcuts)
# ---------------------------------------------------------------------------

_CANONICAL_MODIFIER_ORDER: tuple[str, ...] = ("Cmd", "Ctrl", "Alt", "Shift")
_MODIFIER_ALIASES: dict[str, str] = {
    "cmd": "Cmd",
    "command": "Cmd",
    "meta": "Cmd",
    "super": "Cmd",
    "cmdorctrl": "Cmd",
    "commandorcontrol": "Cmd",
    "⌘": "Cmd",
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "⌃": "Ctrl",
    "alt": "Alt",
    "option": "Alt",
    "opt": "Alt",
    "⌥": "Alt",
    "shift": "Shift",
    "⇧": "Shift",
}

_NAMED_KEY_ALIASES: dict[str, str] = {
    "space": "Space",
    "tab": "Tab",
    "return": "Return",
    "enter": "Return",
    "escape": "Escape",
    "esc": "Escape",
    "backspace": "Backspace",
    "delete": "Delete",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pagedown": "PageDown",
    "plus": "Plus",
    "minus": "Minus",
    "-": "Minus",
    "equal": "Equal",
    "=": "Equal",
    "slash": "Slash",
    "/": "Slash",
    "backslash": "Backslash",
    "\\": "Backslash",
    "comma": "Comma",
    ",": "Comma",
    "period": "Period",
    ".": "Period",
    "semicolon": "Semicolon",
    ";": "Semicolon",
    "quote": "Quote",
    "'": "Quote",
    "bracketleft": "BracketLeft",
    "[": "BracketLeft",
    "bracketright": "BracketRight",
    "]": "BracketRight",
    "backquote": "Backquote",
    "`": "Backquote",
}

# Standard macOS HIToolbox virtual key codes (kVK_ANSI_* / kVK_*).
_MACOS_KEY_CODES: dict[str, int] = {
    "A": 0,
    "S": 1,
    "D": 2,
    "F": 3,
    "H": 4,
    "G": 5,
    "Z": 6,
    "X": 7,
    "C": 8,
    "V": 9,
    "B": 11,
    "Q": 12,
    "W": 13,
    "E": 14,
    "R": 15,
    "Y": 16,
    "T": 17,
    "1": 18,
    "2": 19,
    "3": 20,
    "4": 21,
    "6": 22,
    "5": 23,
    "Equal": 24,
    "Plus": 24,
    "9": 25,
    "7": 26,
    "Minus": 27,
    "8": 28,
    "0": 29,
    "BracketRight": 30,
    "O": 31,
    "U": 32,
    "BracketLeft": 33,
    "I": 34,
    "P": 35,
    "Return": 36,
    "L": 37,
    "J": 38,
    "Quote": 39,
    "K": 40,
    "Semicolon": 41,
    "Backslash": 42,
    "Comma": 43,
    "Slash": 44,
    "N": 45,
    "M": 46,
    "Period": 47,
    "Tab": 48,
    "Space": 49,
    "Backquote": 50,
    "Backspace": 51,
    "Escape": 53,
    "F17": 64,
    "F18": 79,
    "F19": 80,
    "F20": 90,
    "F5": 96,
    "F6": 97,
    "F7": 98,
    "F3": 99,
    "F8": 100,
    "F9": 101,
    "F11": 103,
    "F13": 105,
    "F16": 106,
    "F14": 107,
    "F10": 109,
    "F12": 111,
    "F15": 113,
    "Home": 115,
    "PageUp": 116,
    "Delete": 117,
    "F4": 118,
    "End": 119,
    "F2": 120,
    "PageDown": 121,
    "F1": 122,
    "Left": 123,
    "Right": 124,
    "Down": 125,
    "Up": 126,
}


@dataclass(frozen=True)
class ParsedAccelerator:
    canonical: str
    modifiers: tuple[str, ...]
    key: str
    key_code: int | None = None


def _normalize_primary_key(raw: str) -> str:
    lowered = raw.lower()
    if lowered in _NAMED_KEY_ALIASES:
        return _NAMED_KEY_ALIASES[lowered]
    if len(raw) == 1 and raw.isascii():
        if raw.isalpha():
            return raw.upper()
        if raw.isdigit():
            return raw
    if lowered.startswith("f") and lowered[1:].isdigit():
        num = int(lowered[1:])
        if 1 <= num <= 20:
            return f"F{num}"
    raise ValueError(f"unsupported shortcut key token: {raw!r}")


def parse_accelerator(accelerator: str) -> ParsedAccelerator:
    """Parse and validate a global shortcut accelerator such as ``Cmd+Shift+K``."""
    if not isinstance(accelerator, str) or not accelerator.strip():
        raise ValueError("shortcut accelerator must be a non-empty string")
    raw_parts = accelerator.split("+")
    if any(not part.strip() for part in raw_parts):
        raise ValueError(f"invalid shortcut accelerator syntax: {accelerator!r}")

    seen_modifiers: set[str] = set()
    primary_key: str | None = None
    for raw_part in raw_parts:
        token = raw_part.strip()
        mod = _MODIFIER_ALIASES.get(token.lower())
        if mod is not None:
            if mod in seen_modifiers:
                raise ValueError(f"duplicate modifier {mod!r} in accelerator {accelerator!r}")
            seen_modifiers.add(mod)
            continue
        if primary_key is not None:
            raise ValueError(f"multiple primary keys in accelerator {accelerator!r}")
        primary_key = _normalize_primary_key(token)

    if not seen_modifiers:
        raise ValueError(
            f"global shortcut accelerator {accelerator!r} must include at least one modifier"
        )
    if primary_key is None:
        raise ValueError(f"shortcut accelerator {accelerator!r} is missing a primary key")

    ordered_mods = tuple(m for m in _CANONICAL_MODIFIER_ORDER if m in seen_modifiers)
    canonical = "+".join((*ordered_mods, primary_key))
    return ParsedAccelerator(
        canonical=canonical,
        modifiers=ordered_mods,
        key=primary_key,
        key_code=_MACOS_KEY_CODES.get(primary_key),
    )


def normalize_accelerator(accelerator: str) -> str:
    """Validate and return the canonical string form of a shortcut accelerator."""
    return parse_accelerator(accelerator).canonical


@dataclass(frozen=True)
class ShortcutRegistration:
    shortcut_id: str
    accelerator: str
    description: str = ""
    enabled: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "shortcut_id": self.shortcut_id,
            "accelerator": self.accelerator,
            "description": self.description,
            "enabled": self.enabled,
        }


@dataclass(frozen=True)
class ShortcutResult(DesktopHookResult):
    shortcut_id: str | None = None
    accelerator: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload = super().to_dict()
        payload["shortcut_id"] = self.shortcut_id
        payload["accelerator"] = self.accelerator
        return payload


@runtime_checkable
class ShortcutBackend(Protocol):
    """Pluggable OS global-shortcut backend (injectable for headless testing)."""

    backend_name: str

    def is_available(self) -> bool: ...

    def register(
        self,
        registration: ShortcutRegistration,
        on_trigger: Callable[[str], None],
    ) -> ShortcutResult: ...

    def unregister(self, shortcut_id: str) -> ShortcutResult: ...

    def unregister_all(self) -> ShortcutResult: ...


class NullShortcutBackend:
    """Graceful degradation shortcut backend for headless or non-macOS hosts."""

    backend_name = "headless"

    def __init__(self, reason: str = "shortcuts unavailable in headless/non-macOS runtime") -> None:
        self._reason = reason

    def is_available(self) -> bool:
        return False

    def register(
        self,
        registration: ShortcutRegistration,
        on_trigger: Callable[[str], None],
    ) -> ShortcutResult:
        _ = on_trigger
        return ShortcutResult(
            status="UNAVAILABLE",
            backend=self.backend_name,
            reason=self._reason,
            shortcut_id=registration.shortcut_id,
            accelerator=registration.accelerator,
        )

    def unregister(self, shortcut_id: str) -> ShortcutResult:
        return ShortcutResult(
            status="UNAVAILABLE",
            backend=self.backend_name,
            reason=self._reason,
            shortcut_id=shortcut_id,
        )

    def unregister_all(self) -> ShortcutResult:
        return ShortcutResult(
            status="UNAVAILABLE",
            backend=self.backend_name,
            reason=self._reason,
        )


class MacOSShortcutBackend:
    """macOS global shortcut backend via lazy AppKit NSEvent global monitoring."""

    backend_name = "macos_global_shortcuts"

    def __init__(self, *, platform_name: str | None = None) -> None:
        self._platform_name = platform_name or sys.platform
        self._monitor_token: object | None = None
        self._entries: dict[str, tuple[ParsedAccelerator, Callable[[str], None]]] = {}

    def _is_darwin(self) -> bool:
        return self._platform_name == "darwin"

    def _load_appkit(self) -> dict[str, object] | None:
        if not self._is_darwin():
            return None
        try:
            import AppKit  # type: ignore

            ns_event = getattr(AppKit, "NSEvent", None)
            if ns_event is None or not hasattr(
                ns_event, "addGlobalMonitorForEventsMatchingMask_handler_"
            ):
                return None
            return {
                "NSEvent": ns_event,
                "NSEventMaskKeyDown": int(getattr(AppKit, "NSEventMaskKeyDown", 1 << 10)),
                "NSEventModifierFlagCommand": int(
                    getattr(AppKit, "NSEventModifierFlagCommand", 1 << 20)
                ),
                "NSEventModifierFlagControl": int(
                    getattr(AppKit, "NSEventModifierFlagControl", 1 << 18)
                ),
                "NSEventModifierFlagOption": int(
                    getattr(AppKit, "NSEventModifierFlagOption", 1 << 19)
                ),
                "NSEventModifierFlagShift": int(
                    getattr(AppKit, "NSEventModifierFlagShift", 1 << 17)
                ),
                "NSEventModifierFlagDeviceIndependentFlagsMask": int(
                    getattr(AppKit, "NSEventModifierFlagDeviceIndependentFlagsMask", 0xFFFF0000)
                ),
            }
        except Exception:  # noqa: BLE001
            return None

    def is_available(self) -> bool:
        return self._load_appkit() is not None

    def register(
        self,
        registration: ShortcutRegistration,
        on_trigger: Callable[[str], None],
    ) -> ShortcutResult:
        ns = self._load_appkit()
        if ns is None:
            return ShortcutResult(
                status="UNAVAILABLE",
                backend="unavailable",
                reason="macOS global shortcuts unavailable (requires macOS with PyObjC/AppKit)",
                shortcut_id=registration.shortcut_id,
                accelerator=registration.accelerator,
            )
        parsed = parse_accelerator(registration.accelerator)
        try:
            self._entries[registration.shortcut_id] = (parsed, on_trigger)
            if self._monitor_token is None:
                self._install_monitor(ns)
            return ShortcutResult(
                status="OK",
                backend=self.backend_name,
                shortcut_id=registration.shortcut_id,
                accelerator=parsed.canonical,
            )
        except Exception as exc:  # noqa: BLE001
            self._entries.pop(registration.shortcut_id, None)
            return ShortcutResult(
                status="ERROR",
                backend=self.backend_name,
                reason=str(exc),
                shortcut_id=registration.shortcut_id,
                accelerator=parsed.canonical,
            )

    def unregister(self, shortcut_id: str) -> ShortcutResult:
        ns = self._load_appkit()
        removed = self._entries.pop(shortcut_id, None)
        if not self._entries:
            self._remove_monitor(ns)
        if ns is None:
            return ShortcutResult(
                status="UNAVAILABLE",
                backend="unavailable",
                reason="macOS global shortcuts unavailable",
                shortcut_id=shortcut_id,
                accelerator=removed[0].canonical if removed is not None else None,
            )
        return ShortcutResult(
            status="OK",
            backend=self.backend_name,
            shortcut_id=shortcut_id,
            accelerator=removed[0].canonical if removed is not None else None,
        )

    def unregister_all(self) -> ShortcutResult:
        ns = self._load_appkit()
        self._entries.clear()
        self._remove_monitor(ns)
        if ns is None:
            return ShortcutResult(
                status="UNAVAILABLE",
                backend="unavailable",
                reason="macOS global shortcuts unavailable",
            )
        return ShortcutResult(status="OK", backend=self.backend_name)

    def _modifier_mask(self, ns: dict[str, object], modifiers: tuple[str, ...]) -> int:
        mask = 0
        flag_map = {
            "Cmd": int(ns["NSEventModifierFlagCommand"]),
            "Ctrl": int(ns["NSEventModifierFlagControl"]),
            "Alt": int(ns["NSEventModifierFlagOption"]),
            "Shift": int(ns["NSEventModifierFlagShift"]),
        }
        for mod in modifiers:
            mask |= flag_map.get(mod, 0)
        return mask

    def _install_monitor(self, ns: dict[str, object]) -> None:
        ns_event = ns["NSEvent"]
        relevant_mask = (
            int(ns["NSEventModifierFlagCommand"])
            | int(ns["NSEventModifierFlagControl"])
            | int(ns["NSEventModifierFlagOption"])
            | int(ns["NSEventModifierFlagShift"])
        )
        device_mask = int(ns["NSEventModifierFlagDeviceIndependentFlagsMask"])

        def _handle_event(event: object) -> None:
            try:
                key_code = int(event.keyCode())  # type: ignore[attr-defined]
                raw_flags = int(event.modifierFlags())  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                return
            normalized_flags = (raw_flags & device_mask) & relevant_mask
            for sid, (parsed, cb) in list(self._entries.items()):
                if parsed.key_code is None or parsed.key_code != key_code:
                    continue
                if self._modifier_mask(ns, parsed.modifiers) == normalized_flags:
                    try:
                        cb(sid)
                    except Exception:  # noqa: BLE001
                        continue

        self._monitor_token = ns_event.addGlobalMonitorForEventsMatchingMask_handler_(  # type: ignore[attr-defined]
            int(ns["NSEventMaskKeyDown"]),
            _handle_event,
        )

    def _remove_monitor(self, ns: dict[str, object] | None) -> None:
        if self._monitor_token is None:
            return
        token = self._monitor_token
        self._monitor_token = None
        if ns is None:
            return
        try:
            ns_event = ns["NSEvent"]
            if hasattr(ns_event, "removeMonitor_"):
                ns_event.removeMonitor_(token)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return


class MacOSShortcutsAdapter:
    """Capability-gated manager for ``desktop.shortcuts``."""

    capability = CAPABILITY_DESKTOP_SHORTCUTS

    def __init__(
        self,
        *,
        capability_checker: Iterable[str] | CapabilityCheck | None = None,
        backend: ShortcutBackend | None = None,
        audit_logger: AuditLogger | None = None,
        on_trigger: Callable[[str, str], None] | None = None,
        platform_name: str | None = None,
    ) -> None:
        self._check_capability = normalize_capability_checker(capability_checker)
        self._audit_logger = audit_logger
        self._on_trigger = on_trigger
        self._platform_name = platform_name or sys.platform
        if backend is not None:
            self._backend: ShortcutBackend = backend
        elif self._platform_name == "darwin":
            self._backend = MacOSShortcutBackend(platform_name=self._platform_name)
        else:
            self._backend = NullShortcutBackend(
                reason=f"shortcuts unavailable on platform {self._platform_name!r}"
            )
        self._registrations: dict[str, ShortcutRegistration] = {}
        self._accelerator_index: dict[str, str] = {}
        self._callbacks: dict[str, Callable[[], None]] = {}
        self._events: list[DesktopEvent] = []
        self._lock = threading.Lock()

    @property
    def is_granted(self) -> bool:
        return bool(self._check_capability(self.capability))

    @property
    def is_available(self) -> bool:
        return bool(self._backend.is_available())

    @property
    def backend(self) -> ShortcutBackend:
        return self._backend

    def register_shortcut(
        self,
        shortcut_id: str,
        accelerator: str,
        *,
        description: str = "",
        callback: Callable[[], None] | None = None,
    ) -> ShortcutResult:
        if not self.is_granted:
            return self._denied_result(
                "register_shortcut",
                shortcut_id=shortcut_id,
                accelerator=accelerator,
            )

        if not isinstance(shortcut_id, str) or not shortcut_id.strip():
            raise ValueError("shortcut_id must be a non-empty string")
        clean_id = shortcut_id.strip()
        canonical = normalize_accelerator(accelerator)

        if clean_id in self._registrations:
            _emit_audit(
                self._audit_logger,
                "desktop_shortcut_rejected",
                capability=self.capability,
                shortcut_id=clean_id,
                accelerator=canonical,
                reason="duplicate_shortcut_id",
            )
            return ShortcutResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=f"duplicate shortcut_id: {clean_id}",
                shortcut_id=clean_id,
                accelerator=canonical,
            )

        existing_id = self._accelerator_index.get(canonical)
        if existing_id is not None:
            _emit_audit(
                self._audit_logger,
                "desktop_shortcut_rejected",
                capability=self.capability,
                shortcut_id=clean_id,
                accelerator=canonical,
                reason="duplicate_accelerator",
                existing_shortcut_id=existing_id,
            )
            return ShortcutResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=f"duplicate accelerator {canonical!r} already bound to {existing_id!r}",
                shortcut_id=clean_id,
                accelerator=canonical,
            )

        registration = ShortcutRegistration(
            shortcut_id=clean_id,
            accelerator=canonical,
            description=str(description),
            enabled=True,
        )

        if not self._backend.is_available():
            result = self._backend.register(registration, on_trigger=self._handle_backend_trigger)
            if result.status != "UNAVAILABLE":
                result = ShortcutResult(
                    status="UNAVAILABLE",
                    backend=self._backend.backend_name,
                    reason=result.reason or "shortcut backend unavailable",
                    shortcut_id=clean_id,
                    accelerator=canonical,
                )
            _emit_audit(
                self._audit_logger,
                "desktop_shortcut_unavailable",
                capability=self.capability,
                shortcut_id=clean_id,
                accelerator=canonical,
                backend=result.backend,
            )
            return result

        try:
            result = self._backend.register(registration, on_trigger=self._handle_backend_trigger)
        except Exception as exc:  # noqa: BLE001
            _emit_audit(
                self._audit_logger,
                "desktop_shortcut_error",
                capability=self.capability,
                shortcut_id=clean_id,
                accelerator=canonical,
                error=str(exc),
            )
            return ShortcutResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=str(exc),
                shortcut_id=clean_id,
                accelerator=canonical,
            )

        if result.status == "OK":
            self._registrations[clean_id] = registration
            self._accelerator_index[canonical] = clean_id
            if callback is not None:
                self._callbacks[clean_id] = callback
            _emit_audit(
                self._audit_logger,
                "desktop_shortcut_registered",
                capability=self.capability,
                shortcut_id=clean_id,
                accelerator=canonical,
                backend=result.backend,
            )
        return result

    def unregister_shortcut(self, shortcut_id: str) -> ShortcutResult:
        if not self.is_granted:
            return self._denied_result("unregister_shortcut", shortcut_id=shortcut_id)

        clean_id = str(shortcut_id).strip()
        existing = self._registrations.get(clean_id)
        if existing is None:
            return ShortcutResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=f"unknown shortcut_id: {shortcut_id}",
                shortcut_id=clean_id,
            )

        try:
            result = self._backend.unregister(clean_id)
        except Exception as exc:  # noqa: BLE001
            _emit_audit(
                self._audit_logger,
                "desktop_shortcut_error",
                capability=self.capability,
                shortcut_id=clean_id,
                error=str(exc),
            )
            return ShortcutResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=str(exc),
                shortcut_id=clean_id,
                accelerator=existing.accelerator,
            )

        if result.status in ("OK", "UNAVAILABLE"):
            self._registrations.pop(clean_id, None)
            self._accelerator_index.pop(existing.accelerator, None)
            self._callbacks.pop(clean_id, None)
            _emit_audit(
                self._audit_logger,
                "desktop_shortcut_unregistered",
                capability=self.capability,
                shortcut_id=clean_id,
                accelerator=existing.accelerator,
                backend=result.backend,
            )
        return result

    def unregister_all(self) -> ShortcutResult:
        """Unregister all shortcuts (always permitted for teardown/revocation)."""
        result = self._backend.unregister_all()
        self._registrations.clear()
        self._accelerator_index.clear()
        self._callbacks.clear()
        _emit_audit(
            self._audit_logger,
            "desktop_shortcuts_cleared",
            capability=self.capability,
            backend=result.backend,
        )
        return result

    def list_shortcuts(self) -> tuple[ShortcutRegistration, ...]:
        if not self.is_granted:
            return ()
        return tuple(self._registrations.values())

    def trigger_shortcut(self, shortcut_id: str) -> ShortcutResult:
        if not self.is_granted:
            return self._denied_result("trigger_shortcut", shortcut_id=shortcut_id)

        reg = self._registrations.get(str(shortcut_id))
        if reg is None:
            return ShortcutResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=f"unknown shortcut_id: {shortcut_id}",
                shortcut_id=str(shortcut_id),
            )
        if not reg.enabled:
            return ShortcutResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=f"shortcut disabled: {shortcut_id}",
                shortcut_id=reg.shortcut_id,
                accelerator=reg.accelerator,
            )

        event = DesktopEvent(
            event_type="shortcut.triggered",
            ts_ns=time.time_ns(),
            payload={
                "shortcut_id": reg.shortcut_id,
                "accelerator": reg.accelerator,
                "description": reg.description,
            },
        )
        with self._lock:
            self._events.append(event)

        if self._on_trigger is not None:
            self._on_trigger(reg.shortcut_id, reg.accelerator)
        per_shortcut = self._callbacks.get(reg.shortcut_id)
        if per_shortcut is not None:
            per_shortcut()

        _emit_audit(
            self._audit_logger,
            "desktop_shortcut_triggered",
            capability=self.capability,
            shortcut_id=reg.shortcut_id,
            accelerator=reg.accelerator,
        )
        return ShortcutResult(
            status="OK",
            backend=self._backend.backend_name,
            shortcut_id=reg.shortcut_id,
            accelerator=reg.accelerator,
        )

    def drain_events(self) -> list[DesktopEvent]:
        with self._lock:
            out = list(self._events)
            self._events.clear()
        return out

    def _denied_result(
        self,
        operation: str,
        *,
        shortcut_id: str | None = None,
        accelerator: str | None = None,
    ) -> ShortcutResult:
        reason = f"missing capability: {self.capability}"
        _emit_audit(
            self._audit_logger,
            "desktop_shortcut_denied",
            capability=self.capability,
            operation=operation,
            shortcut_id=shortcut_id,
            accelerator=accelerator,
        )
        return ShortcutResult(
            status="DENIED",
            backend="denied",
            reason=reason,
            shortcut_id=shortcut_id,
            accelerator=accelerator,
        )

    def _handle_backend_trigger(self, shortcut_id: str) -> None:
        self.trigger_shortcut(shortcut_id)


# ---------------------------------------------------------------------------
# Window Overlay Controls (desktop.overlay)
# ---------------------------------------------------------------------------


def validate_overlay_opacity(opacity: float) -> float:
    """Validate overlay window opacity within the safe closed interval [0.0, 1.0]."""
    if isinstance(opacity, bool) or not isinstance(opacity, (int, float)):
        raise ValueError("overlay opacity must be a finite number in [0.0, 1.0]")
    value = float(opacity)
    if not math.isfinite(value) or value < 0.0 or value > 1.0:
        raise ValueError(f"overlay opacity {opacity!r} must be in [0.0, 1.0]")
    return value


def _validate_overlay_bool(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"overlay {name} must be a bool, got {type(value).__name__}")
    return value


@dataclass(frozen=True)
class OverlayState:
    always_on_top: bool = False
    frameless: bool = False
    click_through: bool = False
    opacity: float = 1.0

    def to_dict(self) -> dict[str, object]:
        return {
            "always_on_top": self.always_on_top,
            "frameless": self.frameless,
            "click_through": self.click_through,
            "opacity": self.opacity,
        }


@dataclass(frozen=True)
class OverlayConfig:
    always_on_top: bool | None = None
    frameless: bool | None = None
    click_through: bool | None = None
    opacity: float | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "always_on_top": self.always_on_top,
            "frameless": self.frameless,
            "click_through": self.click_through,
            "opacity": self.opacity,
        }


@dataclass(frozen=True)
class OverlayResult(DesktopHookResult):
    state: OverlayState | None = None

    def to_dict(self) -> dict[str, object]:
        payload = super().to_dict()
        payload["state"] = self.state.to_dict() if self.state is not None else None
        return payload


@runtime_checkable
class OverlayBackend(Protocol):
    """Pluggable OS overlay backend (injectable for headless testing)."""

    backend_name: str

    def is_available(self) -> bool: ...

    def apply(self, state: OverlayState) -> OverlayResult: ...

    def reset(self) -> OverlayResult: ...


class NullOverlayBackend:
    """Graceful degradation overlay backend for headless or non-macOS hosts."""

    backend_name = "headless"

    def __init__(self, reason: str = "overlay unavailable in headless/non-macOS runtime") -> None:
        self._reason = reason

    def is_available(self) -> bool:
        return False

    def apply(self, state: OverlayState) -> OverlayResult:
        _ = state
        return OverlayResult(
            status="UNAVAILABLE",
            backend=self.backend_name,
            reason=self._reason,
            state=OverlayState(),
        )

    def reset(self) -> OverlayResult:
        return OverlayResult(
            status="UNAVAILABLE",
            backend=self.backend_name,
            reason=self._reason,
            state=OverlayState(),
        )


class MacOSOverlayBackend:
    """macOS NSWindow overlay backend with strictly lazy AppKit imports."""

    backend_name = "ns_window_overlay"

    def __init__(
        self,
        *,
        window: object | None = None,
        platform_name: str | None = None,
    ) -> None:
        self._platform_name = platform_name or sys.platform
        self._window = window
        self._baseline_style_mask: int | None = None
        self._state = OverlayState()

    def attach_window(self, window: object | None) -> None:
        self._window = window
        self._baseline_style_mask = None

    def _is_darwin(self) -> bool:
        return self._platform_name == "darwin"

    def _load_appkit(self) -> dict[str, int] | None:
        if not self._is_darwin():
            return None
        try:
            import AppKit  # type: ignore

            return {
                "NSFloatingWindowLevel": int(getattr(AppKit, "NSFloatingWindowLevel", 3)),
                "NSNormalWindowLevel": int(getattr(AppKit, "NSNormalWindowLevel", 0)),
                "NSWindowStyleMaskBorderless": int(
                    getattr(AppKit, "NSWindowStyleMaskBorderless", 0)
                ),
            }
        except Exception:  # noqa: BLE001
            return None

    def is_available(self) -> bool:
        return self._window is not None and self._load_appkit() is not None

    def apply(self, state: OverlayState) -> OverlayResult:
        ns = self._load_appkit()
        if ns is None:
            return OverlayResult(
                status="UNAVAILABLE",
                backend="unavailable",
                reason="macOS overlay controls unavailable (requires macOS with PyObjC/AppKit)",
                state=self._state,
            )
        if self._window is None:
            return OverlayResult(
                status="UNAVAILABLE",
                backend="unavailable",
                reason="no macOS window attached for overlay configuration",
                state=self._state,
            )

        window = self._window
        try:
            if hasattr(window, "setLevel_"):
                level = (
                    ns["NSFloatingWindowLevel"]
                    if state.always_on_top
                    else ns["NSNormalWindowLevel"]
                )
                window.setLevel_(level)  # type: ignore[attr-defined]

            if hasattr(window, "styleMask") and hasattr(window, "setStyleMask_"):
                if self._baseline_style_mask is None:
                    self._baseline_style_mask = int(window.styleMask())  # type: ignore[attr-defined]
                if state.frameless:
                    window.setStyleMask_(ns["NSWindowStyleMaskBorderless"])  # type: ignore[attr-defined]
                else:
                    window.setStyleMask_(self._baseline_style_mask)  # type: ignore[attr-defined]

            if hasattr(window, "setIgnoresMouseEvents_"):
                window.setIgnoresMouseEvents_(bool(state.click_through))  # type: ignore[attr-defined]

            if hasattr(window, "setAlphaValue_"):
                window.setAlphaValue_(float(state.opacity))  # type: ignore[attr-defined]
            if hasattr(window, "setOpaque_"):
                window.setOpaque_(state.opacity >= 1.0)  # type: ignore[attr-defined]

            self._state = state
            return OverlayResult(
                status="OK",
                backend=self.backend_name,
                state=state,
                data=state.to_dict(),
            )
        except Exception as exc:  # noqa: BLE001
            return OverlayResult(
                status="ERROR",
                backend=self.backend_name,
                reason=str(exc),
                state=self._state,
            )

    def reset(self) -> OverlayResult:
        return self.apply(OverlayState())


class MacOSOverlayAdapter:
    """Capability-gated controller for ``desktop.overlay``."""

    capability = CAPABILITY_DESKTOP_OVERLAY

    def __init__(
        self,
        *,
        capability_checker: Iterable[str] | CapabilityCheck | None = None,
        backend: OverlayBackend | None = None,
        audit_logger: AuditLogger | None = None,
        on_change: Callable[[OverlayState], None] | None = None,
        window: object | None = None,
        platform_name: str | None = None,
    ) -> None:
        self._check_capability = normalize_capability_checker(capability_checker)
        self._audit_logger = audit_logger
        self._on_change = on_change
        self._platform_name = platform_name or sys.platform
        if backend is not None:
            self._backend: OverlayBackend = backend
        elif self._platform_name == "darwin":
            self._backend = MacOSOverlayBackend(window=window, platform_name=self._platform_name)
        else:
            self._backend = NullOverlayBackend(
                reason=f"overlay unavailable on platform {self._platform_name!r}"
            )
        self._state = OverlayState()
        self._events: list[DesktopEvent] = []
        self._lock = threading.Lock()

    @property
    def is_granted(self) -> bool:
        return bool(self._check_capability(self.capability))

    @property
    def is_available(self) -> bool:
        return bool(self._backend.is_available())

    @property
    def state(self) -> OverlayState:
        return self._state

    @property
    def backend(self) -> OverlayBackend:
        return self._backend

    def set_always_on_top(self, enabled: bool) -> OverlayResult:
        return self.configure_overlay(always_on_top=enabled)

    def set_frameless(self, enabled: bool) -> OverlayResult:
        return self.configure_overlay(frameless=enabled)

    def set_click_through(self, enabled: bool) -> OverlayResult:
        return self.configure_overlay(click_through=enabled)

    def set_opacity(self, opacity: float) -> OverlayResult:
        return self.configure_overlay(opacity=opacity)

    def configure_overlay(
        self,
        *,
        always_on_top: bool | None = None,
        frameless: bool | None = None,
        click_through: bool | None = None,
        opacity: float | None = None,
        config: OverlayConfig | None = None,
    ) -> OverlayResult:
        if not self.is_granted:
            return self._denied_result("configure_overlay")

        if config is not None:
            if always_on_top is None:
                always_on_top = config.always_on_top
            if frameless is None:
                frameless = config.frameless
            if click_through is None:
                click_through = config.click_through
            if opacity is None:
                opacity = config.opacity

        next_always_on_top = (
            self._state.always_on_top
            if always_on_top is None
            else _validate_overlay_bool("always_on_top", always_on_top)
        )
        next_frameless = (
            self._state.frameless
            if frameless is None
            else _validate_overlay_bool("frameless", frameless)
        )
        next_click_through = (
            self._state.click_through
            if click_through is None
            else _validate_overlay_bool("click_through", click_through)
        )
        next_opacity = (
            self._state.opacity
            if opacity is None
            else validate_overlay_opacity(opacity)
        )
        next_state = OverlayState(
            always_on_top=next_always_on_top,
            frameless=next_frameless,
            click_through=next_click_through,
            opacity=next_opacity,
        )

        if not self._backend.is_available():
            result = self._backend.apply(next_state)
            if result.status != "UNAVAILABLE":
                result = OverlayResult(
                    status="UNAVAILABLE",
                    backend=self._backend.backend_name,
                    reason=result.reason or "overlay backend unavailable",
                    state=self._state,
                )
            _emit_audit(
                self._audit_logger,
                "desktop_overlay_unavailable",
                capability=self.capability,
                backend=result.backend,
            )
            return result

        try:
            result = self._backend.apply(next_state)
        except Exception as exc:  # noqa: BLE001
            _emit_audit(
                self._audit_logger,
                "desktop_overlay_error",
                capability=self.capability,
                error=str(exc),
            )
            return OverlayResult(
                status="ERROR",
                backend=self._backend.backend_name,
                reason=str(exc),
                state=self._state,
            )

        if result.status == "OK":
            applied_state = result.state if result.state is not None else next_state
            self._record_state_change(applied_state)
            _emit_audit(
                self._audit_logger,
                "desktop_overlay_updated",
                capability=self.capability,
                backend=result.backend,
                **applied_state.to_dict(),
            )
            return OverlayResult(
                status="OK",
                backend=result.backend,
                state=applied_state,
                data=applied_state.to_dict(),
            )
        return result

    def reset(self) -> OverlayResult:
        """Reset overlay window properties to defaults (always permitted for teardown/revocation)."""
        result = self._backend.reset()
        self._record_state_change(OverlayState())
        _emit_audit(
            self._audit_logger,
            "desktop_overlay_reset",
            capability=self.capability,
            backend=result.backend,
        )
        return result

    def drain_events(self) -> list[DesktopEvent]:
        with self._lock:
            out = list(self._events)
            self._events.clear()
        return out

    def _record_state_change(self, new_state: OverlayState) -> None:
        if new_state == self._state:
            return
        self._state = new_state
        event = DesktopEvent(
            event_type="overlay.changed",
            ts_ns=time.time_ns(),
            payload=new_state.to_dict(),
        )
        with self._lock:
            self._events.append(event)
        if self._on_change is not None:
            self._on_change(new_state)

    def _denied_result(self, operation: str) -> OverlayResult:
        reason = f"missing capability: {self.capability}"
        _emit_audit(
            self._audit_logger,
            "desktop_overlay_denied",
            capability=self.capability,
            operation=operation,
        )
        return OverlayResult(
            status="DENIED",
            backend="denied",
            reason=reason,
            state=self._state,
        )


# ---------------------------------------------------------------------------
# Unified Facade
# ---------------------------------------------------------------------------


class MacOSDesktopHooks:
    """Coordinator bundling capability-gated notifications, tray, shortcuts, and overlay hooks."""

    def __init__(
        self,
        *,
        capability_checker: Iterable[str] | CapabilityCheck | None = None,
        notification_backend: NotificationBackend | None = None,
        tray_backend: TrayBackend | None = None,
        shortcut_backend: ShortcutBackend | None = None,
        overlay_backend: OverlayBackend | None = None,
        window: object | None = None,
        audit_logger: AuditLogger | None = None,
        on_notification_click: Callable[[str, dict[str, object]], None] | None = None,
        on_tray_action: Callable[[str], None] | None = None,
        on_tray_click: Callable[[], None] | None = None,
        on_background_mode_change: Callable[[bool], None] | None = None,
        on_shortcut_trigger: Callable[[str, str], None] | None = None,
        on_overlay_change: Callable[[OverlayState], None] | None = None,
        platform_name: str | None = None,
    ) -> None:
        checker = normalize_capability_checker(capability_checker)
        self.notifications = MacOSNotificationsAdapter(
            capability_checker=checker,
            backend=notification_backend,
            audit_logger=audit_logger,
            on_click=on_notification_click,
            platform_name=platform_name,
        )
        self.tray = MacOSTrayAdapter(
            capability_checker=checker,
            backend=tray_backend,
            audit_logger=audit_logger,
            on_action=on_tray_action,
            on_tray_click=on_tray_click,
            on_background_mode_change=on_background_mode_change,
            platform_name=platform_name,
        )
        self.shortcuts = MacOSShortcutsAdapter(
            capability_checker=checker,
            backend=shortcut_backend,
            audit_logger=audit_logger,
            on_trigger=on_shortcut_trigger,
            platform_name=platform_name,
        )
        self.overlay = MacOSOverlayAdapter(
            capability_checker=checker,
            backend=overlay_backend,
            audit_logger=audit_logger,
            on_change=on_overlay_change,
            window=window,
            platform_name=platform_name,
        )

    def drain_events(self) -> list[DesktopEvent]:
        events = (
            self.notifications.drain_events()
            + self.tray.drain_events()
            + self.shortcuts.drain_events()
            + self.overlay.drain_events()
        )
        events.sort(key=lambda ev: ev.ts_ns)
        return events

    def should_keep_alive_when_windows_closed(self) -> bool:
        return self.tray.should_keep_alive_when_windows_closed()

    def close(self) -> None:
        self.tray.remove()
        self.notifications.set_click_handler(None)
        self.shortcuts.unregister_all()
        self.overlay.reset()


# ---------------------------------------------------------------------------
# Lazy ObjC target/delegate helpers (never evaluated at import time)
# ---------------------------------------------------------------------------

_TRAY_ACTION_TARGET_CLASS_NAME = "_LuvatrixTrayMenuTarget"
_TRAY_ACTION_TARGET_CACHE: dict[int, type[object]] = {}

_NOTIFICATION_DELEGATE_CLASS_NAME = "_LuvatrixNotificationDelegate"
_NOTIFICATION_DELEGATE_CACHE: dict[int, type[object]] = {}


def _resolve_tray_action_target_class() -> type[object] | None:
    try:
        from Foundation import NSObject  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    base_key = id(NSObject)
    cached = _TRAY_ACTION_TARGET_CACHE.get(base_key)
    if cached is not None:
        return cached
    try:
        import objc  # type: ignore

        existing = objc.lookUpClass(_TRAY_ACTION_TARGET_CLASS_NAME)
        if existing is not None:
            _TRAY_ACTION_TARGET_CACHE[base_key] = existing
            return existing
    except Exception:  # noqa: BLE001
        pass
    dynamic = type(
        _TRAY_ACTION_TARGET_CLASS_NAME,
        (NSObject,),
        {
            "initWithCallback_actionId_": _TrayActionTarget.initWithCallback_actionId_,
            "onTrayAction_": _TrayActionTarget.onTrayAction_,
            "onTrayClick_": _TrayActionTarget.onTrayClick_,
        },
    )
    _TRAY_ACTION_TARGET_CACHE[base_key] = dynamic
    return dynamic


class _TrayActionTarget:
    @classmethod
    def alloc(cls):
        target_cls = _resolve_tray_action_target_class()
        if target_cls is None:
            return cls()
        return target_cls.alloc()

    def initWithCallback_actionId_(self, callback, action_id):  # noqa: N802
        self._callback = callback
        self._action_id = action_id
        return self

    def onTrayAction_(self, _sender):  # noqa: N802
        try:
            self._callback(str(self._action_id))
        except Exception:  # noqa: BLE001
            return

    def onTrayClick_(self, _sender):  # noqa: N802
        try:
            self._callback(str(self._action_id))
        except Exception:  # noqa: BLE001
            return


def _resolve_notification_delegate_class() -> type[object] | None:
    try:
        from Foundation import NSObject  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    base_key = id(NSObject)
    cached = _NOTIFICATION_DELEGATE_CACHE.get(base_key)
    if cached is not None:
        return cached
    try:
        import objc  # type: ignore

        existing = objc.lookUpClass(_NOTIFICATION_DELEGATE_CLASS_NAME)
        if existing is not None:
            _NOTIFICATION_DELEGATE_CACHE[base_key] = existing
            return existing
    except Exception:  # noqa: BLE001
        pass
    dynamic = type(
        _NOTIFICATION_DELEGATE_CLASS_NAME,
        (NSObject,),
        {
            "initWithCallback_": _NotificationDelegateTarget.initWithCallback_,
            "userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_": (
                _NotificationDelegateTarget.userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_
            ),
        },
    )
    _NOTIFICATION_DELEGATE_CACHE[base_key] = dynamic
    return dynamic


class _NotificationDelegateTarget:
    @classmethod
    def alloc(cls):
        target_cls = _resolve_notification_delegate_class()
        if target_cls is None:
            return cls()
        return target_cls.alloc()

    def initWithCallback_(self, callback):  # noqa: N802
        self._callback = callback
        return self

    def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(  # noqa: N802
        self, _center, response, completion_handler
    ):
        try:
            req = response.notification().request()
            notif_id = str(req.identifier())
            raw_info = req.content().userInfo()
            metadata = dict(raw_info.get("metadata", {})) if isinstance(raw_info, dict) else {}
            self._callback(notif_id, metadata)
        except Exception:  # noqa: BLE001
            pass
        finally:
            if callable(completion_handler):
                completion_handler()


__all__ = [
    "AuditLogger",
    "CAPABILITY_DESKTOP_NOTIFICATIONS",
    "CAPABILITY_DESKTOP_OVERLAY",
    "CAPABILITY_DESKTOP_SHORTCUTS",
    "CAPABILITY_DESKTOP_TRAY",
    "CapabilityCheck",
    "DesktopEvent",
    "DesktopHookResult",
    "DesktopHookStatus",
    "MacOSDesktopHooks",
    "MacOSNotificationBackend",
    "MacOSNotificationsAdapter",
    "MacOSOverlayAdapter",
    "MacOSOverlayBackend",
    "MacOSShortcutBackend",
    "MacOSShortcutsAdapter",
    "MacOSTrayAdapter",
    "MacOSTrayBackend",
    "NotificationBackend",
    "NotificationRequest",
    "NotificationResult",
    "NullNotificationBackend",
    "NullOverlayBackend",
    "NullShortcutBackend",
    "NullTrayBackend",
    "OverlayBackend",
    "OverlayConfig",
    "OverlayResult",
    "OverlayState",
    "ParsedAccelerator",
    "ShortcutBackend",
    "ShortcutRegistration",
    "ShortcutResult",
    "TitlebarStyle",
    "TrayBackend",
    "TrayConfig",
    "TrayMenuItem",
    "TrayResult",
    "VALID_TITLEBAR_STYLES",
    "normalize_accelerator",
    "normalize_capability_checker",
    "normalize_titlebar_style",
    "parse_accelerator",
    "validate_overlay_opacity",
]
