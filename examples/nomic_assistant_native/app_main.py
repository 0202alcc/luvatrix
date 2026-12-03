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
import na_seed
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


def _composer_field_frame(layout: na_views.Layout) -> tuple[float, float, float, float]:
    """UITextField rect inset inside the composer chrome, vertically centered."""
    pad_x = 16.0
    field_h = 44.0
    pad_y = max(8.0, (layout.composer.height - field_h) * 0.5)
    return (
        layout.composer.x + pad_x,
        layout.composer.y + pad_y,
        max(80.0, layout.composer.width - pad_x * 2),
        field_h,
    )


def _record_session_store_backend(kind: str, *, detail: str = "") -> None:
    """Best-effort Documents probe so cold-start Keychain failures are visible."""
    try:
        from pathlib import Path as _P

        _P.home().joinpath("Documents", "session_store_backend.txt").write_text(
            f"backend={kind}\nDetail={detail}\n",
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        pass


def _record_session_load_probe(
    store: na_auth.SessionSecretStore,
    *,
    phase: str,
) -> None:
    """Write whether ``store.load()`` succeeded — before network can ``auth.clear()``.

    Fake harness tokens survive Keychain across terminate/relaunch, then get a
    401 from docs-session / list-watch which calls ``auth.clear()``. The UI then
    looks like a failed cold start even though Keychain load worked. This probe
    is the durable evidence for that load.
    """
    try:
        from pathlib import Path as _P

        loaded = store.load()
        text = str(loaded).strip() if loaded is not None else ""
        _P.home().joinpath("Documents", "session_load_probe.txt").write_text(
            f"phase={phase}\n"
            f"loaded={'1' if text else '0'}\n"
            f"needs_login={'0' if text else '1'}\n"
            f"len={len(text)}\n",
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        pass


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
            _record_session_store_backend("ios-keychain")
            return store
        except Exception as exc:  # noqa: BLE001
            ios_err = f"{type(exc).__name__}:{exc}"
        # Darwin / macOS host fallback (simulator harness on Mac desktop tests).
        try:
            store = SecureStringStore.from_keychain(
                app_id=na_config.APP_ID,
                key=na_config.SESSION_COOKIE_NAME,
                platform="darwin",
                granted_capabilities={SECRETS_CAPABILITY},
            )
            _ = store.load()
            _record_session_store_backend("darwin-keychain", detail=f"ios_failed={ios_err}")
            return store
        except Exception as exc:  # noqa: BLE001
            _record_session_store_backend(
                "memory",
                detail=f"ios_failed={ios_err}; darwin_failed={type(exc).__name__}:{exc}",
            )
            return _MemorySessionStore()
    except Exception as exc:  # noqa: BLE001
        _record_session_store_backend("memory", detail=f"outer={type(exc).__name__}:{exc}")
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
        self._composer_field: Any = None
        self._viewport_size: tuple[float, float] = (0.0, 0.0)
        self._continuous_render = False
        self._render_requested = True
        self._list_watch_stop = threading.Event()
        self._list_watch_thread: threading.Thread | None = None
        self._list_watch_interval_s = 2.5
        self._prev_touch_count = 0
        self._login_present_attempts = 0
        self._login_empty_ticks = 0
        self._scroll_drag_origin: tuple[float, float, str, float] | None = None
        self._sync_login_state()

    def _sync_login_state(self) -> None:
        needs = self.auth.needs_login()
        self.store.needs_login = needs
        if needs and not self.store.status_message:
            self.store.status_message = "Sign in to continue"
        elif not needs and self.store.status_message == "Sign in to continue":
            self.store.status_message = ""

    def _maybe_seed_session_from_env(self) -> bool:
        """Harness-only: write a fake ``wos-session`` through the real Keychain store.

        Enabled by ``LUVATRIX_NA_SEED_SESSION=<value>``. This exercises the same
        ``SecureStringStore.save`` path as AuthKit harvest — not the preview UI
        bypass — so terminate/relaunch can prove Keychain persistence without a
        human sign-in.
        """
        import os as _os
        from pathlib import Path as _P

        def _write_seed_probe(**fields: object) -> None:
            try:
                body = "".join(f"{key}={fields[key]}\n" for key in fields)
                _P.home().joinpath("Documents", "session_seed_probe.txt").write_text(
                    body,
                    encoding="utf-8",
                )
            except Exception:  # noqa: BLE001
                pass

        raw = _os.environ.get("LUVATRIX_NA_SEED_SESSION")
        seed = (raw or "").strip()
        if not seed:
            _write_seed_probe(
                seeded=0,
                reason="env-unset" if raw is None else "env-blank",
                env_present="1" if raw is not None else "0",
            )
            return False
        try:
            self._session_store.save(seed)
        except Exception as exc:  # noqa: BLE001
            _write_seed_probe(
                seeded=0,
                reason="save-failed",
                err=f"{type(exc).__name__}:{exc}",
                store=type(self._session_store).__name__,
            )
            return False
        self._sync_login_state()
        loaded = None
        try:
            loaded = self._session_store.load()
        except Exception as exc:  # noqa: BLE001
            _write_seed_probe(
                seeded=0,
                reason="load-failed",
                err=f"{type(exc).__name__}:{exc}",
            )
            return False
        _write_seed_probe(
            seeded=1,
            loaded="1" if loaded == seed else "0",
            needs_login="1" if self.auth.needs_login() else "0",
            len=len(seed),
        )
        if not self.auth.needs_login():
            self.store.status_message = "Signed in (seeded session)"
        return not self.auth.needs_login()

    def _maybe_apply_preview_signed_in(self) -> bool:
        """Harness-only: skip the login sheet with seeded chrome for Simulator shots.

        Enabled by ``LUVATRIX_NA_PREVIEW_SIGNED_IN=1``. Does not hit the network;
        composer + Switzer session list become visible without a real ``wos-session``.
        """
        import os as _os

        flag = _os.environ.get("LUVATRIX_NA_PREVIEW_SIGNED_IN", "").strip().lower()
        if flag not in {"1", "true", "yes"}:
            return False
        if not self.auth.needs_login():
            return False
        try:
            self._session_store.save("preview-local-session")
        except Exception:  # noqa: BLE001
            return False
        self._sync_login_state()
        if not self.store.sessions:
            self.store.sessions = [
                na_store.SessionSummary(
                    id="preview-1",
                    title="Atlas walkthrough",
                    status="finished",
                ),
                na_store.SessionSummary(
                    id="preview-2",
                    title="Embedding eval notes",
                    status="finished",
                ),
                na_store.SessionSummary(
                    id="preview-3",
                    title="Drive folder triage",
                    status="running",
                ),
            ]
            self.store.active_session_id = "preview-1"
        self.store.status_message = "Signed in (preview)"
        return True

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
        # Resume continuous Metal once the WKWebView sheet is gone.
        try:
            self.set_continuous_render(True)
        except Exception:  # noqa: BLE001
            pass
        self._bootstrap_session_state()
        self._ensure_composer_field()
        self._start_session_list_watch()
        self.invalidate()

    def _bootstrap_session_state(self) -> None:
        """Hydrate identity + real interactive session list (Option A seed)."""
        if self.auth.needs_login():
            return
        name = ""
        try:
            docs = self.api.get_docs_session()
            if isinstance(docs, dict):
                name = str(docs.get("name") or docs.get("email") or "").strip()
        except Exception as exc:  # noqa: BLE001
            self.store.status_message = (
                f"Signed in — session hydrate pending ({exc.__class__.__name__})"
            )
            self._start_session_list_watch()
            return
        if name:
            self.store.status_message = f"Signed in as {name}"

        try:
            seeded = self.api.seed_chat_history()
            applied = na_seed.apply_seed_to_store(self.store, seeded)
            if applied:
                self.store.status_message = (
                    f"Signed in as {name}" if name else f"{applied} sessions"
                )
            elif not self.store.sessions:
                # Empty history — mint one interactive session for composer.
                session_id = self.api.create_interactive_session()
                self.store.sessions = [
                    na_store.SessionSummary(
                        id=session_id,
                        title="New session",
                        status="waiting",
                    )
                ]
                self.store.active_session_id = session_id
        except Exception as exc:  # noqa: BLE001
            if not self.store.sessions:
                self.store.status_message = (
                    (f"Signed in as {name} — " if name else "")
                    + f"session seed pending ({exc.__class__.__name__})"
                )
            self._start_session_list_watch()
            return
        self._start_session_list_watch()
        # Optional one-shot smoke submit (set by harness; not for production UX).
        import os as _os

        if _os.environ.get("LUVATRIX_NA_SMOKE_SUBMIT", "").strip() in {"1", "true", "yes"}:
            self.store.composer_text = "Hello from native iOS smoke submit"
            try:
                self.submit_composer()
            except Exception:  # noqa: BLE001
                pass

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

    def ensure_active_session(self) -> str | None:
        """Return the active session id, creating an interactive session when needed."""
        if self.auth.needs_login():
            return None
        active = str(self.store.active_session_id or "").strip()
        if active:
            return active
        for session in self.store.sessions:
            sid = str(session.id or "").strip()
            if sid:
                self.store.active_session_id = sid
                return sid
        try:
            session_id = self.api.create_interactive_session()
        except na_api.AuthRequiredError:
            self._sync_login_state()
            self._present_login_sheet()
            self.invalidate()
            return None
        except Exception as exc:  # noqa: BLE001
            self.store.status_message = f"Create session failed: {exc.__class__.__name__}"
            self.invalidate()
            return None
        self.store.sessions.insert(
            0,
            na_store.SessionSummary(id=session_id, title="New session", status="waiting"),
        )
        self.store.active_session_id = session_id
        self.invalidate()
        return session_id

    def submit_composer(self, text: str | None = None) -> dict[str, Any] | None:
        """POST composer text to the active session (Phase 1 without UITextField)."""
        payload = str(text if text is not None else self.store.composer_text or "").strip()
        if not payload or self.auth.needs_login():
            return None
        session_id = self.ensure_active_session()
        if not session_id:
            return None
        client_request_id = str(uuid.uuid4())
        try:
            result = self.api.submit_prompt(
                session_id=session_id,
                text=payload,
                client_request_id=client_request_id,
            )
        except na_api.AuthRequiredError:
            self._sync_login_state()
            self._present_login_sheet()
            self.invalidate()
            return None
        except Exception as exc:  # noqa: BLE001
            self.store.status_message = f"Submit failed: {exc.__class__.__name__}"
            self.invalidate()
            return None
        self.store.messages.append(
            na_store.ChatMessage(id=client_request_id, role="user", text=payload)
        )
        self.store.composer_text = ""
        self.invalidate()
        return result

    def _hit_test_pointer(self, x: float, y: float) -> str | None:
        width, height = self._viewport()
        layout = na_views.compute_layout(width=width, height=height)
        if (
            layout.composer.x <= x <= layout.composer.x + layout.composer.width
            and layout.composer.y <= y <= layout.composer.y + layout.composer.height
        ):
            return "composer"
        # "New Session" affordance — top of sidebar under brand.
        new_top = layout.sidebar.y + 48.0
        new_bot = layout.sidebar.y + 84.0
        if layout.sidebar.x <= x <= layout.sidebar.x + layout.sidebar.width and new_top <= y <= new_bot:
            return "new_session"
        # Session rows (respect sidebar scroll).
        row_y = layout.sidebar.y + 96.0 - float(self.store.sidebar_scroll_y or 0.0)
        for session in self.store.sessions:
            if (
                layout.sidebar.x <= x <= layout.sidebar.x + layout.sidebar.width
                and row_y <= y <= row_y + 28.0
            ):
                return f"session:{session.id}"
            row_y += 28.0
        if layout.sidebar.x <= x <= layout.sidebar.x + layout.sidebar.width and layout.sidebar.y <= y <= layout.sidebar.y + layout.sidebar.height:
            return "sidebar_scroll"
        if (
            layout.transcript.x <= x <= layout.transcript.x + layout.transcript.width
            and layout.transcript.y <= y <= layout.transcript.y + layout.transcript.height
        ):
            return "transcript_scroll"
        return None

    def _handle_pointer_tap(self, x: float, y: float) -> None:
        if self.store.needs_login or self._login_webview is not None:
            return
        hit = self._hit_test_pointer(x, y)
        if hit is None:
            return
        if hit == "composer":
            if self._composer_field is not None:
                try:
                    self._composer_field.focus()
                except Exception:  # noqa: BLE001
                    pass
                return
            draft = str(self.store.composer_text or "").strip()
            if not draft:
                draft = "Hello from native iOS Nomic Assistant"
                self.store.composer_text = draft
            self.submit_composer(draft)
            return
        if hit == "new_session":
            self.ensure_active_session()
            return
        if hit.startswith("session:"):
            self.store.active_session_id = hit.split(":", 1)[1]
            self.invalidate()

    def _ensure_composer_field(self) -> None:
        if self.store.needs_login or self._composer_field is not None:
            return
        bridge = _get_native_controls()
        if bridge is None or not hasattr(bridge, "create_text_field"):
            return
        width, height = self._viewport()
        layout = na_views.compute_layout(width=width, height=height)
        x, y, w, h = _composer_field_frame(layout)
        try:
            self._composer_field = bridge.create_text_field(
                x=x,
                y=y,
                width=w,
                height=h,
                placeholder=na_config.DEFAULT_PLACEHOLDER,
                value=self.store.composer_text,
                on_change=self._on_composer_change,
                on_submit=self._on_composer_submit,
            )
        except Exception as exc:  # noqa: BLE001
            self.store.status_message = f"Composer field unavailable: {exc.__class__.__name__}"
            self._composer_field = None

    def _on_composer_change(self, value: str) -> None:
        self.store.composer_text = str(value or "")
        self.invalidate()

    def _on_composer_submit(self, value: str) -> None:
        self.store.composer_text = str(value or "")
        self.submit_composer(value)
        if self._composer_field is not None:
            try:
                self._composer_field.set_value("")
            except Exception:  # noqa: BLE001
                pass

    def _dismiss_composer_field(self) -> None:
        field = self._composer_field
        self._composer_field = None
        if field is None:
            return
        try:
            if hasattr(field, "resign"):
                field.resign()
        except Exception:  # noqa: BLE001
            pass
        try:
            if hasattr(field, "destroy"):
                field.destroy()
        except Exception:  # noqa: BLE001
            pass

    def _sync_composer_field_frame(self) -> None:
        if self._composer_field is None:
            return
        width, height = self._viewport()
        layout = na_views.compute_layout(width=width, height=height)
        x, y, w, h = _composer_field_frame(layout)
        try:
            self._composer_field.set_frame(x, y, w, h)
            if hasattr(self._composer_field, "show"):
                self._composer_field.show()
        except Exception:  # noqa: BLE001
            pass

    def _present_login_sheet(self, *, force: bool = False) -> None:
        if self._login_webview is not None and not force:
            return
        if force and self._login_webview is not None:
            self._dismiss_login_sheet()
        bridge = _get_native_controls()
        if bridge is None:
            self.store.status_message = "Native WebView unavailable — cannot present login sheet"
            return
        width, height = self._viewport()
        x, y, sheet_w, sheet_h = _sheet_frame(width, height)
        self._viewport_size = (width, height)
        self._login_present_attempts += 1
        self._login_empty_ticks = 0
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
        view = self._login_webview
        if view is None:
            return
        # Keep the sheet above the Metal layer and force navigation.
        try:
            if hasattr(view, "show"):
                view.show()
        except Exception:  # noqa: BLE001
            pass
        if hasattr(view, "load_url"):
            try:
                current = ""
                if hasattr(view, "current_url"):
                    current = str(view.current_url() or "")
                if not current:
                    view.load_url(na_config.LOGIN_URL)
            except Exception:  # noqa: BLE001
                pass
        self.store.status_message = "Sign in to continue"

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
        self._sync_login_state()
        # Capture Keychain load before seed/preview/network can mutate or clear it.
        _record_session_load_probe(self._session_store, phase="setup")
        seeded = self._maybe_seed_session_from_env()
        if seeded:
            _record_session_load_probe(self._session_store, phase="setup-after-seed")
        preview = self._maybe_apply_preview_signed_in()
        if self.auth.needs_login():
            # Pause continuous Metal while the login sheet is up — on Simulator a
            # constantly-presenting CAMetalLayer can composite over the WKWebView
            # sibling and hide AuthKit entirely.
            self.set_continuous_render(False)
            self._dismiss_composer_field()
            self._present_login_sheet()
        else:
            self.set_continuous_render(True)
            if not preview and not seeded:
                self._bootstrap_session_state()
            self._ensure_composer_field()
            if not preview and not seeded:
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
        self._sync_login_state()
        if self.auth.needs_login() and self._login_webview is None:
            self._present_login_sheet()
        elif self.auth.needs_login() and self._login_webview is not None:
            # WKWebView can attach before the first URL commit. Only recreate
            # after a long empty window — aggressive reloads cancel AuthKit (-999).
            try:
                current = ""
                if hasattr(self._login_webview, "current_url"):
                    current = str(self._login_webview.current_url() or "")
                if not current:
                    self._login_empty_ticks += 1
                else:
                    self._login_empty_ticks = 0
                if self._login_empty_ticks >= 600 and self._login_present_attempts < 3:
                    self._present_login_sheet(force=True)
            except Exception:  # noqa: BLE001
                pass
        self._poll_harvest()

        # Pointer / touch: composer focus, session select, inner-list scroll.
        try:
            state = self.input.snapshot(max_events=64, frame="screen_tl")
        except Exception:  # noqa: BLE001
            state = None
        if state is not None:
            mx = float(state.mouse_x)
            my = float(state.mouse_y)
            if state.left_clicked:
                self._handle_pointer_tap(mx, my)
                hit = self._hit_test_pointer(mx, my)
                if hit in {"sidebar_scroll", "transcript_scroll"}:
                    key = "sidebar_scroll_y" if hit == "sidebar_scroll" else "transcript_scroll_y"
                    self._scroll_drag_origin = (mx, my, key, float(getattr(self.store, key) or 0.0))
            touch_count = int(getattr(state, "touch_count", 0) or 0)
            if self._prev_touch_count > 0 and touch_count == 0:
                self._handle_pointer_tap(mx, my)
                self._scroll_drag_origin = None
            elif touch_count > 0 and self._scroll_drag_origin is not None:
                _ox, oy, key, base = self._scroll_drag_origin
                delta = oy - my
                setattr(self.store, key, max(0.0, base + delta))
                self.invalidate()
            if not bool(getattr(state, "left_down", False)) and touch_count == 0:
                self._scroll_drag_origin = None
            self._prev_touch_count = touch_count

        width, height = self._viewport()
        if self._composer_field is not None and (width, height) != self._viewport_size:
            self._sync_composer_field_frame()
        if self._login_webview is not None and (width, height) != self._viewport_size:
            # Resize only when the viewport changes — per-tick setFrame cancels
            # in-flight AuthKit navigations on Simulator.
            self._viewport_size = (width, height)
            x, y, sheet_w, sheet_h = _sheet_frame(width, height)
            try:
                if hasattr(self._login_webview, "set_frame"):
                    self._login_webview.set_frame(x, y, sheet_w, sheet_h)
                if hasattr(self._login_webview, "show"):
                    self._login_webview.show()
                native = getattr(self._login_webview, "_native", None)
                view_id = getattr(self._login_webview, "view_id", None)
                bring = getattr(native, "bringToFront_", None) if native is not None else None
                if callable(bring) and view_id:
                    bring(view_id)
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
            include_composer_label=self._composer_field is None,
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
        self._dismiss_composer_field()
        self._dismiss_login_sheet()


def create() -> NomicAssistantNativeApp:
    # Register brand fonts before the first Metal frame so Switzer is visible
    # even if ``setup`` is delayed behind auth bootstrap.
    na_fonts.register_app_fonts()
    return NomicAssistantNativeApp()
