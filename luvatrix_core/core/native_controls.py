"""Native controls: host-platform UI widgets embedded in a luvatrix window.

Apps render through the scene graph, but some components — text fields above
all — are better served by the OS-native control: real IME, spellcheck,
pasteboard, focus rings, and accessibility. A native-control bridge creates
and positions those controls over the render surface and bridges value
changes back into app state.

Platform targets create a bridge when their window starts and register it
here; apps reach it through ``luvatrix.app.native_controls()``. Where no
bridge exists (headless, web, or an unsupported host), apps keep their drawn
components — see ``NullNativeControlBridge``.

Two input conflicts are solved by ``GatedHDIEventSource``: keyboard events
must not reach the app while a native control is first responder, and pointer
events inside a native control's frame must not also trigger scene hits.
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Callable, Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from luvatrix_core.core.hdi_thread import HDIEvent, HDIEventSource


SAFARI_MACOS_USER_AGENT: str = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/18.0 Safari/605.1.15"
)

SAFARI_IOS_USER_AGENT: str = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/18.0 Mobile/15E148 Safari/604.1"
)

_INLINE_WEBVIEW_SCHEMES: frozenset[str] = frozenset({"about", "blob", "data", "javascript"})
_HTTP_WEBVIEW_SCHEMES: frozenset[str] = frozenset({"http", "https"})
_DEFAULT_EXTERNAL_SCHEMES: tuple[str, ...] = ("mailto",)


def sanitize_webview_url_for_log(url: str | None) -> str:
    """Format a URL for diagnostic logging without query strings, fragments, or credentials."""
    if not isinstance(url, str):
        return "<empty>"
    raw = url.strip()
    if not raw:
        return "<empty>"
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return "<malformed>"
    scheme = (parsed.scheme or "").lower()
    if not scheme:
        return "<unknown>"
    if scheme in _HTTP_WEBVIEW_SCHEMES:
        host = (parsed.hostname or "").strip().lower()
        port = f":{parsed.port}" if parsed.port is not None else ""
        path = parsed.path or "/"
        return f"{scheme}://{host}{port}{path}"
    return f"{scheme}:"


def resolve_webview_user_agent(
    custom_user_agent: str | None,
    *,
    platform: str = "macos",
) -> str | None:
    """Resolve ``custom_user_agent`` into a concrete User-Agent header or ``None``."""
    if custom_user_agent is None or not isinstance(custom_user_agent, str):
        return None
    stripped = custom_user_agent.strip()
    if not stripped:
        return None
    if stripped.lower() == "safari":
        if str(platform or "macos").strip().lower() == "ios":
            return SAFARI_IOS_USER_AGENT
        return SAFARI_MACOS_USER_AGENT
    return stripped


def host_matches_pattern(host: str, pattern: str) -> bool:
    """Return True if ``host`` matches an exact host or ``*.domain`` wildcard suffix."""
    if not isinstance(host, str) or not isinstance(pattern, str):
        return False
    norm_host = host.strip().lower().rstrip(".")
    norm_pattern = pattern.strip().lower().rstrip(".")
    if not norm_host or not norm_pattern:
        return False
    if norm_pattern.startswith("*."):
        suffix = norm_pattern[2:]
        if not suffix or "*" in suffix or any(ch.isspace() for ch in suffix):
            return False
        return norm_host.endswith("." + suffix) and len(norm_host) > len(suffix) + 1
    if "*" in norm_pattern:
        return False
    return norm_host == norm_pattern


def classify_webview_navigation(
    url: str | None,
    *,
    in_app_hosts: tuple[str, ...] | list[str] | None = None,
    open_external_links: bool = True,
    redirect_prefix: str | None = None,
    is_new_window: bool = False,
    is_user_link: bool = True,
    http_method: str = "GET",
    allowed_external_schemes: tuple[str, ...] = _DEFAULT_EXTERNAL_SCHEMES,
) -> Literal["allow", "open_external", "block", "redirect"]:
    """Decide whether a WebView navigation stays in-app, opens externally, redirects, or is blocked."""
    if not isinstance(url, str):
        return "block"
    raw = url.strip()
    if not raw or any(ch.isspace() for ch in raw):
        return "block"
    if isinstance(redirect_prefix, str) and redirect_prefix and raw.startswith(redirect_prefix):
        return "redirect"
    try:
        parsed = urlsplit(raw)
        scheme = (parsed.scheme or "").lower()
        hostname = parsed.hostname
    except ValueError:
        return "block"

    if not scheme:
        return "block"
    if scheme in _INLINE_WEBVIEW_SCHEMES:
        return "allow"

    if scheme in _HTTP_WEBVIEW_SCHEMES:
        host = (hostname or "").strip().lower().rstrip(".")
        if not host:
            return "block"
        method = str(http_method or "GET").strip().upper() or "GET"
        # Redirects, form submissions, back/forward, reloads, and non-GET requests
        # must stay inside the WebView so OAuth/2FA cookies and POST bodies are preserved.
        if not is_user_link or method != "GET":
            return "allow"
        if in_app_hosts is None:
            if is_new_window:
                return "open_external" if open_external_links else "block"
            return "allow"
        if any(host_matches_pattern(host, pat) for pat in in_app_hosts):
            return "allow"
        return "open_external" if open_external_links else "block"

    allowed_ext = {s.strip().lower() for s in allowed_external_schemes if isinstance(s, str) and s.strip()}
    if scheme in allowed_ext:
        return "open_external" if open_external_links else "block"
    return "block"


def unique_download_path(
    suggested_filename: str | None,
    *,
    download_dir: Path | str | None = None,
) -> Path:
    """Return a non-clobbering, path-traversal-safe path inside ``download_dir``."""
    base_dir = Path(download_dir) if download_dir is not None else (Path.home() / "Downloads")
    raw = "" if not isinstance(suggested_filename, str) else suggested_filename
    normalized = raw.replace("\\", "/")
    leaf = PurePosixPath(normalized).name
    cleaned = "".join(ch for ch in leaf if ord(ch) >= 32 and ch != "\x7f").strip()
    cleaned = cleaned.lstrip(".")
    if not cleaned or cleaned in {".", ".."}:
        cleaned = "download"

    candidate = base_dir / cleaned
    if not candidate.exists():
        return candidate

    stem = Path(cleaned).stem
    suffix = Path(cleaned).suffix
    if not stem:
        stem = "download"
    index = 1
    while True:
        numbered = base_dir / f"{stem} ({index}){suffix}"
        if not numbered.exists():
            return numbered
        index += 1


class _CallableBool:
    """Boolean-compatible value that can also be invoked as a zero-arg method.

    Supports both method-style calls (``view.can_go_back()``) and legacy
    property-style reads (``bool(view.can_go_back)``, ``if view.can_go_back:``).
    """

    __slots__ = ("_value",)

    def __init__(self, value: bool) -> None:
        self._value = bool(value)

    def __call__(self) -> bool:
        return self._value

    def __bool__(self) -> bool:
        return self._value

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _CallableBool):
            return self._value == other._value
        if isinstance(other, bool):
            return self._value == other
        return NotImplemented

    def __repr__(self) -> str:
        return repr(self._value)


@runtime_checkable
class NativeInputGate(Protocol):
    """Decides which HDI events a native-control layer claims."""

    def suppress_keyboard(self) -> bool:
        """True while app-level keyboard handling must stay silent."""
        ...

    def consume_point(self, x: float, y: float) -> bool:
        """True when a window-local top-left point lands on a native control."""
        ...


class GatedHDIEventSource(HDIEventSource):
    """Wraps an HDI source and drops events claimed by native controls.

    Pointer *moves* always pass (hover feedback is harmless); keyboard events
    drop while the gate suppresses them; click and scroll events drop at
    points the gate consumes. A failing gate fails open so input is never
    silently eaten.
    """

    def __init__(self, source: HDIEventSource, gate: NativeInputGate) -> None:
        self._source = source
        self._gate = gate

    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        events = self._source.poll(window_active, ts_ns)
        try:
            suppress_keyboard = bool(self._gate.suppress_keyboard())
        except Exception:
            suppress_keyboard = False
        out: list[HDIEvent] = []
        for event in events:
            if suppress_keyboard and event.device == "keyboard":
                continue
            if event.event_type in ("click", "scroll"):
                payload = event.payload
                if isinstance(payload, dict):
                    try:
                        consumed = bool(
                            self._gate.consume_point(
                                float(payload.get("x", 0.0)), float(payload.get("y", 0.0))
                            )
                        )
                    except Exception:
                        consumed = False
                    if consumed:
                        continue
            out.append(event)
        return out

    def set_wakeup_callback(self, callback: Callable[[], None] | None) -> None:
        setter = getattr(self._source, "set_wakeup_callback", None)
        if callable(setter):
            setter(callback)

    def close(self) -> None:
        close_source = getattr(self._source, "close", None)
        if callable(close_source):
            close_source()
        close_gate = getattr(self._gate, "close", None)
        if callable(close_gate):
            close_gate()


@runtime_checkable
class NativeTextField(Protocol):
    """Handle for one embedded native text field.

    Coordinates are window-local, top-left origin, logical points — the same
    space the scene graph uses. All methods must be called on the main thread.
    """

    @property
    def value(self) -> str: ...

    def set_value(self, value: str) -> None: ...

    def set_frame(self, x: float, y: float, width: float, height: float) -> None: ...

    def show(self) -> None: ...

    def hide(self) -> None: ...

    @property
    def is_visible(self) -> bool: ...

    def focus(self) -> None: ...

    def resign(self) -> None: ...

    def destroy(self) -> None: ...


@runtime_checkable
class NativeGlassSurface(Protocol):
    """Handle for one embedded native glass/material surface.

    Decorative material plate (Liquid Glass on macOS 26+, vibrancy below)
    placed over the render surface. Coordinates are window-local, top-left
    origin, logical points. Glass surfaces never consume input — the bridge
    gate only claims points inside interactive controls.
    """

    @property
    def frame(self) -> tuple[float, float, float, float]: ...

    def set_frame(self, x: float, y: float, width: float, height: float) -> None: ...

    def show(self) -> None: ...

    def hide(self) -> None: ...

    @property
    def is_visible(self) -> bool: ...

    def destroy(self) -> None: ...


@runtime_checkable
class NativeButton(Protocol):
    """Handle for one embedded native push button.

    Borderless, focus-ring-free button in the Liquid Glass family — typically
    parented inside a glass surface's content host. Coordinates are
    window-local, top-left origin, logical points.
    """

    @property
    def frame(self) -> tuple[float, float, float, float]: ...

    def set_frame(self, x: float, y: float, width: float, height: float) -> None: ...

    def show(self) -> None: ...

    def hide(self) -> None: ...

    @property
    def is_visible(self) -> bool: ...

    def set_enabled(self, enabled: bool) -> None: ...

    def destroy(self) -> None: ...


@runtime_checkable
class NativeWebView(Protocol):
    """Handle for one embedded native web view (e.g. WKWebView).

    Supports full-bleed desktop web apps as well as embedded OAuth flows.
    Coordinates are window-local, top-left origin, logical points.
    """

    @property
    def frame(self) -> tuple[float, float, float, float]: ...

    def navigate(self, url: str) -> None: ...

    def load_url(self, url: str) -> None: ...

    def reload(self) -> None: ...

    def can_go_back(self) -> bool:
        """True when the view has page history to step back through."""
        ...

    def go_back(self) -> None:
        """Step back one page in the view's history (no-op when none)."""
        ...

    def can_go_forward(self) -> bool:
        """True when the view has forward page history."""
        ...

    def go_forward(self) -> None:
        """Step forward one page in the view's history (no-op when none)."""
        ...

    def current_url(self) -> str:
        """Return the view's current URL string, or empty string if none."""
        ...

    def get_cookies(self) -> list[dict[str, object]]:
        """Return HTTP cookies from the view's ``WKHTTPCookieStore`` as dicts.

        Each dict uses keys ``name``, ``value``, ``domain``, ``path``, ``secure``,
        ``httpOnly``, ``sameSite``, and optional ``expiresDate`` (unix seconds).
        """
        ...

    def set_cookie(self, cookie: dict[str, object]) -> bool:
        """Inject one cookie into the view's ``WKHTTPCookieStore``.

        Requires a non-empty ``name``. Returns ``False`` when the view is
        destroyed or the cookie payload is rejected by the host bridge.
        """
        ...

    def find_cookie(
        self,
        name: str,
        *,
        domain: str | None = None,
    ) -> dict[str, object] | None:
        """Return the first cookie matching ``name`` (and optional ``domain``)."""
        ...

    def set_frame(self, x: float, y: float, width: float, height: float) -> None: ...

    def show(self) -> None: ...

    def hide(self) -> None: ...

    @property
    def is_visible(self) -> bool: ...

    def destroy(self) -> None: ...


