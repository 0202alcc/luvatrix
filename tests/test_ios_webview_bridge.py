"""Tests for iOS Simulator NativeWebView (WKWebView) support:
1. Platform-aware Safari User-Agent (SAFARI_IOS_USER_AGENT + resolve_webview_user_agent).
2. Python UIKitNativeControlBridge / _UIKitWebView protocol, JSON bridge contract,
   event draining, input gating, and lazy-import isolation.
3. iOS runner Xcode 27.1 Simulator/DeviceHub launch fallback, manifest branding
   (display_name / bundle_id / icon), and multi-file sibling import sys.path support.
4. Package sync inclusion of luvatrix_core/platform/ios/native_controls.py.
5. Native Swift bridge / AppDelegate / project.yml / Info.plist / setup_ios.sh
   contracts and parity between ios/ and luvatrix_core/templates/native/ios/.
"""
from __future__ import annotations

import json
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
from unittest.mock import MagicMock, patch

import pytest

from luvatrix_core.core.hdi_thread import HDIEvent
from luvatrix_core.core.native_controls import (
    GatedHDIEventSource,
    NativeControlBridge,
    NativeWebView,
    active_native_control_bridge,
    unregister_native_control_bridge,
)


ROOT = Path(__file__).resolve().parents[1]
IOS_DIR = ROOT / "ios"
TEMPLATE_IOS_DIR = ROOT / "luvatrix_core" / "templates" / "native" / "ios"


class _FakeHDISource:
    def __init__(self, events: list[HDIEvent] | None = None) -> None:
        self._events = list(events or [])
        self.closed = False

    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        _ = window_active, ts_ns
        out = list(self._events)
        self._events.clear()
        return out

    def close(self) -> None:
        self.closed = True


class _FakeSwiftWebViewBridge:
    """In-memory double for `@objc LuvatrixWebViewBridge.shared`."""

    def __init__(self) -> None:
        self._next_id = 1
        self.created: dict[str, dict] = {}
        self.calls: list[tuple[str, tuple]] = []
        self.state: dict[str, dict] = {}
        self.events: list[dict] = []

    def createWebView_(self, config_json: str) -> str:
        payload = json.loads(config_json)
        view_id = f"wv-{self._next_id}"
        self._next_id += 1
        self.created[view_id] = payload
        self.state[view_id] = {
            "url": payload.get("url", ""),
            "title": "",
            "can_go_back": False,
            "can_go_forward": False,
            "visible": True,
            "frame": (
                payload.get("x", 0.0),
                payload.get("y", 0.0),
                payload.get("width", 0.0),
                payload.get("height", 0.0),
            ),
        }
        self.calls.append(("createWebView_", (payload,)))
        return view_id

    def navigate_url_(self, view_id: str, url: str) -> None:
        self.calls.append(("navigate_url_", (view_id, url)))
        if view_id in self.state:
            self.state[view_id]["url"] = url

    def reload_(self, view_id: str) -> None:
        self.calls.append(("reload_", (view_id,)))

    def goBack_(self, view_id: str) -> None:
        self.calls.append(("goBack_", (view_id,)))

    def goForward_(self, view_id: str) -> None:
        self.calls.append(("goForward_", (view_id,)))

    def canGoBack_(self, view_id: str) -> bool:
        return bool(self.state.get(view_id, {}).get("can_go_back", False))

    def canGoForward_(self, view_id: str) -> bool:
        return bool(self.state.get(view_id, {}).get("can_go_forward", False))

    def currentURL_(self, view_id: str) -> str:
        return str(self.state.get(view_id, {}).get("url", ""))

    def currentTitle_(self, view_id: str) -> str:
        return str(self.state.get(view_id, {}).get("title", ""))

    def setFrame_x_y_width_height_(
        self, view_id: str, x: float, y: float, width: float, height: float
    ) -> None:
        self.calls.append(("setFrame", (view_id, x, y, width, height)))
        if view_id in self.state:
            self.state[view_id]["frame"] = (x, y, width, height)

    def setVisible_visible_(self, view_id: str, visible: bool) -> None:
        self.calls.append(("setVisible", (view_id, bool(visible))))
        if view_id in self.state:
            self.state[view_id]["visible"] = bool(visible)

    def destroy_(self, view_id: str) -> None:
        self.calls.append(("destroy_", (view_id,)))
        self.state.pop(view_id, None)

    def destroyAll(self) -> None:
        self.calls.append(("destroyAll", ()))
        self.state.clear()

    def drainEventsJson(self) -> str:
        out = list(self.events)
        self.events.clear()
        return json.dumps(out)


# ---------------------------------------------------------------------------
# 1. Platform-aware Safari User-Agent
# ---------------------------------------------------------------------------


class TestPlatformAwareSafariUserAgent:
    def test_safari_ios_user_agent_exported_and_mobile_shaped(self) -> None:
        import luvatrix.app as public_app
        from luvatrix_core.core.native_controls import (
            SAFARI_IOS_USER_AGENT,
            SAFARI_MACOS_USER_AGENT,
            resolve_webview_user_agent,
        )

        assert public_app.SAFARI_IOS_USER_AGENT == SAFARI_IOS_USER_AGENT
        assert "iPhone" in SAFARI_IOS_USER_AGENT
        assert "Mobile/" in SAFARI_IOS_USER_AGENT
        assert "Safari/" in SAFARI_IOS_USER_AGENT
        assert "AppleWebKit/" in SAFARI_IOS_USER_AGENT
        assert "Macintosh" not in SAFARI_IOS_USER_AGENT

        # Default remains macOS for backward compatibility.
        assert resolve_webview_user_agent("safari") == SAFARI_MACOS_USER_AGENT
        assert resolve_webview_user_agent("SAFARI", platform="macos") == SAFARI_MACOS_USER_AGENT

        # iOS platform selects Mobile Safari UA.
        assert resolve_webview_user_agent("safari", platform="ios") == SAFARI_IOS_USER_AGENT
        assert resolve_webview_user_agent("  SaFaRi  ", platform="IOS") == SAFARI_IOS_USER_AGENT

        # Explicit custom UA and empty values behave consistently on iOS.
        assert resolve_webview_user_agent("CustomBrowser/2.0", platform="ios") == "CustomBrowser/2.0"
        assert resolve_webview_user_agent(None, platform="ios") is None
        assert resolve_webview_user_agent("   ", platform="ios") is None


# ---------------------------------------------------------------------------
# 2. UIKitNativeControlBridge & _UIKitWebView
# ---------------------------------------------------------------------------


