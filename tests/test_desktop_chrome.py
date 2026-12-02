from __future__ import annotations

import json
import math
import subprocess
import sys
import unittest
from unittest.mock import patch

from luvatrix_core.platform.macos.desktop_hooks import (
    CAPABILITY_DESKTOP_NOTIFICATIONS,
    CAPABILITY_DESKTOP_OVERLAY,
    CAPABILITY_DESKTOP_SHORTCUTS,
    CAPABILITY_DESKTOP_TRAY,
    DesktopEvent,
    DesktopHookResult,
    MacOSDesktopHooks,
    MacOSOverlayAdapter,
    MacOSOverlayBackend,
    MacOSShortcutBackend,
    MacOSShortcutsAdapter,
    NullOverlayBackend,
    NullShortcutBackend,
    OverlayBackend,
    OverlayConfig,
    OverlayResult,
    OverlayState,
    ParsedAccelerator,
    ShortcutBackend,
    ShortcutRegistration,
    ShortcutResult,
    normalize_accelerator,
    parse_accelerator,
    validate_overlay_opacity,
)
from luvatrix_core.platform.macos.window_system import (
    DEFAULT_TRAFFIC_LIGHT_INSET,
    VALID_TITLEBAR_STYLES,
    AppKitWindowSystem,
    normalize_titlebar_style,
)


class _RecordingShortcutBackend:
    """Injectable ShortcutBackend double for headless unit tests."""

    backend_name = "recording_shortcuts"

    def __init__(self, *, available: bool = True, fail_register: bool = False) -> None:
        self.available = available
        self.fail_register = fail_register
        self.registered: dict[str, ShortcutRegistration] = {}
        self.callbacks: dict[str, object] = {}
        self.unregistered: list[str] = []
        self.unregister_all_calls = 0

    def is_available(self) -> bool:
        return self.available

    def register(self, registration: ShortcutRegistration, on_trigger) -> ShortcutResult:
        if not self.available:
            return ShortcutResult(
                status="UNAVAILABLE",
                backend=self.backend_name,
                reason="recording shortcut backend disabled",
                shortcut_id=registration.shortcut_id,
                accelerator=registration.accelerator,
            )
        if self.fail_register:
            raise RuntimeError("simulated shortcut register error")
        self.registered[registration.shortcut_id] = registration
        self.callbacks[registration.shortcut_id] = on_trigger
        return ShortcutResult(
            status="OK",
            backend=self.backend_name,
            shortcut_id=registration.shortcut_id,
            accelerator=registration.accelerator,
        )

    def unregister(self, shortcut_id: str) -> ShortcutResult:
        if not self.available:
            return ShortcutResult(
                status="UNAVAILABLE",
                backend=self.backend_name,
                reason="recording shortcut backend disabled",
                shortcut_id=shortcut_id,
            )
        reg = self.registered.pop(shortcut_id, None)
        self.callbacks.pop(shortcut_id, None)
        self.unregistered.append(shortcut_id)
        return ShortcutResult(
            status="OK",
            backend=self.backend_name,
            shortcut_id=shortcut_id,
            accelerator=reg.accelerator if reg is not None else None,
        )

    def unregister_all(self) -> ShortcutResult:
        self.unregister_all_calls += 1
        self.registered.clear()
        self.callbacks.clear()
        return ShortcutResult(status="OK", backend=self.backend_name)

    def simulate_trigger(self, shortcut_id: str) -> None:
        cb = self.callbacks.get(shortcut_id)
        if callable(cb):
            cb(shortcut_id)


class _RecordingOverlayBackend:
    """Injectable OverlayBackend double for headless unit tests."""

    backend_name = "recording_overlay"

    def __init__(self, *, available: bool = True, fail_apply: bool = False) -> None:
        self.available = available
        self.fail_apply = fail_apply
        self.applied: list[OverlayState] = []
        self.reset_count = 0
        self.current = OverlayState()

    def is_available(self) -> bool:
        return self.available

    def apply(self, state: OverlayState) -> OverlayResult:
        if not self.available:
            return OverlayResult(
                status="UNAVAILABLE",
                backend=self.backend_name,
                reason="recording overlay backend disabled",
                state=self.current,
            )
        if self.fail_apply:
            raise RuntimeError("simulated overlay apply error")
        self.current = state
        self.applied.append(state)
        return OverlayResult(
            status="OK",
            backend=self.backend_name,
            state=state,
            data=state.to_dict(),
        )

    def reset(self) -> OverlayResult:
        self.reset_count += 1
        self.current = OverlayState()
        return OverlayResult(
            status="OK",
            backend=self.backend_name,
            state=self.current,
            data=self.current.to_dict(),
        )


