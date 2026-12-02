from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

import pytest

from luvatrix_core.install.exporter import (
    StandaloneExportError,
    StandaloneExportOptions,
    export_standalone_app,
)
from luvatrix_core.install.signing import (
    ENTITLEMENT_ALLOW_DYLD_ENV,
    ENTITLEMENT_ALLOW_JIT,
    ENTITLEMENT_ALLOW_UNSIGNED_MEMORY,
    ENTITLEMENT_DISABLE_LIBRARY_VALIDATION,
    ENTITLEMENT_NETWORK_CLIENT,
    CleanEnvVerificationError,
    CleanEnvVerificationResult,
    CodesignError,
    CodesignOptions,
    CodesignResult,
    build_codesign_hook,
    build_entitlements_plist,
    sign_macos_app_bundle,
    verify_clean_env_standalone_launch,
)
import main as cli_main

REPO_ROOT = Path(__file__).resolve().parents[1]
HELLO_WORLD_DIR = REPO_ROOT / "examples" / "hello_world"
POLYGLOT_DEMO_DIR = REPO_ROOT / "examples" / "polyglot_demo"


def _run_cli_inproc(argv: list[str]) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    exit_code = 0
    with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        try:
            cli_main.main(argv)
        except SystemExit as exc:
            if exc.code is None:
                exit_code = 0
            elif isinstance(exc.code, int):
                exit_code = exc.code
            else:
                stderr_buf.write(str(exc.code) + "\n")
                exit_code = 1
    return exit_code, stdout_buf.getvalue(), stderr_buf.getvalue()


