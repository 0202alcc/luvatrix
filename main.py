from __future__ import annotations

import argparse
import logging
import platform
import json
import os
import subprocess
import sys
import sysconfig
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from luvatrix_core.cli.registry import CliCommandRegistry

from luvatrix.app import MissingOptionalDependencyError, validate_app_install
from luvatrix_core.core import (
    HDIEvent,
    HDIThread,
    SensorEnergySafetyController,
    SensorManagerThread,
    EnergySafetyPolicy,
)
from luvatrix_core.platform import PresentationMode, normalize_presentation_mode
from luvatrix_core.targets.base import DisplayFrame, RenderTarget


LOGGER = logging.getLogger(__name__)


def __getattr__(name: str) -> Any:
    if name == "UnifiedRuntime":
        from luvatrix_core.core.unified_runtime import UnifiedRuntime

        globals()[name] = UnifiedRuntime
        return UnifiedRuntime
    if name == "WindowMatrix":
        from luvatrix_core.core.window_matrix import WindowMatrix

        globals()[name] = WindowMatrix
        return WindowMatrix
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class _NoopHDISource:
    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        return []


class _LazyWindowMatrix:
    """Defer importing and allocating WindowMatrix on scene-graph startups."""

    def __init__(self, *, height: int, width: int) -> None:
        if height <= 0 or width <= 0:
            raise ValueError("height and width must be > 0")
        self.height = int(height)
        self.width = int(width)
        self._real: Any | None = None

    def _ensure(self) -> Any:
        if self._real is None:
            matrix_cls = globals().get("WindowMatrix") or __getattr__("WindowMatrix")
            self._real = matrix_cls(height=self.height, width=self.width, lazy=True)
        return self._real

    @property
    def is_materialized(self) -> bool:
        return self._real is not None and bool(self._real.is_materialized)

    @property
    def revision(self) -> int:
        return 0 if self._real is None else int(self._real.revision)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ensure(), name)


class _HeadlessTarget(RenderTarget):
    def start(self) -> None:
        return

    def present_frame(self, frame: DisplayFrame) -> None:
        pass

    def stop(self) -> None:
        return


_MACOS_HDI_FALLBACK_POLL_INTERVAL_S = 1.0 / 120.0


class _MacOSPresenterHDISource:
    """Stub HDI source that receives the real MacOSWindowHDISource via inject()
    once the window exists on the main thread."""

    def __init__(self) -> None:
        self._inner = None
        self._wakeup_callback: Callable[[], None] | None = None

    def set_wakeup_callback(self, callback: Callable[[], None] | None) -> None:
        self._wakeup_callback = callback
        if self._inner is not None:
            setter = getattr(self._inner, "set_wakeup_callback", None)
            if callable(setter):
                setter(callback)

    def inject(self, source) -> None:
        self._inner = source
        if self._inner is not None and self._wakeup_callback is not None:
            setter = getattr(self._inner, "set_wakeup_callback", None)
            if callable(setter):
                setter(self._wakeup_callback)
            try:
                self._wakeup_callback()
            except Exception:
                pass

    def poll(self, window_active: bool, ts_ns: int) -> list[HDIEvent]:
        if self._inner is None:
            return []
        return self._inner.poll(window_active, ts_ns)


def _make_macos_window_geometry_provider(backend) -> tuple[float, float, float, float]:
    def _provider() -> tuple[float, float, float, float]:
        handle = getattr(backend, "_window_handle", None)
        if handle is None:
            return (0.0, 0.0, 1.0, 1.0)
        try:
            view = handle.window.contentView()
            bounds = view.bounds()
            return (0.0, 0.0, float(bounds.size.width), float(bounds.size.height))
        except Exception:
            return (0.0, 0.0, 1.0, 1.0)

    return _provider


def _detect_screen_size() -> tuple[int, int] | None:
    try:
        from luvatrix_core.platform.macos.window_system import AppKitWindowSystem
        return AppKitWindowSystem().get_main_screen_size()
    except Exception:
        return None


def _is_free_threaded_runtime() -> bool:
    checker = getattr(sys, "_is_gil_enabled", None)
    if callable(checker):
        try:
            return not bool(checker())
        except Exception:
            pass
    return sysconfig.get_config_var("Py_GIL_DISABLED") == 1


def _warn_if_not_free_threaded():
    if not _is_free_threaded_runtime():
        LOGGER.warning(
            "This build of Python is not free-threaded (GIL is enabled). "
            "Performance and concurrency will be significantly degraded."
        )


def _run_web_shortcut(app_dir: Path, host: str | None, port: int | None) -> None:
    resolved_app_dir = app_dir.resolve()
    app_dev_server = resolved_app_dir / "dev_web.py"
    if app_dev_server.exists():
        command = [sys.executable, str(app_dev_server)]
        if host is not None:
            command.extend(["--host", host])
        if port is not None:
            command.extend(["--port", str(port)])
        subprocess.run(command, cwd=resolved_app_dir, check=True)
        return

    from luvatrix_core.platform.web.server import serve_web_app

    serve_web_app(app_dir, host=host or "127.0.0.1", port=port or 8765)


