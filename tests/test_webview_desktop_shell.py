"""Tests for macOS desktop WebView-shell upgrades:
1. Production-ready NativeWebView (host routing, downloads, persistent storage,
   WKUIDelegate, gestures/inspector/UA, fill_window, title/URL callbacks, shortcuts).
2. Responsive live window resize & [display] config (width/height/resizable).
3. Forwarding manifest.install.titlebar_style through main.py.
4. Idle CPU fix when set_continuous_render(False) at >=90 Hz.
5. Lazy-import isolation (no eager torch/AppKit/WebKit/Foundation/Quartz/Metal).
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import types
from unittest.mock import patch

import pytest

from luvatrix.app import App
from luvatrix_core.core.app_runtime import AppRuntime, read_app_display_config
from luvatrix_core.core.frame_rate_controller import FrameRateController
from luvatrix_core.core.hdi_thread import HDIEvent, HDIThread
from luvatrix_core.core.native_controls import (
    NullNativeControlBridge,
    register_native_control_bridge,
    unregister_native_control_bridge,
)
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.unified_runtime import UnifiedRuntime
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.targets.base import DisplayFrame, RenderTarget


class _NoopHDISource:
    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        return []


# ---------------------------------------------------------------------------
# 1. Pure-Python WebView helpers (host routing, downloads, User-Agent)
# ---------------------------------------------------------------------------


class TestHostRoutingHelper:
    def test_exact_and_wildcard_host_matching(self):
        from luvatrix_core.core.native_controls import host_matches_pattern

        assert host_matches_pattern("alec.drive-research.nomic.ai", "alec.drive-research.nomic.ai") is True
        assert host_matches_pattern("ALEC.Drive-Research.Nomic.AI.", "alec.drive-research.nomic.ai") is True
        assert host_matches_pattern("evilalec.drive-research.nomic.ai", "alec.drive-research.nomic.ai") is False
        assert host_matches_pattern("sub.alec.drive-research.nomic.ai", "alec.drive-research.nomic.ai") is False

        assert host_matches_pattern("auth.workos.com", "*.workos.com") is True
        assert host_matches_pattern("a.b.workos.com", "*.workos.com") is True
        assert host_matches_pattern("workos.com", "*.workos.com") is False
        assert host_matches_pattern("evilworkos.com", "*.workos.com") is False
        assert host_matches_pattern("login.authkit.app", "*.authkit.app") is True
        assert host_matches_pattern("foo.drive-research.nomic.ai", "*.drive-research.nomic.ai") is True

        assert host_matches_pattern("", "*.workos.com") is False
        assert host_matches_pattern("auth.workos.com", "") is False
        assert host_matches_pattern("auth.workos.com", "*") is False
        assert host_matches_pattern("auth.workos.com", "*.") is False

    def test_classify_navigation_in_app_vs_external_vs_block(self):
        from luvatrix_core.core.native_controls import classify_webview_navigation

        hosts = (
            "alec.drive-research.nomic.ai",
            "*.workos.com",
            "*.authkit.app",
            "*.drive-research.nomic.ai",
        )

        # In-app exact and wildcard hosts stay in-app for both regular nav and window.open.
        assert (
            classify_webview_navigation(
                "https://alec.drive-research.nomic.ai/assistant",
                in_app_hosts=hosts,
            )
            == "allow"
        )
        assert (
            classify_webview_navigation(
                "https://sso.workos.com/oauth/authorize",
                in_app_hosts=hosts,
                is_new_window=True,
            )
            == "allow"
        )
        assert (
            classify_webview_navigation(
                "https://app.authkit.app/sign-in",
                in_app_hosts=hosts,
            )
            == "allow"
        )

        # External HTTP/HTTPS links route to browser when open_external_links=True, else block.
        assert (
            classify_webview_navigation(
                "https://github.com/nomic-ai",
                in_app_hosts=hosts,
                open_external_links=True,
            )
            == "open_external"
        )
        assert (
            classify_webview_navigation(
                "https://github.com/nomic-ai",
                in_app_hosts=hosts,
                open_external_links=False,
            )
            == "block"
        )
        assert (
            classify_webview_navigation(
                "https://docs.python.org/3/",
                in_app_hosts=hosts,
                open_external_links=True,
                is_new_window=True,
            )
            == "open_external"
        )

        # Inline schemes always stay in-app.
        for inline in (
            "about:blank",
            "blob:https://alec.drive-research.nomic.ai/1234",
            "data:text/plain;base64,SGVsbG8=",
            "javascript:void(0)",
        ):
            assert classify_webview_navigation(inline, in_app_hosts=hosts) == "allow"

        # Safe default external scheme (mailto:) opens externally when enabled.
        assert (
            classify_webview_navigation(
                "mailto:support@nomic.ai",
                in_app_hosts=hosts,
                open_external_links=True,
            )
            == "open_external"
        )
        assert (
            classify_webview_navigation(
                "mailto:support@nomic.ai",
                in_app_hosts=hosts,
                open_external_links=False,
            )
            == "block"
        )

        # Non-http/https schemes are blocked by default.
        for dangerous in (
            "file:///etc/passwd",
            "ftp://example.com/file",
            "ssh://host",
            "customscheme://open",
        ):
            assert (
                classify_webview_navigation(
                    dangerous,
                    in_app_hosts=hosts,
                    open_external_links=True,
                )
                == "block"
            )

        # Malformed / empty URLs never crash.
        for malformed in (None, "", "   ", "http://[invalid", "not a url"):
            assert classify_webview_navigation(malformed, in_app_hosts=hosts) == "block"

    def test_classify_navigation_oauth_redirects_posts_and_redirect_prefix(self):
        from luvatrix_core.core.native_controls import classify_webview_navigation

        hosts = (
            "alec.drive-research.nomic.ai",
            "*.workos.com",
            "*.authkit.app",
            "*.google.com",
        )

        # Post-2FA redirect (non-link, e.g. WKNavigationTypeOther) to accounts.youtube.com/accounts/SetSID
        # must stay in-app even though accounts.youtube.com is NOT in in_app_hosts.
        assert (
            classify_webview_navigation(
                "https://accounts.youtube.com/accounts/SetSID?ssdc=1&sidt=secret",
                in_app_hosts=hosts,
                open_external_links=True,
                is_user_link=False,
                http_method="GET",
            )
            == "allow"
        )

        # Form submission POST to a non-allowlisted host must stay in-app (never stripped to GET in browser).
        assert (
            classify_webview_navigation(
                "https://oauth2.googleapis.com/token-exchange",
                in_app_hosts=hosts,
                open_external_links=True,
                is_user_link=True,
                http_method="POST",
            )
            == "allow"
        )
        assert (
            classify_webview_navigation(
                "https://gds.google.com/web/chip",
                in_app_hosts=hosts,
                open_external_links=True,
                is_user_link=False,
                http_method="POST",
            )
            == "allow"
        )

        # User-clicked GET link to an external host still opens in default browser.
        assert (
            classify_webview_navigation(
                "https://docs.python.org/3/",
                in_app_hosts=hosts,
                open_external_links=True,
                is_user_link=True,
                http_method="GET",
            )
            == "open_external"
        )

        # redirect_prefix capture always wins FIRST, even on non-link redirects (is_user_link=False)
        # or custom callback schemes.
        assert (
            classify_webview_navigation(
                "https://alec.drive-research.nomic.ai/callback?code=abc123",
                in_app_hosts=hosts,
                open_external_links=True,
                redirect_prefix="https://alec.drive-research.nomic.ai/callback",
                is_user_link=False,
                http_method="GET",
            )
            == "redirect"
        )
        assert (
            classify_webview_navigation(
                "luvatrix://oauth/callback?code=xyz",
                in_app_hosts=hosts,
                open_external_links=True,
                redirect_prefix="luvatrix://oauth/callback",
                is_user_link=False,
                http_method="GET",
            )
            == "redirect"
        )


class TestDownloadPathHelper:
    def test_unique_download_path_avoids_clobbering_and_sanitizes(self, tmp_path: Path):
        from luvatrix_core.core.native_controls import unique_download_path

        p0 = unique_download_path("report.pdf", download_dir=tmp_path)
        assert p0 == tmp_path / "report.pdf"

        p0.write_bytes(b"first")
        p1 = unique_download_path("report.pdf", download_dir=tmp_path)
        assert p1 == tmp_path / "report (1).pdf"

        p1.write_bytes(b"second")
        p2 = unique_download_path("report.pdf", download_dir=tmp_path)
        assert p2 == tmp_path / "report (2).pdf"

        # Extensionless file
        r0 = unique_download_path("README", download_dir=tmp_path)
        assert r0 == tmp_path / "README"
        r0.write_bytes(b"x")
        assert unique_download_path("README", download_dir=tmp_path) == tmp_path / "README (1)"

        # Path traversal and weird characters stay strictly inside download_dir
        trav = unique_download_path("../../etc/passwd", download_dir=tmp_path)
        assert trav.parent == tmp_path
        assert trav.name == "passwd"

        win_trav = unique_download_path(r"..\secret\doc.txt", download_dir=tmp_path)
        assert win_trav.parent == tmp_path
        assert win_trav.name == "doc.txt"

        empty = unique_download_path("   ", download_dir=tmp_path)
        assert empty.parent == tmp_path
        assert empty.name == "download"

        dot_only = unique_download_path("...", download_dir=tmp_path)
        assert dot_only.parent == tmp_path
        assert dot_only.name == "download"


class TestUserAgentHelper:
    def test_resolve_webview_user_agent(self):
        from luvatrix_core.core.native_controls import (
            SAFARI_MACOS_USER_AGENT,
            resolve_webview_user_agent,
        )

        assert resolve_webview_user_agent(None) is None
        assert resolve_webview_user_agent("   ") is None
        assert resolve_webview_user_agent("safari") == SAFARI_MACOS_USER_AGENT
        assert "Safari/" in SAFARI_MACOS_USER_AGENT
        assert "Macintosh" in SAFARI_MACOS_USER_AGENT
        assert resolve_webview_user_agent("MyAgent/1.0") == "MyAgent/1.0"


# ---------------------------------------------------------------------------
# 2. Fake AppKit/WebKit stack for full NativeWebView bridge testing on Linux
# ---------------------------------------------------------------------------


class _FakeNSURL:
    def __init__(self, string: str, *, is_file: bool = False) -> None:
        self._string = string
        self._is_file = is_file

    @classmethod
    def URLWithString_(cls, string: str):
        return cls(str(string))

    @classmethod
    def fileURLWithPath_(cls, path: str):
        return cls(str(path), is_file=True)

    def absoluteString(self) -> str:
        return self._string

    def path(self) -> str:
        return self._string


class _FakeNSURLRequest:
    def __init__(self, url: _FakeNSURL, *, method: str = "GET", body: bytes | None = None) -> None:
        self._url = url
        self._method = method
        self._body = body

    @classmethod
    def requestWithURL_(cls, url: _FakeNSURL):
        return cls(url)

    def URL(self):
        return self._url

    def HTTPMethod(self) -> str:
        return self._method


class _FakeTargetFrame:
    def __init__(self, main: bool) -> None:
        self._main = main

    def isMainFrame(self) -> bool:
        return self._main


class _FakeNavigationAction:
    def __init__(
        self,
        url: str,
        *,
        target_frame: _FakeTargetFrame | None = None,
        has_target_frame: bool = True,
        should_download: bool = False,
        navigation_type: int = 0,
        http_method: str = "GET",
        body: bytes | None = None,
    ) -> None:
        self._request = _FakeNSURLRequest(_FakeNSURL(url), method=http_method, body=body)
        self._target_frame = target_frame
        self._has_target_frame = has_target_frame
        self._should_download = should_download
        self._navigation_type = navigation_type

    def request(self):
        return self._request

    def targetFrame(self):
        if not self._has_target_frame:
            return _FakeTargetFrame(True)
        return self._target_frame

    def shouldPerformDownload(self) -> bool:
        return self._should_download

    def navigationType(self) -> int:
        return self._navigation_type


class _FakeNSError:
    def __init__(self, code: int, domain: str = "NSURLErrorDomain", desc: str = "failed") -> None:
        self._code = code
        self._domain = domain
        self._desc = desc

    def code(self) -> int:
        return self._code

    def domain(self) -> str:
        return self._domain

    def localizedDescription(self) -> str:
        return self._desc


class _FakeNavigationResponse:
    def __init__(self, *, can_show_mime: bool) -> None:
        self._can_show = can_show_mime

    def canShowMIMEType(self) -> bool:
        return self._can_show


class _FakeDownload:
    def __init__(self) -> None:
        self.delegate = None

    def setDelegate_(self, delegate) -> None:
        self.delegate = delegate


class _FakeOpenPanelParams:
    def __init__(self, *, multi: bool = False, dirs: bool = False) -> None:
        self._multi = multi
        self._dirs = dirs

    def allowsMultipleSelection(self) -> bool:
        return self._multi

    def allowsDirectories(self) -> bool:
        return self._dirs


class _FakeNSView:
    def __init__(self) -> None:
        self.frame = None
        self.subviews: list = []
        self.hidden = False
        self.removed = False
        self.autoresizing_mask = 0
        self.bounds_width = 1280.0
        self.bounds_height = 800.0

    @classmethod
    def alloc(cls):
        return cls()

    def initWithFrame_(self, frame):
        self.frame = frame
        return self

    def setFrame_(self, frame):
        self.frame = frame

    def setAutoresizingMask_(self, mask):
        self.autoresizing_mask = int(mask)

    def addSubview_(self, view):
        self.subviews.append(view)

    def addSubview_positioned_relativeTo_(self, view, mode, relative):
        if relative is None and mode == 2:
            self.subviews.insert(0, view)
        else:
            self.subviews.append(view)

    def removeFromSuperview(self):
        self.removed = True

    def setHidden_(self, hidden):
        self.hidden = bool(hidden)

    def isHidden(self):
        return self.hidden

    def bounds(self):
        size = type("S", (), {"width": self.bounds_width, "height": self.bounds_height})()
        return type("B", (), {"size": size})()


class _FakeWKWebsiteDataStore:
    _default = object()
    _non_persistent = object()

    @classmethod
    def defaultDataStore(cls):
        return cls._default

    @classmethod
    def nonPersistentDataStore(cls):
        return cls._non_persistent


class _FakeWKWebViewConfiguration:
    def __init__(self) -> None:
        self.website_data_store = None

    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self

    def setWebsiteDataStore_(self, store):
        self.website_data_store = store


class _FakeWKWebView(_FakeNSView):
    def __init__(self) -> None:
        super().__init__()
        self.configuration = None
        self.navigation_delegate = None
        self.ui_delegate = None
        self.loaded_requests: list = []
        self.reloaded = 0
        self._can_go_back = False
        self._can_go_forward = False
        self.went_back = 0
        self.went_forward = 0
        self._url = ""
        self._title = ""
        self.back_forward_gestures = False
        self.inspectable = False
        self.custom_user_agent = None
        self.kvo_observers: list = []
        self.removed_kvo: list = []

    def initWithFrame_configuration_(self, frame, configuration):
        self.frame = frame
        self.configuration = configuration
        return self

    def setNavigationDelegate_(self, delegate):
        self.navigation_delegate = delegate

    def setUIDelegate_(self, delegate):
        self.ui_delegate = delegate

    def loadRequest_(self, request):
        self.loaded_requests.append(request)
        self._url = request.URL().absoluteString()

    def reload(self):
        self.reloaded += 1

    def canGoBack(self):
        return self._can_go_back

    def goBack(self):
        self.went_back += 1

    def canGoForward(self):
        return self._can_go_forward

    def goForward(self):
        self.went_forward += 1

    def URL(self):
        return _FakeNSURL(self._url) if self._url else None

    def title(self):
        return self._title

    def setAllowsBackForwardNavigationGestures_(self, enabled):
        self.back_forward_gestures = bool(enabled)

    def respondsToSelector_(self, selector):
        return selector == "setInspectable:"

    def setInspectable_(self, enabled):
        self.inspectable = bool(enabled)

    def setCustomUserAgent_(self, ua):
        self.custom_user_agent = ua

    def addObserver_forKeyPath_options_context_(self, observer, key_path, _options, _ctx):
        self.kvo_observers.append((observer, key_path))

    def removeObserver_forKeyPath_(self, observer, key_path):
        self.removed_kvo.append((observer, key_path))

    def fire_kvo(self, key_path: str):
        for observer, kp in list(self.kvo_observers):
            if kp == key_path:
                observer.observeValueForKeyPath_ofObject_change_context_(
                    key_path, self, {}, None
                )


class _FakeWindow:
    def __init__(self, content: _FakeNSView) -> None:
        self._content = content
        self.title = ""
        self.first_responder = None

    def isVisible(self):
        return True

    def contentView(self):
        return self._content

    def firstResponder(self):
        return self.first_responder

    def makeFirstResponder_(self, responder):
        self.first_responder = responder

    def setTitle_(self, title):
        self.title = str(title)


class _FakeWindowHandle:
    def __init__(self) -> None:
        self.content = _FakeNSView()
        self.window = _FakeWindow(self.content)


class _FakeNSObject:
    @classmethod
    def alloc(cls):
        return cls()


def _build_fake_mac_env():
    opened_urls: list[str] = []
    open_panel_state = {
        "response": 1,
        "urls": [_FakeNSURL("/tmp/a.txt", is_file=True)],
        "last_panel": None,
    }
    alert_state = {
        "response": 1000,
        "prompt_text": "typed-value",
        "alerts": [],
    }

    class _FakeWorkspace:
        @classmethod
        def sharedWorkspace(cls):
            return cls()

        def openURL_(self, url):
            opened_urls.append(url.absoluteString())
            return True

    class _FakeNSOpenPanel:
        def __init__(self) -> None:
            self.can_choose_files = False
            self.can_choose_directories = False
            self.allows_multiple = False

        @classmethod
        def openPanel(cls):
            p = cls()
            open_panel_state["last_panel"] = p
            return p

        def setCanChooseFiles_(self, v):
            self.can_choose_files = bool(v)

        def setCanChooseDirectories_(self, v):
            self.can_choose_directories = bool(v)

        def setAllowsMultipleSelection_(self, v):
            self.allows_multiple = bool(v)

        def runModal(self):
            return open_panel_state["response"]

        def URLs(self):
            return list(open_panel_state["urls"])

    class _FakeNSTextField(_FakeNSView):
        def __init__(self) -> None:
            super().__init__()
            self._val = ""

        def setStringValue_(self, value):
            self._val = str(value)

        def stringValue(self):
            return self._val

    class _FakeNSAlert:
        def __init__(self) -> None:
            self.message = ""
            self.buttons: list[str] = []
            self.accessory = None
            alert_state["alerts"].append(self)

        @classmethod
        def alloc(cls):
            return cls()

        def init(self):
            return self

        def setMessageText_(self, msg):
            self.message = str(msg)

        def addButtonWithTitle_(self, title):
            self.buttons.append(str(title))

        def setAccessoryView_(self, view):
            self.accessory = view

        def runModal(self):
            if self.accessory is not None and alert_state["prompt_text"] is not None:
                self.accessory.setStringValue_(alert_state["prompt_text"])
            return alert_state["response"]

    class _FakeNSEvent:
        monitors: list = []
        removed: list = []

        @classmethod
        def addLocalMonitorForEventsMatchingMask_handler_(cls, mask, handler):
            cls.monitors.append((mask, handler))
            return ("monitor", len(cls.monitors))

        @classmethod
        def removeMonitor_(cls, token):
            cls.removed.append(token)

    fake_appkit = type(
        "AppKit",
        (),
        {
            "NSTextField": _FakeNSTextField,
            "NSSecureTextField": _FakeNSTextField,
            "NSMakeRect": lambda x, y, w, h: (x, y, w, h),
            "NSView": _FakeNSView,
            "NSEvent": _FakeNSEvent,
            "NSLeftMouseDownMask": 2,
            "NSWindowBelow": 2,
            "NSViewWidthSizable": 2,
            "NSViewHeightSizable": 16,
            "NSWorkspace": _FakeWorkspace,
            "NSOpenPanel": _FakeNSOpenPanel,
            "NSModalResponseOK": 1,
            "NSAlert": _FakeNSAlert,
            "NSAlertFirstButtonReturn": 1000,
        },
    )
    fake_webkit = type(
        "WebKit",
        (),
        {
            "WKWebView": _FakeWKWebView,
            "WKWebViewConfiguration": _FakeWKWebViewConfiguration,
            "WKWebsiteDataStore": _FakeWKWebsiteDataStore,
        },
    )
    fake_foundation = type(
        "Foundation",
        (),
        {
            "NSObject": _FakeNSObject,
            "NSURL": _FakeNSURL,
            "NSURLRequest": _FakeNSURLRequest,
        },
    )
    fake_objc = type(
        "objc",
        (),
        {"lookUpClass": staticmethod(lambda name: (_ for _ in ()).throw(LookupError(name)))},
    )
    return (
        {
            "AppKit": fake_appkit,
            "WebKit": fake_webkit,
            "Foundation": fake_foundation,
            "objc": fake_objc,
        },
        opened_urls,
        open_panel_state,
        alert_state,
    )


class TestProductionNativeWebView:
    def setup_method(self):
        import luvatrix_core.platform.macos.native_controls as mac_native

        self._mac = mac_native
        self._mac._AppKitWebView._DELEGATE_CLASS = None
        self._patchers = []

    def teardown_method(self):
        for p in self._patchers:
            p.stop()
        self._mac._AppKitWebView._DELEGATE_CLASS = None
        unregister_native_control_bridge()

    def _make_bridge(self):
        modules, opened_urls, open_panel_state, alert_state = _build_fake_mac_env()
        patcher = patch.dict("sys.modules", modules)
        patcher.start()
        self._patchers.append(patcher)
        handle = _FakeWindowHandle()
        bridge = self._mac.AppKitNativeControlBridge(handle, logical_extent=(1280.0, 800.0))
        return bridge, handle, opened_urls, open_panel_state, alert_state

    def test_positional_and_full_contract_and_persistence(self):
        from luvatrix_core.core.native_controls import SAFARI_MACOS_USER_AGENT

        bridge, handle, *_ = self._make_bridge()
        view = bridge.create_web_view(
            0.0,
            0.0,
            1280.0,
            800.0,
            "https://alec.drive-research.nomic.ai/assistant",
            persistent=True,
            in_app_hosts=("alec.drive-research.nomic.ai", "*.workos.com"),
            open_external_links=True,
            allow_file_uploads=True,
            allow_downloads=True,
            allow_back_forward_gestures=True,
            custom_user_agent="safari",
            inspectable=True,
            fill_window=True,
        )

        wk = view.ns_web_view
        assert wk.configuration is not None
        assert wk.configuration.website_data_store is _FakeWKWebsiteDataStore._default
        assert wk.back_forward_gestures is True
        assert wk.inspectable is True
        assert wk.custom_user_agent == SAFARI_MACOS_USER_AGENT
        assert wk.autoresizing_mask == (2 | 16)
        assert handle.window.first_responder is wk
        assert view.current_url() == "https://alec.drive-research.nomic.ai/assistant"

        # Navigation & history methods
        view.navigate("https://alec.drive-research.nomic.ai/chat/1")
        assert view.current_url() == "https://alec.drive-research.nomic.ai/chat/1"
        view.reload()
        assert wk.reloaded == 1
        assert view.can_go_back() is False
        assert view.can_go_forward() is False
        wk._can_go_back = True
        wk._can_go_forward = True
        assert view.can_go_back() is True
        assert view.can_go_forward() is True
        view.go_back()
        view.go_forward()
        assert wk.went_back == 1
        assert wk.went_forward == 1

        # Non-persistent data store
        ephemeral = bridge.create_web_view(
            0.0, 0.0, 400.0, 300.0, "https://example.com", persistent=False
        )
        assert (
            ephemeral.ns_web_view.configuration.website_data_store
            is _FakeWKWebsiteDataStore._non_persistent
        )

    def test_navigation_host_routing_and_ui_delegate_create_webview(self):
        bridge, _, opened_urls, *_ = self._make_bridge()
        view = bridge.create_web_view(
            0,
            0,
            1280,
            800,
            "https://alec.drive-research.nomic.ai/assistant",
            in_app_hosts=("alec.drive-research.nomic.ai", "*.workos.com"),
            open_external_links=True,
        )
        delegate = view.ns_web_view.navigation_delegate
        assert view.ns_web_view.ui_delegate is delegate

        # In-app main-frame navigation is allowed
        policies: list[int] = []
        delegate.webView_decidePolicyForNavigationAction_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationAction("https://sso.workos.com/login", target_frame=_FakeTargetFrame(True)),
            policies.append,
        )
        assert policies == [1]
        assert opened_urls == []

        # External main-frame navigation cancels in WebView and opens default macOS browser
        policies.clear()
        delegate.webView_decidePolicyForNavigationAction_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationAction("https://example.org/docs", target_frame=_FakeTargetFrame(True)),
            policies.append,
        )
        assert policies == [0]
        assert opened_urls == ["https://example.org/docs"]

        # Subframe (iframe) third-party URL stays allowed without popping Safari
        policies.clear()
        opened_urls.clear()
        delegate.webView_decidePolicyForNavigationAction_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationAction("https://challenges.cloudflare.com/turnstile", target_frame=_FakeTargetFrame(False)),
            policies.append,
        )
        assert policies == [1]
        assert opened_urls == []

        # window.open / target="_blank" to in-app host loads in SAME WebView and returns None
        res = delegate.webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(
            view.ns_web_view,
            None,
            _FakeNavigationAction("https://auth.workos.com/sso", target_frame=None),
            None,
        )
        assert res is None
        assert view.current_url() == "https://auth.workos.com/sso"

        # window.open / target="_blank" to external host opens in default browser and returns None
        res2 = delegate.webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(
            view.ns_web_view,
            None,
            _FakeNavigationAction("https://nomic.ai/blog", target_frame=None),
            None,
        )
        assert res2 is None
        assert opened_urls == ["https://nomic.ai/blog"]

    def test_oauth_redirect_and_post_stay_in_app_and_preserve_request(self, capsys, monkeypatch):
        bridge, _, opened_urls, *_ = self._make_bridge()
        redirects: list[str] = []
        view = bridge.create_web_view(
            0,
            0,
            1280,
            800,
            "https://alec.drive-research.nomic.ai/assistant",
            redirect_prefix="https://alec.drive-research.nomic.ai/oauth/done",
            on_redirect=redirects.append,
            in_app_hosts=("alec.drive-research.nomic.ai", "*.workos.com", "*.google.com"),
            open_external_links=True,
        )
        delegate = view.ns_web_view.navigation_delegate

        # 1. WKNavigationTypeOther (-1) post-2FA redirect to accounts.youtube.com/accounts/SetSID
        # MUST stay in-app (policy=1) and NOT pop NSWorkspace!
        policies: list[int] = []
        delegate.webView_decidePolicyForNavigationAction_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationAction(
                "https://accounts.youtube.com/accounts/SetSID?ssdc=1&sidt=supersecret",
                target_frame=_FakeTargetFrame(True),
                navigation_type=-1,
                http_method="GET",
            ),
            policies.append,
        )
        assert policies == [1]
        assert opened_urls == []

        # 2. WKNavigationTypeFormSubmitted (1) POST to a non-allowlisted host MUST stay in-app.
        policies.clear()
        delegate.webView_decidePolicyForNavigationAction_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationAction(
                "https://oauth2.googleapis.com/callback",
                target_frame=_FakeTargetFrame(True),
                navigation_type=1,
                http_method="POST",
                body=b"state=abc&code=def",
            ),
            policies.append,
        )
        assert policies == [1]
        assert opened_urls == []

        # 3. User-clicked GET link (WKNavigationTypeLinkActivated=0) to external host still opens externally.
        policies.clear()
        delegate.webView_decidePolicyForNavigationAction_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationAction(
                "https://example.org/external-article",
                target_frame=_FakeTargetFrame(True),
                navigation_type=0,
                http_method="GET",
            ),
            policies.append,
        )
        assert policies == [0]
        assert opened_urls == ["https://example.org/external-article"]

        # 4. redirect_prefix capture STILL wins even on WKNavigationTypeOther (-1).
        policies.clear()
        delegate.webView_decidePolicyForNavigationAction_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationAction(
                "https://alec.drive-research.nomic.ai/oauth/done?code=ok",
                target_frame=_FakeTargetFrame(True),
                navigation_type=-1,
                http_method="GET",
            ),
            policies.append,
        )
        assert policies == [0]
        assert redirects == ["https://alec.drive-research.nomic.ai/oauth/done?code=ok"]

        # 5. createWebViewWithConfiguration preserves exact action.request() on POST / in-app hops.
        opened_urls.clear()
        post_action = _FakeNavigationAction(
            "https://sso.external-idp.example/acs",
            target_frame=None,
            navigation_type=1,
            http_method="POST",
            body=b"SAMLResponse=xyz",
        )
        res = delegate.webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(
            view.ns_web_view,
            None,
            post_action,
            None,
        )
        assert res is None
        assert opened_urls == []
        assert view.ns_web_view.loaded_requests[-1] is post_action.request()
        assert view.ns_web_view.loaded_requests[-1].HTTPMethod() == "POST"

        # 6. Debug logging under LUVATRIX_WEBVIEW_DEBUG=1 logs scheme/host/path/decision WITHOUT query strings.
        monkeypatch.setenv("LUVATRIX_WEBVIEW_DEBUG", "1")
        policies.clear()
        delegate.webView_decidePolicyForNavigationAction_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationAction(
                "https://accounts.youtube.com/accounts/SetSID?sidt=TOP_SECRET_TOKEN_999#frag",
                target_frame=_FakeTargetFrame(True),
                navigation_type=-1,
                http_method="GET",
            ),
            policies.append,
        )
        err_out = capsys.readouterr().err
        assert "accounts.youtube.com/accounts/SetSID" in err_out
        assert "TOP_SECRET_TOKEN_999" not in err_out
        assert "frag" not in err_out

    def test_navigation_failure_delegates_ignore_cancelled_and_log_real_errors(self, capsys):
        bridge, *_ = self._make_bridge()
        view = bridge.create_web_view(
            0, 0, 800, 600, "https://accounts.google.com/signin?secret_token=DO_NOT_LOG"
        )
        capsys.readouterr()  # Drain bridge setup log before checking failure handlers.
        delegate = view.ns_web_view.navigation_delegate

        # NSURLErrorCancelled (-999) is normal during redirects/external handoffs -> silent.
        delegate.webView_didFailProvisionalNavigation_withError_(
            view.ns_web_view, None, _FakeNSError(-999, "NSURLErrorDomain", "cancelled")
        )
        delegate.webView_didFailNavigation_withError_(
            view.ns_web_view, None, _FakeNSError(-999, "NSURLErrorDomain", "cancelled")
        )
        assert capsys.readouterr().err == ""

        # Non-cancelled errors log concisely WITHOUT query strings.
        delegate.webView_didFailProvisionalNavigation_withError_(
            view.ns_web_view, None, _FakeNSError(-1003, "NSURLErrorDomain", "Cannot find host")
        )
        delegate.webView_didFailNavigation_withError_(
            view.ns_web_view, None, _FakeNSError(-1001, "NSURLErrorDomain", "Timed out")
        )
        err_out = capsys.readouterr().err
        assert "-1003" in err_out
        assert "-1001" in err_out
        assert "accounts.google.com/signin" in err_out
        assert "DO_NOT_LOG" not in err_out

    def test_ui_delegate_open_panel_and_js_dialogs(self):
        bridge, _, _, open_panel_state, alert_state = self._make_bridge()
        view = bridge.create_web_view(
            0, 0, 800, 600, "https://example.com", allow_file_uploads=True
        )
        delegate = view.ns_web_view.ui_delegate

        # File upload panel OK
        selected: list = []
        delegate.webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
            view.ns_web_view,
            _FakeOpenPanelParams(multi=True, dirs=True),
            None,
            selected.append,
        )
        assert len(selected) == 1
        assert len(selected[0]) == 1
        assert open_panel_state["last_panel"].allows_multiple is True
        assert open_panel_state["last_panel"].can_choose_directories is True

        # File upload panel Cancel
        open_panel_state["response"] = 0
        selected.clear()
        delegate.webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
            view.ns_web_view,
            _FakeOpenPanelParams(multi=False, dirs=False),
            None,
            selected.append,
        )
        assert selected == [None]

        # Disallowed file uploads return None immediately without modal
        open_panel_state["last_panel"] = None
        view_no_upload = bridge.create_web_view(
            0, 0, 800, 600, "https://example.com", allow_file_uploads=False
        )
        selected.clear()
        view_no_upload.ns_web_view.ui_delegate.webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
            view_no_upload.ns_web_view,
            _FakeOpenPanelParams(),
            None,
            selected.append,
        )
        assert selected == [None]
        assert open_panel_state["last_panel"] is None

        # JS alert
        alert_done: list[bool] = []
        delegate.webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_(
            view.ns_web_view, "Saved!", None, lambda: alert_done.append(True)
        )
        assert alert_done == [True]
        assert alert_state["alerts"][-1].message == "Saved!"

        # JS confirm (OK -> True, Cancel -> False)
        confirm_res: list[bool] = []
        alert_state["response"] = 1000
        delegate.webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_(
            view.ns_web_view, "Delete chat?", None, confirm_res.append
        )
        alert_state["response"] = 1001
        delegate.webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_(
            view.ns_web_view, "Delete chat?", None, confirm_res.append
        )
        assert confirm_res == [True, False]

        # JS prompt (OK -> input text, Cancel -> None)
        prompt_res: list = []
        alert_state["response"] = 1000
        alert_state["prompt_text"] = "Renamed"
        delegate.webView_runJavaScriptTextInputPanelWithPrompt_defaultText_initiatedByFrame_completionHandler_(
            view.ns_web_view, "Title?", "Default", None, prompt_res.append
        )
        alert_state["response"] = 1001
        delegate.webView_runJavaScriptTextInputPanelWithPrompt_defaultText_initiatedByFrame_completionHandler_(
            view.ns_web_view, "Title?", "Default", None, prompt_res.append
        )
        assert prompt_res == ["Renamed", None]

    def test_downloads_response_policy_and_unique_destination(self, tmp_path: Path, monkeypatch):
        bridge, *_ = self._make_bridge()
        downloads_dir = tmp_path / "Downloads"
        downloads_dir.mkdir()
        (downloads_dir / "export.csv").write_text("existing", encoding="utf-8")
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

        view = bridge.create_web_view(
            0, 0, 800, 600, "https://example.com", allow_downloads=True
        )
        delegate = view.ns_web_view.navigation_delegate

        # Unrenderable MIME type becomes a download (policy 2)
        resp_policies: list[int] = []
        delegate.webView_decidePolicyForNavigationResponse_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationResponse(can_show_mime=False),
            resp_policies.append,
        )
        assert resp_policies == [2]

        # Renderable MIME type stays allowed (policy 1)
        resp_policies.clear()
        delegate.webView_decidePolicyForNavigationResponse_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationResponse(can_show_mime=True),
            resp_policies.append,
        )
        assert resp_policies == [1]

        # Action with shouldPerformDownload=True becomes download (policy 2)
        act_policies: list[int] = []
        delegate.webView_decidePolicyForNavigationAction_decisionHandler_(
            view.ns_web_view,
            _FakeNavigationAction(
                "https://example.com/export.csv",
                target_frame=_FakeTargetFrame(True),
                should_download=True,
            ),
            act_policies.append,
        )
        assert act_policies == [2]

        # Delegate attachment & non-clobbering destination URL
        dl = _FakeDownload()
        delegate.webView_navigationResponse_didBecomeDownload_(view.ns_web_view, None, dl)
        assert dl.delegate is delegate

        dests: list[_FakeNSURL] = []
        delegate.download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(
            dl, None, "export.csv", dests.append
        )
        assert len(dests) == 1
        assert dests[0].path() == str(downloads_dir / "export (1).csv")

    def test_title_url_callbacks_fill_window_resize_and_window_title(self):
        bridge, handle, *_ = self._make_bridge()
        urls: list[str] = []
        titles: list[str] = []
        view = bridge.create_web_view(
            0,
            0,
            1280,
            800,
            "https://alec.drive-research.nomic.ai/assistant",
            on_url_change=urls.append,
            on_title_change=titles.append,
            fill_window=True,
        )
        wk = view.ns_web_view
        delegate = wk.navigation_delegate

        wk._url = "https://alec.drive-research.nomic.ai/assistant/chat/42"
        delegate.webView_didCommitNavigation_(wk, None)
        wk._title = "Nomic Drive — Q4 Analysis"
        delegate.webView_didFinishNavigation_(wk, None)
        # Duplicate didFinish with same URL/title should not spam callbacks
        delegate.webView_didFinishNavigation_(wk, None)
        assert urls == ["https://alec.drive-research.nomic.ai/assistant/chat/42"]
        assert titles == ["Nomic Drive — Q4 Analysis"]

        # KVO title update fires too
        wk._title = "New Chat"
        wk.fire_kvo("title")
        assert titles == ["Nomic Drive — Q4 Analysis", "New Chat"]

        # Window resize updates bridge logical extent and re-lays out fill_window webview
        handle.content.bounds_width = 1600.0
        handle.content.bounds_height = 1000.0
        bridge.set_logical_extent(1600.0, 1000.0)
        assert view.frame == (0.0, 0.0, 1600.0, 1000.0)
        assert wk.frame == (0.0, 0.0, 1600.0, 1000.0)

        # Window title sync via bridge
        bridge.set_window_title("Nomic Drive — New Chat")
        assert handle.window.title == "Nomic Drive — New Chat"

        # Shortcuts helper routes Cmd+R, Cmd+[, Cmd+]
        assert bridge.handle_web_view_shortcut("r", cmd=True) is True
        assert bridge.handle_web_view_shortcut("[", cmd=True) is True
        assert bridge.handle_web_view_shortcut("]", cmd=True) is True
        assert wk.reloaded == 1
        assert wk.went_back == 1
        assert wk.went_forward == 1

        # Destroy cleans up KVO observers and UI delegate
        view.destroy()
        assert wk.ui_delegate is None
        removed_keys = {kp for _, kp in wk.removed_kvo}
        assert {"canGoBack", "title", "URL"}.issubset(removed_keys)

    def test_null_bridge_supports_extended_webview_contract_and_window_title(self):
        bridge = NullNativeControlBridge()
        view = bridge.create_web_view(
            0.0,
            0.0,
            1024.0,
            768.0,
            "https://example.com",
            persistent=False,
            in_app_hosts=("example.com",),
            fill_window=True,
        )
        assert view.current_url() == "https://example.com"
        view.navigate("https://example.com/next")
        assert view.current_url() == "https://example.com/next"
        view.reload()
        assert view.can_go_back() is False
        assert view.can_go_forward() is False
        view.go_back()
        view.go_forward()
        bridge.set_window_title("Test Title")
        bridge.set_logical_extent(1440.0, 900.0)
        view.destroy()
        assert view.destroyed is True


class TestMacOSViewMenuShortcuts:
    def test_view_menu_installs_reload_back_forward_shortcuts(self):
        from luvatrix_core.platform.macos import window_system

        class _Item:
            @classmethod
            def alloc(cls):
                return cls()

            def initWithTitle_action_keyEquivalent_(self, title, action, key):
                self.title = title
                self.action = action
                self.key = key
                self.target = None
                self.enabled = True
                self.submenu = None
                return self

            def setEnabled_(self, v):
                self.enabled = v

        class _Menu:
            @classmethod
            def alloc(cls):
                return cls()

            def initWithTitle_(self, title):
                self.title = title
                self.items = []
                return self

            def addItem_(self, item):
                self.items.append(item)

            def setSubmenu_forItem_(self, menu, item):
                item.submenu = menu

        class _App:
            def setMainMenu_(self, menu):
                self.main_menu = menu

        app = _App()
        fake_appkit = type("AppKit", (), {"NSMenu": _Menu, "NSMenuItem": _Item})
        with patch.dict("sys.modules", {"AppKit": fake_appkit}):
            window_system.AppKitWindowSystem()._install_main_menu(app=app, menu_config=None)

        view_item = next(i for i in app.main_menu.items if i.title == "View")
        entries = [(i.title, i.action, i.key) for i in view_item.submenu.items]
        assert ("Reload", "reload:", "r") in entries
        assert ("Back", "goBack:", "[") in entries
        assert ("Forward", "goForward:", "]") in entries
        for item in view_item.submenu.items:
            assert item.target is None
            assert item.enabled is True


# ---------------------------------------------------------------------------
# 3. [display] Config, Titlebar Forwarding, and Live Window Resize
# ---------------------------------------------------------------------------


class TestDisplayConfigAndTitlebarForwarding:
    def test_manifest_parses_display_width_height_and_resizable(self, tmp_path: Path):
        (tmp_path / "app.toml").write_text(
            "\n".join(
                [
                    'app_id = "ai.nomic.drive-assistant"',
                    'protocol_version = "3"',
                    'entrypoint = "app_main:create"',
                    "[display]",
                    "width = 1280",
                    "height = 840",
                    "resizable = true",
                    'title = "Nomic Drive Assistant"',
                    "[install]",
                    'titlebar_style = "hidden_inset"',
                ]
            ),
            encoding="utf-8",
        )
        (tmp_path / "app_main.py").write_text("def create(): return object()\n", encoding="utf-8")

        runtime = AppRuntime(
            matrix=WindowMatrix(1, 1),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        )
        manifest = runtime.load_manifest(tmp_path)
        assert manifest.display_width == 1280
        assert manifest.display_height == 840
        assert manifest.display_resizable is True
        assert manifest.install.titlebar_style == "hidden_inset"

        # Existing 5-tuple helper stays backward-compatible
        native_w, native_h, _, title, _ = read_app_display_config(tmp_path)
        assert native_w is None
        assert native_h is None
        assert title == "Nomic Drive Assistant"

    def test_resolve_display_window_plan_preserves_defaults_and_honors_resizable(self):
        from main import _resolve_display_window_plan

        # Native dims without resizable -> preserves non-resizable default
        w, h, lw, lh, resizable = _resolve_display_window_plan(
            render="macos-metal",
            cli_width=None,
            cli_height=None,
            lock_window_size=False,
            display_width=None,
            display_height=None,
            native_width=320,
            native_height=180,
            display_resizable=None,
            screen_size=(2560, 1440),
        )
        assert resizable is False
        assert (lw, lh) == (320, 180)
        assert w >= 320 and h >= 180

        # Native dims WITH resizable = true -> resizable window
        w2, h2, lw2, lh2, resizable2 = _resolve_display_window_plan(
            render="macos-metal",
            cli_width=None,
            cli_height=None,
            lock_window_size=False,
            display_width=None,
            display_height=None,
            native_width=1280,
            native_height=800,
            display_resizable=True,
            screen_size=(2560, 1440),
        )
        assert resizable2 is True
        assert (w2, h2, lw2, lh2) == (1280, 800, 1280, 800)

        # width/height in [display] -> resizable by default
        w3, h3, lw3, lh3, resizable3 = _resolve_display_window_plan(
            render="macos-metal",
            cli_width=None,
            cli_height=None,
            lock_window_size=False,
            display_width=1360,
            display_height=880,
            native_width=None,
            native_height=None,
            display_resizable=None,
            screen_size=(2560, 1440),
        )
        assert resizable3 is True
        assert (w3, h3, lw3, lh3) == (1360, 880, 1360, 880)

        # --lock-window-size overrides resizable=true
        _, _, _, _, resizable4 = _resolve_display_window_plan(
            render="macos-metal",
            cli_width=None,
            cli_height=None,
            lock_window_size=True,
            display_width=1280,
            display_height=800,
            native_width=None,
            native_height=None,
            display_resizable=True,
            screen_size=(2560, 1440),
        )
        assert resizable4 is False

    def test_main_forwards_manifest_titlebar_style_and_resizable_to_scene_backend(self, tmp_path: Path):
        from main import main

        (tmp_path / "app.toml").write_text(
            "\n".join(
                [
                    'app_id = "test.titlebar"',
                    'protocol_version = "3"',
                    'entrypoint = "app_main:create"',
                    "[display]",
                    "width = 1200",
                    "height = 760",
                    "resizable = true",
                    "[render]",
                    'preferred = "scene"',
                    "[install]",
                    'titlebar_style = "hidden_inset"',
                ]
            ),
            encoding="utf-8",
        )
        (tmp_path / "app_main.py").write_text(
            "class A:\n"
            "    def init(self, ctx): pass\n"
            "    def loop(self, ctx, dt): pass\n"
            "    def stop(self, ctx): pass\n"
            "def create(): return A()\n",
            encoding="utf-8",
        )

        captured_backend_kwargs: dict[str, object] = {}
        captured_target_kwargs: dict[str, object] = {}

        class _FakeSceneBackend:
            def __init__(self, **kwargs):
                captured_backend_kwargs.update(kwargs)
                self._window_handle = None

        class _FakeSceneTarget:
            def __init__(self, **kwargs):
                captured_target_kwargs.update(kwargs)

        class _FakeRuntime:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def run_app(self, app_dir, **kwargs):
                return types.SimpleNamespace(
                    ticks_run=1,
                    frames_presented=0,
                    stopped_by_target_close=False,
                    stopped_by_energy_safety=False,
                )

        fake_mst = types.ModuleType("luvatrix_core.platform.macos.metal_scene_target")
        fake_mst.MacOSMetalSceneBackend = _FakeSceneBackend
        fake_mst.MacOSMetalSceneTarget = _FakeSceneTarget

        manifest = AppRuntime(
            matrix=WindowMatrix(1, 1),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        ).load_manifest(tmp_path)
        fake_validation = types.SimpleNamespace(
            manifest=manifest,
            target_platform="macos",
            resolved_variant=types.SimpleNamespace(variant_id="default"),
            required_extras=(),
        )

        with (
            patch.object(
                sys,
                "argv",
                ["luvatrix", "run-app", str(tmp_path), "--render", "macos-metal", "--ticks", "1"],
            ),
            patch("main.validate_app_install", return_value=fake_validation),
            patch("main.UnifiedRuntime", _FakeRuntime),
            patch.dict(sys.modules, {"luvatrix_core.platform.macos.metal_scene_target": fake_mst}),
        ):
            main()

        assert captured_backend_kwargs["titlebar_style"] == "hidden_inset"
        assert captured_backend_kwargs["resizable"] is True
        assert captured_target_kwargs["width"] == 1200
        assert captured_target_kwargs["height"] == 760

    def test_metal_scene_backend_forwards_titlebar_style_to_window_system(self):
        from luvatrix_core.platform.macos.metal_scene_target import MacOSMetalSceneBackend
        from luvatrix_core.platform.macos.window_system import MacOSWindowHandle

        created: dict[str, object] = {}

        class _FakeLayer:
            def setDevice_(self, _d): pass
            def setPixelFormat_(self, _f): pass
            def setFramebufferOnly_(self, _b): pass
            def pixelFormat(self): return 80

        class _FakeWin:
            def backingScaleFactor(self): return 2.0

        class _FakeWS:
            def create_window(self, width, height, title, **kwargs):
                created.update({"width": width, "height": height, "title": title, **kwargs})
                return MacOSWindowHandle(window=_FakeWin(), layer=_FakeLayer())

        class _FakeDevice:
            def newCommandQueue(self): return object()
            def newSamplerStateWithDescriptor_(self, _d): return object()

        fake_metal = types.SimpleNamespace(
            MTLCreateSystemDefaultDevice=lambda: _FakeDevice(),
            MTLSamplerDescriptor=type(
                "D", (), {"alloc": classmethod(lambda cls: cls()), "init": lambda self: self,
                          "setMinFilter_": lambda self, v: None, "setMagFilter_": lambda self, v: None}
            ),
        )
        fake_vsync = types.ModuleType("luvatrix_core.platform.macos.vsync")
        fake_vsync.MacOSDisplayLinkVsync = type(
            "V", (), {"start": lambda self, *a, **k: False}
        )

        backend = MacOSMetalSceneBackend(
            window_system=_FakeWS(),
            resizable=True,
            titlebar_style="hidden_inset",
        )
        with (
            patch.dict(
                sys.modules,
                {"Metal": fake_metal, "luvatrix_core.platform.macos.vsync": fake_vsync},
            ),
            patch(
                "luvatrix_core.platform.macos.metal_scene_target._compile_pipeline",
                return_value=object(),
            ),
        ):
            backend.initialize(1280, 800, "Drive")

        assert created["titlebar_style"] == "hidden_inset"
        assert created["lock_window_size"] is False


class TestLiveWindowResizePropagation:
    def teardown_method(self):
        unregister_native_control_bridge()

    def test_live_resize_updates_ctx_bridge_hdi_and_invalidates_app(self, tmp_path: Path):
        (tmp_path / "app.toml").write_text(
            'app_id = "test.resize"\n'
            'protocol_version = "3"\n'
            'entrypoint = "app_main:create"\n'
            'required_capabilities = ["window.write"]\n',
            encoding="utf-8",
        )
        (tmp_path / "app_main.py").write_text(
            textwrap.dedent(
                """
                from luvatrix.app import App

                class ResizeApp(App):
                    def setup(self):
                        self.set_continuous_render(False)
                        self.seen_sizes = []
                        self.render_count = 0

                    def update(self, dt):
                        self.seen_sizes.append((self.ctx.logical_width_px, self.ctx.logical_height_px))

                    def render(self):
                        self.render_count += 1

                def create():
                    return ResizeApp()
                """
            ),
            encoding="utf-8",
        )

        class _FakeResizableBridge(NullNativeControlBridge):
            def __init__(self) -> None:
                self.extents: list[tuple[float, float]] = []

            @property
            def available(self) -> bool:
                return True

            def set_logical_extent(self, width: float, height: float) -> None:
                self.extents.append((width, height))

        class _ResizableTarget(RenderTarget):
            def __init__(self) -> None:
                self.resizable = True
                self._size = (800.0, 600.0)
                self._pumps = 0
                self.updated_sizes: list[tuple[float, float]] = []

            def start(self) -> None:
                return

            def present_frame(self, frame: DisplayFrame) -> None:
                return

            def stop(self) -> None:
                return

            def pump_events(self) -> None:
                self._pumps += 1
                if self._pumps == 2:
                    self._size = (1440.0, 900.0)

            def should_close(self) -> bool:
                return False

            def content_size(self) -> tuple[float, float]:
                return self._size

            def update_size(self, width: float, height: float) -> None:
                self.updated_sizes.append((width, height))

        bridge = _FakeResizableBridge()
        register_native_control_bridge(bridge)

        hdi = HDIThread(
            source=_NoopHDISource(),
            background_poll=False,
            target_extent_provider=lambda: (800.0, 600.0),
        )
        target = _ResizableTarget()
        runtime = UnifiedRuntime(
            matrix=WindowMatrix(height=1, width=1),
            target=target,
            hdi=hdi,
            sensor_manager=SensorManagerThread(providers={}),
            logical_width_px=800.0,
            logical_height_px=600.0,
        )

        # Capture the lifecycle via runtime hook
        created_apps: list[App] = []
        orig_load = runtime._app_runtime.load_lifecycle

        def _capture_load(*a, **k):
            app = orig_load(*a, **k)
            created_apps.append(app)
            return app

        runtime._app_runtime.load_lifecycle = _capture_load  # type: ignore[method-assign]
        runtime.run_app(tmp_path, max_ticks=3, target_fps=1000)

        app = created_apps[0]
        assert app.seen_sizes[0] == (800.0, 600.0)
        assert app.seen_sizes[1] == (1440.0, 900.0)
        assert app.seen_sizes[2] == (1440.0, 900.0)
        # Render ran on tick 1 (initial) AND tick 2 (invalidated by resize), NOT tick 3!
        assert app.render_count == 2
        assert bridge.extents == [(1440.0, 900.0)]
        assert target.updated_sizes == [(1440.0, 900.0)]
        assert hdi._target_extent_provider() == (1440.0, 900.0)


# ---------------------------------------------------------------------------
# 4. Idle CPU Fix when set_continuous_render(False) at >=90 Hz
# ---------------------------------------------------------------------------


class TestIdleCpuPrecisionSpinFix:
    def test_frame_rate_controller_skips_spin_when_allow_precision_spin_false(self):
        rate = FrameRateController(target_fps=120)
        clock_now = [10.001]
        sleep_calls: list[float] = []

        def fake_sleep(duration: float) -> None:
            sleep_calls.append(duration)
            clock_now[0] += duration

        rate.wait_for_next_tick(
            loop_started_at=10.0,
            loop_finished_at=10.001,
            allow_precision_spin=False,
            clock=lambda: clock_now[0],
            sleep_fn=fake_sleep,
        )
        # Exactly one coarse OS sleep, zero 0.0 yield spins.
        assert len(sleep_calls) == 1
        assert sleep_calls[0] == pytest.approx(rate.target_dt - 0.001, rel=1e-4)

    def test_unified_runtime_disables_precision_spin_when_idle_non_continuous(self, tmp_path: Path):
        (tmp_path / "app.toml").write_text(
            'app_id = "test.idle-cpu"\n'
            'protocol_version = "3"\n'
            'entrypoint = "app_main:create"\n'
            'required_capabilities = ["window.write"]\n',
            encoding="utf-8",
        )
        (tmp_path / "app_main.py").write_text(
            textwrap.dedent(
                """
                from luvatrix.app import App

                class IdleApp(App):
                    def setup(self):
                        self.set_continuous_render(False)

                    def render(self):
                        with self.scene_frame(clear=(10, 10, 10, 255)) as f:
                            f.rect(x=0, y=0, width=10, height=10, color=(255, 255, 255, 255))

                def create():
                    return IdleApp()
                """
            ),
            encoding="utf-8",
        )

        class _NoopTarget(RenderTarget):
            def start(self) -> None: pass
            def present_frame(self, frame: DisplayFrame) -> None: pass
            def stop(self) -> None: pass
            def pump_events(self) -> None: pass
            def should_close(self) -> bool: return False

        class _NoopSceneTarget:
            def start(self) -> None: pass
            def present_scene(self, frame, target_present_time=None) -> None: pass
            def stop(self) -> None: pass
            def pump_events(self) -> None: pass
            def should_close(self) -> bool: return False

        spin_flags: list[bool] = []
        orig_wait = FrameRateController.wait_for_next_tick

        def _spy_wait(self, *args, **kwargs):
            spin_flags.append(bool(kwargs.get("allow_precision_spin", True)))
            return 0.0

        runtime = UnifiedRuntime(
            matrix=WindowMatrix(height=1, width=1),
            target=_NoopTarget(),
            scene_target=_NoopSceneTarget(),  # type: ignore[arg-type]
            hdi=HDIThread(source=_NoopHDISource(), background_poll=False),
            sensor_manager=SensorManagerThread(providers={}),
        )

        with patch.object(FrameRateController, "wait_for_next_tick", _spy_wait):
            runtime.run_app(tmp_path, max_ticks=4, target_fps=120)

        # Tick 1 submitted a scene frame -> allow_precision_spin=True.
        # Ticks 2, 3, 4 were idle with continuous_render=False -> allow_precision_spin=False.
        assert spin_flags == [True, False, False, False]
        _ = orig_wait


# ---------------------------------------------------------------------------
# 5. Lazy-Import Isolation
# ---------------------------------------------------------------------------


class TestWebViewShellLazyImportIsolation:
    def test_public_and_native_control_imports_stay_lazy(self):
        script = textwrap.dedent(
            """
            import json
            import sys

            from luvatrix.app import App, NativeWebView, native_controls
            from luvatrix_core.core.native_controls import (
                classify_webview_navigation,
                host_matches_pattern,
                unique_download_path,
                resolve_webview_user_agent,
            )
            import luvatrix_core.platform.macos.native_controls as mac_native

            assert classify_webview_navigation("https://a.com", in_app_hosts=("a.com",)) == "allow"
            assert host_matches_pattern("x.workos.com", "*.workos.com") is True
            assert resolve_webview_user_agent("safari") is not None
            assert hasattr(mac_native, "AppKitNativeControlBridge")

            print(json.dumps({"modules": sorted(sys.modules)}))
            """
        )
        repo_root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
        loaded = json.loads(proc.stdout)["modules"]
        for forbidden in ("torch", "AppKit", "WebKit", "Foundation", "Quartz", "Metal"):
            assert not any(
                m == forbidden or m.startswith(f"{forbidden}.") for m in loaded
            ), f"unexpected eager import: {forbidden}"
