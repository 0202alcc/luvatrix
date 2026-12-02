from __future__ import annotations

import unittest
from unittest.mock import patch

from luvatrix_core.platform.macos import window_system


class _FakeNSObject:
    @classmethod
    def alloc(cls):
        return cls()


class _ExistingTarget:
    @classmethod
    def alloc(cls):
        return cls()


class _FakeNSMenuItem:
    def __init__(self) -> None:
        self.title = None
        self.action = None
        self.key_equivalent = None
        self.enabled = True
        self.target = None
        self.tag = 0
        self.submenu = None

    @classmethod
    def alloc(cls):
        return cls()

    def initWithTitle_action_keyEquivalent_(self, title, action, key_equivalent):
        self.title = title
        self.action = action
        self.key_equivalent = key_equivalent
        return self

    def setEnabled_(self, enabled):
        self.enabled = enabled

    def setTarget_(self, target):
        self.target = target

    def setTag_(self, tag):
        self.tag = tag


class _FakeNSMenu:
    def __init__(self) -> None:
        self.title = None
        self.items: list[_FakeNSMenuItem] = []

    @classmethod
    def alloc(cls):
        return cls()

    def initWithTitle_(self, title):
        self.title = title
        return self

    def addItem_(self, item):
        self.items.append(item)

    def setSubmenu_forItem_(self, menu, item):
        item.submenu = menu


class _FakeApp:
    def __init__(self) -> None:
        self.main_menu = None

    def setMainMenu_(self, menu):
        self.main_menu = menu


def _install_menu_with_fake_appkit(menu_config=None) -> tuple[_FakeApp, _FakeNSMenu]:
    app = _FakeApp()
    fake_appkit = type("AppKit", (), {"NSMenu": _FakeNSMenu, "NSMenuItem": _FakeNSMenuItem})
    with patch.dict("sys.modules", {"AppKit": fake_appkit}):
        window_system.AppKitWindowSystem()._install_main_menu(app=app, menu_config=menu_config)
    return app, app.main_menu


class MacOSMainMenuEditSectionTests(unittest.TestCase):
    """The Edit menu must carry real standard items: key equivalents only reach
    the first responder (e.g. an NSTextField) when menu traversal finds a menu
    item with that equivalent. A disabled placeholder swallows ⌘V/⌘X/⌘C/⌘A."""

    def _edit_menu(self) -> _FakeNSMenu:
        _, main_menu = _install_menu_with_fake_appkit()
        edit_item = next(item for item in main_menu.items if item.title == "Edit")
        return edit_item.submenu

    def test_edit_menu_spec_is_standard_editing_items(self) -> None:
        self.assertEqual(
            window_system._STANDARD_EDIT_MENU_ITEMS,
            (
                ("Cut", "cut:", "x"),
                ("Copy", "copy:", "c"),
                ("Paste", "paste:", "v"),
                ("Select All", "selectAll:", "a"),
            ),
        )

    def test_edit_menu_has_standard_items_with_key_equivalents(self) -> None:
        edit_menu = self._edit_menu()
        entries = [(item.title, item.action, item.key_equivalent) for item in edit_menu.items]
        self.assertEqual(
            entries,
            [
                ("Cut", "cut:", "x"),
                ("Copy", "copy:", "c"),
                ("Paste", "paste:", "v"),
                ("Select All", "selectAll:", "a"),
            ],
        )

    def test_edit_menu_items_use_responder_chain_dispatch(self) -> None:
        # Nil target routes cut:/copy:/paste:/selectAll: down the responder
        # chain, so the focused NSTextField receives them; items stay enabled
        # for AppKit's automatic menu validation.
        for item in self._edit_menu().items:
            self.assertIsNone(item.target)
            self.assertTrue(item.enabled)

    def test_other_sections_keep_disabled_placeholder(self) -> None:
        _, main_menu = _install_menu_with_fake_appkit()
        file_item = next(item for item in main_menu.items if item.title == "File")
        placeholders = file_item.submenu.items
        self.assertEqual(len(placeholders), 1)
        self.assertEqual(placeholders[0].title, "No Action")
        self.assertFalse(placeholders[0].enabled)


class MacOSWindowSystemTargetClassTests(unittest.TestCase):
    def setUp(self) -> None:
        window_system._MENU_ACTION_TARGET_CLASS = None

    def tearDown(self) -> None:
        window_system._MENU_ACTION_TARGET_CLASS = None

    def test_alloc_uses_existing_objc_target_class_when_registered(self) -> None:
        class _FakeObjC:
            @staticmethod
            def lookUpClass(name: str):
                if name != "_LuvatrixDebugMenuTarget":
                    raise LookupError(name)
                return _ExistingTarget

        with patch.dict("sys.modules", {"Foundation": type("F", (), {"NSObject": _FakeNSObject}), "objc": _FakeObjC}):
            target = window_system._MenuActionTarget.alloc()
        self.assertIsInstance(target, _ExistingTarget)
        self.assertIs(window_system._MENU_ACTION_TARGET_CLASS, _ExistingTarget)

    def test_resolver_caches_dynamic_target_class(self) -> None:
        class _FakeObjC:
            calls = 0

            @classmethod
            def lookUpClass(cls, _name: str):
                cls.calls += 1
                raise LookupError("missing")

        with patch.dict("sys.modules", {"Foundation": type("F", (), {"NSObject": _FakeNSObject}), "objc": _FakeObjC}):
            first = window_system._resolve_menu_action_target_class()
            second = window_system._resolve_menu_action_target_class()
        self.assertIsNotNone(first)
        self.assertIs(first, second)
        self.assertEqual(_FakeObjC.calls, 1)

    def test_alloc_falls_back_without_foundation(self) -> None:
        with patch.dict("sys.modules", {"Foundation": None}):
            target = window_system._MenuActionTarget.alloc()
        self.assertIsInstance(target, window_system._MenuActionTarget)


class MacOSWindowSystemPumpEventsAutoreleaseTests(unittest.TestCase):
    def test_pump_events_wraps_event_drain_in_autorelease_pool(self) -> None:
        events_seen: list[tuple[str, int]] = []
        pool_state = {"enters": 0, "exits": 0, "depth": 0}

        class _Pool:
            def __enter__(self):
                pool_state["enters"] += 1
                pool_state["depth"] += 1
                return self

            def __exit__(self, exc_type, exc, tb):
                pool_state["depth"] -= 1
                pool_state["exits"] += 1
                return False

        class _FakePumpApp:
            def __init__(self) -> None:
                self._events = ["ev1", None]

            def nextEventMatchingMask_untilDate_inMode_dequeue_(self, *_args):
                events_seen.append(("nextEvent", pool_state["depth"]))
                return self._events.pop(0)

            def sendEvent_(self, ev) -> None:
                events_seen.append((f"sendEvent:{ev}", pool_state["depth"]))

            def updateWindows(self) -> None:
                events_seen.append(("updateWindows", pool_state["depth"]))

        app = _FakePumpApp()
        fake_appkit = type(
            "AppKit",
            (),
            {"NSDefaultRunLoopMode": "default", "NSEventMaskAny": 0xFFFFFFFF},
        )
        fake_foundation = type(
            "Foundation",
            (),
            {"NSDate": type("NSDate", (), {"dateWithTimeIntervalSinceNow_": staticmethod(lambda _t: "now")})},
        )
        fake_objc = type("objc", (), {"autorelease_pool": staticmethod(lambda: _Pool())})

        ws = window_system.AppKitWindowSystem()
        with (
            patch.object(ws, "_imports", return_value={"NSApp": lambda: app}),
            patch.dict(
                "sys.modules",
                {"AppKit": fake_appkit, "Foundation": fake_foundation, "objc": fake_objc},
            ),
        ):
            ws.pump_events()

        self.assertEqual(pool_state["enters"], 1)
        self.assertEqual(pool_state["exits"], 1)
        self.assertEqual(pool_state["depth"], 0)
        self.assertTrue(all(depth >= 1 for _, depth in events_seen))