def _dev_run_web_shortcut(app_dir: Path, host: str | None, port: int | None, smoke_out: Path | None, smoke_delay: float) -> None:
    resolved_app_dir = app_dir.resolve()
    app_dev_server = resolved_app_dir / "dev_web.py"
    if not app_dev_server.exists():
        raise SystemExit("`luvatrix dev run web` currently requires an app-owned dev_web.py")
    command = [sys.executable, str(app_dev_server), "--visual-smoke"]
    if host is not None:
        command.extend(["--host", host])
    if port is not None:
        command.extend(["--port", str(port)])
    if smoke_out is not None:
        command.extend(["--smoke-out", str(smoke_out)])
    command.extend(["--smoke-delay", str(smoke_delay)])
    subprocess.run(command, cwd=resolved_app_dir, check=True)


_BUILTIN_CLI_COMMANDS: frozenset[str] = frozenset(
    {
        "run-app",
        "build-web",
        "serve-web",
        "run",
        "dev",
        "validate-app",
        "init-app",
        "init-native",
        "upgrade-native",
        "mcp-proxy",
    }
)


def build_parser(cli_registry: CliCommandRegistry | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Luvatrix high-performance UI runtime")
    subparsers = parser.add_subparsers(dest="command")

    run = subparsers.add_parser("run-app", help="Run a luvatrix app")
    run.add_argument(
        "app_dir",
        nargs="?",
        type=Path,
        default=None,
        help="Path to the app directory (containing app.toml)",
    )
    run.add_argument(
        "--installed",
        dest="installed_app_id",
        default=None,
        metavar="APP_ID",
        help="Launch an installed app by app_id (verifies snapshot integrity and sandbox policy).",
    )
    run.add_argument(
        "--install-root",
        type=Path,
        default=None,
        help="Override installed-app root directory when launching with --installed.",
    )
    run.add_argument(
        "--ticks",
        type=int,
        default=None,
        help="Max app-loop ticks. Default: run until window close for macos/web render; 600 for headless render.",
    )
    run.add_argument(
        "--fps",
        type=int,
        default=None,
        help="Target app-loop FPS. Default: 2x display refresh (Nyquist), fallback 120.",
    )
    run.add_argument(
        "--present-fps",
        type=int,
        default=None,
        help="Optional presentation FPS cap. Default: present every app-loop tick.",
    )
    run.add_argument(
        "--render",
        choices=[
            "headless",
            "macos",
            "macos-metal",
            "macos-scene",
            "ios-simulator",
            "ios-device",
            "android-emulator",
            "android-device",
            "web",
        ],
        default="headless",
    )
    run.add_argument(
        "--render-scale",
        type=float,
        default=1.0,
        help=(
            "Internal matrix scale before presenter/window scaling. "
            "Lower values trade sharpness for speed; default: 1.0."
        ),
    )
    run.add_argument(
        "--render-mode",
        choices=["auto", "matrix", "scene"],
        default="auto",
        help="Rendering contract to use. scene enables the retained SceneFrame path when supported.",
    )
    run.add_argument(
        "--mcp",
        action="store_true",
        help=(
            "Enable MCP mode for this run (requires [mcp] enabled = true in app.toml). "
            "Serves a local MCP session for agent inspection/control and writes "
            "<app>/.luvatrix/mcp-session.json. Default: run until the client stops the app."
        ),
    )
    run.add_argument(
        "--presentation-mode",
        choices=[mode.value for mode in PresentationMode],
        default=None,
        help="Presentation fit mode. Default: pixel_preserve for macos, stretch for headless/web.",
    )
    run.add_argument("--simulator", default="iPhone 16", help="Simulator device name for --render ios-simulator.")
    run.add_argument("--device", default=None, help="Physical device name for --render ios-device (default: first connected device).")
    run.add_argument("--team-id", default=None, help="Apple Development Team ID for --render ios-device (or set DEVELOPMENT_TEAM env var).")
    run.add_argument(
        "--bundle-id",
        default=None,
        help="Override iOS bundle identifier for --render ios-device or --render ios-simulator (defaults to app.toml install.bundle_id).",
    )
    run.add_argument("--android-device-id", default=None, help="ADB serial for --render android-device or android-emulator.")
    run.add_argument("--android-package", default="com.luvatrix.app", help="Android package name for native Android render modes.")
    run.add_argument(
        "--native-project",
        type=Path,
        default=None,
        help="Path to an app-owned native scaffold project for Android or iOS render modes.",
    )
    run.add_argument(
        "--android-import-probe",
        action="store_true",
        help="For Android render modes, launch a minimal native import probe instead of the app runtime.",
    )
    run.add_argument(
        "--android-low-latency",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable Android low-latency touch and frame-rate hints for native Android render modes. Default: enabled.",
    )
    run.add_argument(
        "--ios-import-probe",
        action="store_true",
        help="For --render ios-device, launch a minimal native import probe instead of the app runtime.",
    )
    run.add_argument(
        "--lock-window-size",
        action="store_true",
        help="Prevent the macOS window from being user-resizable; presentation fits inside the fixed window size.",
    )
    run.add_argument(
        "--width",
        type=int,
        default=None,
        help="Window/matrix width. Default: display-relative for macos render, 640 for headless/web.",
    )
    run.add_argument(
        "--height",
        type=int,
        default=None,
        help="Window/matrix height. Default: display-relative for macos render, 360 for headless/web.",
    )
    run.add_argument("--sensor-backend", choices=["none", "macos"], default="none")
    run.add_argument(
        "--energy-safety",
        choices=["off", "warn", "enforce"],
        default="off",
        help="Monitor thermal/power sensors and throttle or shutdown. Default: off.",
    )
    run.add_argument("--energy-thermal-warn-c", type=float, default=65.0)
    run.add_argument("--energy-thermal-critical-c", type=float, default=80.0)
    run.add_argument("--energy-power-warn-w", type=float, default=15.0)
    run.add_argument("--energy-power-critical-w", type=float, default=25.0)
    run.add_argument("--energy-critical-streak", type=int, default=30)
    run.add_argument("--audit-sqlite", type=Path, default=None, help="Path to write performance audit events.")
    run.add_argument(
        "--audit-jsonl",
        type=Path,
        default=None,
        help="Path to write structured JSONL audit events.",
    )
    run.add_argument(
        "--policy-file",
        type=Path,
        default=None,
        help="Path to a JSON or TOML capability policy file for non-interactive/CI runs.",
    )
    run.add_argument(
        "--deny-all",
        action="store_true",
        help="Deny all capability requests for this run, overriding Tier 0 defaults and stored grants.",
    )
    run.add_argument(
        "--grant",
        action="append",
        default=None,
        metavar="CAPABILITY",
        help="Explicitly grant a capability for this run (repeatable; overridden by --deny-all).",
    )
    run.add_argument(
        "--permissions-store",
        type=Path,
        default=None,
        help="Override path to the persistent permissions.json grant store.",
    )

    build_web = subparsers.add_parser("build-web", help="Build a static browser-side web app")
    build_web.add_argument("app_dir", type=Path, help="Path to the app directory (containing app.toml)")
    build_web.add_argument("--out", type=Path, required=True, help="Output directory for static web files")

    serve_web = subparsers.add_parser("serve-web", help="Build and serve a browser-side web app")
    serve_web.add_argument("app_dir", type=Path, help="Path to the app directory (containing app.toml)")
    serve_web.add_argument("--host", default="127.0.0.1", help="Host interface to bind. Default: 127.0.0.1.")
    serve_web.add_argument("--port", type=int, default=8765, help="HTTP port to bind. Default: 8765.")

    run_shortcut = subparsers.add_parser("run", help="Run a Luvatrix shortcut command")
    run_shortcut.add_argument("target", choices=["web"], help="Runtime target to launch")
    run_shortcut.add_argument(
        "app_dir",
        nargs="?",
        type=Path,
        default=Path("."),
        help="Path to the app directory. Default: current directory.",
    )
    run_shortcut.add_argument("--host", default=None, help="Host interface to bind.")
    run_shortcut.add_argument("--port", type=int, default=None, help="HTTP port to bind.")

    dev = subparsers.add_parser("dev", help="Run Luvatrix developer workflows")
    dev_subparsers = dev.add_subparsers(dest="dev_command")
    dev_subparsers.required = True
    dev_run = dev_subparsers.add_parser("run", help="Run a developer shortcut command")
    dev_run.add_argument("target", choices=["web"], help="Runtime target to launch")
    dev_run.add_argument(
        "app_dir",
        nargs="?",
        type=Path,
        default=Path("."),
        help="Path to the app directory. Default: current directory.",
    )
    dev_run.add_argument("--host", default=None, help="Host interface to bind.")
    dev_run.add_argument("--port", type=int, default=None, help="HTTP port to bind.")
    dev_run.add_argument("--smoke-out", type=Path, default=None, help="Directory for visual smoke screenshots.")
    dev_run.add_argument("--smoke-delay", type=float, default=8.0, help="Seconds to wait before screenshot capture.")

    validate = subparsers.add_parser("validate-app", help="Validate a luvatrix app for a render target")
    validate.add_argument("app_dir", type=Path, help="Path to the app directory (containing app.toml)")
    validate.add_argument(
        "--render",
        choices=[
            "headless",
            "macos",
            "macos-metal",
            "macos-scene",
            "ios-simulator",
            "ios-device",
            "android-emulator",
            "android-device",
            "web",
        ],
        default="headless",
    )

    init_app = subparsers.add_parser("init-app", help="Create a standalone luvatrix app")
    init_app.add_argument("app_dir", type=Path, help="App directory to create")
    init_app.add_argument("--template", choices=["basic", "full-suite", "camera"], default="basic")
    init_app.add_argument(
        "--platform-support",
        action="append",
        default=None,
        help="Supported platform. May be passed multiple times. Defaults depend on template.",
    )
    init_app.add_argument("--force", action="store_true", help="Replace an existing app directory.")

    init_native = subparsers.add_parser("init-native", help="Create an app-owned native scaffold project")
    init_native.add_argument("app_dir", type=Path, help="Path to the app directory")
    init_native.add_argument("--target", choices=["android", "ios"], required=True)
    init_native.add_argument("--out", type=Path, default=None, help="Native project directory to create")
    init_native.add_argument("--force", action="store_true", help="Replace an existing native project directory.")

    upgrade_native = subparsers.add_parser("upgrade-native", help="Safely update an app-owned native scaffold")
    upgrade_native.add_argument("app_dir", type=Path, help="Path to the app directory")
    upgrade_native.add_argument("--target", choices=["android", "ios"], required=True)
    upgrade_native.add_argument("--out", type=Path, default=None, help="Existing native project directory")
    upgrade_native.add_argument(
        "--adopt",
        action="store_true",
        help="Record provenance for a legacy scaffold without overwriting customized files.",
    )

    mcp_proxy = subparsers.add_parser(
        "mcp-proxy",
        help="Bridge MCP stdio clients (NDJSON) to a running app's MCP session",
    )
    mcp_proxy.add_argument(
        "target",
        type=Path,
        help="App directory (containing .luvatrix/mcp-session.json) or a session file path",
    )

    if cli_registry is None:
        from luvatrix_core.cli.registry import get_default_cli_registry

        cli_registry = get_default_cli_registry()
    cli_registry.attach_subparsers(subparsers, reserved_names=_BUILTIN_CLI_COMMANDS)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    cli_registry: CliCommandRegistry | None = None,
) -> None:
    if cli_registry is None:
        from luvatrix_core.cli.registry import get_default_cli_registry

        cli_registry = get_default_cli_registry()

    parser = build_parser(cli_registry=cli_registry)
    args = parser.parse_args(argv)

    if getattr(args, "_cli_command_spec", None) is not None:
        exit_code = cli_registry.dispatch(args)
        if isinstance(exit_code, int) and exit_code != 0:
            raise SystemExit(exit_code)
        return

    if args.command == "mcp-proxy":
        from luvatrix_core.core.mcp_proxy import run_proxy

        raise SystemExit(run_proxy(args.target))

    if args.command == "build-web":
        from luvatrix_core.platform.web.build import build_web_app

        result = build_web_app(args.app_dir, args.out)
        print(f"[luvatrix] Built browser-side web app: {result.out_dir}")
        return

    if args.command == "serve-web":
        from luvatrix_core.platform.web.server import serve_web_app

        serve_web_app(args.app_dir, host=args.host, port=args.port)
        return

    if args.command == "run":
        if args.target == "web":
            _run_web_shortcut(args.app_dir, host=args.host, port=args.port)
            return

    if args.command == "dev":
        if args.dev_command == "run" and args.target == "web":
            _dev_run_web_shortcut(
                args.app_dir,
                host=args.host,
                port=args.port,
                smoke_out=args.smoke_out,
                smoke_delay=args.smoke_delay,
            )
            return

    if args.command == "validate-app":
        try:
            validation = validate_app_install(args.app_dir, render=args.render)
        except MissingOptionalDependencyError as exc:
            raise SystemExit(str(exc)) from exc
        print(
            f"[luvatrix] app valid: app_id={validation.manifest.app_id} "
            f"render={validation.render} platform={validation.target_platform} "
            f"variant={validation.resolved_variant.variant_id}"
        )
        if validation.required_extras:
            print(f"[luvatrix] required extras: {','.join(validation.required_extras)}")
        return

    if args.command == "init-app":
        from luvatrix_core.scaffold import init_app

        result = init_app(
            args.app_dir,
            template=args.template,
            platform_support=args.platform_support,
            force=args.force,
        )
        print(f"[luvatrix] Created app at {result.path}")
        return

    if args.command == "init-native":
        from luvatrix_core.scaffold import init_native_project

        result = init_native_project(
            args.app_dir,
            target=args.target,
            out=args.out,
            force=args.force,
        )
        print(f"[luvatrix] Created {args.target} native project at {result.path}")
        return

    if args.command == "upgrade-native":
        from luvatrix_core.scaffold import upgrade_native_project

        result = upgrade_native_project(
            args.app_dir,
            target=args.target,
            out=args.out,
            adopt=args.adopt,
        )
        if result.adopted:
            print(f"[luvatrix] Adopted {args.target} native project at {result.path}")
            if result.conflicted_files:
                print(f"[luvatrix] Review legacy-scaffold candidates at {result.candidate_dir}")
        else:
            print(
                f"[luvatrix] Updated {args.target} native project at {result.path}: "
                f"updated={len(result.updated_files)} added={len(result.added_files)} "
                f"removed={len(result.removed_files)} conflicts={len(result.conflicted_files)}"
            )
            if result.conflicted_files:
                print(f"[luvatrix] Review customized-file candidates at {result.candidate_dir}")
        return

    if args.command == "run-app":
        if args.installed_app_id is not None:
            if args.app_dir is not None:
                raise SystemExit("[luvatrix] pass either app_dir or --installed <app_id>, not both")
            from luvatrix_core.install.manager import InstallManager

            manager = InstallManager(install_root=args.install_root)
            try:
                launch_plan = manager.resolve_installed_launch(args.installed_app_id)
            except Exception as exc:
                raise SystemExit(f"[luvatrix] {exc}") from exc
            args.app_dir = launch_plan.app_dir
            if args.permissions_store is None:
                args.permissions_store = launch_plan.permissions_store_path
        elif args.app_dir is None:
            raise SystemExit("[luvatrix] run-app requires an app_dir or --installed <app_id>")

        try:
            validation = validate_app_install(args.app_dir, render=args.render)
        except MissingOptionalDependencyError as exc:
            raise SystemExit(str(exc)) from exc

        if args.render == "web":
            from luvatrix_core.platform.web.server import serve_web_app

            print("[luvatrix] `run-app --render web` now delegates to `serve-web`.")
            serve_web_app(args.app_dir, host="127.0.0.1", port=8765)
            return

        _warn_if_not_free_threaded()

        if args.render == "ios-simulator":
            from luvatrix_core.platform.ios.runner import _run_ios_simulator
            _run_ios_simulator(
                args.app_dir.resolve(),
                simulator_name=args.simulator,
                native_project_dir=args.native_project,
                render_scale=_resolve_render_scale(args.render_scale),
                render_mode=args.render_mode,
                target_fps=_resolve_target_fps(args.fps) if args.fps is not None else None,
                present_fps=args.present_fps,
                low_latency_mode=args.android_low_latency,
                bundle_id=args.bundle_id,
            )
            return
        if args.render == "ios-device":
            from luvatrix_core.platform.ios.runner import _run_ios_device
            _run_ios_device(
                args.app_dir.resolve(),
                device_name=args.device,
                team_id=args.team_id,
                native_project_dir=args.native_project,
                import_probe=args.ios_import_probe,
                render_scale=_resolve_render_scale(args.render_scale),
                render_mode=args.render_mode,
                target_fps=_resolve_target_fps(args.fps) if args.fps is not None else None,
                present_fps=args.present_fps,
                low_latency_mode=args.android_low_latency,
                bundle_id=args.bundle_id,
            )
            return
        if args.render == "android-emulator":
            from luvatrix_core.platform.android.runner import run_android_emulator
            run_android_emulator(
                args.app_dir.resolve(),
                device_id=args.android_device_id,
                package_name=args.android_package,
                native_project_dir=args.native_project,
                import_probe=args.android_import_probe,
                render_scale=_resolve_render_scale(args.render_scale),
                render_mode=args.render_mode,
                target_fps=_resolve_target_fps(args.fps) if args.fps is not None else None,
                present_fps=args.present_fps,
            )
            return
        if args.render == "android-device":
            from luvatrix_core.platform.android.runner import run_android_device
            run_android_device(
                args.app_dir.resolve(),
                device_id=args.android_device_id,
                package_name=args.android_package,
                native_project_dir=args.native_project,
                import_probe=args.android_import_probe,
                render_scale=_resolve_render_scale(args.render_scale),
                render_mode=args.render_mode,
                target_fps=_resolve_target_fps(args.fps) if args.fps is not None else None,
                present_fps=args.present_fps,
            )
            return

        from luvatrix_core.core.app_runtime import read_app_display_spec

        display_spec = read_app_display_spec(args.app_dir)
        bar_color = display_spec.bar_color_rgba
        display_title = display_spec.title
        display_icon = display_spec.icon
        app_title = display_title or "Luvatrix App"
        titlebar_style = (
            getattr(getattr(getattr(validation, "manifest", None), "install", None), "titlebar_style", None)
            or "default"
        )
        icon_path = None
        if display_icon is not None:
            icon_candidate_path = Path(display_icon)
            icon_path = str(icon_candidate_path if icon_candidate_path.is_absolute() else Path(args.app_dir) / icon_candidate_path)

        if args.render == "macos-scene" and args.render_mode == "matrix":
            raise SystemExit(
                "--render macos-scene only supports scene rendering (use --render-mode auto or scene)"
            )

        width, height, logical_width, logical_height, window_resizable = _resolve_display_window_plan(
            render=args.render,
            cli_width=args.width,
            cli_height=args.height,
            lock_window_size=bool(getattr(args, "lock_window_size", False)),
            display_width=display_spec.width,
            display_height=display_spec.height,
            native_width=display_spec.native_width,
            native_height=display_spec.native_height,
            display_resizable=display_spec.resizable,
        )

        render_scale = _resolve_render_scale(args.render_scale)
        matrix_width = max(1, int(round(float(logical_width) * render_scale)))
        matrix_height = max(1, int(round(float(logical_height) * render_scale)))

        manifest_render_preferred = getattr(getattr(validation, "manifest", None), "render_preferred", "auto")
        defer_window_matrix = (
            args.render in ("macos", "macos-metal", "macos-scene")
            and args.render_mode in ("auto", "scene")
            and manifest_render_preferred != "matrix"
        )
        if defer_window_matrix:
            matrix: Any = _LazyWindowMatrix(height=matrix_height, width=matrix_width)
        else:
            matrix_cls = globals().get("WindowMatrix") or __getattr__("WindowMatrix")
            matrix = matrix_cls(height=matrix_height, width=matrix_width)
        providers = {}
        hdi_source = None
        if args.sensor_backend == "macos":
            from luvatrix_core.platform.macos.sensors import make_default_macos_sensor_providers
            providers = make_default_macos_sensor_providers()

        audit_logger = _build_audit_sink(args.audit_sqlite, args.audit_jsonl)
        sensors = SensorManagerThread(providers=providers, audit_logger=audit_logger)

        try:
            sensors.start()
            on_targets_started = None
            scene_target = None
            if args.render == "headless":
                target: RenderTarget = _HeadlessTarget()
                # Describe the virtual window so HDI position normalization
                # (including MCP app_input injection) maps onto the matrix.
                hdi = HDIThread(
                    source=_NoopHDISource(),
                    window_geometry_provider=lambda: (
                        0.0,
                        0.0,
                        float(matrix_width),
                        float(matrix_height),
                    ),
                    target_extent_provider=lambda: (float(matrix_width), float(matrix_height)),
                )
            elif args.render in ("macos", "macos-metal", "macos-scene") and args.render_mode in ("auto", "scene"):
                from luvatrix_core.platform.macos.metal_scene_target import MacOSMetalSceneBackend, MacOSMetalSceneTarget

                scene_backend = MacOSMetalSceneBackend(
                    bar_color_rgba=bar_color,
                    resizable=window_resizable,
                    icon_path=icon_path,
                    titlebar_style=titlebar_style,
                )
                scene_target = MacOSMetalSceneTarget(
                    width=width,
                    height=height,
                    title=app_title,
                    backend=scene_backend,
                )
                target = _HeadlessTarget()
                hdi_source = _MacOSPresenterHDISource()
                hdi = HDIThread(
                    source=hdi_source,
                    poll_interval_s=_MACOS_HDI_FALLBACK_POLL_INTERVAL_S,
                    window_geometry_provider=_make_macos_window_geometry_provider(scene_backend),
                    target_extent_provider=lambda: (float(width), float(height)),
                )

                def on_targets_started(_src=hdi_source, _backend=scene_backend):  # type: ignore[misc]
                    handle = getattr(_backend, "_window_handle", None)
                    if handle is not None:
                        from luvatrix_core.platform.macos.hdi_source import MacOSWindowHDISource
                        from luvatrix_core.platform.macos.native_controls import wire_native_controls
                        _src.inject(wire_native_controls(
                            handle, MacOSWindowHDISource(handle),
                            logical_extent=(float(width), float(height)),
                        ))
            elif args.render == "macos-metal":
                from luvatrix_core.platform.macos.metal_presenter import MacOSMetalPresenter
                from luvatrix_core.targets.metal_target import MetalTarget

                presenter = MacOSMetalPresenter(
                    width=width,
                    height=height,
                    title=app_title,
                    bar_color_rgba=bar_color,
                    resizable=window_resizable,
                    icon_path=icon_path,
                    titlebar_style=titlebar_style,
                )
                target = MetalTarget(presenter=presenter)
                _macos_backend = presenter.backend
                hdi_source = _MacOSPresenterHDISource()
                hdi = HDIThread(
                    source=hdi_source,
                    poll_interval_s=_MACOS_HDI_FALLBACK_POLL_INTERVAL_S,
                    window_geometry_provider=_make_macos_window_geometry_provider(_macos_backend),
                    target_extent_provider=lambda: (float(width), float(height)),
                )

                def on_targets_started(_src=hdi_source, _backend=_macos_backend):  # type: ignore[misc]
                    handle = getattr(_backend, "_window_handle", None)
                    if handle is not None:
                        from luvatrix_core.platform.macos.hdi_source import MacOSWindowHDISource
                        from luvatrix_core.platform.macos.native_controls import wire_native_controls
                        _src.inject(wire_native_controls(
                            handle, MacOSWindowHDISource(handle),
                            logical_extent=(float(width), float(height)),
                        ))
            else:
                from luvatrix_core.platform.macos import MacOSVulkanPresenter
                from luvatrix_core.platform.vulkan_setup import detect_vulkan_preflight_issue
                from luvatrix_core.targets.vulkan_target import VulkanTarget

                # App protocol on macOS should prefer Vulkan by default.
                os.environ.setdefault("LUVATRIX_ENABLE_EXPERIMENTAL_VULKAN", "1")
                preflight_issue = detect_vulkan_preflight_issue()
                if preflight_issue:
                    LOGGER.warning("Vulkan preflight failed: %s; falling back to Cocoa layer blitting.", preflight_issue)

                presenter = MacOSVulkanPresenter(
                    width=width,
                    height=height,
                    title=app_title,
                    bar_color_rgba=bar_color,
                    lock_window_size=not window_resizable,
                    icon_path=icon_path,
                )
                target = VulkanTarget(presenter=presenter)
                _macos_backend = presenter.backend
                hdi_source = _MacOSPresenterHDISource()
                hdi = HDIThread(
                    source=hdi_source,
                    poll_interval_s=_MACOS_HDI_FALLBACK_POLL_INTERVAL_S,
                    window_geometry_provider=_make_macos_window_geometry_provider(_macos_backend),
                    target_extent_provider=lambda: (float(width), float(height)),
                )

                def on_targets_started(_src=hdi_source, _backend=_macos_backend):  # type: ignore[misc]
                    handle = getattr(_backend, "_window_handle", None)
                    if handle is not None:
                        from luvatrix_core.platform.macos.hdi_source import MacOSWindowHDISource
                        from luvatrix_core.platform.macos.native_controls import wire_native_controls
                        _src.inject(wire_native_controls(
                            handle, MacOSWindowHDISource(handle),
                            logical_extent=(float(width), float(height)),
                        ))

            if scene_target is None and args.render_mode == "scene":
                from luvatrix_core.targets.cpu_scene_target import CpuSceneTarget
                scene_target = CpuSceneTarget(target)

            energy_safety = _build_energy_safety(args, sensors, audit_logger)
            capability_decider = _build_capability_decider(
                args=args,
                validation=validation,
                audit_logger=audit_logger,
            )

            runtime_cls = globals().get("UnifiedRuntime") or __getattr__("UnifiedRuntime")
            runtime = runtime_cls(
                matrix=matrix,
                target=target,
                hdi=hdi,
                sensor_manager=sensors,
                capability_decider=capability_decider,
                capability_audit_logger=audit_logger,
                energy_safety=energy_safety,
                logical_width_px=float(logical_width),
                logical_height_px=float(logical_height),
                scene_target=scene_target,
                render_mode=args.render_mode,
                host_os=validation.target_platform,
                mcp_enabled=args.mcp,
            )
            max_ticks = args.ticks
            if max_ticks is None and args.render == "headless" and not args.mcp:
                max_ticks = 600
            target_fps = _resolve_target_fps(args.fps)
            try:
                result = runtime.run_app(
                    args.app_dir,
                    max_ticks=max_ticks,
                    target_fps=target_fps,
                    present_fps=args.present_fps,
                    on_targets_started=on_targets_started,
                )
            except PermissionError as exc:
                raise SystemExit(f"[luvatrix] {exc}") from exc
            print(
                f"run complete: ticks={result.ticks_run} frames={result.frames_presented} "
                f"stopped_by_target_close={result.stopped_by_target_close} "
                f"stopped_by_energy_safety={result.stopped_by_energy_safety}"
            )
        finally:
            sensors.stop()
            audit_sink = getattr(audit_logger, "__self__", None)
            close_audit = getattr(audit_sink, "close", None)
            if callable(close_audit):
                close_audit()