class TestUIKitNativeControlBridge:
    def tearDown(self) -> None:
        unregister_native_control_bridge()

    def test_lazy_import_isolation_no_apple_or_torch_modules(self) -> None:
        code = (
            "import sys\n"
            "import luvatrix_core.platform.ios.native_controls\n"
            "forbidden = {'rubicon', 'rubicon.objc', 'AppKit', 'WebKit', 'Foundation', 'Quartz', 'Metal', 'torch'}\n"
            "loaded = sorted(m for m in forbidden if m in sys.modules)\n"
            "assert not loaded, f'eagerly imported: {loaded}'\n"
        )
        res = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stderr

    def test_bridge_and_webview_protocol_and_json_contract(self) -> None:
        from luvatrix_core.core.native_controls import SAFARI_IOS_USER_AGENT
        from luvatrix_core.platform.ios.native_controls import UIKitNativeControlBridge

        fake = _FakeSwiftWebViewBridge()
        bridge = UIKitNativeControlBridge(native_bridge=fake, logical_extent=(393.0, 852.0))
        assert bridge.available is True
        assert isinstance(bridge, NativeControlBridge)

        redirects: list[str] = []
        urls: list[str] = []
        titles: list[str] = []
        nav_changes: list[int] = []

        view = bridge.create_web_view(
            x=0.0,
            y=0.0,
            width=393.0,
            height=852.0,
            url="https://alec.drive-research.nomic.ai/assistant",
            redirect_prefix="nomic://callback",
            on_redirect=redirects.append,
            on_navigation_state=lambda: nav_changes.append(1),
            persistent=True,
            in_app_hosts=(
                "alec.drive-research.nomic.ai",
                "*.workos.com",
                "*.authkit.app",
            ),
            open_external_links=True,
            allow_file_uploads=True,
            allow_downloads=True,
            allow_back_forward_gestures=True,
            custom_user_agent="safari",
            inspectable=True,
            on_url_change=urls.append,
            on_title_change=titles.append,
            fill_window=True,
        )
        assert isinstance(view, NativeWebView)
        assert len(fake.created) == 1
        view_id, payload = next(iter(fake.created.items()))
        assert payload["url"] == "https://alec.drive-research.nomic.ai/assistant"
        assert payload["persistent"] is True
        assert payload["in_app_hosts"] == [
            "alec.drive-research.nomic.ai",
            "*.workos.com",
            "*.authkit.app",
        ]
        assert payload["open_external_links"] is True
        assert payload["allow_back_forward_gestures"] is True
        assert payload["custom_user_agent"] == SAFARI_IOS_USER_AGENT
        assert payload["inspectable"] is True
        assert payload["fill_window"] is True
        assert payload["redirect_prefix"] == "nomic://callback"

        # Navigation methods + callable-bool parity.
        assert view.can_go_back() is False
        assert bool(view.can_go_back) is False
        fake.state[view_id]["can_go_back"] = True
        fake.state[view_id]["can_go_forward"] = True
        assert view.can_go_back() is True
        assert bool(view.can_go_back) is True
        assert view.can_go_forward() is True
        assert bool(view.can_go_forward) is True

        view.navigate("https://alec.drive-research.nomic.ai/chat")
        assert view.current_url() == "https://alec.drive-research.nomic.ai/chat"
        view.load_url("https://alec.drive-research.nomic.ai/settings")
        assert view.current_url() == "https://alec.drive-research.nomic.ai/settings"
        view.reload()
        view.go_back()
        view.go_forward()
        view.set_frame(10.0, 20.0, 300.0, 600.0)
        assert view.frame == (10.0, 20.0, 300.0, 600.0)
        view.hide()
        assert view.is_visible is False
        view.show()
        assert view.is_visible is True

        # Input gating & no-op desktop methods.
        bridge.set_window_title("Nomic Assistant")
        assert bridge.suppress_keyboard() is True
        assert bridge.consume_point(100.0, 200.0) is True

        # Event draining dispatches Python callbacks safely on the Python thread.
        fake.events.extend(
            [
                {"type": "url_change", "view_id": view_id, "url": "https://alec.drive-research.nomic.ai/assistant"},
                {"type": "url_change", "view_id": view_id, "url": "https://alec.drive-research.nomic.ai/assistant"},
                {"type": "title_change", "view_id": view_id, "title": "Nomic Assistant"},
                {"type": "navigation_state", "view_id": view_id},
                {"type": "redirect", "view_id": view_id, "url": "nomic://callback?code=abc"},
            ]
        )
        bridge.drain_events()
        assert urls == ["https://alec.drive-research.nomic.ai/assistant"]
        assert titles == ["Nomic Assistant"]
        assert len(nav_changes) == 1
        assert redirects == ["nomic://callback?code=abc"]

        # Resize & cleanup.
        bridge.set_logical_extent(430.0, 932.0)
        assert view.frame == (0.0, 0.0, 430.0, 932.0)

        view.destroy()
        assert view.destroyed is True
        assert bridge.suppress_keyboard() is False
        bridge.close()
        assert bridge.available is False

    def test_wire_ios_native_controls_registers_bridge_and_gates_hdi(self) -> None:
        from luvatrix_core.platform.ios.native_controls import wire_ios_native_controls

        unregister_native_control_bridge()
        try:
            fake = _FakeSwiftWebViewBridge()
            raw_source = _FakeHDISource(
                [
                    HDIEvent(
                        event_id=1,
                        ts_ns=10,
                        window_id="ios.main",
                        device="keyboard",
                        event_type="key",
                        status="OK",
                        payload={"key": "a", "phase": "down"},
                    ),
                    HDIEvent(
                        event_id=2,
                        ts_ns=11,
                        window_id="ios.main",
                        device="mouse",
                        event_type="click",
                        status="OK",
                        payload={"x": 50.0, "y": 50.0, "phase": "down"},
                    ),
                ]
            )
            gated, bridge = wire_ios_native_controls(
                raw_source,
                logical_extent=(393.0, 852.0),
                native_bridge=fake,
            )
            assert isinstance(gated, GatedHDIEventSource)
            assert active_native_control_bridge() is bridge
            assert bridge is not None
            bridge.create_web_view(
                url="https://alec.drive-research.nomic.ai/assistant",
                fill_window=True,
            )
            # Keyboard and click events inside the live WebView are gated out.
            assert gated.poll(window_active=True, ts_ns=12) == []
            gated.close()
            assert active_native_control_bridge() is None
        finally:
            unregister_native_control_bridge()


# ---------------------------------------------------------------------------
# 3. iOS runner: Xcode 27.1 Simulator/DeviceHub fallback, branding, sys.path
# ---------------------------------------------------------------------------