@runtime_checkable
class NativeControlBridge(Protocol):
    """Factory + input gate for native controls over one window."""

    @property
    def available(self) -> bool:
        """False when the host cannot embed native controls right now."""
        ...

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
    ) -> NativeWebView: ...

    def set_window_title(self, title: str) -> None: ...

    def set_logical_extent(self, width: float, height: float) -> None: ...

    def create_button(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        title: str,
        within: NativeGlassSurface | None = None,
        on_press: Callable[[], None] | None = None,
    ) -> NativeButton: ...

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
        within: NativeGlassSurface | None = None,
        bordered: bool = True,
        on_change: Callable[[str], None] | None = None,
        on_submit: Callable[[str], None] | None = None,
    ) -> NativeTextField: ...

    def create_glass_surface(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        corner_radius: float = 0.0,
        style: str = "regular",
    ) -> NativeGlassSurface: ...

    def close(self) -> None: ...


class _NullTextField:
    """In-memory stand-in so app code can hold a handle without capability checks."""

    def __init__(self, *, x, y, width, height, placeholder, value, on_change, on_submit) -> None:
        self.frame = (x, y, width, height)
        self.placeholder = placeholder
        self._value = value
        self._on_change = on_change
        self._on_submit = on_submit
        self.is_visible = True
        self.destroyed = False

    @property
    def value(self) -> str:
        return self._value

    def set_value(self, value: str) -> None:
        self._value = value
        if self._on_change is not None:
            self._on_change(value)

    def set_frame(self, x: float, y: float, width: float, height: float) -> None:
        self.frame = (x, y, width, height)

    def show(self) -> None:
        self.is_visible = True

    def hide(self) -> None:
        self.is_visible = False

    def focus(self) -> None:
        pass

    def resign(self) -> None:
        pass

    def destroy(self) -> None:
        self.destroyed = True