def _resolve_target_fps(fps_arg: int | None) -> int:
    if fps_arg is not None:
        return int(fps_arg)
    # TODO: Detect display refresh and use 2x (Nyquist).
    return 120


def _resolve_render_scale(scale_arg: float) -> float:
    return max(0.01, min(2.0, float(scale_arg)))


def _resolve_presentation_mode(render: str, mode: str | None) -> PresentationMode:
    if mode is not None:
        return PresentationMode(mode)
    if render == "macos":
        return PresentationMode.PIXEL_PRESERVE
    return PresentationMode.STRETCH


def _resolve_app_policy_metadata(app_dir: Path, validation: Any) -> tuple[str, tuple[str, ...]]:
    manifest = getattr(validation, "manifest", None)
    app_id = getattr(manifest, "app_id", None)
    if isinstance(app_id, str) and app_id.strip():
        req = getattr(manifest, "required_capabilities", ())
        opt = getattr(manifest, "optional_capabilities", ())
        declared: list[str] = []
        if isinstance(req, (list, tuple)):
            declared.extend(str(c) for c in req)
        if isinstance(opt, (list, tuple)):
            declared.extend(str(c) for c in opt)
        return app_id.strip(), tuple(declared)

    manifest_path = Path(app_dir) / "app.toml"
    if manifest_path.is_file():
        import tomllib

        try:
            raw = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
        raw_id = raw.get("app_id")
        resolved_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else Path(app_dir).resolve().name
        declared = []
        for key in ("required_capabilities", "optional_capabilities"):
            caps = raw.get(key)
            if isinstance(caps, list):
                declared.extend(str(c) for c in caps if isinstance(c, str))
        return resolved_id, tuple(declared)

    return Path(app_dir).resolve().name, ()