class AcceleratorValidationTests(unittest.TestCase):
    def test_normalize_and_parse_canonical_accelerators(self) -> None:
        self.assertEqual(normalize_accelerator("Cmd+Shift+K"), "Cmd+Shift+K")
        self.assertEqual(normalize_accelerator("shift + command + k"), "Cmd+Shift+K")
        self.assertEqual(normalize_accelerator("super+opt+space"), "Cmd+Alt+Space")
        self.assertEqual(normalize_accelerator("ctrl+option+f5"), "Ctrl+Alt+F5")
        self.assertEqual(normalize_accelerator("control+shift+esc"), "Ctrl+Shift+Escape")
        self.assertEqual(normalize_accelerator("cmd+/"), "Cmd+Slash")
        self.assertEqual(normalize_accelerator("cmd+return"), "Cmd+Return")
        self.assertEqual(normalize_accelerator("cmd+enter"), "Cmd+Return")
        self.assertEqual(normalize_accelerator("CommandOrControl+1"), "Cmd+1")

        parsed = parse_accelerator("shift+cmd+k")
        self.assertIsInstance(parsed, ParsedAccelerator)
        self.assertEqual(parsed.canonical, "Cmd+Shift+K")
        self.assertEqual(parsed.modifiers, ("Cmd", "Shift"))
        self.assertEqual(parsed.key, "K")

    def test_invalid_accelerators_raise_value_error(self) -> None:
        invalid_cases = [
            "",
            "   ",
            "K",
            "Space",
            "Cmd",
            "Cmd+Shift",
            "Cmd+Cmd+K",
            "Cmd+Command+K",
            "Cmd+A+B",
            "Cmd+",
            "+K",
            "Cmd++K",
            "Hyper+K",
            "Cmd+NotARealKey",
            "Cmd+F99",
        ]
        for raw in invalid_cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    normalize_accelerator(raw)