class _NullGlassSurface:
    """In-memory stand-in for a glass surface on unsupported hosts."""

    def __init__(self, *, x, y, width, height, corner_radius=0.0, style="regular") -> None:
        self.frame = (x, y, width, height)
        self.corner_radius = corner_radius
        self.style = style
        self.is_visible = True
        self.destroyed = False

    def set_frame(self, x: float, y: float, width: float, height: float) -> None:
        self.frame = (x, y, width, height)

    def show(self) -> None:
        self.is_visible = True

    def hide(self) -> None:
        self.is_visible = False

    def destroy(self) -> None:
        self.destroyed = True


class _NullNativeButton:
    """In-memory stand-in for a native button on unsupported hosts."""

    def __init__(self, *, x, y, width, height, title, on_press) -> None:
        self.frame = (x, y, width, height)
        self.title = title
        self._on_press = on_press
        self.is_visible = True
        self.enabled = True
        self.destroyed = False

    def set_frame(self, x: float, y: float, width: float, height: float) -> None:
        self.frame = (x, y, width, height)

    def show(self) -> None:
        self.is_visible = True

    def hide(self) -> None:
        self.is_visible = False

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def press(self) -> None:
        if self.enabled and self._on_press is not None:
            self._on_press()

    def destroy(self) -> None:
        self.destroyed = True


