"""AppKit native-control bridge: real NSViews over the luvatrix window.

Places genuine AppKit controls (NSTextField first) as subviews of the
window's content view — the same MTKView-overlay pattern games use for HUDs.
The bridge also acts as the ``NativeInputGate`` for the window's HDI source,
solving the two conflicts created by luvatrix's hardware-level input:

- keyboard: IOKit delivers keys even while a native field is first responder,
  so ``suppress_keyboard()`` reports True then and the gate drops them;
- pointer: IOKit clicks land in the scene hit dispatch AND on the control,
  so ``consume_point()`` claims points inside a live control's frame.

Everything here must run on the main thread (AppKit rule); the app loop and
event pump already run there. Off-macOS, ``wire_native_controls`` degrades
silently and returns the original HDI source.
"""
from __future__ import annotations

import os
import sys
import threading

from typing import Callable

from luvatrix_core.core.native_controls import (
    SAFARI_MACOS_USER_AGENT,
    GatedHDIEventSource,
    NativeInputGate,
    _CallableBool,
    classify_webview_navigation,
    host_matches_pattern,
    register_native_control_bridge,
    resolve_webview_user_agent,
    sanitize_webview_url_for_log,
    unique_download_path,
    unregister_native_control_bridge,
)

_WK_NAVIGATION_TYPE_LINK_ACTIVATED = 0
_NS_URL_ERROR_CANCELLED = -999


def _webview_debug_enabled() -> bool:
    return os.environ.get("LUVATRIX_WEBVIEW_DEBUG", "").strip().lower() in ("1", "true", "yes")


def _extract_action_nav_meta(action) -> tuple[int, bool, str]:
    nav_type = _WK_NAVIGATION_TYPE_LINK_ACTIVATED
    nav_type_fn = getattr(action, "navigationType", None)
    if callable(nav_type_fn):
        try:
            nav_type = int(nav_type_fn())
        except Exception:  # noqa: BLE001
            nav_type = _WK_NAVIGATION_TYPE_LINK_ACTIVATED
    http_method = "GET"
    try:
        req = action.request() if hasattr(action, "request") else None
        method_fn = getattr(req, "HTTPMethod", None) if req is not None else None
        if callable(method_fn):
            raw_method = method_fn()
            if raw_method:
                http_method = str(raw_method).strip().upper() or "GET"
    except Exception:  # noqa: BLE001
        http_method = "GET"
    return nav_type, (nav_type == _WK_NAVIGATION_TYPE_LINK_ACTIVATED), http_method


def _debug_log_nav(
    stage: str,
    *,
    nav_type: int,
    http_method: str,
    main_frame: bool,
    new_window: bool,
    url: str,
    decision: str,
) -> None:
    if not _webview_debug_enabled():
        return
    print(
        f"[luvatrix] webview nav: stage={stage} nav_type={nav_type} "
        f"method={http_method} main_frame={main_frame} new_window={new_window} "
        f"url={sanitize_webview_url_for_log(url)} decision={decision}",
        file=sys.stderr,
        flush=True,
    )


def _log_navigation_error(stage: str, webview, error) -> None:
    try:
        code = int(error.code()) if hasattr(error, "code") and callable(error.code) else 0
    except Exception:  # noqa: BLE001
        code = 0
    if code == _NS_URL_ERROR_CANCELLED:
        return
    try:
        domain = str(error.domain()) if hasattr(error, "domain") and callable(error.domain) else "unknown"
    except Exception:  # noqa: BLE001
        domain = "unknown"
    try:
        desc = (
            str(error.localizedDescription())
            if hasattr(error, "localizedDescription") and callable(error.localizedDescription)
            else ""
        )
    except Exception:  # noqa: BLE001
        desc = ""
    raw_url = ""
    try:
        url_obj = webview.URL() if hasattr(webview, "URL") and callable(webview.URL) else None
        if url_obj is not None:
            raw_url = str(url_obj.absoluteString() or "")
    except Exception:  # noqa: BLE001
        raw_url = ""
    print(
        f"[luvatrix] webview navigation failed ({stage}): domain={domain} code={code} "
        f"url={sanitize_webview_url_for_log(raw_url)} desc={desc}",
        file=sys.stderr,
        flush=True,
    )

_ROUNDED_BEZEL = 1  # NSTextFieldRoundedBezel

# None = unresolved, False = resolved-absent (pre-Tahoe), else the class.
_GLASS_EFFECT_VIEW_CLASS = None


def _glass_effect_view_class():
    """Return NSGlassEffectView when the host has it (macOS 26+), else None."""
    global _GLASS_EFFECT_VIEW_CLASS
    if _GLASS_EFFECT_VIEW_CLASS is not None:
        return _GLASS_EFFECT_VIEW_CLASS or None
    try:
        import objc  # type: ignore

        _GLASS_EFFECT_VIEW_CLASS = objc.lookUpClass("NSGlassEffectView")
    except Exception:  # noqa: BLE001
        _GLASS_EFFECT_VIEW_CLASS = False
    resolved = "NSGlassEffectView" if _GLASS_EFFECT_VIEW_CLASS else "NSVisualEffectView (fallback)"
    print(f"[luvatrix] native glass path: {resolved}", file=sys.stderr, flush=True)
    return _GLASS_EFFECT_VIEW_CLASS or None


