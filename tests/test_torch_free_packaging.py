from __future__ import annotations

import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from luvatrix.app import (
    PLATFORM_MACOS,
    RENDER_EXTRA_MODULES,
    RENDER_PLATFORM,
    MissingOptionalDependencyError,
    check_app_install,
    validate_app_install,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_app(root: Path, platform_support: list[str]) -> None:
    (root / "app.toml").write_text(
        "\n".join(
            [
                'app_id = "tests.torch_free"',
                'protocol_version = "3"',
                'entrypoint = "app_main:create"',
                'required_capabilities = ["window.write"]',
                "optional_capabilities = []",
                f"platform_support = {platform_support!r}",
                "",
                "[render]",
                'preferred = "scene"',
                'fallbacks = ["scene", "matrix"]',
            ]
        ),
        encoding="utf-8",
    )
    (root / "app_main.py").write_text("def create():\n    return object()\n", encoding="utf-8")


class TorchFreePackagingTests(unittest.TestCase):
    def test_pyproject_defines_torch_free_macos_scene_extra(self) -> None:
        pyproject = REPO_ROOT / "pyproject.toml"
        with pyproject.open("rb") as f:
            data = tomllib.load(f)

        optional = data["project"]["optional-dependencies"]
        self.assertIn("macos-scene", optional)
        macos_scene = optional["macos-scene"]
        macos = optional["macos"]

        self.assertFalse(
            any(dep.lower().startswith("torch") for dep in macos_scene),
            f"macos-scene extra must not depend on torch: {macos_scene}",
        )
        for prefix in (
            "pyobjc-core",
            "pyobjc-framework-cocoa",
            "pyobjc-framework-quartz",
            "pyobjc-framework-metal",
        ):
            self.assertTrue(
                any(dep.lower().startswith(prefix) for dep in macos_scene),
                f"macos-scene extra missing {prefix}: {macos_scene}",
            )

        # Keep existing `macos` extra backward-compatible.
        self.assertTrue(any(dep.lower().startswith("torch") for dep in macos))
        self.assertTrue(any(dep.lower().startswith("pyobjc-core") for dep in macos))

    def test_process_runtime_imports_and_handles_solid_fill_with_torch_blocked(self) -> None:
        code = r"""
import builtins
import sys
from pathlib import Path

sys.modules["torch"] = None
real_import = builtins.__import__


def blocked_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "torch" or name.startswith("torch."):
        raise ModuleNotFoundError("torch blocked for torch-free test")
    return real_import(name, globals, locals, fromlist, level)


builtins.__import__ = blocked_import

from luvatrix_core.core.app_runtime import AppContext
from luvatrix_core.core.hdi_thread import HDIThread
from luvatrix_core.core.process_runtime import ProcessLifecycleClient
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.window_matrix import WindowMatrix


class _NoopHDI:
    def poll(self, window_active: bool, ts_ns: int):
        return []


matrix = WindowMatrix(height=2, width=3)
ctx = AppContext(
    matrix=matrix,
    hdi=HDIThread(source=_NoopHDI()),
    sensor_manager=SensorManagerThread(providers={}),
    granted_capabilities={"window.write"},
)
client = ProcessLifecycleClient(["python", "-c", "pass"], cwd=Path.cwd())
client._apply_commands(ctx, {"ops": [{"op": "solid_fill", "rgba": [12, 34, 56, 255]}]})

snapshot = matrix.read_snapshot()
assert tuple(snapshot.shape) == (2, 3, 4), snapshot.shape
assert snapshot[0, 0, 0] == 12
assert snapshot[0, 0, 1] == 34
assert snapshot[0, 0, 2] == 56
assert snapshot[0, 0, 3] == 255
assert snapshot[1, 2, 0] == 12
assert snapshot[1, 2, 2] == 56
assert sys.modules.get("torch") is None
"""
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_process_runtime_end_to_end_stdio_jsonl_with_torch_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worker = Path(td) / "worker.py"
            worker.write_text(
                "\n".join(
                    [
                        "from luvatrix_core.core.process_sdk import HostHello, TickEvent, run_stdio_jsonl",
                        "class _Worker:",
                        "    def init(self, hello: HostHello) -> None:",
                        "        self.hello = hello",
                        "    def tick(self, event: TickEvent):",
                        '        return [{"op": "solid_fill", "rgba": [7, 88, 199, 255]}]',
                        "    def stop(self) -> None:",
                        "        pass",
                        'if __name__ == "__main__":',
                        "    run_stdio_jsonl(_Worker())",
                    ]
                ),
                encoding="utf-8",
            )
            code = f"""
import builtins
import sys
from pathlib import Path

sys.modules["torch"] = None
real_import = builtins.__import__


def blocked_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "torch" or name.startswith("torch."):
        raise ModuleNotFoundError("torch blocked for torch-free test")
    return real_import(name, globals, locals, fromlist, level)


builtins.__import__ = blocked_import

from luvatrix_core.core.app_runtime import AppContext
from luvatrix_core.core.hdi_thread import HDIThread
from luvatrix_core.core.process_runtime import ProcessLifecycleClient
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.window_matrix import WindowMatrix


class _NoopHDI:
    def poll(self, window_active: bool, ts_ns: int):
        return []


matrix = WindowMatrix(height=2, width=2)
ctx = AppContext(
    matrix=matrix,
    hdi=HDIThread(source=_NoopHDI()),
    sensor_manager=SensorManagerThread(providers={{}}),
    granted_capabilities={{"window.write"}},
)
client = ProcessLifecycleClient([sys.executable, "-u", {str(worker)!r}], cwd=Path({td!r}))
client.init(ctx)
try:
    client.loop(ctx, 1.0 / 60.0)
finally:
    client.stop(ctx)

snapshot = matrix.read_snapshot()
assert tuple(snapshot.shape) == (2, 2, 4), snapshot.shape
assert [int(snapshot[1, 1, c]) for c in range(4)] == [7, 88, 199, 255]
assert sys.modules.get("torch") is None
"""
            result = subprocess.run(
                [sys.executable, "-c", code],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_process_runtime_rejects_invalid_ops_with_torch_blocked(self) -> None:
        code = r"""
import sys
from pathlib import Path

sys.modules["torch"] = None

from luvatrix_core.core.process_runtime import ProcessLifecycleClient


class _DummyCtx:
    pass


client = ProcessLifecycleClient(["python", "-c", "pass"], cwd=Path.cwd())
for bad_msg in (
    {"ops": "not-a-list"},
    {"ops": [{"op": "unknown_op"}]},
    {"ops": [{"op": "solid_fill", "rgba": [1, 2, 3]}]},
    {"ops": [{"op": "solid_fill", "rgba": [0, 0, 256, 255]}]},
):
    try:
        client._apply_commands(_DummyCtx(), bad_msg)
    except RuntimeError:
        pass
    else:
        raise AssertionError(f"expected RuntimeError for {bad_msg!r}")
"""
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_importing_process_runtime_does_not_eagerly_import_torch(self) -> None:
        code = (
            "import sys\n"
            "import luvatrix_core.core.process_runtime\n"
            "if 'torch' in sys.modules:\n"
            "    raise SystemExit('torch was eagerly imported by process_runtime')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_check_app_install_recognizes_macos_scene_without_torch(self) -> None:
        self.assertEqual(RENDER_PLATFORM.get("macos-scene"), PLATFORM_MACOS)
        self.assertIn("macos-scene", RENDER_EXTRA_MODULES)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_MACOS])
            checked: list[str] = []

            def _only_pyobjc(module_name: str) -> bool:
                checked.append(module_name)
                return module_name in {"AppKit", "Quartz", "Metal", "objc"}

            validation = check_app_install(
                root,
                render="macos-scene",
                host_arch="arm64",
                module_available=_only_pyobjc,
            )

            self.assertTrue(validation.ok)
            self.assertEqual(validation.target_platform, PLATFORM_MACOS)
            self.assertEqual(validation.required_extras, ("macos-scene",))
            self.assertEqual(validation.missing_modules, ())
            self.assertNotIn("torch", checked)

    def test_validate_app_install_macos_scene_reports_actionable_hint_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_MACOS])

            with self.assertRaises(MissingOptionalDependencyError) as cm:
                validate_app_install(
                    root,
                    render="macos-scene",
                    host_arch="arm64",
                    module_available=lambda name: False,
                )

            message = str(cm.exception)
            self.assertIn('pip install "luvatrix[macos-scene]"', message)
            self.assertNotIn("torch", message.lower())
            self.assertEqual(cm.exception.validation.required_extras, ("macos-scene",))
            self.assertEqual(
                cm.exception.validation.missing_modules,
                ("AppKit", "Quartz", "Metal", "objc"),
            )

    def test_validate_app_cli_recognizes_macos_scene_render_target(self) -> None:
        import main

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_MACOS])
            printed: list[str] = []

            with (
                patch.object(sys, "argv", ["luvatrix", "validate-app", str(root), "--render", "macos-scene"]),
                patch(
                    "luvatrix.app._module_available",
                    side_effect=lambda name: name in {"AppKit", "Quartz", "Metal", "objc"},
                ),
                patch("builtins.print", side_effect=lambda *args, **kwargs: printed.append(" ".join(map(str, args)))),
            ):
                main.main()

            output = "\n".join(printed)
            self.assertIn("render=macos-scene", output)
            self.assertIn("platform=macos", output)
            self.assertIn("required extras: macos-scene", output)

    def test_validate_app_and_public_api_never_eagerly_import_macos_or_torch(self) -> None:
        code = r"""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from luvatrix.app import check_app_install, validate_app_install
import main

with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    (root / "app.toml").write_text(
        'app_id = "tests.lazy"\n'
        'protocol_version = "3"\n'
        'entrypoint = "app_main:create"\n'
        'required_capabilities = ["window.write"]\n'
        'optional_capabilities = []\n'
        'platform_support = ["macos", "linux"]\n',
        encoding="utf-8",
    )
    (root / "app_main.py").write_text("def create():\n    return object()\n", encoding="utf-8")

    check_app_install(root, render="headless", host_os="linux", host_arch="x86_64")
    check_app_install(
        root,
        render="macos-scene",
        host_arch="arm64",
        module_available=lambda name: name in {"AppKit", "Quartz", "Metal", "objc"},
    )
    validate_app_install(
        root,
        render="macos-metal",
        host_arch="arm64",
        module_available=lambda name: name in {"AppKit", "Quartz", "Metal", "objc"},
    )
    with patch.object(sys, "argv", ["luvatrix", "validate-app", str(root), "--render", "headless"]):
        main.main()

blocked_prefixes = (
    "torch",
    "luvatrix_core.platform.macos",
    "luvatrix_core.platform.ios",
    "luvatrix_core.platform.android",
    "luvatrix_core.platform.web",
)
blocked_modules = {"torch", "AppKit", "Quartz", "Metal", "objc", "WebKit", "vulkan"}
imported = [
    name
    for name in sys.modules
    if name in blocked_modules or name.startswith(blocked_prefixes)
]
if imported:
    raise SystemExit("unexpected eager imports: " + ", ".join(sorted(imported)))
"""
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_run_app_macos_scene_rejects_matrix_render_mode(self) -> None:
        import main

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_app(root, [PLATFORM_MACOS])
            with (
                patch.object(
                    sys,
                    "argv",
                    [
                        "luvatrix",
                        "run-app",
                        str(root),
                        "--render",
                        "macos-scene",
                        "--render-mode",
                        "matrix",
                        "--ticks",
                        "1",
                    ],
                ),
                patch("main.validate_app_install"),
            ):
                with self.assertRaises(SystemExit) as cm:
                    main.main()
                self.assertIn("macos-scene", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
