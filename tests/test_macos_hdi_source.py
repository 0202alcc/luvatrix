from __future__ import annotations

from collections import deque
import sys
import types
import unittest

from luvatrix_core.platform.macos.hdi_source import MacOSWindowHDISource, _read_pressed_mouse_buttons_mask, _to_top_left_y


class MacOSHDISourceTests(unittest.TestCase):
    def test_to_top_left_y_converts_and_clamps(self) -> None:
        self.assertEqual(_to_top_left_y(99.0, 100.0), 0.0)
        self.assertEqual(_to_top_left_y(0.0, 100.0), 99.0)
        self.assertEqual(_to_top_left_y(-10.0, 100.0), 99.0)
        self.assertEqual(_to_top_left_y(1000.0, 100.0), 0.0)

    def test_scroll_deltas_preserve_user_direction_preference(self) -> None:
        """NSEvent scrollingDelta already carries the user's natural-scroll
        orientation (the system flips the value per the
        com.apple.swipescrolldirection pref; isDirectionInvertedFromDevice
        reports that). A fixed sign flip on top inverts exactly one
        preference group — traditional users (pref=0) scrolled against
        every other app on their machine. Deltas must pass through with
        their sign preserved; only the line/pixel scale applies."""
        from luvatrix_core.platform.macos.hdi_source import _scroll_content_deltas

        dx, dy = _scroll_content_deltas(2.0, 3.0, precise=False)
        self.assertEqual((dx, dy), (2.0 * 120.0, 3.0 * 120.0))
        dx, dy = _scroll_content_deltas(-2.0, -3.0, precise=True)
        self.assertEqual((dx, dy), (-2.0 * 48.0, -3.0 * 48.0))

    def test_poll_prefers_window_local_mouse_location(self) -> None:
        class _Size:
            width = 200.0
            height = 100.0

        class _Bounds:
            size = _Size()

        class _View:
            def bounds(self):
                return _Bounds()

            def convertPoint_fromView_(self, point, _view):
                return point

        class _Window:
            def __init__(self) -> None:
                self._view = _View()

            def contentView(self):
                return self._view

            def mouseLocationOutsideOfEventStream(self):
                return types.SimpleNamespace(x=123.0, y=40.0)

            def convertPointFromScreen_(self, point):
                return point

        fake_appkit = types.SimpleNamespace(
            NSEvent=types.SimpleNamespace(
                mouseLocation=lambda: (_ for _ in ()).throw(RuntimeError("global path should not be used"))
            )
        )

        source = object.__new__(MacOSWindowHDISource)
        source._window_handle = types.SimpleNamespace(window=_Window())
        source._next_id = 1
        source._queued_events = deque()
        source._monitor = None
        source._last_mouse_buttons_mask = 0
        source._iohid = None  # exercise NSEvent fallback path
        source._last_window_active_local = True
        prev = sys.modules.get("AppKit")
        sys.modules["AppKit"] = fake_appkit
        try:
            events = source.poll(window_active=True, ts_ns=42)
        finally:
            if prev is None:
                sys.modules.pop("AppKit", None)
            else:
                sys.modules["AppKit"] = prev

        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event.event_type, "pointer_move")
        self.assertEqual(event.status, "OK")
        self.assertIsInstance(event.payload, dict)
        payload = event.payload or {}
        self.assertAlmostEqual(float(payload.get("x", -1.0)), 123.0)
        self.assertAlmostEqual(float(payload.get("y", -1.0)), 59.0)

    def test_poll_synthesizes_click_from_pressed_buttons(self) -> None:
        class _Size:
            width = 200.0
            height = 100.0

        class _Bounds:
            size = _Size()

        class _View:
            def bounds(self):
                return _Bounds()

            def convertPoint_fromView_(self, point, _view):
                return point

        class _Window:
            def __init__(self) -> None:
                self._view = _View()

            def contentView(self):
                return self._view

            def mouseLocationOutsideOfEventStream(self):
                return types.SimpleNamespace(x=50.0, y=30.0)

            def convertPointFromScreen_(self, point):
                return point

        state = {"mask": 0}
        fake_appkit = types.SimpleNamespace(
            NSEvent=types.SimpleNamespace(
                mouseLocation=lambda: types.SimpleNamespace(x=0.0, y=0.0),
                pressedMouseButtons=lambda: state["mask"],
            )
        )

        source = object.__new__(MacOSWindowHDISource)
        source._window_handle = types.SimpleNamespace(window=_Window())
        source._next_id = 1
        source._queued_events = deque()
        source._monitor = None
        source._last_mouse_buttons_mask = 0
        source._iohid = None  # exercise NSEvent fallback path
        source._last_window_active_local = True
        prev = sys.modules.get("AppKit")
        sys.modules["AppKit"] = fake_appkit
        try:
            state["mask"] = 1
            events_down = source.poll(window_active=True, ts_ns=100)
            state["mask"] = 0
            events_up = source.poll(window_active=True, ts_ns=200)
        finally:
            if prev is None:
                sys.modules.pop("AppKit", None)
            else:
                sys.modules["AppKit"] = prev

        click_down = next(e for e in events_down if e.event_type == "click")
        click_up = next(e for e in events_up if e.event_type == "click")
        self.assertEqual(click_down.payload.get("phase"), "down")
        self.assertEqual(click_up.payload.get("phase"), "up")

    def test_read_pressed_mouse_buttons_mask_uses_nsevent_first(self) -> None:
        fake_nsevent = types.SimpleNamespace(pressedMouseButtons=lambda: 3)
        self.assertEqual(_read_pressed_mouse_buttons_mask(NSEvent=fake_nsevent), 3)

    def test_poll_uses_iohid_screen_position(self) -> None:
        """When _iohid is set, poll() emits pointer_move using IOKit screen coords."""

        class _Bounds:
            class size:
                height = 100.0

        class _View:
            def bounds(self):
                return _Bounds()

        class _Frame:
            class origin:
                x = 50.0
                y = 20.0

        class _Window:
            def contentView(self):
                return _View()

            def frame(self):
                return _Frame()

        class _FakeIOHID:
            def drain_events(self):
                return []

            def current_screen_xy(self):
                # Screen x=150, y=70 in NSEvent bottom-left coords.
                return (150.0, 70.0)

            def current_buttons_mask(self):
                return 0

        source = object.__new__(MacOSWindowHDISource)
        source._window_handle = types.SimpleNamespace(window=_Window())
        source._next_id = 1
        source._queued_events = deque()
        source._monitor = None
        source._last_mouse_buttons_mask = 0
        source._iohid = _FakeIOHID()
        source._last_window_active_local = True

        events = source.poll(window_active=True, ts_ns=99)

        move = next(e for e in events if e.event_type == "pointer_move")
        payload = move.payload or {}
        # window-local x: 150 - 50 = 100
        self.assertAlmostEqual(float(payload["x"]), 100.0)
        # window-local y (top-left): _to_top_left_y(70 - 20, 100) = _to_top_left_y(50, 100) = 49
        self.assertAlmostEqual(float(payload["y"]), 49.0)

    def test_poll_iohid_suppresses_stationary_pointer_move(self) -> None:
        class _Bounds:
            class size:
                height = 100.0

        class _View:
            def bounds(self):
                return _Bounds()

        class _Frame:
            class origin:
                x = 0.0
                y = 0.0

        class _Window:
            def contentView(self):
                return _View()

            def frame(self):
                return _Frame()

        class _FakeIOHID:
            def drain_events(self):
                return []

            def current_screen_xy(self):
                return (12.0, 34.0)

            def current_buttons_mask(self):
                return 0

        source = object.__new__(MacOSWindowHDISource)
        source._window_handle = types.SimpleNamespace(window=_Window())
        source._next_id = 1
        source._queued_events = deque()
        source._monitor = None
        source._last_mouse_buttons_mask = 0
        source._last_pointer_payload = None
        source._iohid = _FakeIOHID()
        source._last_window_active_local = True

        first = source.poll(window_active=True, ts_ns=1)
        second = source.poll(window_active=True, ts_ns=2)

        self.assertEqual([event.event_type for event in first], ["pointer_move"])
        self.assertEqual(second, [])

    def test_queue_event_coalesces_scroll_burst_before_hdi_thread(self) -> None:
        from luvatrix_core.core.hdi_thread import HDIEvent

        source = object.__new__(MacOSWindowHDISource)
        source._queued_events = deque()
        source._next_id = 1

        source._queue_event(
            HDIEvent(
                event_id=1,
                ts_ns=1,
                window_id="w",
                device="trackpad",
                event_type="scroll",
                status="OK",
                payload={
                    "x": 10.0,
                    "y": 20.0,
                    "delta_x": 1.0,
                    "delta_y": 2.0,
                    "phase": "changed",
                    "momentum_phase": "none",
                },
            )
        )
        source._queue_event(
            HDIEvent(
                event_id=2,
                ts_ns=2,
                window_id="w",
                device="trackpad",
                event_type="scroll",
                status="OK",
                payload={
                    "x": 12.0,
                    "y": 22.0,
                    "delta_x": 3.0,
                    "delta_y": 4.0,
                    "phase": "changed",
                    "momentum_phase": "none",
                },
            )
        )

        self.assertEqual(len(source._queued_events), 1)
        payload = source._queued_events[0].payload
        assert isinstance(payload, dict)
        self.assertEqual(payload["x"], 12.0)
        self.assertEqual(payload["y"], 22.0)
        self.assertAlmostEqual(float(payload["delta_x"]), 4.0)
        self.assertAlmostEqual(float(payload["delta_y"]), 6.0)
        self.assertEqual(payload["coalesced_count"], 2)

    def test_poll_iohid_flushes_on_activation(self) -> None:
        """Events accumulated while inactive are discarded on window re-activation."""
        from luvatrix_core.core.hdi_thread import HDIEvent

        class _Bounds:
            class size:
                height = 100.0

        class _View:
            def bounds(self):
                return _Bounds()

        class _Frame:
            class origin:
                x = 0.0
                y = 0.0

        class _Window:
            def contentView(self):
                return _View()

            def frame(self):
                return _Frame()

        stale_event = HDIEvent(
            event_id=0, ts_ns=1, window_id="", device="keyboard",
            event_type="key_down", status="OK", payload={"key": "a", "code": 0},
        )

        drained = []

        class _FakeIOHID:
            def __init__(self):
                self._pending = [stale_event]

            def drain_events(self):
                out = list(self._pending)
                drained.extend(out)
                self._pending.clear()
                return out

            def calibrate_position(self, x, y):
                pass

            def current_screen_xy(self):
                return (0.0, 0.0)

            def current_buttons_mask(self):
                return 0

        fake_appkit = types.SimpleNamespace(
            NSEvent=types.SimpleNamespace(mouseLocation=lambda: types.SimpleNamespace(x=0.0, y=0.0))
        )

        source = object.__new__(MacOSWindowHDISource)
        source._window_handle = types.SimpleNamespace(window=_Window())
        source._next_id = 1
        source._queued_events = deque()
        source._monitor = None
        source._last_mouse_buttons_mask = 0
        source._iohid = _FakeIOHID()
        source._last_window_active_local = False  # was inactive

        prev = sys.modules.get("AppKit")
        sys.modules["AppKit"] = fake_appkit
        try:
            events = source.poll(window_active=True, ts_ns=1)
        finally:
            if prev is None:
                sys.modules.pop("AppKit", None)
            else:
                sys.modules["AppKit"] = prev

        # The stale keyboard event was drained-and-discarded on activation,
        # so it must not appear in the returned events.
        keyboard_events = [e for e in events if e.device == "keyboard"]
        self.assertEqual(keyboard_events, [])
        self.assertEqual(len(drained), 1)  # drain WAS called (to discard)

    def test_wakeup_callback_fires_on_queued_event_and_forwards_to_iohid(self) -> None:
        from luvatrix_core.core.hdi_thread import HDIEvent

        wakes = [0]
        forwarded: list[object] = []

        class _FakeIOHID:
            def set_wakeup_callback(self, cb) -> None:
                forwarded.append(cb)

            def stop(self) -> None:
                pass

        source = object.__new__(MacOSWindowHDISource)
        source._queued_events = deque()
        source._next_id = 1
        source._monitor = None
        source._iohid = _FakeIOHID()
        source._wakeup_callback = None

        cb = lambda: wakes.__setitem__(0, wakes[0] + 1)
        source.set_wakeup_callback(cb)
        self.assertEqual(forwarded, [cb])

        source._queue_event(
            HDIEvent(1, 1, "w", "trackpad", "scroll", "OK", {"x": 1.0, "y": 2.0, "delta_x": 0.0, "delta_y": 1.0})
        )
        self.assertEqual(wakes[0], 1)

        source.close()
        self.assertIsNone(forwarded[-1])

    def test_gated_and_presenter_hdi_sources_forward_wakeup_callback(self) -> None:
        import main
        from luvatrix_core.core.native_controls import GatedHDIEventSource

        wakes = [0]
        received_callbacks: list[object] = []

        class _LeafSource:
            def set_wakeup_callback(self, cb) -> None:
                received_callbacks.append(cb)

            def poll(self, window_active: bool, ts_ns: int):
                return []

        class _AllowAllGate:
            def suppress_keyboard(self) -> bool:
                return False

            def consume_point(self, x: float, y: float) -> bool:
                return False

        proxy = main._MacOSPresenterHDISource()
        cb = lambda: wakes.__setitem__(0, wakes[0] + 1)
        proxy.set_wakeup_callback(cb)
        gated = GatedHDIEventSource(_LeafSource(), _AllowAllGate())
        proxy.inject(gated)

        self.assertEqual(received_callbacks, [cb])
        # Injecting a real source must wake HDIThread once immediately.
        self.assertEqual(wakes[0], 1)

    def test_main_macos_hdi_avoids_1000hz_busy_polling(self) -> None:
        from pathlib import Path

        main_src = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
        self.assertNotIn("1.0 / 1000.0", main_src)


if __name__ == "__main__":
    unittest.main()