class _NullWebView:
    """In-memory stand-in for a web view on unsupported hosts."""

    def __init__(
        self,
        *,
        x,
        y,
        width,
        height,
        url=None,
        redirect_prefix=None,
        on_redirect=None,
        on_navigation_state=None,
        persistent=True,
        in_app_hosts=None,
        open_external_links=True,
        allow_file_uploads=True,
        allow_downloads=True,
        allow_back_forward_gestures=True,
        custom_user_agent=None,
        inspectable=True,
        on_url_change=None,
        on_title_change=None,
        fill_window=False,
    ) -> None:
        self.frame = (float(x), float(y), float(width), float(height))
        self.redirect_prefix = redirect_prefix or ""
        self._on_redirect = on_redirect
        self._on_navigation_state = on_navigation_state
        self.persistent = bool(persistent)
        self.in_app_hosts = None if in_app_hosts is None else tuple(in_app_hosts)
        self.open_external_links = bool(open_external_links)
        self.allow_file_uploads = bool(allow_file_uploads)
        self.allow_downloads = bool(allow_downloads)
        self.allow_back_forward_gestures = bool(allow_back_forward_gestures)
        self.custom_user_agent = resolve_webview_user_agent(custom_user_agent)
        self.inspectable = bool(inspectable)
        self._on_url_change = on_url_change
        self._on_title_change = on_title_change
        self.fill_window = bool(fill_window)
        self.is_visible = True
        self.destroyed = False
        self.loaded_urls: list[str] = []
        self._current_url = ""
        if url:
            self.navigate(str(url))

    def navigate(self, url: str) -> None:
        target = str(url)
        self.loaded_urls.append(target)
        self._current_url = target

    def load_url(self, url: str) -> None:
        self.navigate(url)

    def reload(self) -> None:
        pass

    @property
    def can_go_back(self) -> _CallableBool:
        return _CallableBool(False)

    def go_back(self) -> None:
        pass

    @property
    def can_go_forward(self) -> _CallableBool:
        return _CallableBool(False)

    def go_forward(self) -> None:
        pass

    def current_url(self) -> str:
        return self._current_url

    def set_frame(self, x: float, y: float, width: float, height: float) -> None:
        self.frame = (float(x), float(y), float(width), float(height))

    def show(self) -> None:
        self.is_visible = True

    def hide(self) -> None:
        self.is_visible = False

    def destroy(self) -> None:
        self.destroyed = True