class AppKitNativeControlBridge:
    """Native controls over one AppKit window's content view."""

    def __init__(self, window_handle, logical_extent: tuple[float, float] | None = None) -> None:
        try:
            from AppKit import NSTextField  # type: ignore  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "native controls require PyObjC/AppKit; install "
                "pyobjc-framework-Cocoa (luvatrix[macos])"
            ) from exc
        self._window_handle = window_handle
        self._logical_extent = logical_extent
        self._fields: list[_AppKitTextField] = []
        self._buttons: list[_AppKitButton] = []
        self._web_views: list[_AppKitWebView] = []
        self._glass: list[_AppKitGlassSurface] = []
        self._button_monitor = None
        self._closed = False

    # -- NativeControlBridge ---------------------------------------------------

    @property
    def available(self) -> bool:
        if self._closed:
            return False
        try:
            return bool(self._window_handle.window.isVisible())
        except Exception:  # noqa: BLE001
            return False

    def create_text_field(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        placeholder: str = "",
        value: str = "",
        secure: bool = False,
        within=None,
        bordered: bool = True,
        on_change=None,
        on_submit=None,
    ) -> "_AppKitTextField":
        self._require_main_thread()
        if not self.available:
            raise RuntimeError("native-control bridge is not available (no live window)")
        field = _AppKitTextField(
            self,
            x=x,
            y=y,
            width=width,
            height=height,
            placeholder=placeholder,
            value=value,
            secure=secure,
            within=within,
            bordered=bordered,
            on_change=on_change,
            on_submit=on_submit,
        )
        self._fields.append(field)
        return field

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
    ) -> "_AppKitWebView":
        self._require_main_thread()
        if not self.available:
            raise RuntimeError("native-control bridge is not available (no live window)")
        try:
            from WebKit import WKWebView  # type: ignore  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "native web view requires pyobjc-framework-WebKit (luvatrix[macos])"
            ) from exc
        view = _AppKitWebView(
            self,
            x=x,
            y=y,
            width=width,
            height=height,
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
        self._install_button_monitor()
        return view

    def set_window_title(self, title: str) -> None:
        """Safely update the macOS window title on the main thread."""
        if self._closed:
            return
        try:
            self._window_handle.window.setTitle_(str(title))
        except Exception:  # noqa: BLE001
            pass

    def set_logical_extent(self, width: float, height: float) -> None:
        """Update the logical scene extent after a live window resize and re-layout fill controls."""
        w = float(width)
        h = float(height)
        if w <= 0.0 or h <= 0.0:
            return
        self._logical_extent = (w, h)
        for view in list(self._web_views):
            if not view.destroyed and view._fill_window:
                try:
                    view.set_frame(0.0, 0.0, w, h)
                except Exception:  # noqa: BLE001
                    pass

    def handle_web_view_shortcut(self, key: str, *, cmd: bool = False) -> bool:
        """Route standard macOS WebView shortcuts (Cmd+R, Cmd+[, Cmd+]) to the active WebView."""
        if not cmd:
            return False
        target = None
        for view in reversed(self._web_views):
            if not view.destroyed and view.is_visible:
                target = view
                break
        if target is None:
            return False
        normalized = str(key).strip().lower()
        if normalized == "r":
            target.reload()
            return True
        if normalized == "[":
            target.go_back()
            return True
        if normalized == "]":
            target.go_forward()
            return True
        return False

    def create_button(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        title: str = "",
        within=None,
        on_press=None,
    ) -> "_AppKitButton":
        self._require_main_thread()
        if not self.available:
            raise RuntimeError("native-control bridge is not available (no live window)")
        button = _AppKitButton(
            self,
            x=x,
            y=y,
            width=width,
            height=height,
            title=title,
            within=within,
            on_press=on_press,
        )
        self._buttons.append(button)
        # stderr on purpose: piped stdout is block-buffered and loses lines.
        print(f"[luvatrix] native button created title={button._title!r} "
              f"frame={button.frame} buttons={len(self._buttons)}", file=sys.stderr, flush=True)
        return button

    def create_glass_surface(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        corner_radius: float = 0.0,
        style: str = "regular",
    ) -> "_AppKitGlassSurface":
        self._require_main_thread()
        if not self.available:
            raise RuntimeError("native-control bridge is not available (no live window)")
        surface = _AppKitGlassSurface(
            self,
            x=x,
            y=y,
            width=width,
            height=height,
            corner_radius=corner_radius,
            style=style,
        )
        self._glass.append(surface)
        return surface

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._remove_button_monitor()
        for field in list(self._fields):
            try:
                field.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._fields.clear()
        for button in list(self._buttons):
            try:
                button.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._buttons.clear()
        for view in list(self._web_views):
            try:
                view.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._web_views.clear()
        for surface in list(self._glass):
            try:
                surface.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._glass.clear()
        unregister_native_control_bridge(self)

    # -- NativeInputGate ---------------------------------------------------------

    def suppress_keyboard(self) -> bool:
        """True while any bridged field owns the keyboard (first responder)."""
        # A live web view (embedded OAuth) owns the screen: keys go to the
        # page's form, never to app shortcuts.
        for view in self._web_views:
            if not view.destroyed and view.is_visible:
                return True
        try:
            first = self._window_handle.window.firstResponder()
        except Exception:  # noqa: BLE001
            return False
        if first is None:
            return False
        for field in self._fields:
            if field.destroyed or not field.is_visible:
                continue
            ns_field = field.ns_field
            if first is ns_field:
                return True
            # While editing, the first responder is the field editor (NSTextView).
            try:
                if ns_field.currentEditor() is not None and first is ns_field.currentEditor():
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def consume_point(self, x: float, y: float) -> bool:
        """True when the window-local top-left point is inside a live control."""
        for control in (*self._fields, *self._buttons, *self._web_views):
            if control.destroyed or not control.is_visible:
                continue
            fx, fy, fw, fh = control.frame
            if fx <= x <= fx + fw and fy <= y <= fy + fh:
                return True
        return False

    # -- internals ---------------------------------------------------------------

    def _content_view(self):
        return self._window_handle.window.contentView()

    def _view_scale(self) -> tuple[float, float]:
        """Logical (scene) → view points; 1:1 unless the window resized."""
        extent = self._logical_extent
        if not extent or extent[0] <= 0 or extent[1] <= 0:
            return (1.0, 1.0)
        try:
            bounds = self._content_view().bounds().size
            return (float(bounds.width) / float(extent[0]),
                    float(bounds.height) / float(extent[1]))
        except Exception:  # noqa: BLE001
            return (1.0, 1.0)

    def _remove(self, field: "_AppKitTextField") -> None:
        if field in self._fields:
            self._fields.remove(field)

    def _remove_button(self, button: "_AppKitButton") -> None:
        if button in self._buttons:
            self._buttons.remove(button)

    def _remove_web_view(self, view: "_AppKitWebView") -> None:
        if view in self._web_views:
            self._web_views.remove(view)
        if not any(not v.destroyed for v in self._web_views):
            self._remove_button_monitor()

    # -- button event routing while a web view is live --------------------------
    # WKWebView's compositing layer can win AppKit hit-testing over sibling
    # buttons on the CAMetalLayer-hosted content view (embedded-login Cancel
    # rendered but clicks passed through to the page). While a web view is
    # live, left-mouse-downs are matched against native button frames through
    # an NSEvent local monitor instead of relying on view hit-testing.

    def _install_button_monitor(self) -> None:
        if self._button_monitor is not None:
            return
        from AppKit import NSEvent, NSLeftMouseDownMask  # type: ignore

        def _handler(event):
            return self._route_button_mousedown(event)

        self._button_monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            NSLeftMouseDownMask, _handler)
        print(f"[luvatrix] button monitor installed token={self._button_monitor!r}",
              file=sys.stderr, flush=True)

    def _remove_button_monitor(self) -> None:
        token = self._button_monitor
        self._button_monitor = None
        if token is None:
            return
        try:
            from AppKit import NSEvent  # type: ignore

            NSEvent.removeMonitor_(token)
            print(f"[luvatrix] button monitor removed token={token!r}", file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001
            pass

    def _route_button_mousedown(self, event):
        """Fire the native button under a left-mouse-down, swallowing the event.

        Returns the event untouched when no live, visible, enabled button
        contains the point, so the page and every other responder see it.
        """
        try:
            point = event.locationInWindow()
            content = self._content_view()
            local = content.convertPoint_fromView_(point, None)
            sx, sy = self._view_scale()
            view_h = float(content.bounds().size.height)
            x = float(local.x) / sx
            y = (view_h - float(local.y)) / sy
        except Exception as exc:  # noqa: BLE001
            print(f"[luvatrix] button-monitor click conversion failed: {exc!r}",
                  file=sys.stderr, flush=True)
            return event
        for button in reversed(self._buttons):
            if button.destroyed or not button.is_visible or not button._enabled:
                continue
            fx, fy, fw, fh = button.frame
            if fx <= x <= fx + fw and fy <= y <= fy + fh:
                print(f"[luvatrix] button-monitor click logical=({x:.1f}, {y:.1f}) "
                      f"buttons={len(self._buttons)} match={button._title!r} -> swallowed",
                      file=sys.stderr, flush=True)
                if button._on_press is not None:
                    button._on_press()
                return None  # swallowed: the web page must not see this click
        print(f"[luvatrix] button-monitor click logical=({x:.1f}, {y:.1f}) "
              f"buttons={len(self._buttons)} match=none -> passthrough", file=sys.stderr, flush=True)
        return event

    def _remove_glass(self, surface: "_AppKitGlassSurface") -> None:
        if surface in self._glass:
            self._glass.remove(surface)

    def _set_view_frame(self, view, x: float, y: float, width: float, height: float) -> None:
        """Place a subview using scene logical (top-left) coordinates."""
        from AppKit import NSMakeRect  # type: ignore

        sx, sy = self._view_scale()
        view_h = float(self._content_view().bounds().size.height)
        vx, vw = float(x) * sx, float(width) * sx
        vh = float(height) * sy
        appkit_y = view_h - float(y) * sy - vh
        view.setFrame_(NSMakeRect(vx, appkit_y, vw, vh))

    @staticmethod
    def _require_main_thread() -> None:
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("native controls must be used on the main thread")


class _AppKitGlassSurface:
    """Material plate: NSGlassEffectView (macOS 26+) or NSVisualEffectView below.

    Pure decoration — the input gate never claims its points, so scene hit
    dispatch keeps working underneath it.
    """

    def __init__(self, bridge: AppKitNativeControlBridge, *, x, y, width, height,
                 corner_radius=0.0, style="regular") -> None:
        from AppKit import NSMakeRect  # type: ignore

        self._bridge = bridge
        self.destroyed = False
        glass_cls = _glass_effect_view_class()
        if glass_cls is not None:
            from AppKit import NSView  # type: ignore

            self._view = glass_cls.alloc().initWithFrame_(
                NSMakeRect(0.0, 0.0, float(width), float(height)))
            # NSGlassEffectView does not auto-create its content view (verified
            # on macOS 26.6); install one before anything parents into it.
            host = self._view.contentView()
            if host is None:
                host = NSView.alloc().initWithFrame_(
                    NSMakeRect(0.0, 0.0, float(width), float(height)))
                self._view.setContentView_(host)
            self._host = host
            if corner_radius:
                self._apply_corner_radius(float(corner_radius))
        else:
            from AppKit import (  # type: ignore
                NSVisualEffectBlendingModeWithinWindow,
                NSVisualEffectMaterialHUD,
                NSVisualEffectMaterialSidebar,
                NSVisualEffectStateActive,
                NSVisualEffectView,
            )

            self._view = NSVisualEffectView.alloc().initWithFrame_(
                NSMakeRect(0.0, 0.0, float(width), float(height)))
            self._view.setMaterial_(
                NSVisualEffectMaterialSidebar if style == "sidebar" else NSVisualEffectMaterialHUD)
            self._view.setBlendingMode_(NSVisualEffectBlendingModeWithinWindow)
            self._view.setState_(NSVisualEffectStateActive)
            if corner_radius:
                # NSVisualEffectView has no corner-radius API; round its layer.
                self._view.setWantsLayer_(True)
                layer = self._view.layer()
                if layer is not None:
                    layer.setCornerRadius_(float(corner_radius))
                    layer.setMasksToBounds_(True)
            self._host = self._view
        bridge._content_view().addSubview_(self._view)
        self._logical_frame = (float(x), float(y), float(width), float(height))
        self.set_frame(x, y, width, height)

    def _apply_corner_radius(self, radius: float) -> None:
        """Round the visible edge, and log what actually took.

        macOS 26.6 accepted ``setCornerRadius:`` without error yet rendered
        pixel-square (Mac round-2 evidence) — the property alone does not
        drive the effect's shape, so the view's own layer clips the edge as
        well. Applied after the content view is installed.
        """
        try:
            self._view.setCornerRadius_(radius)
        except Exception as exc:  # noqa: BLE001
            print(f"[luvatrix] NSGlassEffectView.setCornerRadius_ failed: {exc!r}",
                  file=sys.stderr, flush=True)
        layer_rounded = False
        try:
            self._view.setWantsLayer_(True)
            layer = self._view.layer()
            if layer is not None:
                layer.setCornerRadius_(radius)
                layer.setMasksToBounds_(True)
                layer_rounded = True
        except Exception:  # noqa: BLE001
            pass
        try:
            readback = float(self._view.cornerRadius())
        except Exception:  # noqa: BLE001
            readback = float("nan")
        try:
            config_sel = bool(self._view.respondsToSelector_("setCornerConfiguration:"))
        except Exception:  # noqa: BLE001
            config_sel = False
        print(f"[luvatrix] glass corner radius: set={radius} readback={readback} "
              f"layer-rounded={layer_rounded} corner-config-selector={config_sel}",
              file=sys.stderr, flush=True)

    def _content_host(self):
        """View that should parent controls placed inside this surface."""
        return self._host

    # -- NativeGlassSurface protocol -------------------------------------------

    @property
    def frame(self) -> tuple[float, float, float, float]:
        return self._logical_frame

    def set_frame(self, x: float, y: float, width: float, height: float) -> None:
        self._logical_frame = (float(x), float(y), float(width), float(height))
        self._bridge._set_view_frame(self._view, x, y, width, height)

    def show(self) -> None:
        self._view.setHidden_(False)

    def hide(self) -> None:
        self._view.setHidden_(True)

    @property
    def is_visible(self) -> bool:
        return not bool(self._view.isHidden())

    def destroy(self) -> None:
        if self.destroyed:
            return
        self.destroyed = True
        try:
            self._view.removeFromSuperview()
        except Exception:  # noqa: BLE001
            pass
        self._bridge._remove_glass(self)


class _AppKitWebView:
    """One WKWebView in scene logical coordinates with full desktop web-app capabilities.

    Supports redirect interception, host-scoped external link routing,
    persistent vs ephemeral website data stores, WKUIDelegate (window.open,
    NSOpenPanel uploads, JS alert/confirm/prompt), WKDownloadDelegate,
    back/forward gestures, Web Inspector, custom User-Agent, window-fill
    autoresizing, and URL/title observation callbacks.
    """

    _DELEGATE_CLASS = None

    def __init__(
        self,
        bridge: AppKitNativeControlBridge,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        url: str | None = None,
        redirect_prefix: str | None = None,
        on_redirect=None,
        on_navigation_state=None,
        persistent: bool = True,
        in_app_hosts: tuple[str, ...] | list[str] | None = None,
        open_external_links: bool = True,
        allow_file_uploads: bool = True,
        allow_downloads: bool = True,
        allow_back_forward_gestures: bool = True,
        custom_user_agent: str | None = None,
        inspectable: bool = True,
        on_url_change=None,
        on_title_change=None,
        fill_window: bool = False,
    ) -> None:
        import AppKit  # type: ignore
        import WebKit  # type: ignore

        NSMakeRect = AppKit.NSMakeRect
        WKWebView = WebKit.WKWebView

        self._bridge = bridge
        self._redirect_prefix = redirect_prefix or ""
        self._on_redirect = on_redirect
        self._on_nav_state = on_navigation_state
        self._persistent = bool(persistent)
        self._in_app_hosts = None if in_app_hosts is None else tuple(in_app_hosts)
        self._open_external_links = bool(open_external_links)
        self._allow_file_uploads = bool(allow_file_uploads)
        self._allow_downloads = bool(allow_downloads)
        self._allow_back_forward_gestures = bool(allow_back_forward_gestures)
        self._custom_user_agent = resolve_webview_user_agent(custom_user_agent)
        self._inspectable = bool(inspectable)
        self._on_url_change = on_url_change
        self._on_title_change = on_title_change
        self._fill_window = bool(fill_window)
        self._last_reported_url: str | None = None
        self._last_reported_title: str | None = None
        self._kvo_key_paths: list[str] = []
        self.destroyed = False

        if self._fill_window and (float(width) <= 0.0 or float(height) <= 0.0):
            try:
                bounds = bridge._content_view().bounds().size
                width = float(bounds.width)
                height = float(bounds.height)
            except Exception:  # noqa: BLE001
                pass

        init_rect = NSMakeRect(0.0, 0.0, float(width), float(height))
        wk_config_cls = getattr(WebKit, "WKWebViewConfiguration", None)
        wk_store_cls = getattr(WebKit, "WKWebsiteDataStore", None)
        wk_alloc = WKWebView.alloc()
        if (
            wk_config_cls is not None
            and wk_store_cls is not None
            and hasattr(wk_alloc, "initWithFrame_configuration_")
        ):
            config = wk_config_cls.alloc().init()
            store = (
                wk_store_cls.defaultDataStore()
                if self._persistent
                else wk_store_cls.nonPersistentDataStore()
            )
            config.setWebsiteDataStore_(store)
            self._wk = wk_alloc.initWithFrame_configuration_(init_rect, config)
        else:
            self._wk = wk_alloc.initWithFrame_(init_rect)

        if hasattr(self._wk, "setAllowsBackForwardNavigationGestures_"):
            try:
                self._wk.setAllowsBackForwardNavigationGestures_(self._allow_back_forward_gestures)
            except Exception:  # noqa: BLE001
                pass

        if self._inspectable and hasattr(self._wk, "respondsToSelector_"):
            try:
                if self._wk.respondsToSelector_("setInspectable:"):
                    self._wk.setInspectable_(True)
            except Exception:  # noqa: BLE001
                pass

        if self._custom_user_agent and hasattr(self._wk, "setCustomUserAgent_"):
            try:
                self._wk.setCustomUserAgent_(self._custom_user_agent)
            except Exception:  # noqa: BLE001
                pass

        if self._fill_window and hasattr(self._wk, "setAutoresizingMask_"):
            try:
                width_sizable = int(getattr(AppKit, "NSViewWidthSizable", 2))
                height_sizable = int(getattr(AppKit, "NSViewHeightSizable", 16))
                self._wk.setAutoresizingMask_(width_sizable | height_sizable)
            except Exception:  # noqa: BLE001
                pass

        self._owner_key: int | None = None
        self._delegate = self._make_delegate()
        self._wk.setNavigationDelegate_(self._delegate)
        if hasattr(self._wk, "setUIDelegate_"):
            try:
                self._wk.setUIDelegate_(self._delegate)
            except Exception:  # noqa: BLE001
                pass

        # WKWebView.canGoBack is always observed; title/URL are added when callbacks exist
        # so minimal embedded sheets never attach unused KVO paths.
        kvo_paths = ["canGoBack"]
        if self._on_title_change is not None:
            kvo_paths.append("title")
        if self._on_url_change is not None:
            kvo_paths.append("URL")
        for key_path in kvo_paths:
            try:
                self._wk.addObserver_forKeyPath_options_context_(
                    self._delegate, key_path, 0, None
                )
                self._kvo_key_paths.append(key_path)
            except Exception:  # noqa: BLE001
                pass

        # Insert below every sibling: the compositing WKWebView can obscure
        # native controls on the layer tree regardless of NSView add order.
        NSWindowBelow = AppKit.NSWindowBelow
        bridge._content_view().addSubview_positioned_relativeTo_(
            self._wk, NSWindowBelow, None
        )
        self._logical_frame = (float(x), float(y), float(width), float(height))
        self.set_frame(x, y, width, height)

        if self._fill_window:
            try:
                bridge._window_handle.window.makeFirstResponder_(self._wk)
            except Exception:  # noqa: BLE001
                pass

        if url:
            self.navigate(str(url))

    # -- NativeWebView protocol -------------------------------------------------

    @property
    def frame(self) -> tuple[float, float, float, float]:
        return self._logical_frame

    def navigate(self, url: str) -> None:
        from Foundation import NSURL, NSURLRequest  # type: ignore

        ns_url = NSURL.URLWithString_(str(url))
        if ns_url is None:
            return
        self._wk.loadRequest_(NSURLRequest.requestWithURL_(ns_url))

    def load_url(self, url: str) -> None:
        self.navigate(url)

    def reload(self) -> None:
        try:
            self._wk.reload()
        except Exception:  # noqa: BLE001
            pass

    @property
    def can_go_back(self) -> _CallableBool:
        try:
            return _CallableBool(bool(self._wk.canGoBack()))
        except Exception:  # noqa: BLE001
            return _CallableBool(False)

    def go_back(self) -> None:
        try:
            self._wk.goBack()
        except Exception:  # noqa: BLE001
            pass

    @property
    def can_go_forward(self) -> _CallableBool:
        try:
            return _CallableBool(bool(self._wk.canGoForward()))
        except Exception:  # noqa: BLE001
            return _CallableBool(False)

    def go_forward(self) -> None:
        try:
            self._wk.goForward()
        except Exception:  # noqa: BLE001
            pass

    def current_url(self) -> str:
        try:
            url_obj = self._wk.URL()
            if url_obj is None:
                return ""
            return str(url_obj.absoluteString() or "")
        except Exception:  # noqa: BLE001
            return ""

    def get_cookies(self) -> list[dict[str, object]]:
        """macOS cookie harvest is a follow-up; iOS implements the Option A path."""
        return []

    def set_cookie(self, cookie: dict[str, object]) -> bool:
        _ = cookie
        return False

    def find_cookie(
        self,
        name: str,
        *,
        domain: str | None = None,
    ) -> dict[str, object] | None:
        _ = name, domain
        return None

    def _current_title(self) -> str:
        try:
            title = self._wk.title()
            return "" if title is None else str(title)
        except Exception:  # noqa: BLE001
            return ""

    def _notify_nav_state(self) -> None:
        if self._on_nav_state is None:
            return
        try:
            self._on_nav_state()
        except Exception:  # noqa: BLE001
            pass

    def _notify_url_change(self, url: str | None = None) -> None:
        if self._on_url_change is None:
            return
        current = self.current_url() if url is None else str(url)
        if not current or current == self._last_reported_url:
            return
        self._last_reported_url = current
        try:
            self._on_url_change(current)
        except Exception:  # noqa: BLE001
            pass

    def _notify_title_change(self, title: str | None = None) -> None:
        if self._on_title_change is None:
            return
        current = self._current_title() if title is None else str(title)
        if not current or current == self._last_reported_title:
            return
        self._last_reported_title = current
        try:
            self._on_title_change(current)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _open_external_url(url: str) -> None:
        try:
            from AppKit import NSWorkspace  # type: ignore
            from Foundation import NSURL  # type: ignore

            ns_url = NSURL.URLWithString_(str(url))
            if ns_url is not None:
                NSWorkspace.sharedWorkspace().openURL_(ns_url)
        except Exception:  # noqa: BLE001
            pass

    def set_frame(self, x: float, y: float, width: float, height: float) -> None:
        self._logical_frame = (float(x), float(y), float(width), float(height))
        self._bridge._set_view_frame(self._wk, x, y, width, height)

    def show(self) -> None:
        self._wk.setHidden_(False)

    def hide(self) -> None:
        self._wk.setHidden_(True)

    @property
    def is_visible(self) -> bool:
        return not bool(self._wk.isHidden())

    def destroy(self) -> None:
        if self.destroyed:
            return
        self.destroyed = True
        if self._owner_key is not None:
            _AppKitWebView._delegate_owners.pop(self._owner_key, None)
            self._owner_key = None
        for key_path in list(self._kvo_key_paths):
            try:
                # A leaked KVO observer crashes on the next notification.
                self._wk.removeObserver_forKeyPath_(self._delegate, key_path)
            except Exception:  # noqa: BLE001
                pass
        self._kvo_key_paths.clear()
        try:
            self._wk.setNavigationDelegate_(None)
            if hasattr(self._wk, "setUIDelegate_"):
                self._wk.setUIDelegate_(None)
            self._wk.removeFromSuperview()
        except Exception:  # noqa: BLE001
            pass
        self._bridge._remove_web_view(self)

    @property
    def ns_web_view(self):
        return self._wk

    # -- navigation / UI / download delegate -------------------------------------

    @classmethod
    def _delegate_class(cls):
        if cls._DELEGATE_CLASS is not None:
            return cls._DELEGATE_CLASS
        import objc  # type: ignore
        from Foundation import NSObject  # type: ignore

        name = "_LuvatrixWebNavDelegate"
        try:
            existing = objc.lookUpClass(name)
            if existing is not None:
                cls._DELEGATE_CLASS = existing
                return existing
        except Exception:  # noqa: BLE001
            pass

        def webView_decidePolicyForNavigationAction_decisionHandler_(  # noqa: N802
            self, webview, action, handler
        ):
            owner = _AppKitWebView._delegate_owners.get(self._owner_key)
            url = ""
            try:
                url = str(action.request().URL().absoluteString() or "")
            except Exception:  # noqa: BLE001
                pass
            nav_type, is_user_link, http_method = _extract_action_nav_meta(action)

            if (
                owner is not None
                and owner._redirect_prefix
                and url.startswith(owner._redirect_prefix)
            ):
                _debug_log_nav(
                    "decidePolicy",
                    nav_type=nav_type,
                    http_method=http_method,
                    main_frame=True,
                    new_window=False,
                    url=url,
                    decision="redirect",
                )
                handler(0)  # WKNavigationActionPolicyCancel
                if owner._on_redirect is not None:
                    owner._on_redirect(url)
                return

            if owner is not None and owner._allow_downloads:
                should_download_fn = getattr(action, "shouldPerformDownload", None)
                if callable(should_download_fn):
                    try:
                        if bool(should_download_fn()):
                            _debug_log_nav(
                                "decidePolicy",
                                nav_type=nav_type,
                                http_method=http_method,
                                main_frame=True,
                                new_window=False,
                                url=url,
                                decision="download",
                            )
                            handler(2)  # WKNavigationActionPolicyDownload
                            return
                    except Exception:  # noqa: BLE001
                        pass

            if owner is not None:
                target_frame_fn = getattr(action, "targetFrame", None)
                is_new_window = False
                is_subframe = False
                if callable(target_frame_fn):
                    try:
                        target_frame = target_frame_fn()
                        if target_frame is None:
                            is_new_window = True
                        elif hasattr(target_frame, "isMainFrame") and not bool(target_frame.isMainFrame()):
                            is_subframe = True
                    except Exception:  # noqa: BLE001
                        pass

                if is_subframe:
                    # Keep third-party iframes (Turnstile/SSO/embeds) in-page for web schemes,
                    # without popping external browser tabs.
                    decision = classify_webview_navigation(
                        url,
                        in_app_hosts=None,
                        open_external_links=False,
                        is_new_window=False,
                        is_user_link=False,
                        http_method=http_method,
                    )
                    _debug_log_nav(
                        "decidePolicy",
                        nav_type=nav_type,
                        http_method=http_method,
                        main_frame=False,
                        new_window=False,
                        url=url,
                        decision=decision,
                    )
                    handler(1 if decision == "allow" else 0)
                    return

                if owner._in_app_hosts is not None or is_new_window:
                    decision = classify_webview_navigation(
                        url,
                        in_app_hosts=owner._in_app_hosts,
                        open_external_links=owner._open_external_links,
                        redirect_prefix=owner._redirect_prefix or None,
                        is_new_window=is_new_window,
                        is_user_link=is_user_link,
                        http_method=http_method,
                    )
                    _debug_log_nav(
                        "decidePolicy",
                        nav_type=nav_type,
                        http_method=http_method,
                        main_frame=not is_new_window,
                        new_window=is_new_window,
                        url=url,
                        decision=decision,
                    )
                    if decision == "redirect":
                        handler(0)
                        if owner._on_redirect is not None:
                            owner._on_redirect(url)
                        return
                    if decision == "allow":
                        handler(1)
                        return
                    if decision == "open_external":
                        handler(0)
                        owner._open_external_url(url)
                        return
                    handler(0)
                    return

            _debug_log_nav(
                "decidePolicy",
                nav_type=nav_type,
                http_method=http_method,
                main_frame=True,
                new_window=False,
                url=url,
                decision="allow",
            )
            handler(1)  # WKNavigationActionPolicyAllow

        def webView_decidePolicyForNavigationResponse_decisionHandler_(  # noqa: N802
            self, webview, response, handler
        ):
            owner = _AppKitWebView._delegate_owners.get(self._owner_key)
            if owner is not None and owner._allow_downloads:
                can_show_fn = getattr(response, "canShowMIMEType", None)
                if callable(can_show_fn):
                    try:
                        if not bool(can_show_fn()):
                            handler(2)  # WKNavigationResponsePolicyDownload
                            return
                    except Exception:  # noqa: BLE001
                        pass
            handler(1)  # WKNavigationResponsePolicyAllow

        def webView_navigationAction_didBecomeDownload_(  # noqa: N802
            self, webview, action, download
        ):
            try:
                download.setDelegate_(self)
            except Exception:  # noqa: BLE001
                pass

        def webView_navigationResponse_didBecomeDownload_(  # noqa: N802
            self, webview, response, download
        ):
            try:
                download.setDelegate_(self)
            except Exception:  # noqa: BLE001
                pass

        def download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(  # noqa: N802
            self, download, response, suggested_filename, completion_handler
        ):
            try:
                from Foundation import NSURL  # type: ignore

                dest = unique_download_path(suggested_filename)
                dest.parent.mkdir(parents=True, exist_ok=True)
                completion_handler(NSURL.fileURLWithPath_(str(dest)))
            except Exception:  # noqa: BLE001
                try:
                    completion_handler(None)
                except Exception:  # noqa: BLE001
                    pass

        def downloadDidFinish_(self, download):  # noqa: N802
            _ = download

        def download_didFailWithError_resumeData_(self, download, error, resume_data):  # noqa: N802
            _ = download, resume_data
            print(f"[luvatrix] webview download failed: {error!r}", file=sys.stderr, flush=True)

        def webView_didCommitNavigation_(self, webview, navigation):  # noqa: N802
            _ = navigation
            owner = _AppKitWebView._delegate_owners.get(self._owner_key)
            if owner is not None:
                owner._notify_url_change()
                owner._notify_nav_state()

        def webView_didFinishNavigation_(self, webview, navigation):  # noqa: N802
            _ = navigation
            owner = _AppKitWebView._delegate_owners.get(self._owner_key)
            if owner is not None:
                owner._notify_url_change()
                owner._notify_title_change()
                owner._notify_nav_state()

        def webView_didFailProvisionalNavigation_withError_(  # noqa: N802
            self, webview, navigation, error
        ):
            _ = navigation
            _log_navigation_error("provisional", webview, error)

        def webView_didFailNavigation_withError_(  # noqa: N802
            self, webview, navigation, error
        ):
            _ = navigation
            _log_navigation_error("committed", webview, error)

        def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(  # noqa: N802
            self, webview, configuration, action, window_features
        ):
            _ = configuration, window_features
            owner = _AppKitWebView._delegate_owners.get(self._owner_key)
            if owner is None:
                return None
            url = ""
            req = None
            try:
                req = action.request()
                url = str(req.URL().absoluteString() or "")
            except Exception:  # noqa: BLE001
                pass
            nav_type, is_user_link, http_method = _extract_action_nav_meta(action)
            decision = classify_webview_navigation(
                url,
                in_app_hosts=owner._in_app_hosts,
                open_external_links=owner._open_external_links,
                redirect_prefix=owner._redirect_prefix or None,
                is_new_window=True,
                is_user_link=is_user_link,
                http_method=http_method,
            )
            _debug_log_nav(
                "createWebView",
                nav_type=nav_type,
                http_method=http_method,
                main_frame=False,
                new_window=True,
                url=url,
                decision=decision,
            )
            if decision == "redirect":
                if owner._on_redirect is not None:
                    owner._on_redirect(url)
                return None
            if decision == "allow":
                if req is not None and hasattr(webview, "loadRequest_"):
                    try:
                        webview.loadRequest_(req)
                        return None
                    except Exception:  # noqa: BLE001
                        pass
                owner.navigate(url)
            elif decision == "open_external":
                owner._open_external_url(url)
            return None

        def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(  # noqa: N802
            self, webview, parameters, frame, completion_handler
        ):
            _ = webview, frame
            owner = _AppKitWebView._delegate_owners.get(self._owner_key)
            if owner is None or not owner._allow_file_uploads:
                completion_handler(None)
                return
            try:
                import AppKit  # type: ignore

                panel = AppKit.NSOpenPanel.openPanel()
                allows_multi = bool(
                    parameters.allowsMultipleSelection()
                    if hasattr(parameters, "allowsMultipleSelection")
                    else False
                )
                allows_dirs = bool(
                    parameters.allowsDirectories()
                    if hasattr(parameters, "allowsDirectories")
                    else False
                )
                panel.setCanChooseFiles_(True)
                panel.setCanChooseDirectories_(allows_dirs)
                panel.setAllowsMultipleSelection_(allows_multi)
                ok_code = int(getattr(AppKit, "NSModalResponseOK", 1))
                if int(panel.runModal()) == ok_code:
                    completion_handler(list(panel.URLs()))
                else:
                    completion_handler(None)
            except Exception:  # noqa: BLE001
                completion_handler(None)

        def webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_(  # noqa: N802
            self, webview, message, frame, completion_handler
        ):
            _ = webview, frame
            try:
                import AppKit  # type: ignore

                alert = AppKit.NSAlert.alloc().init()
                alert.setMessageText_(str(message or ""))
                alert.addButtonWithTitle_("OK")
                alert.runModal()
            except Exception:  # noqa: BLE001
                pass
            finally:
                completion_handler()

        def webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_(  # noqa: N802
            self, webview, message, frame, completion_handler
        ):
            _ = webview, frame
            confirmed = False
            try:
                import AppKit  # type: ignore

                alert = AppKit.NSAlert.alloc().init()
                alert.setMessageText_(str(message or ""))
                alert.addButtonWithTitle_("OK")
                alert.addButtonWithTitle_("Cancel")
                ok_code = int(getattr(AppKit, "NSAlertFirstButtonReturn", 1000))
                confirmed = int(alert.runModal()) == ok_code
            except Exception:  # noqa: BLE001
                confirmed = False
            finally:
                completion_handler(confirmed)

        def webView_runJavaScriptTextInputPanelWithPrompt_defaultText_initiatedByFrame_completionHandler_(  # noqa: N802
            self, webview, prompt, default_text, frame, completion_handler
        ):
            _ = webview, frame
            result: str | None = None
            try:
                import AppKit  # type: ignore

                alert = AppKit.NSAlert.alloc().init()
                alert.setMessageText_(str(prompt or ""))
                alert.addButtonWithTitle_("OK")
                alert.addButtonWithTitle_("Cancel")
                field = AppKit.NSTextField.alloc().initWithFrame_(
                    AppKit.NSMakeRect(0.0, 0.0, 260.0, 24.0)
                )
                field.setStringValue_(str(default_text or ""))
                alert.setAccessoryView_(field)
                ok_code = int(getattr(AppKit, "NSAlertFirstButtonReturn", 1000))
                if int(alert.runModal()) == ok_code:
                    result = str(field.stringValue())
            except Exception:  # noqa: BLE001
                result = None
            finally:
                completion_handler(result)

        def initWithOwnerKey_(self, key):
            self._owner_key = key
            return self

        def observeValueForKeyPath_ofObject_change_context_(  # noqa: N802
            self, key_path, _obj, _change, _ctx
        ):
            owner = _AppKitWebView._delegate_owners.get(self._owner_key)
            if owner is None:
                return
            if key_path == "canGoBack":
                owner._notify_nav_state()
            elif key_path == "title":
                owner._notify_title_change()
            elif key_path == "URL":
                owner._notify_url_change()

        cls._DELEGATE_CLASS = type(
            name,
            (NSObject,),
            {
                "webView_decidePolicyForNavigationAction_decisionHandler_":
                    webView_decidePolicyForNavigationAction_decisionHandler_,
                "webView_decidePolicyForNavigationResponse_decisionHandler_":
                    webView_decidePolicyForNavigationResponse_decisionHandler_,
                "webView_navigationAction_didBecomeDownload_":
                    webView_navigationAction_didBecomeDownload_,
                "webView_navigationResponse_didBecomeDownload_":
                    webView_navigationResponse_didBecomeDownload_,
                "download_decideDestinationUsingResponse_suggestedFilename_completionHandler_":
                    download_decideDestinationUsingResponse_suggestedFilename_completionHandler_,
                "downloadDidFinish_": downloadDidFinish_,
                "download_didFailWithError_resumeData_": download_didFailWithError_resumeData_,
                "webView_didCommitNavigation_": webView_didCommitNavigation_,
                "webView_didFinishNavigation_": webView_didFinishNavigation_,
                "webView_didFailProvisionalNavigation_withError_":
                    webView_didFailProvisionalNavigation_withError_,
                "webView_didFailNavigation_withError_":
                    webView_didFailNavigation_withError_,
                "webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_":
                    webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_,
                "webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_":
                    webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_,
                "webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_":
                    webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_,
                "webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_":
                    webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_,
                "webView_runJavaScriptTextInputPanelWithPrompt_defaultText_initiatedByFrame_completionHandler_":
                    webView_runJavaScriptTextInputPanelWithPrompt_defaultText_initiatedByFrame_completionHandler_,
                "observeValueForKeyPath_ofObject_change_context_":
                    observeValueForKeyPath_ofObject_change_context_,
                "initWithOwnerKey_": initWithOwnerKey_,
            },
        )
        return cls._DELEGATE_CLASS

    _delegate_owners: dict[int, "_AppKitWebView"] = {}
    _next_owner_key = 1

    def _make_delegate(self):
        delegate_cls = self._delegate_class()
        key = _AppKitWebView._next_owner_key
        _AppKitWebView._next_owner_key += 1
        _AppKitWebView._delegate_owners[key] = self
        self._owner_key = key
        return delegate_cls.alloc().initWithOwnerKey_(key)


class _AppKitButton:
    """Borderless NSButton (Liquid Glass family) in scene logical coordinates.

    Always borderless with the focus ring suppressed — the enclosing glass
    capsule is the affordance. Fires ``on_press`` via a dynamic delegate.
    """

    _DELEGATE_CLASS = None

    def __init__(self, bridge: AppKitNativeControlBridge, *, x, y, width, height,
                 title, within=None, on_press) -> None:
        from AppKit import NSButton, NSColor, NSFocusRingTypeNone, NSMakeRect  # type: ignore

        self._bridge = bridge
        self._within = within
        self._on_press = on_press
        self._title = str(title)
        self.destroyed = False
        self._enabled = True
        self._ns = NSButton.alloc().initWithFrame_(
            NSMakeRect(0.0, 0.0, float(width), float(height)))
        self._ns.setTitle_(self._title)
        self._ns.setBordered_(False)
        self._ns.setFocusRingType_(NSFocusRingTypeNone)
        self._ns.setButtonType_(7)  # NSMomentaryPushInButton
        # Borderless titles default to controlTextColor — black in light mode,
        # invisible over the dark login page. Pin a light tint.
        self._ns.setContentTintColor_(NSColor.whiteColor())
        self._owner_key: int | None = None
        self._delegate = self._make_delegate()
        self._ns.setTarget_(self._delegate)
        self._ns.setAction_("onButtonPress:")
        parent = within._content_host() if within is not None else bridge._content_view()
        parent.addSubview_(self._ns)
        self._logical_frame = (float(x), float(y), float(width), float(height))
        self.set_frame(x, y, width, height)

    # -- NativeButton protocol --------------------------------------------------

    @property
    def frame(self) -> tuple[float, float, float, float]:
        return self._logical_frame

    def set_frame(self, x: float, y: float, width: float, height: float) -> None:
        from AppKit import NSMakeRect  # type: ignore

        self._logical_frame = (float(x), float(y), float(width), float(height))
        if self._within is not None:
            # Parent-local frame inside the glass surface's content host; the
            # stored logical frame stays window-local for the input gate.
            gx, gy, _gw, gh = self._within.frame
            sx, sy = self._bridge._view_scale()
            parent_h = float(gh) * sy
            lx = (float(x) - gx) * sx
            ly = parent_h - (float(y) - gy) * sy - float(height) * sy
            self._ns.setFrame_(NSMakeRect(lx, ly, float(width) * sx, float(height) * sy))
            return
        self._bridge._set_view_frame(self._ns, x, y, width, height)

    def show(self) -> None:
        self._ns.setHidden_(False)

    def hide(self) -> None:
        self._ns.setHidden_(True)

    @property
    def is_visible(self) -> bool:
        return not bool(self._ns.isHidden())

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self._ns.setEnabled_(bool(enabled))

    def destroy(self) -> None:
        if self.destroyed:
            return
        self.destroyed = True
        if self._owner_key is not None:
            _AppKitButton._delegate_owners.pop(self._owner_key, None)
            self._owner_key = None
        try:
            self._ns.setTarget_(None)
            self._ns.removeFromSuperview()
        except Exception:  # noqa: BLE001
            pass
        self._bridge._remove_button(self)

    @property
    def ns_button(self):
        return self._ns

    # -- delegate ----------------------------------------------------------------

    @classmethod
    def _delegate_class(cls):
        if cls._DELEGATE_CLASS is not None:
            return cls._DELEGATE_CLASS
        import objc  # type: ignore
        from Foundation import NSObject  # type: ignore

        name = "_LuvatrixNativeButtonDelegate"
        try:
            existing = objc.lookUpClass(name)
            if existing is not None:
                cls._DELEGATE_CLASS = existing
                return existing
        except Exception:  # noqa: BLE001
            pass

        def onButtonPress_(self, sender):  # noqa: N802
            owner = _AppKitButton._delegate_owners.get(self._owner_key)
            if owner is not None and owner._on_press is not None:
                owner._on_press()

        def initWithOwnerKey_(self, key):
            self._owner_key = key
            return self

        cls._DELEGATE_CLASS = type(
            name,
            (NSObject,),
            {
                "onButtonPress_": onButtonPress_,
                "initWithOwnerKey_": initWithOwnerKey_,
            },
        )
        return cls._DELEGATE_CLASS

    _delegate_owners: dict[int, "_AppKitButton"] = {}
    _next_owner_key = 1

    def _make_delegate(self):
        delegate_cls = self._delegate_class()
        key = _AppKitButton._next_owner_key
        _AppKitButton._next_owner_key += 1
        _AppKitButton._delegate_owners[key] = self
        self._owner_key = key
        return delegate_cls.alloc().initWithOwnerKey_(key)


class _AppKitTextField:
    """One NSTextField positioned in scene (top-left logical) coordinates."""

    _DELEGATE_CLASS = None

    def __init__(self, bridge: AppKitNativeControlBridge, *, x, y, width, height,
                 placeholder, value, secure, within=None, bordered=True,
                 on_change, on_submit) -> None:
        from AppKit import NSMakeRect, NSSecureTextField, NSTextField  # type: ignore

        self._bridge = bridge
        self._within = within
        self._on_change = on_change
        self._on_submit = on_submit
        self.destroyed = False
        cls = NSSecureTextField if secure else NSTextField
        self._ns = cls.alloc().initWithFrame_(NSMakeRect(0.0, 0.0, float(width), float(height)))
        if bordered:
            self._ns.setBezeled_(True)
            self._ns.setBezelStyle_(_ROUNDED_BEZEL)
            self._ns.setDrawsBackground_(True)
        else:
            from AppKit import NSFocusRingTypeNone  # type: ignore

            self._ns.setBezeled_(False)
            self._ns.setBordered_(False)
            self._ns.setDrawsBackground_(False)
            # The glass capsule is the affordance; an accent-colored ring
            # around a borderless field reads as a stray rectangle.
            self._ns.setFocusRingType_(NSFocusRingTypeNone)
        self._ns.setEditable_(True)
        self._ns.setSelectable_(True)
        if placeholder:
            self._ns.setPlaceholderString_(str(placeholder))
        if value:
            self._ns.setStringValue_(str(value))
        self._owner_key: int | None = None
        self._delegate = self._make_delegate()
        self._ns.setDelegate_(self._delegate)
        if on_submit is not None:
            self._ns.setTarget_(self._delegate)
            self._ns.setAction_("onFieldSubmit:")
        parent = within._content_host() if within is not None else bridge._content_view()
        parent.addSubview_(self._ns)
        self._logical_frame = (float(x), float(y), float(width), float(height))
        self.set_frame(x, y, width, height)

    # -- NativeTextField protocol ---------------------------------------------

    @property
    def value(self) -> str:
        return str(self._ns.stringValue())

    def set_value(self, value: str) -> None:
        self._ns.setStringValue_(str(value))

    def set_frame(self, x: float, y: float, width: float, height: float) -> None:
        from AppKit import NSMakeRect  # type: ignore

        self._logical_frame = (float(x), float(y), float(width), float(height))
        if self._within is not None:
            # Parent-local frame inside the glass surface's content host; the
            # stored logical frame stays window-local for the input gate.
            gx, gy, _gw, gh = self._within.frame
            sx, sy = self._bridge._view_scale()
            parent_h = float(gh) * sy
            lx = (float(x) - gx) * sx
            ly = parent_h - (float(y) - gy) * sy - float(height) * sy
            self._ns.setFrame_(NSMakeRect(lx, ly, float(width) * sx, float(height) * sy))
            return
        self._bridge._set_view_frame(self._ns, x, y, width, height)

    @property
    def frame(self) -> tuple[float, float, float, float]:
        """Logical (scene, top-left) frame — the same space HDI events use."""
        return self._logical_frame

    def show(self) -> None:
        self._ns.setHidden_(False)

    def hide(self) -> None:
        self._ns.setHidden_(True)

    @property
    def is_visible(self) -> bool:
        return not bool(self._ns.isHidden())

    def focus(self) -> None:
        self._bridge._window_handle.window.makeFirstResponder_(self._ns)

    def resign(self) -> None:
        self._bridge._window_handle.window.makeFirstResponder_(None)

    def destroy(self) -> None:
        if self.destroyed:
            return
        self.destroyed = True
        if self._owner_key is not None:
            _AppKitTextField._delegate_owners.pop(self._owner_key, None)
            self._owner_key = None
        try:
            self._ns.setDelegate_(None)
            self._ns.setTarget_(None)
            self._ns.removeFromSuperview()
        except Exception:  # noqa: BLE001
            pass
        self._bridge._remove(self)

    @property
    def ns_field(self):
        return self._ns

    # -- delegate ----------------------------------------------------------------

    @classmethod
    def _delegate_class(cls):
        if cls._DELEGATE_CLASS is not None:
            return cls._DELEGATE_CLASS
        import objc  # type: ignore
        from Foundation import NSObject  # type: ignore

        name = "_LuvatrixNativeFieldDelegate"
        try:
            existing = objc.lookUpClass(name)
            if existing is not None:
                cls._DELEGATE_CLASS = existing
                return existing
        except Exception:  # noqa: BLE001
            pass

        def controlTextDidChange_(self, notification):  # noqa: N802
            owner = _AppKitTextField._delegate_owners.get(self._owner_key)
            if owner is not None and owner._on_change is not None:
                owner._on_change(owner.value)

        def onFieldSubmit_(self, sender):  # noqa: N802
            owner = _AppKitTextField._delegate_owners.get(self._owner_key)
            if owner is not None and owner._on_submit is not None:
                owner._on_submit(owner.value)

        def initWithOwnerKey_(self, key):
            self._owner_key = key
            return self

        cls._DELEGATE_CLASS = type(
            name,
            (NSObject,),
            {
                "controlTextDidChange_": controlTextDidChange_,
                "onFieldSubmit_": onFieldSubmit_,
                "initWithOwnerKey_": initWithOwnerKey_,
            },
        )
        return cls._DELEGATE_CLASS

    _delegate_owners: dict[int, "_AppKitTextField"] = {}
    _next_owner_key = 1

    def _make_delegate(self):
        delegate_cls = self._delegate_class()
        key = _AppKitTextField._next_owner_key
        _AppKitTextField._next_owner_key += 1
        _AppKitTextField._delegate_owners[key] = self
        self._owner_key = key
        return delegate_cls.alloc().initWithOwnerKey_(key)


def wire_native_controls(window_handle, source, logical_extent: tuple[float, float] | None = None):
    """Create + register the bridge and wrap the window's HDI source with its gate.

    Degrades silently: without PyObjC (or any failure) the app keeps the plain
    source and no bridge is registered, so ``luvatrix.app.native_controls()``
    returns None and apps keep drawn components.
    """
    try:
        bridge = AppKitNativeControlBridge(window_handle, logical_extent=logical_extent)
    except Exception:  # noqa: BLE001
        return source
    register_native_control_bridge(bridge)
    assert isinstance(bridge, NativeInputGate)
    return GatedHDIEventSource(source, bridge)