class DesktopShortcutsTests(unittest.TestCase):
    def test_protocols_are_runtime_checkable(self) -> None:
        self.assertIsInstance(_RecordingShortcutBackend(), ShortcutBackend)
        self.assertIsInstance(NullShortcutBackend(), ShortcutBackend)
        self.assertIsInstance(MacOSShortcutBackend(platform_name="linux"), ShortcutBackend)

    def test_shortcuts_default_deny_and_audit(self) -> None:
        backend = _RecordingShortcutBackend()
        audit_events: list[dict[str, object]] = []
        adapter = MacOSShortcutsAdapter(
            capability_checker=None,
            backend=backend,
            audit_logger=audit_events.append,
        )

        res = adapter.register_shortcut("quick-open", "Cmd+Shift+K")
        self.assertIsInstance(res, DesktopHookResult)
        self.assertIsInstance(res, ShortcutResult)
        self.assertEqual(res.status, "DENIED")
        self.assertFalse(res.ok)
        self.assertIn(CAPABILITY_DESKTOP_SHORTCUTS, res.reason or "")
        self.assertEqual(adapter.list_shortcuts(), ())
        self.assertEqual(backend.registered, {})
        self.assertEqual(adapter.unregister_shortcut("quick-open").status, "DENIED")
        self.assertEqual(adapter.trigger_shortcut("quick-open").status, "DENIED")
        self.assertTrue(any(ev["action"] == "desktop_shortcut_denied" for ev in audit_events))

    def test_register_list_trigger_and_unregister_shortcuts(self) -> None:
        backend = _RecordingShortcutBackend()
        audit_events: list[dict[str, object]] = []
        triggered_global: list[tuple[str, str]] = []
        triggered_local: list[str] = []

        adapter = MacOSShortcutsAdapter(
            capability_checker={CAPABILITY_DESKTOP_SHORTCUTS},
            backend=backend,
            audit_logger=audit_events.append,
            on_trigger=lambda sid, accel: triggered_global.append((sid, accel)),
        )

        res = adapter.register_shortcut(
            "palette",
            "shift + command + k",
            description="Open command palette",
            callback=lambda: triggered_local.append("palette"),
        )
        self.assertEqual(res.status, "OK")
        self.assertTrue(res.ok)
        self.assertEqual(res.shortcut_id, "palette")
        self.assertEqual(res.accelerator, "Cmd+Shift+K")

        listed = adapter.list_shortcuts()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].shortcut_id, "palette")
        self.assertEqual(listed[0].accelerator, "Cmd+Shift+K")
        self.assertEqual(listed[0].description, "Open command palette")

        backend.simulate_trigger("palette")
        self.assertEqual(triggered_global, [("palette", "Cmd+Shift+K")])
        self.assertEqual(triggered_local, ["palette"])

        events = adapter.drain_events()
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], DesktopEvent)
        self.assertEqual(events[0].event_type, "shortcut.triggered")
        self.assertEqual(events[0].kind, "shortcut.triggered")
        self.assertEqual(events[0].payload["shortcut_id"], "palette")
        self.assertEqual(events[0].payload["accelerator"], "Cmd+Shift+K")
        self.assertEqual(adapter.drain_events(), [])

        unreg = adapter.unregister_shortcut("palette")
        self.assertEqual(unreg.status, "OK")
        self.assertEqual(adapter.list_shortcuts(), ())
        self.assertEqual(backend.unregistered, ["palette"])

        actions = [ev["action"] for ev in audit_events]
        self.assertIn("desktop_shortcut_registered", actions)
        self.assertIn("desktop_shortcut_triggered", actions)
        self.assertIn("desktop_shortcut_unregistered", actions)

    def test_duplicate_shortcut_id_and_accelerator_are_rejected(self) -> None:
        backend = _RecordingShortcutBackend()
        adapter = MacOSShortcutsAdapter(
            capability_checker={CAPABILITY_DESKTOP_SHORTCUTS},
            backend=backend,
        )
        self.assertEqual(adapter.register_shortcut("open", "Cmd+Shift+K").status, "OK")

        # Duplicate shortcut_id
        dup_id = adapter.register_shortcut("open", "Cmd+Shift+L")
        self.assertEqual(dup_id.status, "ERROR")
        self.assertIn("duplicate", (dup_id.reason or "").lower())

        # Duplicate normalized accelerator under different alias casing/order
        dup_accel = adapter.register_shortcut("other", "shift+command+k")
        self.assertEqual(dup_accel.status, "ERROR")
        self.assertIn("duplicate", (dup_accel.reason or "").lower())

        # Original registration remains intact
        listed = adapter.list_shortcuts()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].shortcut_id, "open")
        self.assertEqual(listed[0].accelerator, "Cmd+Shift+K")

        # After unregistering, accelerator can be claimed again
        self.assertEqual(adapter.unregister_shortcut("open").status, "OK")
        self.assertEqual(adapter.register_shortcut("other", "shift+command+k").status, "OK")

    def test_invalid_inputs_and_dynamic_revocation(self) -> None:
        granted = True
        backend = _RecordingShortcutBackend()
        adapter = MacOSShortcutsAdapter(
            capability_checker=lambda cap: granted and cap == CAPABILITY_DESKTOP_SHORTCUTS,
            backend=backend,
        )

        with self.assertRaises(ValueError):
            adapter.register_shortcut("   ", "Cmd+K")
        with self.assertRaises(ValueError):
            adapter.register_shortcut("bad", "K")

        self.assertEqual(adapter.register_shortcut("s1", "Cmd+K").status, "OK")
        self.assertEqual(adapter.unregister_shortcut("missing").status, "ERROR")
        self.assertEqual(adapter.trigger_shortcut("missing").status, "ERROR")

        granted = False
        self.assertEqual(adapter.register_shortcut("s2", "Cmd+L").status, "DENIED")
        self.assertEqual(adapter.trigger_shortcut("s1").status, "DENIED")
        self.assertEqual(adapter.list_shortcuts(), ())
        # Teardown always permitted
        self.assertEqual(adapter.unregister_all().status, "OK")
        self.assertEqual(backend.unregister_all_calls, 1)

    def test_macos_shortcut_backend_with_fake_appkit_nsevent(self) -> None:
        handlers: list[object] = []
        removed: list[object] = []
        triggered: list[str] = []

        class _FakeNSEvent:
            @staticmethod
            def addGlobalMonitorForEventsMatchingMask_handler_(mask, handler):
                token = ("global-monitor", mask, handler)
                handlers.append(handler)
                return token

            @staticmethod
            def removeMonitor_(token):
                removed.append(token)

        class _FakeKeyEvent:
            def __init__(self, key_code: int, modifier_flags: int) -> None:
                self._key_code = key_code
                self._modifier_flags = modifier_flags

            def keyCode(self) -> int:
                return self._key_code

            def modifierFlags(self) -> int:
                return self._modifier_flags

        cmd_flag = 1 << 20
        shift_flag = 1 << 17
        ctrl_flag = 1 << 18
        alt_flag = 1 << 19
        device_mask = 0xFFFF0000

        fake_appkit = type(
            "AppKit",
            (),
            {
                "NSEvent": _FakeNSEvent,
                "NSEventMaskKeyDown": 1 << 10,
                "NSEventModifierFlagCommand": cmd_flag,
                "NSEventModifierFlagShift": shift_flag,
                "NSEventModifierFlagControl": ctrl_flag,
                "NSEventModifierFlagOption": alt_flag,
                "NSEventModifierFlagDeviceIndependentFlagsMask": device_mask,
            },
        )

        with patch.dict("sys.modules", {"AppKit": fake_appkit}):
            backend = MacOSShortcutBackend(platform_name="darwin")
            self.assertTrue(backend.is_available())
            reg = ShortcutRegistration(shortcut_id="palette", accelerator="Cmd+Shift+K")
            res = backend.register(reg, on_trigger=triggered.append)
            self.assertEqual(res.status, "OK")
            self.assertEqual(len(handlers), 1)

            # Non-matching event (missing Shift) is ignored
            handlers[0](_FakeKeyEvent(40, cmd_flag))
            self.assertEqual(triggered, [])

            # Exact Cmd+Shift+K keyCode=40 triggers callback
            handlers[0](_FakeKeyEvent(40, cmd_flag | shift_flag))
            self.assertEqual(triggered, ["palette"])

            unreg = backend.unregister("palette")
            self.assertEqual(unreg.status, "OK")
            self.assertEqual(len(removed), 1)

    def test_shortcuts_graceful_degradation_on_linux_and_missing_appkit(self) -> None:
        adapter = MacOSShortcutsAdapter(
            capability_checker={CAPABILITY_DESKTOP_SHORTCUTS},
            platform_name="linux",
        )
        self.assertFalse(adapter.is_available)
        res = adapter.register_shortcut("palette", "Cmd+Shift+K")
        self.assertEqual(res.status, "UNAVAILABLE")
        self.assertEqual(res.backend, "headless")
        self.assertEqual(adapter.list_shortcuts(), ())

        with patch.dict("sys.modules", {"AppKit": None}):
            darwin_backend = MacOSShortcutBackend(platform_name="darwin")
            self.assertFalse(darwin_backend.is_available())
            res_darwin = darwin_backend.register(
                ShortcutRegistration(shortcut_id="x", accelerator="Cmd+K"),
                on_trigger=lambda _sid: None,
            )
            self.assertEqual(res_darwin.status, "UNAVAILABLE")