class TestIOSRunnerSimulatorEnhancements:
    def test_open_simulator_gui_falls_back_to_device_hub_on_xcode_27(self) -> None:
        from luvatrix_core.platform.ios.runner import _open_simulator_gui

        invocations: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            invocations.append(list(cmd))
            res = MagicMock()
            res.returncode = 0
            return res

        device_hub = "/Applications/Xcode.app/Contents/Applications/DeviceHub.app"
        opened = _open_simulator_gui(
            run_fn=fake_run,
            path_exists=lambda p: str(p) == device_hub,
        )
        assert opened == device_hub
        assert invocations == [["open", "-a", device_hub]]

    def test_open_simulator_gui_never_raises_when_gui_open_fails(self) -> None:
        from luvatrix_core.platform.ios.runner import _open_simulator_gui

        def failing_run(cmd, **kwargs):
            res = MagicMock()
            res.returncode = 1
            res.stderr = "Unable to find application"
            return res

        opened = _open_simulator_gui(
            run_fn=failing_run,
            path_exists=lambda _p: False,
        )
        assert opened is None

    def test_read_ios_app_branding_from_app_toml(self, tmp_path: Path) -> None:
        from luvatrix_core.platform.ios.runner import _read_ios_app_branding

        assets = tmp_path / "assets"
        assets.mkdir()
        icon_file = assets / "nomic_icon.png"
        icon_file.write_bytes(b"\x89PNG\r\n\x1a\n")
        (tmp_path / "app.toml").write_text(
            'app_id = "nomic.assistant"\n'
            'protocol_version = "3"\n'
            'entrypoint = "app_main:create"\n'
            'platform_support = ["macos", "ios"]\n'
            "\n"
            "[display]\n"
            'title = "Fallback Title"\n'
            "\n"
            "[install]\n"
            'display_name = "Nomic Assistant"\n'
            'bundle_id = "ai.nomic.assistant"\n'
            'icon = "assets/nomic_icon.png"\n',
            encoding="utf-8",
        )
        branding = _read_ios_app_branding(tmp_path)
        assert branding.display_name == "Nomic Assistant"
        assert branding.bundle_id == "ai.nomic.assistant"
        assert branding.icon_path == icon_file.resolve()

    def test_read_ios_app_branding_defaults_and_rejects_traversal(self, tmp_path: Path) -> None:
        from luvatrix_core.platform.ios.runner import _read_ios_app_branding

        (tmp_path / "app.toml").write_text(
            'app_id = "demo.app"\n'
            'protocol_version = "3"\n'
            'entrypoint = "app_main:create"\n'
            "[install]\n"
            'icon = "../escape.png"\n',
            encoding="utf-8",
        )
        branding = _read_ios_app_branding(tmp_path)
        assert branding.display_name == "demo.app"
        assert branding.bundle_id == "com.luvatrix.app"
        assert branding.icon_path is None

    def test_ensure_app_dir_on_sys_path_supports_sibling_imports(self, tmp_path: Path) -> None:
        from luvatrix_core.platform.ios.runner import _ensure_app_dir_on_sys_path

        resolved = str(tmp_path.resolve())
        original = list(sys.path)
        try:
            sys.path[:] = [p for p in sys.path if p != resolved]
            _ensure_app_dir_on_sys_path(tmp_path)
            assert sys.path[0] == resolved
            # Idempotent — calling again does not duplicate.
            _ensure_app_dir_on_sys_path(tmp_path)
            assert sys.path.count(resolved) == 1
        finally:
            sys.path[:] = original

    def test_run_ios_simulator_passes_branding_and_uses_gui_fallback(self, tmp_path: Path) -> None:
        from luvatrix_core.platform.ios import runner

        app_dir = tmp_path / "drive_app"
        (app_dir / "assets").mkdir(parents=True)
        (app_dir / "assets" / "nomic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (app_dir / "app.toml").write_text(
            'app_id = "nomic.assistant"\n'
            'protocol_version = "3"\n'
            'entrypoint = "app_main:create"\n'
            'platform_support = ["macos", "ios"]\n'
            "[install]\n"
            'display_name = "Nomic Assistant"\n'
            'bundle_id = "ai.nomic.assistant"\n'
            'icon = "assets/nomic.png"\n',
            encoding="utf-8",
        )

        ios_proj = tmp_path / "ios_proj"
        (ios_proj / "PyPackages-simulator" / "numpy").mkdir(parents=True)
        (ios_proj / "PyPackages-simulator" / "numpy" / "_core.cpython-312-iphonesimulator.so").write_bytes(b"")
        (ios_proj / "Luvatrix" / "Assets.xcassets" / "AppIcon.appiconset").mkdir(parents=True)
        built_app = ios_proj / ".build" / "Build" / "Products" / "Debug-iphonesimulator" / "Luvatrix.app"
        built_app.mkdir(parents=True)

        calls: list[list[str]] = []

        def fake_subprocess_run(cmd, **kwargs):
            calls.append(list(cmd))
            res = MagicMock()
            res.returncode = 0
            if cmd[:3] == ["xcrun", "simctl", "list"]:
                res.stdout = json.dumps(
                    {
                        "devices": {
                            "com.apple.CoreSimulator.SimRuntime.iOS-27-1": [
                                {
                                    "name": "iPhone 18 Pro",
                                    "udid": "UDID-18-PRO",
                                    "isAvailable": True,
                                    "state": "Booted",
                                }
                            ]
                        }
                    }
                )
            else:
                res.stdout = ""
            return res

        with (
            patch.object(runner, "_sync_luvatrix_packages"),
            patch.object(runner, "_open_simulator_gui", return_value="/Applications/Xcode.app/Contents/Applications/DeviceHub.app") as mock_gui,
            patch.object(runner.subprocess, "run", side_effect=fake_subprocess_run),
        ):
            runner._run_ios_simulator(
                app_dir,
                simulator_name="iPhone 18 Pro",
                native_project_dir=ios_proj,
            )

        mock_gui.assert_called_once()
        xcodebuild_cmds = [c for c in calls if c and c[0] == "xcodebuild"]
        assert len(xcodebuild_cmds) == 1
        assert "PRODUCT_BUNDLE_IDENTIFIER=ai.nomic.assistant" in xcodebuild_cmds[0]
        assert "LUVATRIX_DISPLAY_NAME=Nomic Assistant" in xcodebuild_cmds[0]

        launch_cmds = [c for c in calls if c[:3] == ["xcrun", "simctl", "launch"]]
        assert len(launch_cmds) == 1
        assert launch_cmds[0][-1] == "ai.nomic.assistant"

        copied_icon = ios_proj / "Luvatrix" / "Assets.xcassets" / "AppIcon.appiconset" / "icon.png"
        assert copied_icon.read_bytes() == b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# 4. Package sync includes iOS native_controls.py
# ---------------------------------------------------------------------------


class TestIOSPackageSyncIncludesNativeControls:
    def test_sync_luvatrix_packages_includes_ios_native_controls(self) -> None:
        from luvatrix_core.platform.ios.runner import _sync_luvatrix_packages

        with tempfile.TemporaryDirectory() as td:
            packages_dir = Path(td) / "PyPackages-simulator"
            _sync_luvatrix_packages(packages_dir)

            ios_pkg = packages_dir / "luvatrix_core" / "platform" / "ios"
            assert (ios_pkg / "native_controls.py").is_file()
            assert not (packages_dir / "luvatrix_core" / "platform" / "macos").exists()


# ---------------------------------------------------------------------------
# 5. Native Swift bridge, AppDelegate, project.yml, Info.plist & setup_ios.sh parity
# ---------------------------------------------------------------------------