class NullNativeControlBridge:
    """Bridge for hosts without native-control support.

    ``available`` is False so apps keep their drawn components; handles are
    inert in-memory stubs so defensive app code never crashes.
    """

    @property
    def available(self) -> bool:
        return False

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
    ) -> _NullWebView:
        return _NullWebView(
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

    def set_window_title(self, title: str) -> None:
        self._last_window_title = str(title)

    def set_logical_extent(self, width: float, height: float) -> None:
        self._last_logical_extent = (float(width), float(height))

    def create_button(self, **kwargs) -> _NullNativeButton:
        return _NullNativeButton(
            x=kwargs.get("x", 0.0),
            y=kwargs.get("y", 0.0),
            width=kwargs.get("width", 0.0),
            height=kwargs.get("height", 0.0),
            title=kwargs.get("title", ""),
            on_press=kwargs.get("on_press"),
        )

    def create_text_field(self, **kwargs) -> _NullTextField:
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

    def create_glass_surface(self, **kwargs) -> _NullGlassSurface:
        return _NullGlassSurface(
            x=kwargs.get("x", 0.0),
            y=kwargs.get("y", 0.0),
            width=kwargs.get("width", 0.0),
            height=kwargs.get("height", 0.0),
            corner_radius=kwargs.get("corner_radius", 0.0),
            style=kwargs.get("style", "regular"),
        )

    def suppress_keyboard(self) -> bool:
        return False

    def consume_point(self, x: float, y: float) -> bool:
        return False

    def close(self) -> None:
        pass


_active_bridge: NativeControlBridge | NullNativeControlBridge | None = None


def register_native_control_bridge(bridge: NativeControlBridge | NullNativeControlBridge) -> None:
    global _active_bridge
    _active_bridge = bridge


def unregister_native_control_bridge(bridge: object | None = None) -> None:
    global _active_bridge
    if bridge is None or _active_bridge is bridge:
        _active_bridge = None


def active_native_control_bridge() -> NativeControlBridge | NullNativeControlBridge | None:
    """The bridge for the currently running window, if a target registered one.

    Apps must still check ``bridge.available`` — a bridge whose window was
    destroyed reports False until the next target start re-registers.
    """
    return _active_bridge