class DesktopOverlayTests(unittest.TestCase):
    def test_protocols_are_runtime_checkable(self) -> None:
        self.assertIsInstance(_RecordingOverlayBackend(), OverlayBackend)
        self.assertIsInstance(NullOverlayBackend(), OverlayBackend)
        self.assertIsInstance(MacOSOverlayBackend(platform_name="linux"), OverlayBackend)

    def test_overlay_capability_gating_and_audit(self) -> None:
        backend = _RecordingOverlayBackend()
        audit_events: list[dict[str, object]] = []
        adapter = MacOSOverlayAdapter(
            capability_checker={CAPABILITY_DESKTOP_SHORTCUTS},
            backend=backend,
            audit_logger=audit_events.append,
        )

        self.assertEqual(adapter.set_always_on_top(True).status, "DENIED")
        self.assertEqual(adapter.set_frameless(True).status, "DENIED")
        self.assertEqual(adapter.set_click_through(True).status, "DENIED")
        self.assertEqual(adapter.set_opacity(0.5).status, "DENIED")
        self.assertEqual(adapter.configure_overlay(always_on_top=True, opacity=0.7).status, "DENIED")
        self.assertEqual(backend.applied, [])
        self.assertEqual(adapter.state, OverlayState())
        self.assertTrue(any(ev["action"] == "desktop_overlay_denied" for ev in audit_events))

    def test_overlay_opacity_and_flag_validation(self) -> None:
        self.assertEqual(validate_overlay_opacity(0.0), 0.0)
        self.assertEqual(validate_overlay_opacity(0.5), 0.5)
        self.assertEqual(validate_overlay_opacity(1), 1.0)

        for bad_opacity in (-0.01, 1.01, math.nan, math.inf, -math.inf, True, False, "0.5"):
            with self.subTest(bad_opacity=bad_opacity):
                with self.assertRaises(ValueError):
                    validate_overlay_opacity(bad_opacity)  # type: ignore[arg-type]

        backend = _RecordingOverlayBackend()
        adapter = MacOSOverlayAdapter(
            capability_checker={CAPABILITY_DESKTOP_OVERLAY},
            backend=backend,
        )
        with self.assertRaises(ValueError):
            adapter.set_opacity(1.5)
        with self.assertRaises(ValueError):
            adapter.set_always_on_top("yes")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            adapter.set_frameless(1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            adapter.set_click_through("false")  # type: ignore[arg-type]
        self.assertEqual(backend.applied, [])

    def test_overlay_state_updates_callbacks_and_events(self) -> None:
        backend = _RecordingOverlayBackend()
        observed_states: list[OverlayState] = []
        audit_events: list[dict[str, object]] = []
        adapter = MacOSOverlayAdapter(
            capability_checker={CAPABILITY_DESKTOP_OVERLAY},
            backend=backend,
            audit_logger=audit_events.append,
            on_change=observed_states.append,
        )

        r1 = adapter.set_always_on_top(True)
        self.assertIsInstance(r1, DesktopHookResult)
        self.assertIsInstance(r1, OverlayResult)
        self.assertEqual(r1.status, "OK")
        self.assertTrue(adapter.state.always_on_top)

        r2 = adapter.set_frameless(True)
        self.assertEqual(r2.status, "OK")
        self.assertTrue(adapter.state.frameless)

        r3 = adapter.set_click_through(True)
        self.assertEqual(r3.status, "OK")
        self.assertTrue(adapter.state.click_through)

        r4 = adapter.set_opacity(0.65)
        self.assertEqual(r4.status, "OK")
        self.assertAlmostEqual(adapter.state.opacity, 0.65)

        r5 = adapter.configure_overlay(
            config=OverlayConfig(always_on_top=False, click_through=False, opacity=0.9)
        )
        self.assertEqual(r5.status, "OK")
        self.assertEqual(
            adapter.state,
            OverlayState(always_on_top=False, frameless=True, click_through=False, opacity=0.9),
        )
        self.assertEqual(len(observed_states), 5)

        events = adapter.drain_events()
        self.assertEqual(len(events), 5)
        self.assertTrue(all(ev.event_type == "overlay.changed" for ev in events))
        self.assertTrue(all(ev.kind == "overlay.changed" for ev in events))
        self.assertAlmostEqual(float(events[-1].payload["opacity"]), 0.9)
        self.assertEqual(adapter.drain_events(), [])

        # Reset restores defaults
        reset_res = adapter.reset()
        self.assertEqual(reset_res.status, "OK")
        self.assertEqual(adapter.state, OverlayState())
        self.assertEqual(backend.reset_count, 1)

    def test_macos_overlay_backend_with_fake_nswindow(self) -> None:
        class _FakeOverlayWindow:
            def __init__(self) -> None:
                self.level = 0
                self._style_mask = 15  # titled | closable | miniaturizable | resizable
                self.ignores_mouse = False
                self.alpha = 1.0
                self.opaque = True

            def setLevel_(self, level: int) -> None:
                self.level = level

            def styleMask(self) -> int:
                return self._style_mask

            def setStyleMask_(self, mask: int) -> None:
                self._style_mask = mask

            def setIgnoresMouseEvents_(self, flag: bool) -> None:
                self.ignores_mouse = bool(flag)

            def setAlphaValue_(self, value: float) -> None:
                self.alpha = float(value)

            def setOpaque_(self, flag: bool) -> None:
                self.opaque = bool(flag)

        fake_appkit = type(
            "AppKit",
            (),
            {
                "NSFloatingWindowLevel": 3,
                "NSNormalWindowLevel": 0,
                "NSWindowStyleMaskBorderless": 0,
            },
        )
        win = _FakeOverlayWindow()

        with patch.dict("sys.modules", {"AppKit": fake_appkit}):
            backend = MacOSOverlayBackend(window=win, platform_name="darwin")
            self.assertTrue(backend.is_available())

            applied = backend.apply(
                OverlayState(always_on_top=True, frameless=True, click_through=True, opacity=0.75)
            )
            self.assertEqual(applied.status, "OK")
            self.assertEqual(win.level, 3)
            self.assertEqual(win.styleMask(), 0)
            self.assertTrue(win.ignores_mouse)
            self.assertAlmostEqual(win.alpha, 0.75)
            self.assertFalse(win.opaque)

            # Reset restores baseline style mask and normal window behavior
            reset_res = backend.reset()
            self.assertEqual(reset_res.status, "OK")
            self.assertEqual(win.level, 0)
            self.assertEqual(win.styleMask(), 15)
            self.assertFalse(win.ignores_mouse)
            self.assertAlmostEqual(win.alpha, 1.0)
            self.assertTrue(win.opaque)

    def test_overlay_graceful_degradation_on_linux_and_without_window(self) -> None:
        adapter = MacOSOverlayAdapter(
            capability_checker={CAPABILITY_DESKTOP_OVERLAY},
            platform_name="linux",
        )
        self.assertFalse(adapter.is_available)
        res = adapter.set_always_on_top(True)
        self.assertEqual(res.status, "UNAVAILABLE")
        self.assertEqual(res.backend, "headless")
        self.assertFalse(adapter.state.always_on_top)

        with patch.dict("sys.modules", {"AppKit": None}):
            darwin_backend = MacOSOverlayBackend(window=object(), platform_name="darwin")
            self.assertFalse(darwin_backend.is_available())
            self.assertEqual(darwin_backend.apply(OverlayState(always_on_top=True)).status, "UNAVAILABLE")


class TitlebarStyleChromeTests(unittest.TestCase):
    def test_normalize_titlebar_style_validation(self) -> None:
        self.assertEqual(VALID_TITLEBAR_STYLES, ("default", "hidden_inset", "hidden"))
        self.assertEqual(normalize_titlebar_style(None), "default")
        self.assertEqual(normalize_titlebar_style("default"), "default")
        self.assertEqual(normalize_titlebar_style("  HIDDEN_INSET "), "hidden_inset")
        self.assertEqual(normalize_titlebar_style("Hidden"), "hidden")

        for invalid in ("", "   ", "frameless", "transparent", "custom", 42):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    normalize_titlebar_style(invalid)  # type: ignore[arg-type]

    def _build_fake_appkit_env(self):
        created_windows: list[object] = []

        class _FakeRect:
            def __init__(self, x: float, y: float, w: float, h: float) -> None:
                self.origin = type("Origin", (), {"x": x, "y": y})()
                self.size = type("Size", (), {"width": w, "height": h})()

        class _FakeSuperview:
            def __init__(self, height: float = 40.0) -> None:
                self._frame = _FakeRect(0.0, 0.0, 600.0, height)

            def frame(self):
                return self._frame

        class _FakeButton:
            def __init__(self, button_id: int, superview: _FakeSuperview) -> None:
                self.button_id = button_id
                self.hidden = False
                self._superview = superview
                self._frame = _FakeRect(7.0 + button_id * 20.0, 10.0, 12.0, 12.0)
                self.frame_origins: list[tuple[float, float]] = []

            def setHidden_(self, flag: bool) -> None:
                self.hidden = bool(flag)

            def frame(self):
                return self._frame

            def superview(self):
                return self._superview

            def setFrameOrigin_(self, origin) -> None:
                pt = (float(origin[0]), float(origin[1]))
                self.frame_origins.append(pt)
                self._frame = _FakeRect(pt[0], pt[1], self._frame.size.width, self._frame.size.height)

        class _FakeContentView:
            def __init__(self) -> None:
                self.wants_layer = False
                self.layer = None

            def setWantsLayer_(self, flag: bool) -> None:
                self.wants_layer = bool(flag)

            def setLayer_(self, layer) -> None:
                self.layer = layer

        class _FakeNSWindow:
            def __init__(self) -> None:
                self._style_mask = 0
                self.title = ""
                self.titlebar_transparent = False
                self.title_visibility = 0
                self.movable_by_bg = False
                self._content_view = _FakeContentView()
                self._superview = _FakeSuperview(height=40.0)
                self._buttons = {
                    0: _FakeButton(0, self._superview),
                    1: _FakeButton(1, self._superview),
                    2: _FakeButton(2, self._superview),
                }

            @classmethod
            def alloc(cls):
                win = cls()
                created_windows.append(win)
                return win

            def initWithContentRect_styleMask_backing_defer_(self, _frame, style, _backing, _defer):
                self._style_mask = int(style)
                return self

            def styleMask(self) -> int:
                return self._style_mask

            def setStyleMask_(self, mask: int) -> None:
                self._style_mask = int(mask)

            def setTitle_(self, title: str) -> None:
                self.title = title

            def setTitlebarAppearsTransparent_(self, flag: bool) -> None:
                self.titlebar_transparent = bool(flag)

            def setTitleVisibility_(self, vis: int) -> None:
                self.title_visibility = int(vis)

            def setMovableByWindowBackground_(self, flag: bool) -> None:
                self.movable_by_bg = bool(flag)

            def standardWindowButton_(self, btn_id: int):
                return self._buttons.get(btn_id)

            def contentView(self):
                return self._content_view

            def makeKeyAndOrderFront_(self, _sender) -> None:
                pass

            def setContentMinSize_(self, _size) -> None:
                pass

            def setContentMaxSize_(self, _size) -> None:
                pass

        class _FakeLayer:
            def __init__(self) -> None:
                self.gravity = None

            @classmethod
            def layer(cls):
                return cls()

            def setContentsGravity_(self, gravity: str) -> None:
                self.gravity = gravity

        class _FakeApp:
            def setActivationPolicy_(self, _policy) -> None:
                pass

            def setApplicationIconImage_(self, _img) -> None:
                pass

            def activateIgnoringOtherApps_(self, _flag: bool) -> None:
                pass

            def setMainMenu_(self, _menu) -> None:
                pass

        fake_app = _FakeApp()
        fake_appkit = type(
            "AppKit",
            (),
            {
                "NSApp": lambda: fake_app,
                "NSApplication": type("NSApplication", (), {"sharedApplication": staticmethod(lambda: fake_app)}),
                "NSApplicationActivationPolicyRegular": 0,
                "NSBackingStoreBuffered": 2,
                "NSBezierPath": object,
                "NSColor": object,
                "NSImage": object,
                "NSMakeRect": lambda x, y, w, h: _FakeRect(x, y, w, h),
                "NSWindow": _FakeNSWindow,
                "NSWindowStyleMaskTitled": 1 << 0,
                "NSWindowStyleMaskClosable": 1 << 1,
                "NSWindowStyleMaskMiniaturizable": 1 << 2,
                "NSWindowStyleMaskResizable": 1 << 3,
                "NSWindowStyleMaskFullSizeContentView": 1 << 15,
                "NSWindowTitleVisible": 0,
                "NSWindowTitleHidden": 1,
                "NSWindowCloseButton": 0,
                "NSWindowMiniaturizeButton": 1,
                "NSWindowZoomButton": 2,
            },
        )
        fake_quartz = type("Quartz", (), {"CALayer": _FakeLayer, "CAMetalLayer": _FakeLayer})
        return fake_appkit, fake_quartz, created_windows

    def test_create_window_default_hidden_inset_and_hidden_titlebar_styles(self) -> None:
        fake_appkit, fake_quartz, created_windows = self._build_fake_appkit_env()
        full_size_mask = 1 << 15

        with patch.dict("sys.modules", {"AppKit": fake_appkit, "Quartz": fake_quartz}):
            ws = AppKitWindowSystem()

            # 1. default
            h_default = ws.create_window(800, 600, "Default", titlebar_style="default")
            w_def = h_default.window
            self.assertEqual(w_def.styleMask() & full_size_mask, 0)
            self.assertFalse(w_def.titlebar_transparent)
            self.assertEqual(w_def.title_visibility, 0)
            self.assertFalse(w_def.movable_by_bg)
            self.assertTrue(all(not btn.hidden for btn in w_def._buttons.values()))

            # 2. hidden_inset (with custom inset)
            h_inset = ws.create_window(
                800,
                600,
                "Inset",
                titlebar_style="hidden_inset",
                traffic_light_inset=(20.0, 14.0),
            )
            w_inset = h_inset.window
            self.assertNotEqual(w_inset.styleMask() & full_size_mask, 0)
            self.assertTrue(w_inset.titlebar_transparent)
            self.assertEqual(w_inset.title_visibility, 1)
            self.assertTrue(w_inset.movable_by_bg)
            self.assertTrue(all(not btn.hidden for btn in w_inset._buttons.values()))
            # Close button x should start at inset_x=20.0, subsequent buttons spaced horizontally
            self.assertEqual(w_inset._buttons[0].frame_origins[-1][0], 20.0)
            self.assertGreater(
                w_inset._buttons[1].frame_origins[-1][0],
                w_inset._buttons[0].frame_origins[-1][0],
            )
            self.assertGreater(
                w_inset._buttons[2].frame_origins[-1][0],
                w_inset._buttons[1].frame_origins[-1][0],
            )

            # 3. hidden
            h_hidden = ws.create_window(800, 600, "Hidden", titlebar_style="hidden")
            w_hid = h_hidden.window
            self.assertNotEqual(w_hid.styleMask() & full_size_mask, 0)
            self.assertTrue(w_hid.titlebar_transparent)
            self.assertEqual(w_hid.title_visibility, 1)
            self.assertTrue(w_hid.movable_by_bg)
            self.assertTrue(all(btn.hidden for btn in w_hid._buttons.values()))

            # 4. Dynamic transition back to default via apply_titlebar_style
            applied = ws.apply_titlebar_style(w_hid, "default")
            self.assertEqual(applied, "default")
            self.assertEqual(w_hid.styleMask() & full_size_mask, 0)
            self.assertFalse(w_hid.titlebar_transparent)
            self.assertEqual(w_hid.title_visibility, 0)
            self.assertTrue(all(not btn.hidden for btn in w_hid._buttons.values()))

        self.assertEqual(len(created_windows), 3)

    def test_invalid_titlebar_style_or_inset_raises_before_appkit_import(self) -> None:
        self.assertEqual(len(DEFAULT_TRAFFIC_LIGHT_INSET), 2)
        with patch.dict("sys.modules", {"AppKit": None, "Quartz": None}):
            ws = AppKitWindowSystem()
            with self.assertRaises(ValueError):
                ws.create_window(400, 300, "Bad", titlebar_style="invalid")
            with self.assertRaises(ValueError):
                ws.create_window(400, 300, "BadInset", titlebar_style="hidden_inset", traffic_light_inset=(-1.0, 10.0))
            with self.assertRaises(ValueError):
                ws.apply_titlebar_style(object(), "bad_style")


class DesktopHooksFacadeAndLazyImportTests(unittest.TestCase):
    def test_facade_wires_shortcuts_and_overlay_and_aggregates_events(self) -> None:
        shortcut_backend = _RecordingShortcutBackend()
        overlay_backend = _RecordingOverlayBackend()
        hooks = MacOSDesktopHooks(
            capability_checker={
                CAPABILITY_DESKTOP_NOTIFICATIONS,
                CAPABILITY_DESKTOP_TRAY,
                CAPABILITY_DESKTOP_SHORTCUTS,
                CAPABILITY_DESKTOP_OVERLAY,
            },
            shortcut_backend=shortcut_backend,
            overlay_backend=overlay_backend,
            platform_name="linux",
        )

        self.assertEqual(hooks.shortcuts.register_shortcut("toggle", "Cmd+Shift+K").status, "OK")
        self.assertEqual(hooks.overlay.set_always_on_top(True).status, "OK")
        shortcut_backend.simulate_trigger("toggle")

        events = hooks.drain_events()
        types = [ev.event_type for ev in events]
        self.assertIn("overlay.changed", types)
        self.assertIn("shortcut.triggered", types)
        self.assertEqual(hooks.drain_events(), [])

        hooks.close()
        self.assertEqual(shortcut_backend.unregister_all_calls, 1)
        self.assertEqual(overlay_backend.reset_count, 1)

    def test_macos_package_lazy_exports_chrome_symbols(self) -> None:
        import luvatrix_core.platform.macos as macos_pkg

        self.assertIs(macos_pkg.CAPABILITY_DESKTOP_SHORTCUTS, CAPABILITY_DESKTOP_SHORTCUTS)
        self.assertIs(macos_pkg.CAPABILITY_DESKTOP_OVERLAY, CAPABILITY_DESKTOP_OVERLAY)
        self.assertIs(macos_pkg.DesktopHookResult, DesktopHookResult)
        self.assertIs(macos_pkg.MacOSShortcutsAdapter, MacOSShortcutsAdapter)
        self.assertIs(macos_pkg.MacOSOverlayAdapter, MacOSOverlayAdapter)
        self.assertIs(macos_pkg.normalize_accelerator, normalize_accelerator)
        self.assertIs(macos_pkg.normalize_titlebar_style, normalize_titlebar_style)

    def test_subprocess_lazy_import_isolation_loads_zero_pyobjc(self) -> None:
        code = """
import json, sys
import luvatrix_core.platform.macos as macos_pkg
from luvatrix_core.platform.macos.desktop_hooks import (
    CAPABILITY_DESKTOP_OVERLAY,
    CAPABILITY_DESKTOP_SHORTCUTS,
    MacOSDesktopHooks,
    normalize_accelerator,
)
from luvatrix_core.platform.macos.window_system import (
    AppKitWindowSystem,
    normalize_titlebar_style,
)

assert normalize_accelerator("shift+cmd+k") == "Cmd+Shift+K"
assert normalize_titlebar_style("hidden_inset") == "hidden_inset"
hooks = MacOSDesktopHooks(
    capability_checker={CAPABILITY_DESKTOP_SHORTCUTS, CAPABILITY_DESKTOP_OVERLAY},
    platform_name="linux",
)
assert hooks.shortcuts.register_shortcut("k", "Cmd+Shift+K").status == "UNAVAILABLE"
assert hooks.overlay.set_always_on_top(True).status == "UNAVAILABLE"
_ = AppKitWindowSystem()
_ = macos_pkg.MacOSOverlayAdapter

forbidden = [
    "AppKit",
    "Foundation",
    "Quartz",
    "QuartzCore",
    "UserNotifications",
    "Cocoa",
    "Metal",
    "objc",
]
loaded = [name for name in forbidden if name in sys.modules]
print(json.dumps({"loaded": loaded}))
"""
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout.strip())
        self.assertEqual(payload["loaded"], [])


if __name__ == "__main__":
    unittest.main()