def _build_capability_decider(*, args: argparse.Namespace, validation: Any, audit_logger: Any):
    from luvatrix_core.core.capability_policy import (
        InvalidCapabilityError,
        PermissionStoreError,
        PolicyFileError,
        SymlinkEscapeError,
        build_runtime_capability_decider,
    )

    app_id, declared_capabilities = _resolve_app_policy_metadata(args.app_dir, validation)
    try:
        return build_runtime_capability_decider(
            app_id=app_id,
            app_dir=args.app_dir,
            declared_capabilities=declared_capabilities,
            store_path=getattr(args, "permissions_store", None),
            policy_file=getattr(args, "policy_file", None),
            deny_all=bool(getattr(args, "deny_all", False)),
            cli_grants=getattr(args, "grant", None),
            audit_logger=audit_logger,
        )
    except (PolicyFileError, PermissionStoreError, InvalidCapabilityError, SymlinkEscapeError) as exc:
        raise SystemExit(f"[luvatrix] {exc}") from exc


def _build_audit_sink(audit_sqlite: Path | None, audit_jsonl: Path | None = None):
    sinks = []
    if audit_sqlite is not None:
        from luvatrix_core.core.audit import SQLiteAuditSink
        sinks.append(SQLiteAuditSink(audit_sqlite))
    if audit_jsonl is not None:
        from luvatrix_core.core.audit import JsonlAuditSink
        sinks.append(JsonlAuditSink(audit_jsonl))
    if not sinks:
        return None
    if len(sinks) == 1:
        return sinks[0].log
    from luvatrix_core.core.audit import CompositeAuditSink
    return CompositeAuditSink(sinks).log