def _run_cli_subprocess(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "main.py"), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def _make_dummy_bundle(root: Path, name: str = "Sample.app") -> Path:
    bundle = root / name
    (bundle / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
    (bundle / "Contents" / "Resources").mkdir(parents=True, exist_ok=True)
    (bundle / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleExecutable": "luvatrix-launcher"}, fmt=plistlib.FMT_XML)
    )
    return bundle


# ---------------------------------------------------------------------------
# 1. Hardened-runtime entitlements plist generation
# ---------------------------------------------------------------------------


def test_build_entitlements_plist_least_privilege_defaults() -> None:
    raw = build_entitlements_plist()
    assert isinstance(raw, bytes)
    assert b"<?xml" in raw
    parsed = plistlib.loads(raw)
    assert isinstance(parsed, dict)
    assert parsed[ENTITLEMENT_ALLOW_JIT] is False
    assert parsed[ENTITLEMENT_ALLOW_UNSIGNED_MEMORY] is False
    assert parsed[ENTITLEMENT_ALLOW_DYLD_ENV] is False
    assert parsed[ENTITLEMENT_DISABLE_LIBRARY_VALIDATION] is False
    assert parsed[ENTITLEMENT_NETWORK_CLIENT] is False


def test_build_entitlements_plist_explicit_opt_ins_and_validation() -> None:
    raw = build_entitlements_plist(
        allow_jit=True,
        allow_network_client=True,
        extra_entitlements={"com.apple.security.files.user-selected.read-only": True},
    )
    parsed = plistlib.loads(raw)
    assert parsed[ENTITLEMENT_ALLOW_JIT] is True
    assert parsed[ENTITLEMENT_ALLOW_UNSIGNED_MEMORY] is False
    assert parsed[ENTITLEMENT_ALLOW_DYLD_ENV] is False
    assert parsed[ENTITLEMENT_DISABLE_LIBRARY_VALIDATION] is False
    assert parsed[ENTITLEMENT_NETWORK_CLIENT] is True
    assert parsed["com.apple.security.files.user-selected.read-only"] is True

    with pytest.raises(CodesignError):
        build_entitlements_plist(extra_entitlements={"": True})
    with pytest.raises(CodesignError):
        build_entitlements_plist(extra_entitlements={"bad\x00key": True})
    with pytest.raises(CodesignError):
        build_entitlements_plist(extra_entitlements={"bad key": True})
    with pytest.raises(CodesignError):
        build_entitlements_plist(allow_jit="yes")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. codesign command assembly, verification, identity validation, fail-closed
# ---------------------------------------------------------------------------


def test_sign_macos_app_bundle_command_assembly_and_verify_via_mock_runner(tmp_path: Path) -> None:
    bundle = _make_dummy_bundle(tmp_path)
    entitlements_xml = build_entitlements_plist()
    captured_cmds: list[list[str]] = []
    captured_entitlements: list[dict[str, object]] = []
    entitlements_paths: list[Path] = []

    def _mock_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        captured_cmds.append(cmd_list)
        if "--entitlements" in cmd_list:
            ent_path = Path(cmd_list[cmd_list.index("--entitlements") + 1])
            entitlements_paths.append(ent_path)
            assert ent_path.is_file()
            captured_entitlements.append(plistlib.loads(ent_path.read_bytes()))
        return subprocess.CompletedProcess(cmd_list, 0, stdout="ok\n", stderr="")

    options = CodesignOptions(
        identity="Developer ID Application: Luvatrix Test (ABCDE12345)",
        hardened_runtime=True,
        timestamp=True,
        deep=True,
        entitlements_xml=entitlements_xml,
        verify=True,
    )
    result = sign_macos_app_bundle(bundle, options, runner=_mock_runner)

    assert isinstance(result, CodesignResult)
    assert result.bundle_path == bundle.resolve()
    assert result.identity == options.identity
    assert result.hardened_runtime is True
    assert result.timestamp is True
    assert result.deep is True
    assert result.verified is True
    assert result.entitlements_applied is True
    assert len(captured_cmds) == 2

    sign_cmd, verify_cmd = captured_cmds
    assert sign_cmd[0] == "codesign"
    assert "--force" in sign_cmd
    assert "--deep" in sign_cmd
    assert "--options" in sign_cmd
    assert sign_cmd[sign_cmd.index("--options") + 1] == "runtime"
    assert "--timestamp" in sign_cmd
    assert "--sign" in sign_cmd
    assert sign_cmd[sign_cmd.index("--sign") + 1] == options.identity
    assert "--entitlements" in sign_cmd
    assert sign_cmd[-1] == str(bundle.resolve())

    assert verify_cmd == ["codesign", "--verify", "--deep", "--strict", str(bundle.resolve())]
    assert len(captured_entitlements) == 1
    assert captured_entitlements[0][ENTITLEMENT_ALLOW_JIT] is False
    # Temporary entitlements plist is cleaned up after signing completes
    assert len(entitlements_paths) == 1
    assert not entitlements_paths[0].exists()

    # JSON serializable metadata
    encoded = json.dumps(result.to_dict())
    assert options.identity in encoded


def test_sign_macos_app_bundle_adhoc_minimal_flags_no_verify(tmp_path: Path) -> None:
    bundle = _make_dummy_bundle(tmp_path)
    captured_cmds: list[list[str]] = []

    def _mock_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        captured_cmds.append(cmd_list)
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    options = CodesignOptions(
        identity="-",
        hardened_runtime=False,
        timestamp=False,
        deep=False,
        entitlements_xml=None,
        verify=False,
    )
    result = sign_macos_app_bundle(bundle, options, runner=_mock_runner)
    assert result.verified is False
    assert result.entitlements_applied is False
    assert result.verify_command is None
    assert captured_cmds == [["codesign", "--force", "--sign", "-", str(bundle.resolve())]]


@pytest.mark.parametrize(
    "bad_identity",
    [
        "",
        "   ",
        "--force",
        "-s",
        "--options=runtime",
        "--",
        " -",
        "- ",
        "Developer ID\x00Injected",
        "Developer ID\n--force",
        "Developer ID\rInjected",
        "Developer ID\tInjected",
    ],
)
def test_sign_macos_app_bundle_rejects_identity_injection(tmp_path: Path, bad_identity: str) -> None:
    bundle = _make_dummy_bundle(tmp_path)
    called = False

    def _never_called(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        nonlocal called
        called = True
        return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")

    with pytest.raises(CodesignError):
        sign_macos_app_bundle(bundle, CodesignOptions(identity=bad_identity), runner=_never_called)
    assert called is False


def test_sign_macos_app_bundle_fail_closed_non_darwin_missing_binary_and_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _make_dummy_bundle(tmp_path)
    opts = CodesignOptions(identity="-")

    # Non-darwin without injected runner must fail closed (never silently skip)
    with pytest.raises(CodesignError, match="darwin"):
        sign_macos_app_bundle(bundle, opts, platform="linux")

    # Darwin with missing codesign binary must fail closed
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    with pytest.raises(CodesignError, match="codesign"):
        sign_macos_app_bundle(bundle, opts, platform="darwin")

    # Non-zero exit from codesign sign step fails closed and skips verify
    calls: list[list[str]] = []

    def _fail_sign(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return subprocess.CompletedProcess(list(cmd), 1, stdout="", stderr="errSecInternalComponent")

    with pytest.raises(CodesignError, match="errSecInternalComponent"):
        sign_macos_app_bundle(bundle, opts, runner=_fail_sign)
    assert len(calls) == 1

    # Non-zero exit from codesign --verify fails closed
    verify_calls: list[list[str]] = []

    def _fail_verify(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        verify_calls.append(cmd_list)
        if "--verify" in cmd_list:
            return subprocess.CompletedProcess(cmd_list, 3, stdout="", stderr="invalid signature")
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    with pytest.raises(CodesignError, match="invalid signature"):
        sign_macos_app_bundle(bundle, opts, runner=_fail_verify)
    assert len(verify_calls) == 2

    # Symlink bundle path is rejected
    symlink_bundle = tmp_path / "Link.app"
    symlink_bundle.symlink_to(bundle)
    with pytest.raises(CodesignError):
        sign_macos_app_bundle(
            symlink_bundle,
            opts,
            runner=lambda cmd: subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr=""),
        )


# ---------------------------------------------------------------------------
# 3. Pre-promotion atomic rollback when codesign_hook / codesign_options fails
# ---------------------------------------------------------------------------


def test_export_standalone_app_codesign_pre_promotion_rollback_and_success(tmp_path: Path) -> None:
    out_bundle = tmp_path / "Hello Signed.app"
    observed_staged_paths: list[Path] = []

    def _ok_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        observed_staged_paths.append(Path(cmd_list[-1]))
        return subprocess.CompletedProcess(cmd_list, 0, stdout="signed\n", stderr="")

    hook = build_codesign_hook(
        CodesignOptions(identity="-", entitlements_xml=build_entitlements_plist()),
        runner=_ok_runner,
    )
    res = export_standalone_app(
        HELLO_WORLD_DIR,
        out_bundle,
        format="app",
        options=StandaloneExportOptions(codesign_hook=hook),
    )
    assert out_bundle.is_dir()
    assert isinstance(res.codesign_metadata, CodesignResult)
    assert res.codesign_metadata.verified is True
    assert observed_staged_paths[0] != out_bundle.resolve()  # ran pre-promotion on temp dir
    # Ensure result.to_dict() is strictly JSON serializable
    as_json = json.loads(json.dumps(res.to_dict()))
    assert as_json["codesign_metadata"]["verified"] is True

    # Failing codesign hook rolls back atomically with NO partial .app at destination
    failed_out = tmp_path / "Failed Signed.app"
    failing_hook = build_codesign_hook(
        CodesignOptions(identity="-"),
        runner=lambda cmd: subprocess.CompletedProcess(list(cmd), 1, stdout="", stderr="signing denied"),
    )
    with pytest.raises(CodesignError, match="signing denied"):
        export_standalone_app(
            HELLO_WORLD_DIR,
            failed_out,
            format="app",
            options=StandaloneExportOptions(codesign_hook=failing_hook),
        )
    assert not failed_out.exists()
    leftover_tmps = [p for p in tmp_path.iterdir() if p.name.startswith(".luvatrix-export-")]
    assert leftover_tmps == []

    # Overwriting an existing bundle when codesign fails preserves the original bundle intact
    marker = out_bundle / "Contents" / "Resources" / "original-marker.txt"
    marker.write_text("keep-me\n", encoding="utf-8")
    with pytest.raises(CodesignError, match="signing denied"):
        export_standalone_app(
            HELLO_WORLD_DIR,
            out_bundle,
            format="app",
            options=StandaloneExportOptions(codesign_hook=failing_hook, overwrite=True),
        )
    assert marker.is_file()
    assert marker.read_text(encoding="utf-8") == "keep-me\n"

    # Passing both codesign_hook and codesign_options is rejected cleanly
    with pytest.raises(StandaloneExportError):
        export_standalone_app(
            HELLO_WORLD_DIR,
            tmp_path / "Conflict.app",
            format="app",
            options=StandaloneExportOptions(
                codesign_hook=hook,
                codesign_options=CodesignOptions(identity="-"),
            ),
        )


# ---------------------------------------------------------------------------
# 4. REAL clean-env (env-scrubbed) standalone .app launch verification
#    for BOTH Python (examples/hello_world) AND polyglot Node (examples/polyglot_demo)
# ---------------------------------------------------------------------------


def test_verify_clean_env_standalone_launch_python_hello_world_relocated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    export_parent = tmp_path / "export_py_stage"
    original_bundle = export_parent / "Hello World App.app"
    export_res = export_standalone_app(HELLO_WORLD_DIR, original_bundle, format="app")

    isolated_dir = tmp_path / "isolated_py_location"
    isolated_dir.mkdir(parents=True)
    relocated_bundle = isolated_dir / "Relocated Hello.app"
    shutil.move(str(original_bundle), str(relocated_bundle))
    shutil.rmtree(export_parent)
    assert not export_parent.exists()

    # Poison ambient host env to prove scrubbing strips PYTHONPATH, VIRTUAL_ENV, UV_*, secrets
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    monkeypatch.setenv("VIRTUAL_ENV", str(REPO_ROOT / ".venv"))
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", str(REPO_ROOT / ".venv"))
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "should-never-leak")

    verification = verify_clean_env_standalone_launch(relocated_bundle, render="headless", ticks=1)
    assert isinstance(verification, CleanEnvVerificationResult)
    assert verification.returncode == 0
    assert verification.app_id == "examples.hello_world"
    assert verification.standalone is True
    assert verification.sandbox_required is True
    assert verification.snapshot_sha256 == export_res.snapshot_sha256
    assert "run complete: ticks=1" in verification.stdout

    expected_runtime = (relocated_bundle / "Contents" / "Resources" / "runtime").resolve()
    assert verification.bundled_runtime_dir == expected_runtime
    assert verification.resolved_runtime_module.is_relative_to(expected_runtime)
    assert not verification.resolved_runtime_module.is_relative_to(REPO_ROOT)

    for forbidden_key in ("PYTHONPATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "AWS_SECRET_ACCESS_KEY"):
        assert forbidden_key not in verification.scrubbed_env_keys


def test_verify_clean_env_standalone_launch_polyglot_node_relocated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if shutil.which("node") is None:
        pytest.skip("node runtime not available in PATH")

    export_parent = tmp_path / "export_node_stage"
    original_bundle = export_parent / "Polyglot Demo.app"
    export_res = export_standalone_app(POLYGLOT_DEMO_DIR, original_bundle, format="app")

    isolated_dir = tmp_path / "isolated_node_location"
    isolated_dir.mkdir(parents=True)
    relocated_bundle = isolated_dir / "Relocated Polyglot.app"
    shutil.move(str(original_bundle), str(relocated_bundle))
    shutil.rmtree(export_parent)
    assert not export_parent.exists()

    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    monkeypatch.setenv("VIRTUAL_ENV", str(REPO_ROOT / ".venv"))
    monkeypatch.setenv("UV_CACHE_DIR", "/tmp/fake-uv-cache")

    verification = verify_clean_env_standalone_launch(relocated_bundle, render="headless", ticks=1)
    assert isinstance(verification, CleanEnvVerificationResult)
    assert verification.returncode == 0
    assert verification.app_id == "examples.polyglot_demo"
    assert verification.standalone is True
    assert verification.sandbox_required is True
    assert verification.snapshot_sha256 == export_res.snapshot_sha256
    assert "run complete: ticks=1" in verification.stdout

    expected_runtime = (relocated_bundle / "Contents" / "Resources" / "runtime").resolve()
    assert verification.bundled_runtime_dir == expected_runtime
    assert verification.resolved_runtime_module.is_relative_to(expected_runtime)
    assert not verification.resolved_runtime_module.is_relative_to(REPO_ROOT)

    for forbidden_key in ("PYTHONPATH", "VIRTUAL_ENV", "UV_CACHE_DIR"):
        assert forbidden_key not in verification.scrubbed_env_keys


def test_verify_clean_env_standalone_launch_rejects_tampering_and_host_paths(tmp_path: Path) -> None:
    bundle = tmp_path / "Tamper.app"
    export_standalone_app(HELLO_WORLD_DIR, bundle, format="app")
    cfg_path = bundle / "Contents" / "Resources" / "luvatrix-app.json"
    original_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    # 1. Host absolute path in luvatrix-app.json must fail closed
    bad_cfg = dict(original_cfg)
    bad_cfg["extra_args"] = ["/Users/host/secret/path"]
    cfg_path.write_text(json.dumps(bad_cfg), encoding="utf-8")
    with pytest.raises(CleanEnvVerificationError, match="absolute"):
        verify_clean_env_standalone_launch(bundle)

    # 2. sandbox_required=False must fail closed
    bad_sandbox_cfg = dict(original_cfg)
    bad_sandbox_cfg["sandbox_required"] = False
    cfg_path.write_text(json.dumps(bad_sandbox_cfg), encoding="utf-8")
    with pytest.raises(CleanEnvVerificationError, match="sandbox_required"):
        verify_clean_env_standalone_launch(bundle)

    # 3. standalone=False must fail closed
    bad_standalone_cfg = dict(original_cfg)
    bad_standalone_cfg["standalone"] = False
    cfg_path.write_text(json.dumps(bad_standalone_cfg), encoding="utf-8")
    with pytest.raises(CleanEnvVerificationError, match="standalone"):
        verify_clean_env_standalone_launch(bundle)

    # Restore valid config, then tamper with Contents/Resources/app -> SHA-256 mismatch
    cfg_path.write_text(json.dumps(original_cfg), encoding="utf-8")
    (bundle / "Contents" / "Resources" / "app" / "tampered.txt").write_text("evil\n", encoding="utf-8")
    with pytest.raises(CleanEnvVerificationError, match="snapshot"):
        verify_clean_env_standalone_launch(bundle)


def test_verify_clean_env_standalone_launch_in_process_env_and_runtime_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe_src = tmp_path / "env_probe_src"
    probe_src.mkdir(parents=True)
    (probe_src / "app.toml").write_text(
        'app_id = "dev.luvatrix.clean_env_probe"\n'
        'protocol_version = "3"\n'
        'version = "1.0.0"\n'
        'entrypoint = "app_main:create"\n'
        'required_capabilities = ["window.write"]\n'
        "\n"
        "[display]\n"
        'title = "Clean Env Probe"\n'
        "native_width = 64\n"
        "native_height = 64\n",
        encoding="utf-8",
    )
    (probe_src / "app_main.py").write_text(
        "import json, os, pathlib, luvatrix_core\n"
        "class _Probe:\n"
        "    def init(self, ctx):\n"
        "        snapshot = {\n"
        "            'core_file': str(pathlib.Path(luvatrix_core.__file__).resolve()),\n"
        "            'pythonpath': os.environ.get('PYTHONPATH'),\n"
        "            'virtual_env': os.environ.get('VIRTUAL_ENV'),\n"
        "            'uv_env': os.environ.get('UV_PROJECT_ENVIRONMENT'),\n"
        "            'aws_secret': os.environ.get('AWS_SECRET_ACCESS_KEY'),\n"
        "            'standalone_flag': os.environ.get('LUVATRIX_STANDALONE_BUNDLE'),\n"
        "            'sandbox_flag': os.environ.get('LUVATRIX_SANDBOX_REQUIRED'),\n"
        "            'home': os.environ.get('HOME'),\n"
        "            'tmpdir': os.environ.get('TMPDIR'),\n"
        "            'path': os.environ.get('PATH', ''),\n"
        "        }\n"
        "        print('CLEAN_ENV_PROBE=' + json.dumps(snapshot, sort_keys=True), flush=True)\n"
        "    def loop(self, ctx, dt):\n"
        "        pass\n"
        "    def stop(self, ctx):\n"
        "        pass\n"
        "def create():\n"
        "    return _Probe()\n",
        encoding="utf-8",
    )

    stage_parent = tmp_path / "probe_export_stage"
    orig_bundle = stage_parent / "Clean Env Probe.app"
    export_standalone_app(probe_src, orig_bundle, format="app")
    isolated = tmp_path / "probe_isolated"
    isolated.mkdir()
    relocated = isolated / "Probe Relocated.app"
    shutil.move(str(orig_bundle), str(relocated))
    shutil.rmtree(stage_parent)

    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    monkeypatch.setenv("VIRTUAL_ENV", str(REPO_ROOT / ".venv"))
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", str(REPO_ROOT / ".venv"))
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "top-secret-leaked")

    result = verify_clean_env_standalone_launch(relocated, render="headless", ticks=1)
    probe_lines = [line for line in result.stdout.splitlines() if line.startswith("CLEAN_ENV_PROBE=")]
    assert len(probe_lines) == 1, f"missing probe line in stdout:\n{result.stdout}"
    observed = json.loads(probe_lines[0].removeprefix("CLEAN_ENV_PROBE="))

    expected_runtime = (relocated / "Contents" / "Resources" / "runtime").resolve()
    assert Path(observed["core_file"]).is_relative_to(expected_runtime)
    assert not Path(observed["core_file"]).is_relative_to(REPO_ROOT)
    assert observed["pythonpath"] == str(expected_runtime)
    assert observed["virtual_env"] is None
    assert observed["uv_env"] is None
    assert observed["aws_secret"] is None
    assert observed["standalone_flag"] == "1"
    assert observed["sandbox_flag"] == "1"
    assert str(REPO_ROOT) not in observed["path"]
    assert observed["home"] != os.environ.get("HOME")
    assert observed["tmpdir"] is not None


# ---------------------------------------------------------------------------
# 5. CLI integration (--codesign-identity, --no-hardened-runtime, --verify-clean-env)
# ---------------------------------------------------------------------------


def test_cli_export_app_signing_and_verify_clean_env_flags(tmp_path: Path) -> None:
    help_proc = _run_cli_subprocess(["export-app", "--help"])
    assert help_proc.returncode == 0, help_proc.stderr
    for flag in ("--codesign-identity", "--no-hardened-runtime", "--verify-clean-env"):
        assert flag in help_proc.stdout

    # --verify-clean-env end-to-end via CLI with --json
    verified_bundle = tmp_path / "cli_verified" / "Hello Verified.app"
    code, out, err = _run_cli_inproc(
        [
            "export-app",
            str(HELLO_WORLD_DIR),
            "--standalone",
            "--out",
            str(verified_bundle),
            "--verify-clean-env",
            "--json",
        ]
    )
    assert code == 0, err
    payload = json.loads(out)
    assert payload["standalone"] is True
    assert payload["clean_env_verification"]["returncode"] == 0
    assert payload["clean_env_verification"]["sandbox_required"] is True

    # --codesign-identity with injected flag fails closed and leaves no partial .app
    injected_bundle = tmp_path / "cli_injected" / "Bad.app"
    code_inj, _out_inj, err_inj = _run_cli_inproc(
        [
            "export-app",
            str(HELLO_WORLD_DIR),
            "--standalone",
            "--out",
            str(injected_bundle),
            "--codesign-identity=--force",
        ]
    )
    assert code_inj == 2
    assert "error:" in err_inj.lower()
    assert not injected_bundle.exists()

    # --codesign-identity on non-darwin fails closed (exit 2) and leaves no partial .app
    if sys.platform != "darwin":
        non_darwin_bundle = tmp_path / "cli_nondarwin" / "Unsigned.app"
        code_nd, _out_nd, err_nd = _run_cli_inproc(
            [
                "export-app",
                str(HELLO_WORLD_DIR),
                "--standalone",
                "--out",
                str(non_darwin_bundle),
                "--codesign-identity",
                "-",
            ]
        )
        assert code_nd == 2
        assert "error:" in err_nd.lower()
        assert not non_darwin_bundle.exists()

    # --no-hardened-runtime without --codesign-identity is rejected cleanly
    code_nhr, _out_nhr, err_nhr = _run_cli_inproc(
        [
            "export-app",
            str(HELLO_WORLD_DIR),
            "--standalone",
            "--out",
            str(tmp_path / "cli_nhr" / "NoHR.app"),
            "--no-hardened-runtime",
        ]
    )
    assert code_nhr == 2
    assert "codesign-identity" in err_nhr.lower()

    # --verify-clean-env and --codesign-identity rejected for --format lvx
    code_lvx_v, _out_lv, err_lv = _run_cli_inproc(
        [
            "export-app",
            str(HELLO_WORLD_DIR),
            "--format",
            "lvx",
            "--out",
            str(tmp_path / "lvx_v.lvx"),
            "--allow-unsigned-lvx",
            "--verify-clean-env",
        ]
    )
    assert code_lvx_v == 2
    assert "format" in err_lv.lower() or "app" in err_lv.lower()


def test_cli_export_app_codesign_options_wiring_hardened_and_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import luvatrix_core.install.signing as signing_mod

    recorded: list[tuple[CodesignOptions, list[str]]] = []

    def _fake_build_codesign_hook(options: CodesignOptions, **_kwargs: object):
        def _hook(staged_bundle: Path, _meta: dict[str, object]) -> CodesignResult:
            cmds: list[str] = []

            def _runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
                cmds.extend(list(cmd))
                return subprocess.CompletedProcess(list(cmd), 0, stdout="ok\n", stderr="")

            res = sign_macos_app_bundle(staged_bundle, options, runner=_runner)
            recorded.append((options, cmds))
            return res

        return _hook

    monkeypatch.setattr(signing_mod, "build_codesign_hook", _fake_build_codesign_hook)

    # Default --codesign-identity enables hardened runtime + least-privilege entitlements
    b1 = tmp_path / "SignedDefault.app"
    code1, out1, err1 = _run_cli_inproc(
        [
            "export-app",
            str(HELLO_WORLD_DIR),
            "--standalone",
            "--out",
            str(b1),
            "--codesign-identity",
            "Developer ID Application: Test (TEAM123)",
            "--json",
        ]
    )
    assert code1 == 0, err1
    p1 = json.loads(out1)
    assert p1["codesign_metadata"]["hardened_runtime"] is True
    assert p1["codesign_metadata"]["entitlements_applied"] is True
    assert p1["codesign_metadata"]["verified"] is True
    assert recorded[0][0].hardened_runtime is True
    assert recorded[0][0].entitlements_xml is not None
    parsed_ent = plistlib.loads(recorded[0][0].entitlements_xml)
    assert parsed_ent[ENTITLEMENT_ALLOW_JIT] is False

    # --no-hardened-runtime disables hardened runtime and entitlements
    b2 = tmp_path / "SignedNoHR.app"
    code2, out2, err2 = _run_cli_inproc(
        [
            "export-app",
            str(HELLO_WORLD_DIR),
            "--standalone",
            "--out",
            str(b2),
            "--codesign-identity",
            "-",
            "--no-hardened-runtime",
            "--json",
        ]
    )
    assert code2 == 0, err2
    p2 = json.loads(out2)
    assert p2["codesign_metadata"]["hardened_runtime"] is False
    assert p2["codesign_metadata"]["entitlements_applied"] is False
    assert recorded[1][0].hardened_runtime is False
    assert recorded[1][0].entitlements_xml is None


# ---------------------------------------------------------------------------
# 6. Lazy / torch-free import isolation
# ---------------------------------------------------------------------------


def test_signing_and_export_modules_import_without_torch_or_platform_modules() -> None:
    probe = (
        "import json, sys\n"
        "import luvatrix_core.install.signing\n"
        "import luvatrix_core.install.exporter\n"
        "import luvatrix_core.cli.commands.export\n"
        "import main\n"
        "main.build_parser()\n"
        "forbidden = [\n"
        "    'torch', 'AppKit', 'Quartz', 'Metal', 'objc',\n"
        "    'luvatrix_core.platform.macos',\n"
        "    'luvatrix_core.platform.ios',\n"
        "    'luvatrix_core.platform.android',\n"
        "    'luvatrix_core.platform.web',\n"
        "]\n"
        "loaded = [m for m in forbidden if m in sys.modules]\n"
        "print(json.dumps(loaded))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == []
