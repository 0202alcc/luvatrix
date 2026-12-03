"""UIKit native-control bridge: real WKWebView over the iOS Luvatrix window.

Delegates all UIKit/WebKit creation and mutations to the native Swift
``LuvatrixWebViewBridge`` singleton (via ``rubicon-objc``), which dispatches
UIKit work asynchronously onto ``DispatchQueue.main`` and mirrors state behind
an ``NSLock`` so background-thread Python calls from ``run_loop()`` never
violate UIKit main-thread rules or deadlock the Python GIL.

Strictly lazy: imports zero ``rubicon``, ``AppKit``, ``WebKit``, ``Foundation``,
``Quartz``, ``Metal``, or ``torch`` modules at import time.
"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable

from luvatrix_core.core.native_controls import (
    GatedHDIEventSource,
    NativeInputGate,
    _CallableBool,
    _NullGlassSurface,
    _NullNativeButton,
    _NullTextField,
    register_native_control_bridge,
    resolve_webview_user_agent,
    unregister_native_control_bridge,
)


def _resolve_swift_webview_bridge() -> object | None:
    if sys.platform not in ("ios", "darwin"):
        return None
    try:
        from rubicon.objc import ObjCClass  # noqa: PLC0415

        bridge_cls = ObjCClass("LuvatrixWebViewBridge")
        shared_attr = getattr(bridge_cls, "shared", None)
        if callable(shared_attr):
            return shared_attr()
        return shared_attr
    except Exception:  # noqa: BLE001
        return None


class UIKitNativeControlBridge:
    """Native controls over an iOS UIKit window via ``LuvatrixWebViewBridge``."""

    def __init__(
        self,
        *,
        native_bridge: object | None = None,
        logical_extent: tuple[float, float] | None = None,
    ) -> None:
        self._native_bridge = (
            native_bridge if native_bridge is not None else _resolve_swift_webview_bridge()
        )
        self._logical_extent = logical_extent
        self._web_views: list[_UIKitWebView] = []
        self._text_fields: list[_UIKitTextField] = []
        self._views_by_id: dict[str, _UIKitWebView | _UIKitTextField] = {}
        self._last_window_title: str = ""
        self._closed = False

    @property
    def available(self) -> bool:
        return not self._closed and self._native_bridge is not None

    def create_web_view(
        self,
        x: float = 0.0,
        y: float = 0.0,
        width: float = 0.0,
        height: float = 0.0,
        url: str | None = None,
        *,
        redirect_prefix: str | None = None,
        on_redirect: Callable[[str], None] | None = None,
        on_navigation_state: Callable[[], None] | None = None,
        persistent: bool = True,
        in_app_hosts: tuple[str, ...] | list[str] | None = None,
        open_external_links: bool = True,
        allow_file_uploads: bool = True,
        allow_downloads: bool = True,
        allow_back_forward_gestures: bool = True,
        custom_user_agent: str | None = None,
        inspectable: bool = True,
        on_url_change: Callable[[str], None] | None = None,
        on_title_change: Callable[[str], None] | None = None,
        fill_window: bool = False,
    ) -> "_UIKitWebView":
        if not self.available:
            raise RuntimeError("iOS native-control bridge is not available")
        resolved_w = float(width)
        resolved_h = float(height)
        if fill_window and (resolved_w <= 0.0 or resolved_h <= 0.0) and self._logical_extent:
            resolved_w, resolved_h = float(self._logical_extent[0]), float(self._logical_extent[1])

        view = _UIKitWebView(
            self,
            x=float(x),
            y=float(y),
            width=resolved_w,
            height=resolved_h,
            url=url,
            redirect_prefix=redirect_prefix,
            on_redirect=on_redirect,
            on_navigation_state=on_navigation_state,
            persistent=persistent,
            in_app_hosts=in_app_hosts,
            open_external_links=open_external_links,
            allow_file_uploads=allow_file_uploads,
            allow_downloads=allow_downloads,
            allow_back_forward_gestures=allow_back_forward_gestures,
            custom_user_agent=custom_user_agent,
            inspectable=inspectable,
            on_url_change=on_url_change,
            on_title_change=on_title_change,
            fill_window=fill_window,
        )
        self._web_views.append(view)
        if view.view_id:
            self._views_by_id[view.view_id] = view
        return view

    def set_window_title(self, title: str) -> None:
        self._last_window_title = str(title)

    def set_logical_extent(self, width: float, height: float) -> None:
        w = float(width)
        h = float(height)
        if w <= 0.0 or h <= 0.0:
            return
        self._logical_extent = (w, h)
        for view in list(self._web_views):
            if not view.destroyed and view.fill_window:
                try:
                    view.set_frame(0.0, 0.0, w, h)
                except Exception:  # noqa: BLE001
                    pass

    def create_button(self, **kwargs: Any) -> _NullNativeButton:
        return _NullNativeButton(
            x=kwargs.get("x", 0.0),
            y=kwargs.get("y", 0.0),
            width=kwargs.get("width", 0.0),
            height=kwargs.get("height", 0.0),
            title=kwargs.get("title", ""),
            on_press=kwargs.get("on_press"),
        )

    def create_text_field(self, **kwargs: Any) -> _NullTextField | "_UIKitTextField":
        if not self.available:
            return _NullTextField(
                x=kwargs.get("x", 0.0),
                y=kwargs.get("y", 0.0),
                width=kwargs.get("width", 0.0),
                height=kwargs.get("height", 0.0),
                placeholder=kwargs.get("placeholder", ""),
                value=kwargs.get("value", ""),
                on_change=kwargs.get("on_change"),
                on_submit=kwargs.get("on_submit"),
            )
        field = _UIKitTextField(
            self,
            x=float(kwargs.get("x", 0.0) or 0.0),
            y=float(kwargs.get("y", 0.0) or 0.0),
            width=float(kwargs.get("width", 0.0) or 0.0),
            height=float(kwargs.get("height", 0.0) or 0.0),
            placeholder=str(kwargs.get("placeholder", "") or ""),
            value=str(kwargs.get("value", "") or ""),
            on_change=kwargs.get("on_change"),
            on_submit=kwargs.get("on_submit"),
        )
        self._text_fields.append(field)
        if field.field_id:
            self._views_by_id[field.field_id] = field
        return field

    def create_glass_surface(self, **kwargs: Any) -> _NullGlassSurface:
        return _NullGlassSurface(
            x=kwargs.get("x", 0.0),
            y=kwargs.get("y", 0.0),
            width=kwargs.get("width", 0.0),
            height=kwargs.get("height", 0.0),
            corner_radius=kwargs.get("corner_radius", 0.0),
            style=kwargs.get("style", "regular"),
        )

    def drain_events(self) -> None:
        """Drain queued navigation/UI events from Swift and invoke Python callbacks."""
        if not self.available or not self._views_by_id:
            return
        drain_fn = getattr(self._native_bridge, "drainEventsJson", None)
        if not callable(drain_fn):
            return
        try:
            raw = drain_fn()
            if not raw:
                return
            events = json.loads(str(raw))
        except Exception:  # noqa: BLE001
            return
        if not isinstance(events, list):
            return
        for item in events:
            if not isinstance(item, dict):
                continue
            view_id = str(item.get("view_id", ""))
            view = self._views_by_id.get(view_id)
            if view is None or getattr(view, "destroyed", False):
                continue
            event_type = str(item.get("type", ""))
            if isinstance(view, _UIKitTextField):
                if event_type == "text_change":
                    view._notify_change(str(item.get("value", "")))
                elif event_type == "text_submit":
                    view._notify_submit(str(item.get("value", "")))
                continue
            if event_type == "redirect":
                url = str(item.get("url", ""))
                if url:
                    view._notify_redirect(url)
            elif event_type == "url_change":
                url = str(item.get("url", ""))
                if url:
                    view._notify_url_change(url)
            elif event_type == "title_change":
                title = str(item.get("title", ""))
                if title:
                    view._notify_title_change(title)
            elif event_type == "navigation_state":
                view._notify_nav_state()

    def suppress_keyboard(self) -> bool:
        self.drain_events()
        if any(not v.destroyed and v.is_visible for v in self._text_fields):
            return True
        return any(not v.destroyed and v.is_visible for v in self._web_views)

    def consume_point(self, x: float, y: float) -> bool:
        for field in self._text_fields:
            if field.destroyed or not field.is_visible:
                continue
            fx, fy, fw, fh = field.frame
            if fx <= x <= fx + fw and fy <= y <= fy + fh:
                return True
        for view in self._web_views:
            if view.destroyed or not view.is_visible:
                continue
            if view.fill_window:
                return True
            fx, fy, fw, fh = view.frame
            if fx <= x <= fx + fw and fy <= y <= fy + fh:
                return True
        return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for field in list(self._text_fields):
            try:
                field.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._text_fields.clear()
        for view in list(self._web_views):
            try:
                view.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._web_views.clear()
        self._views_by_id.clear()
        destroy_all = getattr(self._native_bridge, "destroyAll", None)
        if callable(destroy_all):
            try:
                destroy_all()
            except Exception:  # noqa: BLE001
                pass
        unregister_native_control_bridge(self)

    def _remove_web_view(self, view: "_UIKitWebView") -> None:
        if view in self._web_views:
            self._web_views.remove(view)
        if view.view_id:
            self._views_by_id.pop(view.view_id, None)

    def _remove_text_field(self, field: "_UIKitTextField") -> None:
        if field in self._text_fields:
            self._text_fields.remove(field)
        if field.field_id:
            self._views_by_id.pop(field.field_id, None)


class _UIKitWebView:
    """One WKWebView managed by ``LuvatrixWebViewBridge`` on iOS."""

    def __init__(
        self,
        bridge: UIKitNativeControlBridge,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        url: str | None = None,
        redirect_prefix: str | None = None,
        on_redirect: Callable[[str], None] | None = None,
        on_navigation_state: Callable[[], None] | None = None,
        persistent: bool = True,
        in_app_hosts: tuple[str, ...] | list[str] | None = None,
        open_external_links: bool = True,
        allow_file_uploads: bool = True,
        allow_downloads: bool = True,
        allow_back_forward_gestures: bool = True,
        custom_user_agent: str | None = None,
        inspectable: bool = True,
        on_url_change: Callable[[str], None] | None = None,
        on_title_change: Callable[[str], None] | None = None,
        fill_window: bool = False,
    ) -> None:
        self._bridge = bridge
        self._native = bridge._native_bridge
        self._logical_frame = (float(x), float(y), float(width), float(height))
        self._redirect_prefix = str(redirect_prefix or "")
        self._on_redirect = on_redirect
        self._on_nav_state = on_navigation_state
        self._on_url_change = on_url_change
        self._on_title_change = on_title_change
        self._last_reported_url: str | None = None
        self._last_reported_title: str | None = None
        self.fill_window = bool(fill_window)
        self._visible = True
        self.destroyed = False

        resolved_ua = resolve_webview_user_agent(custom_user_agent, platform="ios")
        payload = {
            "x": float(x),
            "y": float(y),
            "width": float(width),
            "height": float(height),
            "url": str(url) if url else "",
            "redirect_prefix": self._redirect_prefix,
            "persistent": bool(persistent),
            "in_app_hosts": None if in_app_hosts is None else [str(h) for h in in_app_hosts],
            "open_external_links": bool(open_external_links),
            "allow_file_uploads": bool(allow_file_uploads),
            "allow_downloads": bool(allow_downloads),
            "allow_back_forward_gestures": bool(allow_back_forward_gestures),
            "custom_user_agent": resolved_ua or "",
            "inspectable": bool(inspectable),
            "fill_window": self.fill_window,
        }
        raw_id = self._native.createWebView_(json.dumps(payload, sort_keys=True))
        self.view_id = str(raw_id or "")
        if not self.view_id:
            raise RuntimeError("LuvatrixWebViewBridge failed to create WKWebView")

    @property
    def frame(self) -> tuple[float, float, float, float]:
        return self._logical_frame

    def navigate(self, url: str) -> None:
        if self.destroyed:
            return
        self._native.navigate_url_(self.view_id, str(url))

    def load_url(self, url: str) -> None:
        self.navigate(url)

    def reload(self) -> None:
        if self.destroyed:
            return
        self._native.reload_(self.view_id)

    @property
    def can_go_back(self) -> _CallableBool:
        if self.destroyed:
            return _CallableBool(False)
        try:
            return _CallableBool(bool(self._native.canGoBack_(self.view_id)))
        except Exception:  # noqa: BLE001
            return _CallableBool(False)

    def go_back(self) -> None:
        if self.destroyed:
            return
        self._native.goBack_(self.view_id)

    @property
    def can_go_forward(self) -> _CallableBool:
        if self.destroyed:
            return _CallableBool(False)
        try:
            return _CallableBool(bool(self._native.canGoForward_(self.view_id)))
        except Exception:  # noqa: BLE001
            return _CallableBool(False)

    def go_forward(self) -> None:
        if self.destroyed:
            return
        self._native.goForward_(self.view_id)

    def current_url(self) -> str:
        if self.destroyed:
            return ""
        try:
            raw = self._native.currentURL_(self.view_id)
            return "" if raw is None else str(raw)
        except Exception:  # noqa: BLE001
            return ""

    def get_cookies(self) -> list[dict[str, object]]:
        if self.destroyed:
            return []
        getter = getattr(self._native, "getCookiesJson_", None)
        if not callable(getter):
            return []
        try:
            raw = getter(self.view_id)
            if not raw:
                return []
            parsed = json.loads(str(raw))
        except Exception:  # noqa: BLE001
            return []
        if not isinstance(parsed, list):
            return []
        out: list[dict[str, object]] = []
        for item in parsed:
            if isinstance(item, dict) and str(item.get("name", "")).strip():
                out.append(dict(item))
        return out

    def set_cookie(self, cookie: dict[str, object]) -> bool:
        if self.destroyed:
            return False
        if not isinstance(cookie, dict):
            return False
        name = str(cookie.get("name", "")).strip()
        if not name:
            return False
        setter = getattr(self._native, "setCookieJson_json_", None)
        if not callable(setter):
            return False
        payload = {
            "name": name,
            "value": str(cookie.get("value", "")),
            "domain": str(cookie.get("domain", "")),
            "path": str(cookie.get("path", "/") or "/"),
            "secure": bool(cookie.get("secure", False)),
            "httpOnly": bool(cookie.get("httpOnly", False)),
            "sameSite": str(cookie.get("sameSite", "")),
            "expiresDate": cookie.get("expiresDate"),
        }
        try:
            return bool(setter(self.view_id, json.dumps(payload, sort_keys=True)))
        except Exception:  # noqa: BLE001
            return False

    def find_cookie(
        self,
        name: str,
        *,
        domain: str | None = None,
    ) -> dict[str, object] | None:
        wanted = str(name).strip()
        if not wanted:
            return None
        domain_filter = None if domain is None else str(domain).strip().lower()
        for cookie in self.get_cookies():
            if str(cookie.get("name", "")) != wanted:
                continue
            if domain_filter is not None:
                cookie_domain = str(cookie.get("domain", "")).strip().lower().lstrip(".")
                if cookie_domain != domain_filter.lstrip("."):
                    continue
            return cookie
        return None

    def set_frame(self, x: float, y: float, width: float, height: float) -> None:
        self._logical_frame = (float(x), float(y), float(width), float(height))
        if self.destroyed:
            return
        self._native.setFrame_x_y_width_height_(
            self.view_id, float(x), float(y), float(width), float(height)
        )

    def show(self) -> None:
        self._visible = True
        if not self.destroyed:
            self._native.setVisible_visible_(self.view_id, True)

    def hide(self) -> None:
        self._visible = False
        if not self.destroyed:
            self._native.setVisible_visible_(self.view_id, False)

    @property
    def is_visible(self) -> bool:
        return self._visible and not self.destroyed

    def destroy(self) -> None:
        if self.destroyed:
            return
        self.destroyed = True
        self._visible = False
        try:
            self._native.destroy_(self.view_id)
        except Exception:  # noqa: BLE001
            pass
        self._bridge._remove_web_view(self)

    def _notify_redirect(self, url: str) -> None:
        if self._on_redirect is None:
            return
        try:
            self._on_redirect(url)
        except Exception:  # noqa: BLE001
            pass

    def _notify_nav_state(self) -> None:
        if self._on_nav_state is None:
            return
        try:
            self._on_nav_state()
        except Exception:  # noqa: BLE001
            pass

    def _notify_url_change(self, url: str) -> None:
        if self._on_url_change is None or not url or url == self._last_reported_url:
            return
        self._last_reported_url = url
        try:
            self._on_url_change(url)
        except Exception:  # noqa: BLE001
            pass

    def _notify_title_change(self, title: str) -> None:
        if self._on_title_change is None or not title or title == self._last_reported_title:
            return
        self._last_reported_title = title
        try:
            self._on_title_change(title)
        except Exception:  # noqa: BLE001
            pass


class _UIKitTextField:
    """One UITextField managed by ``LuvatrixWebViewBridge`` on iOS."""

    def __init__(
        self,
        bridge: UIKitNativeControlBridge,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        placeholder: str = "",
        value: str = "",
        on_change: Callable[[str], None] | None = None,
        on_submit: Callable[[str], None] | None = None,
    ) -> None:
        self._bridge = bridge
        self._native = bridge._native_bridge
        self._logical_frame = (float(x), float(y), float(width), float(height))
        self._on_change = on_change
        self._on_submit = on_submit
        self._value = str(value or "")
        self._visible = True
        self.destroyed = False
        self.field_id = ""
        payload = {
            "x": float(x),
            "y": float(y),
            "width": float(width),
            "height": float(height),
            "placeholder": str(placeholder or ""),
            "value": self._value,
        }
        raw_id = self._native.createTextField_(json.dumps(payload, sort_keys=True))
        self.field_id = str(raw_id or "").strip()
        if not self.field_id:
            raise RuntimeError("LuvatrixWebViewBridge failed to create UITextField")

    @property
    def frame(self) -> tuple[float, float, float, float]:
        return self._logical_frame

    @property
    def value(self) -> str:
        getter = getattr(self._native, "textFieldValue_", None)
        if callable(getter) and self.field_id and not self.destroyed:
            try:
                self._value = str(getter(self.field_id) or "")
            except Exception:  # noqa: BLE001
                pass
        return self._value

    def set_value(self, value: str) -> None:
        self._value = str(value or "")
        if self.destroyed:
            return
        setter = getattr(self._native, "setTextFieldValue_value_", None)
        if callable(setter):
            try:
                setter(self.field_id, self._value)
            except Exception:  # noqa: BLE001
                pass

    def set_frame(self, x: float, y: float, width: float, height: float) -> None:
        self._logical_frame = (float(x), float(y), float(width), float(height))
        if self.destroyed:
            return
        setter = getattr(self._native, "setTextFieldFrame_x_y_width_height_", None)
        if callable(setter):
            try:
                setter(self.field_id, float(x), float(y), float(width), float(height))
            except Exception:  # noqa: BLE001
                pass

    def show(self) -> None:
        self._visible = True
        if self.destroyed:
            return
        setter = getattr(self._native, "setTextFieldVisible_visible_", None)
        if callable(setter):
            try:
                setter(self.field_id, True)
            except Exception:  # noqa: BLE001
                pass

    def hide(self) -> None:
        self._visible = False
        if self.destroyed:
            return
        setter = getattr(self._native, "setTextFieldVisible_visible_", None)
        if callable(setter):
            try:
                setter(self.field_id, False)
            except Exception:  # noqa: BLE001
                pass

    @property
    def is_visible(self) -> bool:
        return self._visible and not self.destroyed

    def focus(self) -> None:
        if self.destroyed:
            return
        focus = getattr(self._native, "focusTextField_", None)
        if callable(focus):
            try:
                focus(self.field_id)
            except Exception:  # noqa: BLE001
                pass

    def resign(self) -> None:
        if self.destroyed:
            return
        resign = getattr(self._native, "resignTextField_", None)
        if callable(resign):
            try:
                resign(self.field_id)
            except Exception:  # noqa: BLE001
                pass

    def destroy(self) -> None:
        if self.destroyed:
            return
        self.destroyed = True
        self._visible = False
        destroy = getattr(self._native, "destroyTextField_", None)
        if callable(destroy):
            try:
                destroy(self.field_id)
            except Exception:  # noqa: BLE001
                pass
        self._bridge._remove_text_field(self)

    def _notify_change(self, value: str) -> None:
        self._value = str(value or "")
        if self._on_change is None:
            return
        try:
            self._on_change(self._value)
        except Exception:  # noqa: BLE001
            pass

    def _notify_submit(self, value: str) -> None:
        self._value = str(value or "")
        if self._on_submit is None:
            return
        try:
            self._on_submit(self._value)
        except Exception:  # noqa: BLE001
            pass


def wire_ios_native_controls(
    source,
    *,
    logical_extent: tuple[float, float] | None = None,
    native_bridge: object | None = None,
) -> tuple[Any, UIKitNativeControlBridge | None]:
    """Create and register the iOS native-control bridge and gate the HDI source.

    Degrades silently when ``LuvatrixWebViewBridge`` is unavailable (e.g. non-iOS
    hosts or older native scaffolds), returning ``(source, None)``.
    """
    try:
        bridge = UIKitNativeControlBridge(
            native_bridge=native_bridge,
            logical_extent=logical_extent,
        )
    except Exception:  # noqa: BLE001
        return source, None
    if not bridge.available:
        return source, None
    register_native_control_bridge(bridge)
    if not isinstance(bridge, NativeInputGate):
        raise TypeError("UIKitNativeControlBridge must satisfy NativeInputGate")
    return GatedHDIEventSource(source, bridge), bridge
