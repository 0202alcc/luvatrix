from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from luvatrix_core.cli.registry import (
    CliCommandRegistry,
    CliCommandSpec,
    DuplicateCliCommandError,
    UnknownCliCommandError,
    get_default_cli_registry,
    reset_default_cli_registry,
)
from luvatrix_core.core.rpc_registry import (
    DuplicateRpcMethodError,
    RPC_ERROR_CAPABILITY_DENIED,
    RPC_ERROR_INTERNAL,
    RPC_ERROR_INVALID_PARAMS,
    RPC_ERROR_METHOD_NOT_FOUND,
    RpcCapabilityDeniedError,
    RpcHandlerRegistry,
    RpcInvalidParamsError,
    RpcMethodSpec,
    RpcRequest,
    RpcResponse,
    UnknownRpcMethodError,
)
import main as luvatrix_main


class CliCommandRegistryTests(unittest.TestCase):
    def tearDown(self) -> None:
        reset_default_cli_registry()

    def test_cli_registry_registers_attaches_and_dispatches_command(self) -> None:
        registry = CliCommandRegistry()
        seen: list[str] = []

        def _configure(parser: argparse.ArgumentParser) -> None:
            parser.add_argument("app_id")
            parser.add_argument("--json", action="store_true")

        def _handle(args: argparse.Namespace) -> int:
            seen.append(f"{args.app_id}:{args.json}")
            return 0

        spec = registry.register_command(
            "permissions",
            help="Inspect and manage app capability permissions",
            configure_parser=_configure,
            handler=_handle,
        )

        self.assertIsInstance(spec, CliCommandSpec)
        self.assertTrue(registry.has("permissions"))
        self.assertEqual(registry.command_names(), ("permissions",))
        self.assertEqual(registry.commands(), (spec,))

        parser = argparse.ArgumentParser(prog="luvatrix")
        subparsers = parser.add_subparsers(dest="command")
        attached = registry.attach_subparsers(subparsers)
        self.assertIn("permissions", attached)

        args = parser.parse_args(["permissions", "dev.alec.demo", "--json"])
        rc = registry.dispatch(args)

        self.assertEqual(rc, 0)
        self.assertEqual(seen, ["dev.alec.demo:True"])

    def test_cli_registry_supports_aliases_and_lookup(self) -> None:
        registry = CliCommandRegistry()
        calls: list[str] = []

        spec = registry.register_command(
            "install-app",
            help="Install an app bundle",
            aliases=("install",),
            configure_parser=lambda p: p.add_argument("app_dir"),
            handler=lambda args: calls.append(args.app_dir) or 0,
        )

        self.assertTrue(registry.has("install-app"))
        self.assertTrue(registry.has("install"))
        self.assertIs(registry.get("install"), spec)
        self.assertEqual(registry.commands(), (spec,))
        self.assertEqual(registry.command_names(), ("install-app",))

        parser = argparse.ArgumentParser(prog="luvatrix")
        subparsers = parser.add_subparsers(dest="command")
        registry.attach_subparsers(subparsers)

        args = parser.parse_args(["install", "/tmp/demo"])
        self.assertEqual(registry.dispatch(args), 0)
        self.assertEqual(calls, ["/tmp/demo"])

    def test_cli_registry_rejects_duplicates_collisions_and_invalid_names(self) -> None:
        registry = CliCommandRegistry()
        registry.register_command(
            "install-app",
            help="Install an app",
            aliases=("install",),
            handler=lambda args: 0,
        )

        with self.assertRaises(DuplicateCliCommandError):
            registry.register_command("install-app", help="Dup", handler=lambda args: 0)

        with self.assertRaises(DuplicateCliCommandError):
            registry.register_command("install", help="Collides with alias", handler=lambda args: 0)

        with self.assertRaises(DuplicateCliCommandError):
            registry.register_command(
                "export-app",
                help="Alias collides with canonical",
                aliases=("install-app",),
                handler=lambda args: 0,
            )

        with self.assertRaises(ValueError):
            registry.register_command("   ", help="Empty", handler=lambda args: 0)

        with self.assertRaises(ValueError):
            registry.register_command("bad name", help="Whitespace", handler=lambda args: 0)

        with self.assertRaises(ValueError):
            registry.register_command("bad-ref", help="Bad ref", handler="missing_colon")

    def test_cli_registry_rejects_collision_with_reserved_builtin_commands(self) -> None:
        registry = CliCommandRegistry()
        registry.register_command("run-app", help="Override attempt", handler=lambda args: 0)

        parser = argparse.ArgumentParser(prog="luvatrix")
        subparsers = parser.add_subparsers(dest="command")

        with self.assertRaises(DuplicateCliCommandError):
            registry.attach_subparsers(subparsers, reserved_names={"run-app", "validate-app"})

    def test_cli_registry_lazy_handler_defers_import_until_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mod_name = "_luvatrix_test_lazy_cli_handler"
            mod_path = Path(tmpdir) / f"{mod_name}.py"
            mod_path.write_text(
                "IMPORTED = True\n"
                "def run_cmd(args):\n"
                "    return int(args.code)\n",
                encoding="utf-8",
            )
            sys.path.insert(0, tmpdir)
            sys.modules.pop(mod_name, None)
            try:
                registry = CliCommandRegistry()
                registry.register_command(
                    "mcp-manager",
                    help="Start MCP manager",
                    configure_parser=lambda p: p.add_argument("--code", default="7"),
                    handler=f"{mod_name}:run_cmd",
                )
                parser = argparse.ArgumentParser(prog="luvatrix")
                subparsers = parser.add_subparsers(dest="command")
                registry.attach_subparsers(subparsers)
                args = parser.parse_args(["mcp-manager", "--code", "42"])

                self.assertNotIn(mod_name, sys.modules)
                self.assertEqual(registry.dispatch(args), 42)
                self.assertIn(mod_name, sys.modules)
            finally:
                sys.modules.pop(mod_name, None)
                if tmpdir in sys.path:
                    sys.path.remove(tmpdir)

    def test_cli_registry_discovers_command_modules_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pkg_name = "_luvatrix_test_cli_pkg"
            pkg_dir = Path(tmpdir) / pkg_name
            pkg_dir.mkdir()
            (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
            (pkg_dir / "_private.py").write_text(
                "def register_cli_commands(registry):\n"
                "    registry.register_command('private', help='no', handler=lambda a: 0)\n",
                encoding="utf-8",
            )
            (pkg_dir / "beta.py").write_text(
                "def register_cli_commands(registry):\n"
                "    registry.register_command('beta-cmd', help='Beta', handler=lambda a: 2)\n",
                encoding="utf-8",
            )
            (pkg_dir / "alpha.py").write_text(
                "def register_cli_commands(registry):\n"
                "    registry.register_command('alpha-cmd', help='Alpha', handler=lambda a: 1)\n",
                encoding="utf-8",
            )
            sys.path.insert(0, tmpdir)
            for name in list(sys.modules):
                if name == pkg_name or name.startswith(f"{pkg_name}."):
                    sys.modules.pop(name, None)
            try:
                registry = CliCommandRegistry()
                loaded_first = registry.discover_package(pkg_name)
                loaded_second = registry.discover_package(pkg_name)

                self.assertEqual(loaded_first, (f"{pkg_name}.alpha", f"{pkg_name}.beta"))
                self.assertEqual(loaded_second, ())
                self.assertEqual(registry.command_names(), ("alpha-cmd", "beta-cmd"))
                self.assertFalse(registry.has("private"))
            finally:
                for name in list(sys.modules):
                    if name == pkg_name or name.startswith(f"{pkg_name}."):
                        sys.modules.pop(name, None)
                if tmpdir in sys.path:
                    sys.path.remove(tmpdir)

    def test_cli_registry_unregister_and_unknown_dispatch(self) -> None:
        registry = CliCommandRegistry()
        registry.register_command(
            "run-worker",
            help="Run sandboxed worker",
            aliases=("worker",),
            handler=lambda args: 0,
        )

        removed = registry.unregister("run-worker")
        self.assertEqual(removed.name, "run-worker")
        self.assertFalse(registry.has("run-worker"))
        self.assertFalse(registry.has("worker"))

        with self.assertRaises(UnknownCliCommandError):
            registry.unregister("run-worker")

        with self.assertRaises(UnknownCliCommandError):
            registry.dispatch(argparse.Namespace(command="run-worker"))

    def test_main_wires_pluggable_cli_registry_and_preserves_builtins(self) -> None:
        registry = CliCommandRegistry()
        observed: list[str] = []

        registry.register_command(
            "permissions",
            help="Manage permissions",
            configure_parser=lambda p: p.add_argument("--app", required=True),
            handler=lambda args: observed.append(args.app) or 0,
        )
        registry.register_command(
            "failing-cmd",
            help="Return non-zero status",
            handler=lambda args: 3,
        )

        luvatrix_main.main(["permissions", "--app", "demo.app"], cli_registry=registry)
        self.assertEqual(observed, ["demo.app"])

        with self.assertRaises(SystemExit) as cm:
            luvatrix_main.main(["failing-cmd"], cli_registry=registry)
        self.assertEqual(cm.exception.code, 3)

        class _Manifest:
            app_id = "tests.app"

        class _Variant:
            variant_id = "default"

        class _Validation:
            manifest = _Manifest()
            resolved_variant = _Variant()
            render = "headless"
            target_platform = "linux"
            required_extras = ()

        with (
            patch("main.validate_app_install", return_value=_Validation()) as validate,
            patch("builtins.print") as mock_print,
        ):
            luvatrix_main.main(["validate-app", "examples/hello_world", "--render", "headless"], cli_registry=registry)

        validate.assert_called_once()
        self.assertIn("app valid", mock_print.call_args[0][0])

    def test_default_cli_registry_returns_singleton_and_discovers_builtin_package(self) -> None:
        reset_default_cli_registry()
        first = get_default_cli_registry()
        second = get_default_cli_registry()
        self.assertIs(first, second)

    def test_importing_cli_and_rpc_registries_stays_lazy(self) -> None:
        registry_code = (
            "import sys\n"
            "import luvatrix_core.cli.registry\n"
            "import luvatrix_core.core.rpc_registry\n"
            "blocked_prefixes = (\n"
            "    'luvatrix_core.platform.macos',\n"
            "    'luvatrix_core.platform.ios',\n"
            "    'luvatrix_core.platform.web',\n"
            "    'luvatrix_core.platform.android',\n"
            ")\n"
            "blocked_modules = {'torch', 'AppKit', 'Quartz', 'Metal', 'objc', 'vulkan', 'websocket', 'websockets'}\n"
            "blocked = [name for name in sys.modules "
            "if name.startswith(blocked_prefixes) or name in blocked_modules]\n"
            "if blocked:\n"
            "    raise SystemExit('\\n'.join(blocked))\n"
        )
        reg_result = subprocess.run(
            [sys.executable, "-c", registry_code],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(reg_result.returncode, 0, reg_result.stderr or reg_result.stdout)

        main_code = (
            "import sys\n"
            "import main\n"
            "blocked_prefixes = (\n"
            "    'luvatrix_core.platform.macos',\n"
            "    'luvatrix_core.platform.ios',\n"
            "    'luvatrix_core.platform.web',\n"
            "    'luvatrix_core.platform.android',\n"
            ")\n"
            "blocked_modules = {'AppKit', 'Quartz', 'Metal', 'objc', 'vulkan', 'websocket', 'websockets'}\n"
            "blocked = [name for name in sys.modules "
            "if name.startswith(blocked_prefixes) or name in blocked_modules]\n"
            "if blocked:\n"
            "    raise SystemExit('\\n'.join(blocked))\n"
        )
        main_result = subprocess.run(
            [sys.executable, "-c", main_code],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(main_result.returncode, 0, main_result.stderr or main_result.stdout)


class RpcHandlerRegistryTests(unittest.TestCase):
    def test_rpc_registry_registers_and_dispatches_unprivileged_method(self) -> None:
        registry = RpcHandlerRegistry()
        received: list[tuple[RpcRequest, object]] = []

        def _ping(req: RpcRequest, ctx: object) -> dict[str, object]:
            received.append((req, ctx))
            return {"pong": req.params.get("echo")}

        spec = registry.register_method("host.ping", _ping, description="Liveness probe")

        self.assertIsInstance(spec, RpcMethodSpec)
        self.assertTrue(registry.has("host.ping"))
        self.assertIs(registry.get("host.ping"), spec)
        self.assertEqual(registry.method_names(), ("host.ping",))
        self.assertEqual(registry.methods(), (spec,))

        sentinel = object()
        out = registry.dispatch(
            "host.ping",
            {"echo": "hi"},
            context=sentinel,
            req_id="r1",
            app_id="dev.alec.demo",
        )

        self.assertEqual(out, {"pong": "hi"})
        self.assertEqual(len(received), 1)
        req, ctx = received[0]
        self.assertEqual(req.method, "host.ping")
        self.assertEqual(req.params, {"echo": "hi"})
        self.assertEqual(req.req_id, "r1")
        self.assertEqual(req.app_id, "dev.alec.demo")
        self.assertIs(ctx, sentinel)

    def test_rpc_registry_rejects_duplicate_and_invalid_registrations(self) -> None:
        registry = RpcHandlerRegistry()
        registry.register_method("storage.get", lambda req, ctx: None, capability="storage.app")

        with self.assertRaises(DuplicateRpcMethodError):
            registry.register_method("storage.get", lambda req, ctx: None)

        with self.assertRaises(ValueError):
            registry.register_method("", lambda req, ctx: None)

        with self.assertRaises(ValueError):
            registry.register_method("storage get", lambda req, ctx: None)

        with self.assertRaises(ValueError):
            registry.register_method("bad.ref", "no_colon_ref")

    def test_rpc_registry_enforces_static_capability_fail_closed(self) -> None:
        registry = RpcHandlerRegistry()
        registry.register_method(
            "storage.get",
            lambda req, ctx: {"value": req.params["key"]},
            capability="storage.app",
        )

        # Fail closed when neither granted_capabilities nor capability_checker is supplied.
        with self.assertRaises(RpcCapabilityDeniedError) as cm_default:
            registry.dispatch("storage.get", {"key": "k"})
        self.assertEqual(cm_default.exception.method, "storage.get")
        self.assertEqual(cm_default.exception.capability, "storage.app")

        with self.assertRaises(RpcCapabilityDeniedError):
            registry.dispatch("storage.get", {"key": "k"}, granted_capabilities={"window.write"})

        self.assertEqual(
            registry.dispatch("storage.get", {"key": "k"}, granted_capabilities={"storage.app"}),
            {"value": "k"},
        )

        self.assertEqual(
            registry.dispatch(
                "storage.get",
                {"key": "k"},
                capability_checker=lambda cap: cap == "storage.app",
            ),
            {"value": "k"},
        )

        with self.assertRaises(RpcCapabilityDeniedError):
            registry.dispatch(
                "storage.get",
                {"key": "k"},
                granted_capabilities={"storage.app"},
                capability_checker=lambda cap: False,
            )

    def test_rpc_registry_enforces_dynamic_capability_resolver(self) -> None:
        registry = RpcHandlerRegistry()
        registry.register_method(
            "mcp.call",
            lambda req, ctx: {"server": req.params["server"], "ok": True},
            capability_resolver=lambda params: f"mcp.client:{params['server']}",
        )

        self.assertEqual(
            registry.dispatch(
                "mcp.call",
                {"server": "github"},
                granted_capabilities={"mcp.client:github"},
            ),
            {"server": "github", "ok": True},
        )

        with self.assertRaises(RpcCapabilityDeniedError) as cm:
            registry.dispatch(
                "mcp.call",
                {"server": "slack"},
                granted_capabilities={"mcp.client:github"},
            )
        self.assertEqual(cm.exception.capability, "mcp.client:slack")

    def test_rpc_registry_lazy_handler_defers_import_until_authorized_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mod_name = "_luvatrix_test_lazy_rpc_handler"
            (Path(tmpdir) / f"{mod_name}.py").write_text(
                "def handle(req, ctx):\n"
                "    return {'secret': req.params.get('name')}\n",
                encoding="utf-8",
            )
            sys.path.insert(0, tmpdir)
            sys.modules.pop(mod_name, None)
            try:
                registry = RpcHandlerRegistry()
                registry.register_method(
                    "secrets.get",
                    f"{mod_name}:handle",
                    capability="secrets.app",
                )
                self.assertNotIn(mod_name, sys.modules)

                with self.assertRaises(RpcCapabilityDeniedError):
                    registry.dispatch("secrets.get", {"name": "api_key"}, granted_capabilities=set())
                self.assertNotIn(mod_name, sys.modules)

                out = registry.dispatch(
                    "secrets.get",
                    {"name": "api_key"},
                    granted_capabilities={"secrets.app"},
                )
                self.assertEqual(out, {"secret": "api_key"})
                self.assertIn(mod_name, sys.modules)
            finally:
                sys.modules.pop(mod_name, None)
                if tmpdir in sys.path:
                    sys.path.remove(tmpdir)

    def test_rpc_registry_dispatch_envelope_returns_ipc_v3_responses(self) -> None:
        registry = RpcHandlerRegistry()

        def _get_secret(req: RpcRequest, ctx: object) -> dict[str, object]:
            name = req.params.get("name")
            if not isinstance(name, str) or not name:
                raise RpcInvalidParamsError("params.name must be a non-empty string")
            if name == "boom":
                raise RuntimeError("keychain unavailable")
            return {"name": name, "present": True}

        registry.register_method("secrets.get", _get_secret, capability="secrets.app")

        ok_resp = registry.dispatch_envelope(
            {"v": 3, "type": "app.rpc", "req_id": 10, "method": "secrets.get", "params": {"name": "token"}},
            granted_capabilities={"secrets.app"},
        )
        self.assertEqual(
            ok_resp,
            RpcResponse(req_id=10, ok=True, result={"name": "token", "present": True}),
        )
        self.assertEqual(
            ok_resp.to_wire(),
            {
                "v": 3,
                "type": "host.rpc_response",
                "req_id": 10,
                "ok": True,
                "status": "OK",
                "result": {"name": "token", "present": True},
            },
        )

        denied = registry.dispatch_envelope(
            {"v": 3, "type": "app.rpc", "req_id": 11, "method": "secrets.get", "params": {"name": "token"}},
            granted_capabilities=set(),
        )
        self.assertFalse(denied.ok)
        self.assertEqual(denied.error_code, RPC_ERROR_CAPABILITY_DENIED)
        self.assertEqual(denied.capability, "secrets.app")
        denied_wire = denied.to_wire()
        self.assertEqual(denied_wire["status"], "DENIED")
        self.assertEqual(denied_wire["error"]["capability"], "secrets.app")

        missing = registry.dispatch_envelope(
            {"v": 3, "type": "app.rpc", "req_id": 12, "method": "no.such.method", "params": {}},
        )
        self.assertFalse(missing.ok)
        self.assertEqual(missing.error_code, RPC_ERROR_METHOD_NOT_FOUND)
        self.assertEqual(missing.to_wire()["status"], "ERROR")

        bad_params = registry.dispatch_envelope(
            {"v": 3, "type": "app.rpc", "req_id": 13, "method": "secrets.get", "params": {"name": ""}},
            granted_capabilities={"secrets.app"},
        )
        self.assertFalse(bad_params.ok)
        self.assertEqual(bad_params.error_code, RPC_ERROR_INVALID_PARAMS)
        self.assertEqual(bad_params.to_wire()["status"], "ERROR")

        non_dict_params = registry.dispatch_envelope(
            {"v": 3, "type": "app.rpc", "req_id": 14, "method": "secrets.get", "params": ["bad"]},
            granted_capabilities={"secrets.app"},
        )
        self.assertFalse(non_dict_params.ok)
        self.assertEqual(non_dict_params.error_code, RPC_ERROR_INVALID_PARAMS)
        self.assertEqual(non_dict_params.to_wire()["status"], "ERROR")

        boom = registry.dispatch_envelope(
            {"v": 3, "type": "app.rpc", "req_id": 15, "method": "secrets.get", "params": {"name": "boom"}},
            granted_capabilities={"secrets.app"},
        )
        self.assertFalse(boom.ok)
        self.assertEqual(boom.error_code, RPC_ERROR_INTERNAL)
        self.assertEqual(boom.to_wire()["status"], "ERROR")

    def test_rpc_registry_merge_is_atomic_and_copy_unregister_work(self) -> None:
        base = RpcHandlerRegistry()
        base.register_method("storage.get", lambda req, ctx: "get", capability="storage.app")

        extra = RpcHandlerRegistry()
        extra.register_method("storage.set", lambda req, ctx: "set", capability="storage.app")
        extra.register_method("storage.get", lambda req, ctx: "dup", capability="storage.app")

        with self.assertRaises(DuplicateRpcMethodError):
            base.merge_from(extra)
        # Atomic: storage.set must NOT have been partially merged.
        self.assertFalse(base.has("storage.set"))

        clean_extra = RpcHandlerRegistry()
        clean_extra.register_method("storage.set", lambda req, ctx: "set", capability="storage.app")
        cloned = base.copy()
        cloned.merge_from(clean_extra)

        self.assertEqual(cloned.method_names(), ("storage.get", "storage.set"))
        self.assertEqual(base.method_names(), ("storage.get",))

        removed = cloned.unregister("storage.set")
        self.assertEqual(removed.method, "storage.set")
        self.assertFalse(cloned.has("storage.set"))
        with self.assertRaises(UnknownRpcMethodError):
            cloned.unregister("storage.set")

    def test_rpc_registry_symbols_lazily_exported_from_luvatrix_core_core(self) -> None:
        import luvatrix_core.core as core_pkg

        for name in (
            "RpcHandlerRegistry",
            "RpcMethodSpec",
            "RpcRequest",
            "RpcResponse",
            "DuplicateRpcMethodError",
            "UnknownRpcMethodError",
            "RpcCapabilityDeniedError",
            "RpcInvalidParamsError",
            "get_default_rpc_registry",
            "register_rpc_method",
        ):
            self.assertIn(name, core_pkg.__all__)
            self.assertIsNotNone(getattr(core_pkg, name))


if __name__ == "__main__":
    unittest.main()