class TestIOSNativeTemplateContractsAndParity:
    def test_swift_webview_bridge_exists_and_matches_template(self) -> None:
        repo_swift = IOS_DIR / "Luvatrix" / "LuvatrixWebViewBridge.swift"
        tmpl_swift = TEMPLATE_IOS_DIR / "Luvatrix" / "LuvatrixWebViewBridge.swift"
        assert repo_swift.is_file(), f"missing {repo_swift}"
        assert tmpl_swift.is_file(), f"missing {tmpl_swift}"
        source = repo_swift.read_text(encoding="utf-8")
        assert source == tmpl_swift.read_text(encoding="utf-8")

        # Key Swift/WebKit contracts.
        for token in (
            "import WebKit",
            "@objc(LuvatrixWebViewBridge)",
            "WKNavigationDelegate",
            "WKUIDelegate",
            "WKWebsiteDataStore.default()",
            "WKWebsiteDataStore.nonPersistent()",
            # fill_window pins to the host view edges (edge-to-edge); safe-area
            # padding is applied in-page via env(safe-area-inset-*).
            "hostView.topAnchor",
            "contentInsetAdjustmentBehavior",
            "allowsBackForwardNavigationGestures",
            "#available(iOS 16.4, *)",
            "isInspectable",
            "navigationType != .linkActivated",
            'httpMethod != "GET"',
            "createWebViewWith",
            "UIApplication.shared.open",
            "UIAlertController",
            "NSURLErrorCancelled",
            "containsPoint",
            "DispatchQueue.main.async",
        ):
            assert token in source, f"expected {token!r} in LuvatrixWebViewBridge.swift"

        # Never deadlock the Python GIL against the UIKit main thread.
        assert "DispatchQueue.main.sync" not in source

    def test_app_delegate_hit_test_passthrough_and_template_parity(self) -> None:
        repo_delegate = IOS_DIR / "Luvatrix" / "AppDelegate.swift"
        tmpl_delegate = TEMPLATE_IOS_DIR / "Luvatrix" / "AppDelegate.swift"
        source = repo_delegate.read_text(encoding="utf-8")
        assert source == tmpl_delegate.read_text(encoding="utf-8")
        assert "override func hitTest(" in source
        assert "LuvatrixWebViewBridge.shared.containsPoint" in source

    def test_project_yml_and_info_plist_webkit_and_display_name(self) -> None:
        for base in (IOS_DIR, TEMPLATE_IOS_DIR):
            yml = (base / "project.yml").read_text(encoding="utf-8")
            assert "- sdk: WebKit.framework" in yml
            assert "CFBundleDisplayName" in yml
            assert "LUVATRIX_DISPLAY_NAME" in yml

            with (base / "Luvatrix" / "Info.plist").open("rb") as fh:
                plist = plistlib.load(fh)
            assert plist.get("CFBundleDisplayName") == "$(LUVATRIX_DISPLAY_NAME)"

    def test_setup_ios_scripts_support_pip_override_uv_and_python_version(self) -> None:
        for script_path in (
            IOS_DIR / "scripts" / "setup_ios.sh",
            TEMPLATE_IOS_DIR / "scripts" / "setup_ios.sh",
        ):
            text = script_path.read_text(encoding="utf-8")
            assert "PIP_CMD" in text
            assert "uv run" in text
            assert '--python-version "$PYTHON_VER"' in text
            # install_pure_package itself must also include --python-version "$PYTHON_VER".
            pure_section = text.split("install_pure_package()", 1)[1].split("}", 1)[0]
            assert '--python-version "$PYTHON_VER"' in pure_section

    def test_project_yml_process_pypackages_falls_back_to_ios_template_plist(
        self, tmp_path: Path
    ) -> None:
        """Process PyPackages script handles BeeWare b8 (only iOS-dylib-Info-template.plist)."""
        for label, yml_path in (
            ("ios", IOS_DIR / "project.yml"),
            ("template", TEMPLATE_IOS_DIR / "project.yml"),
        ):
            lines = yml_path.read_text(encoding="utf-8").splitlines()
            start_idx = next(
                i
                for i, line in enumerate(lines)
                if "name: Process PyPackages native extensions" in line
            )
            script_idx = next(
                i for i in range(start_idx + 1, len(lines)) if lines[i].strip() == "script: |"
            )
            body_lines: list[str] = []
            base_indent: int | None = None
            for line in lines[script_idx + 1 :]:
                if not line.strip():
                    body_lines.append("")
                    continue
                indent = len(line) - len(line.lstrip(" "))
                if base_indent is None:
                    base_indent = indent
                if indent < base_indent:
                    break
                body_lines.append(line[base_indent:])
            script = "\n".join(body_lines) + "\n"

            for case, platform_name, has_sim_template, expected_family in (
                ("b8_sim_only_ios_plist", "iphonesimulator", False, "iOS"),
                ("sim_with_sim_plist", "iphonesimulator", True, "iOS-simulator"),
                ("device_ios", "iphoneos", False, "iOS"),
            ):
                proj_dir = tmp_path / f"{label}_{case}"
                build_dir = proj_dir / "Python" / "PythonSupport.xcframework" / "build"
                build_dir.mkdir(parents=True)
                (build_dir / "iOS-dylib-Info-template.plist").write_text("<plist/>", encoding="utf-8")
                if has_sim_template:
                    (build_dir / "iOS-simulator-dylib-Info-template.plist").write_text(
                        "<plist/>", encoding="utf-8"
                    )
                (build_dir / "utils.sh").write_text(
                    'process_dylibs() {\n'
                    '  local xcframework="$1"\n'
                    '  local tpl="$PROJECT_DIR/$xcframework/build/${PLATFORM_FAMILY_NAME}-dylib-Info-template.plist"\n'
                    '  if [ ! -f "$tpl" ]; then\n'
                    '    echo "MISSING_TEMPLATE:$tpl" >&2\n'
                    '    return 1\n'
                    '  fi\n'
                    '  echo "PLATFORM_FAMILY_NAME=$PLATFORM_FAMILY_NAME"\n'
                    '}\n',
                    encoding="utf-8",
                )
                built_products = proj_dir / "built"
                (built_products / "Luvatrix.app").mkdir(parents=True)

                env = {
                    "PATH": "/usr/bin:/bin",
                    "PROJECT_DIR": str(proj_dir),
                    "BUILT_PRODUCTS_DIR": str(built_products),
                    "PRODUCT_NAME": "Luvatrix",
                    "PLATFORM_NAME": platform_name,
                    "CODE_SIGNING_ALLOWED": "NO",
                }
                proc = subprocess.run(
                    ["bash", "-c", script],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                assert proc.returncode == 0, (
                    f"{label}/{case} failed (rc={proc.returncode}): {proc.stderr}"
                )
                assert f"PLATFORM_FAMILY_NAME={expected_family}" in proc.stdout, (
                    f"{label}/{case} expected PLATFORM_FAMILY_NAME={expected_family}, got: {proc.stdout!r}"
                )

    def test_resolve_ios_project_precedence_and_repo_fallback(self, tmp_path: Path) -> None:
        """_resolve_ios_project honors explicit > <app>/ios > <app>/.luvatrix/ios > repo ios/."""
        from luvatrix_core.platform.ios import runner

        external_app = tmp_path / "external_app"
        external_app.mkdir()

        # 1. No app-local scaffold -> falls back to repo checkout's ios/ directory.
        expected_repo_ios = Path(runner.__file__).resolve().parents[3] / "ios"
        assert runner._resolve_ios_project(external_app) == expected_repo_ios

        # 2. <app_dir>/.luvatrix/ios wins over repo checkout fallback.
        dot_luvatrix_ios = external_app / ".luvatrix" / "ios"
        dot_luvatrix_ios.mkdir(parents=True)
        assert runner._resolve_ios_project(external_app) == dot_luvatrix_ios

        # 3. <app_dir>/ios (with project.yml) wins over <app_dir>/.luvatrix/ios.
        app_local_ios = external_app / "ios"
        app_local_ios.mkdir(parents=True)
        (app_local_ios / "project.yml").write_text("name: Luvatrix\n", encoding="utf-8")
        assert runner._resolve_ios_project(external_app) == app_local_ios

        # 4. Explicit --native-project wins over everything.
        explicit_ios = tmp_path / "explicit_ios"
        explicit_ios.mkdir()
        assert runner._resolve_ios_project(external_app, explicit_ios) == explicit_ios

        # 5. When no candidate exists (e.g. wheel install without repo ios/), raises RuntimeError.
        bare_app = tmp_path / "bare_app"
        bare_app.mkdir()
        with patch.object(runner, "_default_repo_ios_project", return_value=None):
            with pytest.raises(RuntimeError, match="init-native"):
                runner._resolve_ios_project(bare_app)

    def test_project_yml_process_pypackages_adhoc_codesign_and_resign_on_simulator(
        self, tmp_path: Path
    ) -> None:
        """Simulator builds default empty signing identity to '-' and re-sign after PlistBuddy."""
        for label, yml_path in (
            ("ios", IOS_DIR / "project.yml"),
            ("template", TEMPLATE_IOS_DIR / "project.yml"),
        ):
            lines = yml_path.read_text(encoding="utf-8").splitlines()
            start_idx = next(
                i
                for i, line in enumerate(lines)
                if "name: Process PyPackages native extensions" in line
            )
            script_idx = next(
                i for i in range(start_idx + 1, len(lines)) if lines[i].strip() == "script: |"
            )
            body_lines: list[str] = []
            base_indent: int | None = None
            for line in lines[script_idx + 1 :]:
                if not line.strip():
                    body_lines.append("")
                    continue
                indent = len(line) - len(line.lstrip(" "))
                if base_indent is None:
                    base_indent = indent
                if indent < base_indent:
                    break
                body_lines.append(line[base_indent:])
            script = "\n".join(body_lines) + "\n"

            assert "/usr/libexec/PlistBuddy" in script
            assert "/usr/bin/codesign" in script

            for case, platform_name, code_sign_id, expanded_id, signing_allowed, expected_id in (
                ("sim_unsigned_empty", "iphonesimulator", "", "", "NO", "-"),
                ("device_signed", "iphoneos", "", "Apple Development: Test", "YES", "Apple Development: Test"),
            ):
                proj_dir = tmp_path / f"{label}_{case}"
                build_dir = proj_dir / "Python" / "PythonSupport.xcframework" / "build"
                build_dir.mkdir(parents=True)
                (build_dir / "iOS-dylib-Info-template.plist").write_text("<plist/>", encoding="utf-8")

                log_file = proj_dir / "calls.log"
                stub_dir = proj_dir / "stubs"
                stub_dir.mkdir()

                plistbuddy_stub = stub_dir / "PlistBuddy"
                plistbuddy_stub.write_text(
                    "#!/usr/bin/env bash\n"
                    'if [ "$2" = "Print :CFBundleExecutable" ]; then\n'
                    '  basename "$(dirname "$3")" .framework\n'
                    "  exit 0\n"
                    "fi\n"
                    f'printf "PLISTBUDDY|%s|%s\\n" "$2" "$3" >> "{log_file}"\n',
                    encoding="utf-8",
                )
                plistbuddy_stub.chmod(0o755)

                codesign_stub = stub_dir / "codesign"
                codesign_stub.write_text(
                    "#!/usr/bin/env bash\n"
                    f'printf "CODESIGN|%s\\n" "$*" >> "{log_file}"\n',
                    encoding="utf-8",
                )
                codesign_stub.chmod(0o755)

                (build_dir / "utils.sh").write_text(
                    "process_dylibs() {\n"
                    '  if [ -z "${EXPANDED_CODE_SIGN_IDENTITY:-}" ]; then\n'
                    '    echo ": no identity found" >&2\n'
                    "    return 1\n"
                    "  fi\n"
                    f'  printf "PROCESS_DYLIBS|id=%s|name=%s\\n" "$EXPANDED_CODE_SIGN_IDENTITY" "${{EXPANDED_CODE_SIGN_IDENTITY_NAME:-}}" >> "{log_file}"\n'
                    '  mkdir -p "$CODESIGNING_FOLDER_PATH/Frameworks/Python.framework"\n'
                    '  printf "<plist/>" > "$CODESIGNING_FOLDER_PATH/Frameworks/Python.framework/Info.plist"\n'
                    '  mkdir -p "$CODESIGNING_FOLDER_PATH/Frameworks/_multiarray.framework"\n'
                    '  printf "<plist/>" > "$CODESIGNING_FOLDER_PATH/Frameworks/_multiarray.framework/Info.plist"\n'
                    "}\n",
                    encoding="utf-8",
                )

                built_products = proj_dir / "built"
                (built_products / "Luvatrix.app").mkdir(parents=True)

                env = {
                    "PATH": "/usr/bin:/bin",
                    "PROJECT_DIR": str(proj_dir),
                    "BUILT_PRODUCTS_DIR": str(built_products),
                    "PRODUCT_NAME": "Luvatrix",
                    "PRODUCT_BUNDLE_IDENTIFIER": "ai.nomic.assistant",
                    "PLATFORM_NAME": platform_name,
                    "CODE_SIGN_IDENTITY": code_sign_id,
                    "EXPANDED_CODE_SIGN_IDENTITY": expanded_id,
                    "CODE_SIGNING_ALLOWED": signing_allowed,
                    "PLISTBUDDY": str(plistbuddy_stub),
                    "CODESIGN": str(codesign_stub),
                }
                proc = subprocess.run(
                    ["bash", "-c", script],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                assert proc.returncode == 0, (
                    f"{label}/{case} failed (rc={proc.returncode}): {proc.stderr}"
                )
                entries = log_file.read_text(encoding="utf-8").splitlines()
                assert any(
                    line.startswith(f"PROCESS_DYLIBS|id={expected_id}|") for line in entries
                ), f"{label}/{case} unexpected process_dylibs log: {entries}"
                if case == "sim_unsigned_empty":
                    assert any(
                        line == "PROCESS_DYLIBS|id=-|name=ad-hoc" for line in entries
                    ), f"{label}/{case} missing ad-hoc name: {entries}"

                pb_idx = next(
                    (
                        i
                        for i, line in enumerate(entries)
                        if line.startswith(
                            "PLISTBUDDY|Set :CFBundleIdentifier ai.nomic.assistant.pyext.multiarray|"
                        )
                    ),
                    None,
                )
                assert pb_idx is not None, f"{label}/{case} PlistBuddy not called: {entries}"

                if case == "sim_unsigned_empty":
                    expected_cs_prefix = (
                        f"CODESIGN|--force --sign {expected_id} "
                        "--preserve-metadata=identifier,entitlements,flags --timestamp=none "
                    )
                else:
                    expected_cs_prefix = f"CODESIGN|--force --sign {expected_id} "

                cs_idx = next(
                    (
                        i
                        for i, line in enumerate(entries)
                        if line.startswith(expected_cs_prefix)
                        and line.endswith("/Frameworks/_multiarray.framework")
                    ),
                    None,
                )
                assert cs_idx is not None, f"{label}/{case} codesign not called properly: {entries}"
                if case == "device_signed":
                    assert "--preserve-metadata=identifier" not in entries[cs_idx]
                    assert "--timestamp=none" not in entries[cs_idx]
                assert cs_idx > pb_idx, f"{label}/{case} codesign must run after PlistBuddy: {entries}"
                # Python.framework itself must be skipped by the pyext loop.
                assert not any("Python.framework" in line for line in entries), entries

    def test_uiscene_manifest_in_info_plist_and_project_yml(self) -> None:
        """Both ios/ and template declare UIApplicationSceneManifest for iOS 27+ UIScene."""
        for base in (IOS_DIR, TEMPLATE_IOS_DIR):
            with (base / "Luvatrix" / "Info.plist").open("rb") as fh:
                plist = plistlib.load(fh)
            manifest = plist.get("UIApplicationSceneManifest")
            assert isinstance(manifest, dict), f"missing UIApplicationSceneManifest in {base}/Luvatrix/Info.plist"
            assert manifest.get("UIApplicationSupportsMultipleScenes") is False
            configs = manifest.get("UISceneConfigurations", {})
            app_roles = configs.get("UIWindowSceneSessionRoleApplication", [])
            assert len(app_roles) >= 1
            assert app_roles[0].get("UISceneConfigurationName") == "Default Configuration"
            assert app_roles[0].get("UISceneDelegateClassName") == "$(PRODUCT_MODULE_NAME).SceneDelegate"

            yml = (base / "project.yml").read_text(encoding="utf-8")
            for token in (
                "UIApplicationSceneManifest:",
                "UIApplicationSupportsMultipleScenes: false",
                "UISceneConfigurations:",
                "UIWindowSceneSessionRoleApplication:",
                "UISceneConfigurationName: Default Configuration",
                'UISceneDelegateClassName: "$(PRODUCT_MODULE_NAME).SceneDelegate"',
            ):
                assert token in yml, f"expected {token!r} in {base}/project.yml"

    def test_scene_delegate_and_uiscene_window_lifecycle_parity(self) -> None:
        """AppDelegate/SceneDelegate adopt UIScene lifecycle and stay synced with template."""
        repo_delegate = IOS_DIR / "Luvatrix" / "AppDelegate.swift"
        tmpl_delegate = TEMPLATE_IOS_DIR / "Luvatrix" / "AppDelegate.swift"
        source = repo_delegate.read_text(encoding="utf-8")
        assert source == tmpl_delegate.read_text(encoding="utf-8")

        for token in (
            "class SceneDelegate: UIResponder, UIWindowSceneDelegate",
            "UIWindow(windowScene:",
            "configurationForConnecting",
            "config.delegateClass = SceneDelegate.self",
            "sceneWillResignActive",
            "sceneDidBecomeActive",
            "sceneDidEnterBackground",
            "sceneWillEnterForeground",
            "hasStartedRuntime",
            "connectedScenes",
        ):
            assert token in source, f"expected {token!r} in AppDelegate.swift"

        assert "UIWindow(frame:" not in source
        assert "UIScreen.main" not in source

        bridge_source = (IOS_DIR / "Luvatrix" / "LuvatrixWebViewBridge.swift").read_text(
            encoding="utf-8"
        )
        assert bridge_source == (
            TEMPLATE_IOS_DIR / "Luvatrix" / "LuvatrixWebViewBridge.swift"
        ).read_text(encoding="utf-8")
        assert "connectedScenes" in bridge_source
        assert ".foregroundActive" in bridge_source

    def test_python_setup_ui_reuses_uiscene_window_without_detached_window(self) -> None:
        """runner.setup_ui reuses UIWindowScene's window and avoids detached UIWindow(frame:)."""
        from luvatrix_core.platform.ios import runner

        inserted_layers: list[tuple[object, int | None]] = []

        class _FakeLayer:
            def insertSublayer_atIndex_(self, layer: object, index: int) -> None:
                inserted_layers.append((layer, index))

            def addSublayer_(self, layer: object) -> None:
                inserted_layers.append((layer, None))

        class _FakeView:
            def __init__(self) -> None:
                self.layer = _FakeLayer()

        class _FakeVC:
            def __init__(self) -> None:
                self.view = _FakeView()

        class _FakeScreen:
            bounds = ((0.0, 0.0), (393.0, 852.0))
            scale = 3.0

        class _FakeWindow:
            def __init__(self, scene: object, *, is_key: bool = True, has_vc: bool = True) -> None:
                self.windowScene = scene
                self.isKeyWindow = is_key
                self.bounds = ((0.0, 0.0), (393.0, 852.0))
                self.rootViewController = _FakeVC() if has_vc else None
                self.make_key_calls = 0

            def makeKeyAndVisible(self) -> None:
                self.make_key_calls += 1

        class _FakeWindowScene:
            def __init__(self) -> None:
                self.screen = _FakeScreen()
                self.windows: list[_FakeWindow] = []

        class _FakeSet:
            def __init__(self, items: list[object]) -> None:
                self._items = items

            def allObjects(self) -> list[object]:
                return list(self._items)

        scene = _FakeWindowScene()
        existing_window = _FakeWindow(scene, is_key=True, has_vc=True)
        scene.windows.append(existing_window)

        ui_window_alloc_calls: list[str] = []

        class _FakeUIWindowClass:
            @classmethod
            def alloc(cls):
                ui_window_alloc_calls.append("alloc")

                class _InitProxy:
                    def initWithWindowScene_(self, sc):
                        ui_window_alloc_calls.append("initWithWindowScene")
                        return _FakeWindow(sc, is_key=True, has_vc=False)

                    def initWithFrame_(self, _bounds):
                        ui_window_alloc_calls.append("initWithFrame")
                        raise AssertionError("Must not allocate detached UIWindow(frame:) under UIScene")

                return _InitProxy()

        class _FakeCAMetalLayer:
            @classmethod
            def alloc(cls):
                class _Init:
                    def init(self):
                        return _FakeCAMetalLayer()

                return _Init()

        class _FakeUIApplication:
            sharedApplication = MagicMock(
                connectedScenes=_FakeSet([scene]),
                delegate=MagicMock(window=existing_window),
            )

        class _FakeUIScreen:
            mainScreen = _FakeScreen()

        class _FakeUIViewController:
            @classmethod
            def alloc(cls):
                class _Init:
                    def init(self):
                        return _FakeVC()

                return _Init()

        class_map = {
            "UIApplication": _FakeUIApplication,
            "UIScreen": _FakeUIScreen,
            "UIWindow": _FakeUIWindowClass,
            "UIViewController": _FakeUIViewController,
            "CAMetalLayer": _FakeCAMetalLayer,
        }

        fake_rubicon = MagicMock()
        fake_rubicon.ObjCClass = lambda name: class_map[name]

        with (
            patch.dict(sys.modules, {"rubicon": MagicMock(), "rubicon.objc": fake_rubicon}),
            patch.object(runner, "_setup_syslog_redirect"),
            patch.object(runner, "_ios_import_probe_requested", return_value=False),
        ):
            runner.setup_ui(393, 852)

        assert ui_window_alloc_calls == [], f"unexpected UIWindow allocs: {ui_window_alloc_calls}"
        assert runner._window is existing_window
        assert runner._vc is existing_window.rootViewController
        assert len(inserted_layers) == 1

        # Also verify when a UIWindowScene exists without a window, initWithWindowScene_ is used.
        scene_empty = _FakeWindowScene()
        _FakeUIApplication.sharedApplication = MagicMock(
            connectedScenes=_FakeSet([scene_empty]),
            delegate=MagicMock(window=None),
        )
        ui_window_alloc_calls.clear()
        with (
            patch.dict(sys.modules, {"rubicon": MagicMock(), "rubicon.objc": fake_rubicon}),
            patch.object(runner, "_setup_syslog_redirect"),
            patch.object(runner, "_ios_import_probe_requested", return_value=False),
        ):
            runner.setup_ui(393, 852)
        assert ui_window_alloc_calls == ["alloc", "initWithWindowScene"]

    def test_project_yml_process_pypackages_cleans_stale_incomplete_frameworks(
        self, tmp_path: Path
    ) -> None:
        """Stale .framework dirs missing Info.plist are removed before process_dylibs runs."""
        for label, yml_path in (
            ("ios", IOS_DIR / "project.yml"),
            ("template", TEMPLATE_IOS_DIR / "project.yml"),
        ):
            lines = yml_path.read_text(encoding="utf-8").splitlines()
            start_idx = next(
                i
                for i, line in enumerate(lines)
                if "name: Process PyPackages native extensions" in line
            )
            script_idx = next(
                i for i in range(start_idx + 1, len(lines)) if lines[i].strip() == "script: |"
            )
            body_lines: list[str] = []
            base_indent: int | None = None
            for line in lines[script_idx + 1 :]:
                if not line.strip():
                    body_lines.append("")
                    continue
                indent = len(line) - len(line.lstrip(" "))
                if base_indent is None:
                    base_indent = indent
                if indent < base_indent:
                    break
                body_lines.append(line[base_indent:])
            script = "\n".join(body_lines) + "\n"

            proj_dir = tmp_path / f"{label}_stale"
            build_dir = proj_dir / "Python" / "PythonSupport.xcframework" / "build"
            build_dir.mkdir(parents=True)
            (build_dir / "iOS-dylib-Info-template.plist").write_text("<plist/>", encoding="utf-8")

            built_products = proj_dir / "built"
            frameworks_dir = built_products / "Luvatrix.app" / "Frameworks"
            stale_fw = frameworks_dir / "numpy.core._umath_tests.framework"
            stale_fw.mkdir(parents=True)
            valid_fw = frameworks_dir / "Python.framework"
            valid_fw.mkdir(parents=True)
            (valid_fw / "Info.plist").write_text("<plist/>", encoding="utf-8")

            (build_dir / "utils.sh").write_text(
                "process_dylibs() {\n"
                '  if [ -d "$CODESIGNING_FOLDER_PATH/Frameworks/numpy.core._umath_tests.framework" ]; then\n'
                '    echo "STALE_FRAMEWORK_STILL_PRESENT" >&2\n'
                "    return 1\n"
                "  fi\n"
                '  if [ ! -f "$CODESIGNING_FOLDER_PATH/Frameworks/Python.framework/Info.plist" ]; then\n'
                '    echo "VALID_FRAMEWORK_REMOVED" >&2\n'
                "    return 1\n"
                "  fi\n"
                '  echo "CLEAN_OK"\n'
                "}\n",
                encoding="utf-8",
            )

            stub_dir = proj_dir / "stubs"
            stub_dir.mkdir()
            noop = stub_dir / "noop"
            noop.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            noop.chmod(0o755)

            env = {
                "PATH": "/usr/bin:/bin",
                "PROJECT_DIR": str(proj_dir),
                "BUILT_PRODUCTS_DIR": str(built_products),
                "PRODUCT_NAME": "Luvatrix",
                "PLATFORM_NAME": "iphonesimulator",
                "CODE_SIGNING_ALLOWED": "NO",
                "PLISTBUDDY": str(noop),
                "CODESIGN": str(noop),
            }
            proc = subprocess.run(
                ["bash", "-c", script],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, (
                f"{label} failed (rc={proc.returncode}): {proc.stderr}"
            )
            assert "CLEAN_OK" in proc.stdout
            assert not stale_fw.exists()
            assert (valid_fw / "Info.plist").is_file()

    def test_copy_pypackages_preserves_synced_app_and_falls_back_when_absent(
        self, tmp_path: Path
    ) -> None:
        """Copy PyPackages in ios/project.yml preserves synced luvatrix_app/app.toml."""
        lines = (IOS_DIR / "project.yml").read_text(encoding="utf-8").splitlines()
        start_idx = next(
            i for i, line in enumerate(lines) if "name: Copy PyPackages into bundle" in line
        )
        script_idx = next(
            i for i in range(start_idx + 1, len(lines)) if lines[i].strip() == "script: |"
        )
        body_lines: list[str] = []
        base_indent: int | None = None
        for line in lines[script_idx + 1 :]:
            if not line.strip():
                body_lines.append("")
                continue
            indent = len(line) - len(line.lstrip(" "))
            if base_indent is None:
                base_indent = indent
            if indent < base_indent:
                break
            body_lines.append(line[base_indent:])
        script = "\n".join(body_lines) + "\n"

        # Verify template project.yml never overwrites luvatrix_app with full_suite_interactive.
        tmpl_yml = (TEMPLATE_IOS_DIR / "project.yml").read_text(encoding="utf-8")
        assert "examples/full_suite_interactive" not in tmpl_yml

        for case, has_synced_app, expected_app_id in (
            ("preserves_synced_app", True, "ai.nomic.drive_assistant"),
            ("fallback_when_absent", False, "examples.full_suite_interactive"),
        ):
            fake_repo = tmp_path / case
            for pkg in ("luvatrix", "luvatrix_core", "luvatrix_ui"):
                (fake_repo / pkg).mkdir(parents=True)
                (fake_repo / pkg / "__init__.py").write_text("", encoding="utf-8")

            fsi_dir = fake_repo / "examples" / "full_suite_interactive"
            fsi_dir.mkdir(parents=True)
            (fsi_dir / "app.toml").write_text(
                'app_id = "examples.full_suite_interactive"\n', encoding="utf-8"
            )

            proj_dir = fake_repo / "ios"
            py_pkgs = proj_dir / "PyPackages-simulator"
            py_pkgs.mkdir(parents=True)
            if has_synced_app:
                synced_app = py_pkgs / "luvatrix_app"
                synced_app.mkdir(parents=True)
                (synced_app / "app.toml").write_text(
                    'app_id = "ai.nomic.drive_assistant"\n', encoding="utf-8"
                )

            built_products = proj_dir / "built"
            (built_products / "Luvatrix.app").mkdir(parents=True)

            stub_dir = fake_repo / "bin"
            stub_dir.mkdir()
            rsync_shim = stub_dir / "rsync"
            rsync_shim.write_text(
                "#!/usr/bin/env bash\n"
                "set -e\n"
                "delete=0\n"
                "args=()\n"
                'while [ "$#" -gt 0 ]; do\n'
                '  case "$1" in\n'
                "    -a) shift ;;\n"
                "    --delete) delete=1; shift ;;\n"
                "    --exclude) shift 2 ;;\n"
                '    *) args+=("$1"); shift ;;\n'
                "  esac\n"
                "done\n"
                'src="${args[0]}"\n'
                'dst="${args[1]}"\n'
                'if [ "$delete" -eq 1 ]; then rm -rf "$dst"; fi\n'
                'mkdir -p "$dst"\n'
                'cp -a "${src%/}/." "$dst/"\n',
                encoding="utf-8",
            )
            rsync_shim.chmod(0o755)

            env = {
                "PATH": f"{stub_dir}:/usr/local/bin:/usr/bin:/bin",
                "PROJECT_DIR": str(proj_dir),
                "BUILT_PRODUCTS_DIR": str(built_products),
                "PRODUCT_NAME": "Luvatrix",
                "PLATFORM_NAME": "iphonesimulator",
            }
            proc = subprocess.run(
                ["bash", "-c", script],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, f"{case} failed (rc={proc.returncode}): {proc.stderr}"
            bundled_toml = (
                built_products / "Luvatrix.app" / "PyPackages" / "luvatrix_app" / "app.toml"
            )
            assert bundled_toml.is_file()
            assert expected_app_id in bundled_toml.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 6. Physical iOS device deploy: NameError fix, branding/icon, --bundle-id,
#    and Personal Team automatic signing entitlements
# ---------------------------------------------------------------------------


class TestIOSDeviceDeployAndBranding:
    def test_run_ios_device_no_name_error_and_propagates_branding_icon_and_bundle_id(
        self, tmp_path: Path
    ) -> None:
        from luvatrix_core.platform.ios import runner

        app_dir = tmp_path / "nomic_app"
        (app_dir / "assets").mkdir(parents=True)
        (app_dir / "assets" / "nomic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (app_dir / "app.toml").write_text(
            'app_id = "nomic.assistant"\n'
            'protocol_version = "3"\n'
            'entrypoint = "app_main:create"\n'
            'platform_support = ["macos", "ios"]\n'
            "[install]\n"
            'display_name = "Nomic Assistant"\n'
            'bundle_id = "ai.nomic.assistant"\n'
            'icon = "assets/nomic.png"\n',
            encoding="utf-8",
        )

        ios_proj = tmp_path / "ios_proj"
        (ios_proj / "PyPackages-device" / "numpy").mkdir(parents=True)
        (ios_proj / "PyPackages-device" / "numpy" / "_core.cpython-312-iphoneos.so").write_bytes(b"")
        (ios_proj / "Luvatrix" / "Assets.xcassets" / "AppIcon.appiconset").mkdir(parents=True)
        built_app = ios_proj / ".build-device" / "Build" / "Products" / "Debug-iphoneos" / "Luvatrix.app"
        built_app.mkdir(parents=True)

        calls: list[list[str]] = []
        install_attempts = {"count": 0}

        def fake_subprocess_run(cmd, **kwargs):
            calls.append(list(cmd))
            if cmd[:5] == ["xcrun", "devicectl", "device", "install", "app"]:
                install_attempts["count"] += 1
                if install_attempts["count"] == 1:
                    raise subprocess.CalledProcessError(1, cmd)
            res = MagicMock()
            res.returncode = 0
            res.stdout = ""
            res.stderr = ""
            return res

        with (
            patch.object(runner, "_sync_luvatrix_packages"),
            patch.object(runner, "_find_device_id", return_value=("DEV-UDID-18", "Alec's iPhone 18 Pro")),
            patch.object(runner, "_validate_ios_xcode_app_python_abi"),
            patch.object(runner, "_validate_ios_extension_framework_layout"),
            patch.object(runner, "_validate_ios_bundle_symlinks"),
            patch.object(runner, "_start_device_log_stream", return_value=(None, None)),
            patch.object(runner, "_get_mac_local_ip", return_value=""),
            patch.object(runner.subprocess, "run", side_effect=fake_subprocess_run),
        ):
            runner._run_ios_device(
                app_dir,
                device_name="iPhone 18 Pro",
                team_id="PERSONAL7D",
                native_project_dir=ios_proj,
            )

        xcodebuild_cmds = [c for c in calls if c and c[0] == "xcodebuild"]
        assert len(xcodebuild_cmds) == 1
        assert "PRODUCT_BUNDLE_IDENTIFIER=ai.nomic.assistant" in xcodebuild_cmds[0]
        assert "LUVATRIX_DISPLAY_NAME=Nomic Assistant" in xcodebuild_cmds[0]
        assert "DEVELOPMENT_TEAM=PERSONAL7D" in xcodebuild_cmds[0]
        assert "-allowProvisioningUpdates" in xcodebuild_cmds[0]
        assert "-allowProvisioningDeviceRegistration" in xcodebuild_cmds[0]
        dest_idx = xcodebuild_cmds[0].index("-destination")
        assert xcodebuild_cmds[0][dest_idx + 1] == "platform=iOS,id=DEV-UDID-18"

        copied_icon = ios_proj / "Luvatrix" / "Assets.xcassets" / "AppIcon.appiconset" / "icon.png"
        assert copied_icon.read_bytes() == b"\x89PNG\r\n\x1a\n"

        uninstall_cmds = [c for c in calls if c[:5] == ["xcrun", "devicectl", "device", "uninstall", "app"]]
        assert len(uninstall_cmds) == 1
        assert uninstall_cmds[0][-1] == "ai.nomic.assistant"

        launch_cmds = [c for c in calls if c[:4] == ["xcrun", "devicectl", "device", "process"] and "launch" in c]
        assert len(launch_cmds) == 1
        launch_cmd = launch_cmds[0]
        assert launch_cmd[-1] == "ai.nomic.assistant"
        assert "--environment-variables" in launch_cmd
        env_idx = launch_cmd.index("--environment-variables")
        env_payload = json.loads(launch_cmd[env_idx + 1])
        assert env_payload["LUVATRIX_RENDER_MODE"] == "auto"
        assert "LUVATRIX_IOS_RENDER_SCALE" in env_payload

    def test_bundle_id_override_in_branding_and_cli(self, tmp_path: Path) -> None:
        import main as cli_main
        from luvatrix_core.platform.ios import runner

        app_dir = tmp_path / "nomic_app"
        app_dir.mkdir()
        (app_dir / "app.toml").write_text(
            'app_id = "nomic.assistant"\n'
            'protocol_version = "3"\n'
            'entrypoint = "app_main:create"\n'
            'platform_support = ["macos", "ios"]\n'
            "[install]\n"
            'display_name = "Nomic Assistant"\n'
            'bundle_id = "ai.nomic.assistant"\n',
            encoding="utf-8",
        )
        (app_dir / "app_main.py").write_text("def create():\n    return object()\n", encoding="utf-8")

        branding = runner._read_ios_app_branding(app_dir, bundle_id_override="com.alec.personal.nomic")
        assert branding.bundle_id == "com.alec.personal.nomic"
        assert branding.display_name == "Nomic Assistant"

        with patch("luvatrix_core.platform.ios.runner._run_ios_device") as mock_device:
            cli_main.main(
                [
                    "run-app",
                    str(app_dir),
                    "--render",
                    "ios-device",
                    "--team-id",
                    "PERSONAL7D",
                    "--bundle-id",
                    "com.alec.personal.nomic",
                ]
            )
        mock_device.assert_called_once()
        assert mock_device.call_args.kwargs["bundle_id"] == "com.alec.personal.nomic"
        assert mock_device.call_args.kwargs["team_id"] == "PERSONAL7D"

        with patch("luvatrix_core.platform.ios.runner._run_ios_simulator") as mock_sim:
            cli_main.main(
                [
                    "run-app",
                    str(app_dir),
                    "--render",
                    "ios-simulator",
                    "--bundle-id",
                    "com.alec.sim.nomic",
                ]
            )
        mock_sim.assert_called_once()
        assert mock_sim.call_args.kwargs["bundle_id"] == "com.alec.sim.nomic"

    def test_ios_entitlements_clean_for_automatic_personal_team_signing(self) -> None:
        repo_ent = IOS_DIR / "Luvatrix" / "Luvatrix.entitlements"
        tmpl_ent = TEMPLATE_IOS_DIR / "Luvatrix" / "Luvatrix.entitlements"
        assert repo_ent.read_text(encoding="utf-8") == tmpl_ent.read_text(encoding="utf-8")
        for path in (repo_ent, tmpl_ent):
            with path.open("rb") as fh:
                ent = plistlib.load(fh)
            assert isinstance(ent, dict)
            for conflicting_key in (
                "application-identifier",
                "com.apple.developer.team-identifier",
                "get-task-allow",
                "keychain-access-groups",
            ):
                assert conflicting_key not in ent, (
                    f"{path} should not hardcode {conflicting_key!r} under Automatic signing"
                )

    def test_build_ios_device_app_destination_fallback_and_find_device_id_matches_udid(
        self, tmp_path: Path
    ) -> None:
        from luvatrix_core.platform.ios import runner

        ios_proj = tmp_path / "ios_proj"
        built_app = ios_proj / ".build-device" / "Build" / "Products" / "Debug-iphoneos" / "Luvatrix.app"
        built_app.mkdir(parents=True)

        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            res = MagicMock()
            res.returncode = 0
            res.stdout = ""
            res.stderr = ""
            return res

        with patch.object(runner.subprocess, "run", side_effect=fake_run):
            runner._build_ios_device_app(ios_proj, device_id=None)
            runner._build_ios_device_app(ios_proj, device_id="00008160-001945EA1E70000A")

        xb = [c for c in calls if c and c[0] == "xcodebuild"]
        assert len(xb) == 2
        assert xb[0][xb[0].index("-destination") + 1] == "generic/platform=iOS"
        assert "-allowProvisioningUpdates" in xb[0]
        assert "-allowProvisioningDeviceRegistration" in xb[0]

        assert xb[1][xb[1].index("-destination") + 1] == "platform=iOS,id=00008160-001945EA1E70000A"
        assert "-allowProvisioningUpdates" in xb[1]
        assert "-allowProvisioningDeviceRegistration" in xb[1]

        devicectl_payload = {
            "result": {
                "devices": [
                    {
                        "identifier": "CORE-UUID-123",
                        "state": "available",
                        "deviceProperties": {
                            "name": "Alec's iPhone",
                            "ddiServicesAvailable": True,
                        },
                        "hardwareProperties": {
                            "udid": "00008160-001945EA1E70000A",
                        },
                        "connectionProperties": {
                            "tunnelState": "connected",
                        },
                    }
                ]
            }
        }

        def fake_devicectl(cmd, **kwargs):
            out_path = Path(cmd[cmd.index("--json-output") + 1])
            out_path.write_text(json.dumps(devicectl_payload), encoding="utf-8")
            res = MagicMock()
            res.returncode = 0
            res.stdout = ""
            res.stderr = ""
            return res

        with patch.object(runner.subprocess, "run", side_effect=fake_devicectl):
            assert runner._find_device_id("Alec's iPhone") == (
                "00008160-001945EA1E70000A",
                "Alec's iPhone",
            )
            assert runner._find_device_id("00008160-001945EA1E70000A") == (
                "00008160-001945EA1E70000A",
                "Alec's iPhone",
            )
            assert runner._find_device_id("CORE-UUID-123") == (
                "00008160-001945EA1E70000A",
                "Alec's iPhone",
            )