class MacOSMetalOwnershipMetadataTests(unittest.TestCase):
    """pyobjc-framework-Metal==12.1 omits `already_retained: True` on Metal
    `new*` selectors, leaving retainCount==2 and permanently leaking GPU
    IOAccelerator allocations when Python drops/evicts MTLTexture/MTLBuffer."""

    REQUIRED_SELECTORS = (
        b"newTextureWithDescriptor:",
        b"newBufferWithLength:options:",
        b"newBufferWithBytes:length:options:",
        b"newBufferWithBytesNoCopy:length:options:deallocator:",
        b"newCommandQueue",
        b"newSamplerStateWithDescriptor:",
        b"newLibraryWithSource:options:error:",
        b"newRenderPipelineStateWithDescriptor:error:",
        b"newComputePipelineStateWithFunction:error:",
        b"newFunctionWithName:",
    )

    def test_registers_already_retained_for_all_metal_new_selectors_and_codebase_calls(self) -> None:
        from pathlib import Path
        import re

        recorded: list[tuple[bytes, bytes, dict]] = []

        def fake_register(cls_name: bytes, selector: bytes, metadata: dict) -> None:
            recorded.append((cls_name, selector, metadata))

        fake_objc = type("objc", (), {"registerMetaDataForSelector": staticmethod(fake_register)})
        with patch.dict("sys.modules", {"objc": fake_objc}):
            ok = window_system.ensure_metal_ownership_metadata()

        self.assertTrue(ok)
        by_selector = {sel: (cls_name, meta) for cls_name, sel, meta in recorded}
        for sel in self.REQUIRED_SELECTORS:
            self.assertIn(sel, by_selector, f"missing ownership metadata for {sel!r}")
            cls_name, meta = by_selector[sel]
            self.assertEqual(cls_name, b"NSObject")
            self.assertIs(meta.get("retval", {}).get("already_retained"), True)

        # Preserve out-param and C-buffer argument metadata so Metal calls do not lose tuple unpacking or bytes marshaling.
        self.assertEqual(
            by_selector[b"newLibraryWithSource:options:error:"][1]["arguments"][4]["type_modifier"],
            b"o",
        )
        self.assertEqual(
            by_selector[b"newRenderPipelineStateWithDescriptor:error:"][1]["arguments"][3]["type_modifier"],
            b"o",
        )
        self.assertEqual(
            by_selector[b"newComputePipelineStateWithFunction:error:"][1]["arguments"][3]["type_modifier"],
            b"o",
        )
        self.assertEqual(
            by_selector[b"newBufferWithBytes:length:options:"][1]["arguments"][2],
            {"type_modifier": b"n", "c_array_length_in_arg": 3},
        )

        # Static audit: every `.new[A-Z]...(` selector invoked in platform/macos/ must be registered.
        macos_dir = Path(window_system.__file__).resolve().parent
        discovered: set[bytes] = set()
        for py_file in macos_dir.glob("*.py"):
            source = py_file.read_text(encoding="utf-8")
            for match in re.finditer(r"\.(new[A-Z][A-Za-z0-9_]*)\s*\(", source):
                py_sel = match.group(1)
                objc_sel = py_sel.replace("_", ":").encode("ascii")
                discovered.add(objc_sel)
        self.assertGreater(len(discovered), 0)
        missing = discovered - set(by_selector.keys())
        self.assertEqual(missing, set(), f"unregistered Metal new* selectors in platform/macos: {missing}")

    def test_ensure_metal_ownership_metadata_is_idempotent_and_safe_without_objc(self) -> None:
        calls: list[bytes] = []

        def fake_register(_cls: bytes, selector: bytes, _meta: dict) -> None:
            calls.append(selector)

        fake_objc = type("objc", (), {"registerMetaDataForSelector": staticmethod(fake_register)})
        with patch.dict("sys.modules", {"objc": fake_objc}):
            first = window_system.ensure_metal_ownership_metadata()
            count_after_first = len(calls)
            second = window_system.ensure_metal_ownership_metadata()
            count_after_second = len(calls)

        self.assertTrue(first)
        self.assertTrue(second)
        self.assertGreater(count_after_first, 0)
        self.assertEqual(
            count_after_second,
            count_after_first,
            "repeat calls with same objc/Metal modules must be an idempotent no-op",
        )

        with patch.dict("sys.modules", {"objc": None}):
            self.assertFalse(window_system.ensure_metal_ownership_metadata())

        fake_objc_no_reg = type("objc", (), {})
        with patch.dict("sys.modules", {"objc": fake_objc_no_reg}):
            self.assertFalse(window_system.ensure_metal_ownership_metadata())

    def test_importing_macos_metal_modules_stays_strictly_lazy(self) -> None:
        import subprocess
        import sys

        code = (
            "import sys\n"
            "import main\n"
            "import luvatrix.app\n"
            "import luvatrix_core.platform.macos.window_system\n"
            "bad_core = [m for m in ('torch', 'objc', 'AppKit', 'Foundation', 'Quartz', 'Metal') if m in sys.modules]\n"
            "assert not bad_core, f'core/window_system loaded {bad_core}'\n"
            "import luvatrix_core.platform.macos.metal_backend\n"
            "import luvatrix_core.platform.macos.metal_scene_target\n"
            "bad_objc = [m for m in ('objc', 'AppKit', 'Foundation', 'Quartz', 'Metal') if m in sys.modules]\n"
            "assert not bad_objc, f'metal modules loaded {bad_objc}'\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")


if __name__ == "__main__":
    unittest.main()