def _build_energy_safety(args, sensors: SensorManagerThread, audit_logger):
    if args.energy_safety == "off":
        return None
    return SensorEnergySafetyController(
        sensor_manager=sensors,
        policy=EnergySafetyPolicy(
            thermal_warn_c=args.energy_thermal_warn_c,
            thermal_critical_c=args.energy_thermal_critical_c,
            power_warn_w=args.energy_power_warn_w,
            power_critical_w=args.energy_power_critical_w,
            critical_streak_for_shutdown=args.energy_critical_streak,
        ),
        audit_logger=audit_logger,
        enforce_shutdown=args.energy_safety == "enforce",
    )


def _resolve_display_window_plan(
    *,
    render: str,
    cli_width: int | None,
    cli_height: int | None,
    lock_window_size: bool = False,
    display_width: int | None = None,
    display_height: int | None = None,
    native_width: int | None = None,
    native_height: int | None = None,
    display_resizable: bool | None = None,
    screen_size: tuple[int, int] | None = None,
) -> tuple[int, int, int, int, bool]:
    """Resolve ``(window_w, window_h, logical_w, logical_h, resizable)`` for ``run-app``.

    Preserves backward compatibility when ``[display]`` only declares
    ``native_width`` / ``native_height`` (non-resizable integer-scaled window)
    while enabling resizable desktop windows when ``resizable = true`` or
    ``width`` / ``height`` are declared. ``--lock-window-size`` always forces
    a non-resizable window.
    """
    has_native = native_width is not None and native_height is not None
    if lock_window_size:
        resizable = False
    elif display_resizable is not None:
        resizable = bool(display_resizable)
    else:
        resizable = not has_native

    if cli_width is not None or cli_height is not None:
        width, height = _resolve_run_dimensions(render, cli_width, cli_height)
        if has_native and not resizable:
            logical_width, logical_height = int(native_width), int(native_height)
        else:
            logical_width, logical_height = int(width), int(height)
        return width, height, logical_width, logical_height, resizable

    if has_native and not resizable:
        assert native_width is not None and native_height is not None
        if render in ("macos", "macos-metal", "macos-scene"):
            screen = screen_size or _detect_screen_size() or (2560, 1440)
            raw_scale = min(screen[0] * 0.82 / native_width, screen[1] * 0.82 / native_height)
            scale = max(1, int(raw_scale))
            width, height = int(native_width) * scale, int(native_height) * scale
        else:
            width, height = _resolve_run_dimensions(render, None, None)
        return width, height, int(native_width), int(native_height), False

    if display_width is not None or display_height is not None:
        width, height = _resolve_run_dimensions(render, display_width, display_height)
        return width, height, int(width), int(height), resizable

    if has_native:
        assert native_width is not None and native_height is not None
        width, height = int(native_width), int(native_height)
        return width, height, width, height, resizable

    width, height = _resolve_run_dimensions(render, None, None)
    return width, height, int(width), int(height), resizable


def _resolve_run_dimensions(render: str, width: int | None, height: int | None) -> tuple[int, int]:
    aspect = 16.0 / 9.0
    if width is not None and width <= 0:
        width = None
    if height is not None and height <= 0:
        height = None

    if render in ("macos", "macos-metal", "macos-scene") and width is None and height is None:
        screen = _detect_screen_size()
        if screen:
            w, h = screen
            return (int(w * 0.8), int(h * 0.8))
        return (1600, 1000)

    if width is not None and height is not None:
        return (width, height)
    if width is not None:
        return (width, int(width / aspect))
    if height is not None:
        return (int(height * aspect), height)
    return (640, 360)


if __name__ == "__main__":
    main()
