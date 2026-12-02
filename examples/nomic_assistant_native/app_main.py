"""Native Luvatrix iOS Nomic Assistant — scene UI + WKWebView login sheet only.

Auth path (Option A): modal login sheet → harvest ``wos-session`` → Keychain →
native HTTP with Cookie injection. The WKWebView is never the product shell.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import threading
import uuid

from luvatrix.app import App, native_controls

import na_api
import na_auth
import na_config
import na_fonts
import na_sse
import na_store
import na_views


class _MemorySessionStore:
    def __init__(self, value: str | None = None) -> None:
        self._value = value

    def load(self) -> str | None:
        return self._value

    def save(self, value: str) -> None:
        self._value = value

    def clear(self) -> None:
        self._value = None


def _get_native_controls() -> Any:
    try:
        return native_controls()
    except Exception:  # noqa: BLE001
        return None


def _make_session_store() -> na_auth.SessionSecretStore:
    """Prefer iOS/macOS Keychain; fall back to in-memory for headless unit tests."""
    try:
        from luvatrix.auth import SecureStringStore
        from luvatrix_core.platform.mobile_storage_contract import SECRETS_CAPABILITY

        platform = "ios"
        try:
            store = SecureStringStore.from_keychain(
                app_id=na_config.APP_ID,
                key=na_config.SESSION_COOKIE_NAME,
                platform=platform,
                granted_capabilities={SECRETS_CAPABILITY},
            )
            # Probe access so a denied capability fails over to memory early.
            _ = store.load()
            return store
        except Exception:  # noqa: BLE001
            pass
        # Darwin / macOS host fallback (simulator harness on Mac desktop tests).
        store = SecureStringStore.from_keychain(
            app_id=na_config.APP_ID,
            key=na_config.SESSION_COOKIE_NAME,
            platform="darwin",
            granted_capabilities={SECRETS_CAPABILITY},
        )
        _ = store.load()
        return store
    except Exception:  # noqa: BLE001
        return _MemorySessionStore()


def _sheet_frame(width: float, height: float) -> tuple[float, float, float, float]:
    """Inset modal sheet — never fill_window product shell."""
    inset_x = 16.0
    inset_y = 64.0
    bottom = 24.0
    sheet_w = max(200.0, float(width) - inset_x * 2.0)
    sheet_h = max(320.0, float(height) - inset_y - bottom)
    return inset_x, inset_y, sheet_w, sheet_h


class NomicAssistantNativeApp(App):
    """Sidebar + transcript + composer scene; WKWebView is login-sheet only."""

    fill_window_webview = False
    ui_mode = "native"

    def __init__(
        self,
        *,
        session_store: na_auth.SessionSecretStore | None = None,
        api_client: na_api.AssistantApiClient | None = None,
    ) -> None:
        self.store = na_store.AssistantStore()
        self._session_store = session_store if session_store is not None else _make_session_store()
        self.auth = na_auth.AuthSession(store=self._session_store)
        self.api = api_client or na_api.AssistantApiClient(auth=self.auth)
        self._login_webview: Any = None
        self._viewport_size: tuple[float, float] = (0.0, 0.0)
        self._continuous_render = False
        self._render_requested = True
        self._list_watch_stop = threading.Event()
        self._list_watch_thread: threading.Thread | None = None
        self._list_watch_interval_s = 5.0
        self._sync_login_state()

    def _sync_login_state(self) -> None:
        needs = self.auth.needs_login()
        self.store.needs_login = needs
        if needs and not self.store.status_message:
            self.store.status_message = "Sign in to continue"
        elif not needs and self.store.status_message == "Sign in to continue":
            self.store.status_message = ""

    def _viewport(self) -> tuple[float, float]:
        ctx = getattr(self, "ctx", None)
        width = float(getattr(ctx, "logical_width_px", 0.0) or 0.0)
        height = float(getattr(ctx, "logical_height_px", 0.0) or 0.0)
        if width <= 0.0:
            width = float(getattr(ctx, "display_width_px", na_config.DEFAULT_WIDTH) or na_config.DEFAULT_WIDTH)
        if height <= 0.0:
            height = float(getattr(ctx, "display_height_px", na_config.DEFAULT_HEIGHT) or na_config.DEFAULT_HEIGHT)
        return width, height

    def layout_snapshot(self, *, width: float, height: float) -> dict:
        layout = na_views.compute_layout(width=width, height=height)
        return {
            "sidebar": {
                "x": layout.sidebar.x,
                "y": layout.sidebar.y,
                "width": layout.sidebar.width,
                "height": layout.sidebar.height,
            },
            "transcript": {
                "x": layout.transcript.x,
                "y": layout.transcript.y,
                "width": layout.transcript.width,
                "height": layout.transcript.height,
            },
            "composer": {
                "x": layout.composer.x,
                "y": layout.composer.y,
                "width": layout.composer.width,
                "height": layout.composer.height,
            },
        }

    def _dismiss_login_sheet(self) -> None:
        view = self._login_webview
        self._login_webview = None
        if view is None:
            return
        try:
            if hasattr(view, "hide"):
                view.hide()
        except Exception:  # noqa: BLE001
            pass
        try:
            if hasattr(view, "destroy"):
                view.destroy()
        except Exception:  # noqa: BLE001
            pass

    def _on_login_url_change(self, url: str) -> None:
        view = self._login_webview
        if view is None:
            return
        # Keep the webview's notion of current URL in sync for harvest helpers.
        if hasattr(view, "_url"):
            try:
                view._url = str(url)
            except Exception:  # noqa: BLE001
                pass
        harvested = self.auth.harvest_from_webview(view)
        if harvested is None:
            return
        self._on_authenticated()

    def _on_authenticated(self) -> None:
        self._sync_login_state()
        self.store.status_message = ""
        self._dismiss_login_sheet()
        self._bootstrap_session_state()
        self._start_session_list_watch()
        self.invalidate()

    def _bootstrap_session_state(self) -> None:
        """Best-effort hydrate from docs-session; native UI still shows on failure."""
        if self.auth.needs_login():
            return
        try:
            docs = self.api.get_docs_session()
        except Exception as exc:  # noqa: BLE001
            self.store.status_message = f"Signed in — session hydrate pending ({exc.__class__.__name__})"
            self._start_session_list_watch()
            return
        # docs-session shape varies; keep a light status + optional session stub.
        name = ""
        if isinstance(docs, dict):
            name = str(docs.get("name") or docs.get("email") or "").strip()
        if name:
            self.store.status_message = f"Signed in as {name}"
        if not self.store.sessions:
            self.store.sessions = [
                na_store.SessionSummary(id="local-bootstrap", title="New session", status="finished")
            ]
            self.store.active_session_id = "local-bootstrap"

    def ingest_session_list_sse(self, raw: str) -> int:
        """Parse an SSE chunk and patch the sidebar store. Returns frames applied."""
        changed = na_sse.apply_list_frames(self.store, na_sse.parse_sse_frames(raw))
        if changed:
            self.invalidate()
        return changed

    def poll_session_list_watch_once(self) -> int:
        if self.auth.needs_login():
            return 0
        try:
            chunk = self.api.fetch_session_list_sse_chunk()
        except na_api.AuthRequiredError:
            self._sync_login_state()
            self._present_login_sheet()
            self.invalidate()
            return 0
        except Exception as exc:  # noqa: BLE001
            self.store.status_message = f"Session list watch: {exc.__class__.__name__}"
            return 0
        return self.ingest_session_list_sse(chunk)

    def _list_watch_loop(self) -> None:
        while not self._list_watch_stop.wait(self._list_watch_interval_s):
            if self.auth.needs_login():
                continue
            try:
                self.poll_session_list_watch_once()
            except Exception:  # noqa: BLE001
                continue

    def _start_session_list_watch(self) -> None:
        if self._list_watch_thread is not None and self._list_watch_thread.is_alive():
            return
        if self.auth.needs_login():
            return
        self._list_watch_stop.clear()
        self._list_watch_thread = threading.Thread(
            target=self._list_watch_loop,
            name="na-session-list-watch",
            daemon=True,
        )
        self._list_watch_thread.start()

    def _stop_session_list_watch(self) -> None:
        self._list_watch_stop.set()
        thread = self._list_watch_thread
        self._list_watch_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.2)

    def submit_composer(self) -> dict[str, Any] | None:
        """POST composer text to the active session (Phase 1 stub without UITextField)."""
        text = str(self.store.composer_text or "").strip()
        session_id = self.store.active_session_id
        if not text or not session_id or self.auth.needs_login():
            return None
        client_request_id = str(uuid.uuid4())
        try:
            result = self.api.submit_prompt(
                session_id=session_id,
                text=text,
                client_request_id=client_request_id,
            )
        except na_api.AuthRequiredError:
            self._sync_login_state()
            self._present_login_sheet()
            self.invalidate()
            return None
        self.store.messages.append(
            na_store.ChatMessage(id=client_request_id, role="user", text=text)
        )
        self.store.composer_text = ""
        self.invalidate()
        return result

    def _present_login_sheet(self) -> None:
        if self._login_webview is not None:
            return
        bridge = _get_native_controls()
        if bridge is None:
            self.store.status_message = "Native WebView unavailable — cannot present login sheet"
            return
        width, height = self._viewport()
        x, y, sheet_w, sheet_h = _sheet_frame(width, height)
        self._viewport_size = (width, height)
        try:
            self._login_webview = bridge.create_web_view(
                x,
                y,
                sheet_w,
                sheet_h,
                url=na_config.LOGIN_URL,
                persistent=True,
                in_app_hosts=na_config.DEFAULT_IN_APP_HOSTS,
                open_external_links=True,
                custom_user_agent="safari",
                inspectable=True,
                fill_window=False,
                on_url_change=self._on_login_url_change,
            )
        except TypeError:
            # Older bridges may omit newer kwargs; retry with the minimum set.
            self._login_webview = bridge.create_web_view(
                x,
                y,
                sheet_w,
                sheet_h,
                url=na_config.LOGIN_URL,
                fill_window=False,
                on_url_change=self._on_login_url_change,
            )
        except Exception as exc:  # noqa: BLE001
            self._login_webview = None
            self.store.status_message = f"Login sheet failed: {exc}"
            return
        # Some bridges create without navigating when url= is ignored — force load.
        if self._login_webview is not None and hasattr(self._login_webview, "load_url"):
            try:
                current = ""
                if hasattr(self._login_webview, "current_url"):
                    current = str(self._login_webview.current_url() or "")
                if not current:
                    self._login_webview.load_url(na_config.LOGIN_URL)
            except Exception:  # noqa: BLE001
                pass

    def _poll_harvest(self) -> None:
        """Retry harvest each tick — cookies can land after the URL change event."""
        view = self._login_webview
        if view is None or not self.auth.needs_login():
            return
        harvested = self.auth.harvest_from_webview(view)
        if harvested is not None:
            self._on_authenticated()

    def setup(self) -> None:
        na_fonts.register_app_fonts()
        # Keep the display link painting while the login sheet / SSE settle;
        # scene chrome is cheap and continuous avoids a blank first frame after
        # Keychain/webview work on the main thread.
        self.set_continuous_render(True)
        self._sync_login_state()
        if self.auth.needs_login():
            self._present_login_sheet()
        else:
            self._bootstrap_session_state()
            self._start_session_list_watch()
        self.invalidate()

    def update(self, dt: float) -> None:
        _ = dt
        bridge = _get_native_controls()
        if bridge is not None and hasattr(bridge, "drain_events"):
            try:
                bridge.drain_events()
            except Exception:  # noqa: BLE001
                pass
        self._poll_harvest()
        width, height = self._viewport()
        if (width, height) != self._viewport_size and self._login_webview is not None:
            self._viewport_size = (width, height)
            x, y, sheet_w, sheet_h = _sheet_frame(width, height)
            if hasattr(self._login_webview, "set_frame"):
                try:
                    self._login_webview.set_frame(x, y, sheet_w, sheet_h)
                except Exception:  # noqa: BLE001
                    pass
            self.invalidate()

    def render(self) -> None:
        width, height = self._viewport()
        # Prefer display helpers when App.init has wired them.
        display = getattr(self, "display", None)
        if display is not None:
            try:
                width = float(display.width_px)
                height = float(display.height_px)
            except Exception:  # noqa: BLE001
                pass
        primitives = na_views.build_scene_primitives(
            self.store,
            width=width,
            height=height,
        )
        with self.frame(clear=na_config.COLOR_BG) as frame:
            for prim in primitives:
                if prim["kind"] == "rect":
                    frame.rect(
                        x=float(prim["x"]),
                        y=float(prim["y"]),
                        width=float(prim["width"]),
                        height=float(prim["height"]),
                        color=tuple(prim["color"]),
                    )
                elif prim["kind"] == "text":
                    text = str(prim["text"])
                    x = float(prim["x"])
                    y = float(prim["y"])
                    color = tuple(prim["color"])
                    font_family = str(prim.get("font_family") or na_config.FONT_FAMILY)
                    font_size_px = float(
                        prim.get("font_size_px") or na_config.FONT_SIZE_UI_PX
                    )
                    try:
                        frame.text(
                            text,
                            x=x,
                            y=y,
                            color=color,
                            font_family=font_family,
                            font_size_px=font_size_px,
                        )
                    except TypeError:
                        # Older frame adapters may omit font_family.
                        frame.text(
                            text,
                            x=x,
                            y=y,
                            color=color,
                            font_size_px=font_size_px,
                        )

    def teardown(self) -> None:
        self._stop_session_list_watch()
        self._dismiss_login_sheet()


def create() -> NomicAssistantNativeApp:
    return NomicAssistantNativeApp()
