from __future__ import annotations

import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import zipfile
from contextlib import redirect_stderr, redirect_stdout

import pytest

from luvatrix_core.core.capability_policy import PermissionDecision
from luvatrix_core.core.sandbox import SandboxPolicy
from luvatrix_core.install import (
    AppAlreadyInstalledError,
    AppNotInstalledError,
    CapabilityApprovalRequiredError,
    InstallAppResult,
    InstallManager,
    InstallManagerError,
    InstalledAppStatus,
    InstalledLaunchPlan,
    MANAGED_RUNTIME_DIRNAME,
    MANAGED_RUNTIME_FILENAME,
    ManagedRuntimeInfo,
    ReapprovalRequiredError,
    SnapshotIntegrityError,
    UninstallAppResult,
    UpdateAppResult,
    resolve_managed_runtime,
)
from luvatrix_core.install.lvx_archive import (
    HmacSha256LvxSigner,
    HmacSha256LvxVerifier,
    LvxSignatureError,
    LvxTamperError,
    pack_lvx,
)
import main as cli_main

REPO_ROOT = Path(__file__).resolve().parents[1]
HELLO_WORLD_DIR = REPO_ROOT / "examples" / "hello_world"
POLYGLOT_DEMO_DIR = REPO_ROOT / "examples" / "polyglot_demo"


def _write_python_app(
    app_dir: Path,
    *,
    app_id: str = "dev.luvatrix.clitest",
    version: str = "1.0.0",
    display_name: str = "CLI Test App",
    required_capabilities: list[str] | None = None,
    optional_capabilities: list[str] | None = None,
    sandbox_profile: str = "strict",
    allow_env: list[str] | None = None,
    body_marker: str = "v1",
) -> Path:
    app_dir.mkdir(parents=True, exist_ok=True)
    req = ["window.write"] if required_capabilities is None else required_capabilities
    opt = [] if optional_capabilities is None else optional_capabilities

    lines = [
        f'app_id = "{app_id}"',
        'protocol_version = "3"',
        f'version = "{version}"',
        'entrypoint = "app_main:create"',
        f"required_capabilities = {json.dumps(req)}",
        f"optional_capabilities = {json.dumps(opt)}",
        "",
        "[display]",
        f'title = "{display_name}"',
        "native_width = 64",
        "native_height = 64",
        "",
        "[runtime.sandbox]",
        f'profile = "{sandbox_profile}"',
        f"allow_env = {json.dumps(allow_env or [])}",
        "",
        "[install]",
        f'display_name = "{display_name}"',
    ]
    (app_dir / "app.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (app_dir / "app_main.py").write_text(
        f'MARKER = "{body_marker}"\n'
        "class _App:\n"
        "    def init(self, ctx):\n"
        "        self.ticks = 0\n"
        "    def loop(self, ctx, dt):\n"
        "        self.ticks += 1\n"
        "    def stop(self, ctx):\n"
        "        pass\n"
        "def create():\n"
        "    return _App()\n",
        encoding="utf-8",
    )
    return app_dir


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


def _run_cli_subprocess(args: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "main.py"), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        env=merged_env,
    )


# ---------------------------------------------------------------------------
# Managed runtime resolution
# ---------------------------------------------------------------------------


def test_resolve_managed_runtime_persists_and_reloads_descriptor(tmp_path: Path) -> None:
    install_root = tmp_path / "installed"
    first = resolve_managed_runtime(install_root=install_root)
    assert isinstance(first, ManagedRuntimeInfo)
    assert first.executable.is_absolute()
    assert first.torch_free is True
    descriptor = install_root / MANAGED_RUNTIME_DIRNAME / MANAGED_RUNTIME_FILENAME
    assert descriptor.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(descriptor.stat().st_mode) == 0o600
    assert first.descriptor_path == descriptor

    second = resolve_managed_runtime(install_root=install_root)
    assert second.source == "descriptor"
    assert second.executable == first.executable
    assert second.args == first.args


def test_resolve_managed_runtime_supports_override_and_rejects_corrupt_descriptor(tmp_path: Path) -> None:
    install_root = tmp_path / "installed"
    override_exe = Path(sys.executable).resolve()
    overridden = resolve_managed_runtime(
        install_root=install_root,
        runtime_override=override_exe,
        runtime_args=("-m", "main"),
    )
    assert overridden.source == "override"
    assert overridden.executable == override_exe
    assert overridden.args == ("-m", "main")

    descriptor = install_root / MANAGED_RUNTIME_DIRNAME / MANAGED_RUNTIME_FILENAME
    descriptor.parent.mkdir(parents=True, exist_ok=True)
    descriptor.write_text("{corrupt-json", encoding="utf-8")
    with pytest.raises(InstallManagerError):
        resolve_managed_runtime(install_root=install_root)


# ---------------------------------------------------------------------------
# InstallManager core lifecycle, integrity, sandbox policy, & source safety
# ---------------------------------------------------------------------------


def test_install_manager_pinned_lifecycle_and_source_preservation(tmp_path: Path) -> None:
    install_root = tmp_path / "install_root"
    apps_dir = tmp_path / "Applications"
    src_dir = _write_python_app(tmp_path / "workspace" / "demo_app")

    manager = InstallManager(install_root=install_root, applications_dir=apps_dir, compile_launcher=False)
    installed = manager.install_app(src_dir)
    assert isinstance(installed, InstallAppResult)
    assert installed.record.app_id == "dev.luvatrix.clitest"
    assert installed.record.mode == "snapshot"
    assert installed.bundle is not None
    assert installed.bundle.bundle_path.is_dir()
    assert installed.bundle.info_plist_path.is_file()

    plist_data = plistlib.loads(installed.bundle.info_plist_path.read_bytes())
    assert plist_data["LuvatrixAppID"] == "dev.luvatrix.clitest"
    assert plist_data["LuvatrixAppContentHash"] == installed.record.content_hash

    statuses = manager.list_apps()
    assert len(statuses) == 1
    assert isinstance(statuses[0], InstalledAppStatus)
    assert statuses[0].record.app_id == "dev.luvatrix.clitest"
    assert statuses[0].integrity_ok is True
    assert statuses[0].bundle_exists is True
    assert statuses[0].effective_app_dir_exists is True

    launch_plan = manager.resolve_installed_launch("dev.luvatrix.clitest")
    assert isinstance(launch_plan, InstalledLaunchPlan)
    assert launch_plan.app_dir == installed.record.effective_app_dir
    assert launch_plan.integrity_verified is True
    assert launch_plan.sandbox_required is True
    assert isinstance(launch_plan.sandbox_policy, SandboxPolicy)
    assert launch_plan.sandbox_policy.fail_closed is True
    assert launch_plan.sandbox_policy.app_id == "dev.luvatrix.clitest"
    assert launch_plan.sandbox_policy.app_dir == installed.record.effective_app_dir.resolve()

    # Duplicate install fails closed unless replace_existing=True.
    with pytest.raises(AppAlreadyInstalledError):
        manager.install_app(src_dir)

    snapshot_dir = Path(installed.record.snapshot_dir or "")
    bundle_path = installed.bundle.bundle_path
    assert snapshot_dir.is_dir()
    assert bundle_path.is_dir()

    uninstalled = manager.uninstall_app("dev.luvatrix.clitest")
    assert isinstance(uninstalled, UninstallAppResult)
    assert uninstalled.removed is True
    assert uninstalled.bundle_removed is True
    assert not bundle_path.exists()
    assert not snapshot_dir.exists()
    assert manager.list_apps() == []

    # Original source workspace MUST be completely untouched.
    assert src_dir.is_dir()
    assert (src_dir / "app.toml").is_file()
    assert 'MARKER = "v1"' in (src_dir / "app_main.py").read_text(encoding="utf-8")


def test_install_manager_macos_bundle_defaults_to_macos_metal_and_respects_overrides(
    tmp_path: Path,
) -> None:
    install_root = tmp_path / "install_root"
    apps_dir = tmp_path / "Applications"
    src_dir = _write_python_app(
        tmp_path / "workspace" / "gui_default_app",
        app_id="dev.luvatrix.guidefault",
        version="1.0.0",
        display_name="GUI Default App",
    )

    manager = InstallManager(
        install_root=install_root,
        applications_dir=apps_dir,
        runtime_override=Path(sys.executable).resolve(),
        runtime_args=(str(REPO_ROOT / "main.py"),),
        compile_launcher=False,
    )
    installed = manager.install_app(src_dir)
    assert installed.bundle is not None
    cfg = json.loads(installed.bundle.launcher_config_path.read_text(encoding="utf-8"))
    assert cfg["extra_args"] == ["--render", "macos-metal"]

    # Runtime --render headless override still works end-to-end through the installed .app launcher.
    launch_proc = subprocess.run(
        [
            str(installed.bundle.executable_path),
            "--render",
            "headless",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert launch_proc.returncode == 0, launch_proc.stderr
    assert "run complete: ticks=1" in launch_proc.stdout

    # Updating the app keeps the macos-metal default in the regenerated bundle.
    _write_python_app(
        src_dir,
        app_id="dev.luvatrix.guidefault",
        version="1.1.0",
        display_name="GUI Default App",
        body_marker="v2",
    )
    updated = manager.update_app("dev.luvatrix.guidefault")
    assert updated.bundle is not None
    upd_cfg = json.loads(updated.bundle.launcher_config_path.read_text(encoding="utf-8"))
    assert upd_cfg["extra_args"] == ["--render", "macos-metal"]

    # Explicit extra_args override is respected on install and update.
    overridden = manager.install_app(
        src_dir,
        replace_existing=True,
        extra_args=("--render", "macos-scene"),
    )
    assert overridden.bundle is not None
    ov_cfg = json.loads(overridden.bundle.launcher_config_path.read_text(encoding="utf-8"))
    assert ov_cfg["extra_args"] == ["--render", "macos-scene"]



def test_install_manager_editable_uninstall_preserves_workspace(tmp_path: Path) -> None:
    install_root = tmp_path / "install_root"
    apps_dir = tmp_path / "Applications"
    src_dir = _write_python_app(tmp_path / "workspace" / "live_app", app_id="dev.luvatrix.live")

    manager = InstallManager(install_root=install_root, applications_dir=apps_dir, compile_launcher=False)
    installed = manager.install_app(src_dir, editable=True)
    assert installed.record.mode == "editable"
    assert installed.record.snapshot_dir is None
    assert installed.record.effective_app_dir == src_dir.resolve()
    assert installed.bundle is not None and installed.bundle.bundle_path.is_dir()

    launch_plan = manager.resolve_installed_launch("dev.luvatrix.live")
    assert launch_plan.app_dir == src_dir.resolve()
    assert launch_plan.sandbox_required is True

    uninstalled = manager.uninstall_app("dev.luvatrix.live")
    assert uninstalled.removed is True
    assert not installed.bundle.bundle_path.exists()
    assert src_dir.is_dir()
    assert (src_dir / "app.toml").is_file()
    assert (src_dir / "app_main.py").is_file()


def test_tampered_snapshot_fails_closed_on_resolve_and_list(tmp_path: Path) -> None:
    install_root = tmp_path / "install_root"
    apps_dir = tmp_path / "Applications"
    src_dir = _write_python_app(tmp_path / "workspace" / "tamper_app", app_id="dev.luvatrix.tamper")

    manager = InstallManager(install_root=install_root, applications_dir=apps_dir, compile_launcher=False)
    installed = manager.install_app(src_dir)
    snapshot_main = installed.record.effective_app_dir / "app_main.py"
    snapshot_main.write_text("# tampered!\n", encoding="utf-8")

    statuses = manager.list_apps()
    assert len(statuses) == 1
    assert statuses[0].integrity_ok is False
    assert statuses[0].integrity_reason is not None

    with pytest.raises(SnapshotIntegrityError):
        manager.resolve_installed_launch("dev.luvatrix.tamper")

    with pytest.raises(AppNotInstalledError):
        manager.resolve_installed_launch("dev.luvatrix.nonexistent")


# ---------------------------------------------------------------------------
# Capability approval & update re-approval
# ---------------------------------------------------------------------------


def test_install_blocks_privileged_capabilities_until_approved(tmp_path: Path) -> None:
    install_root = tmp_path / "install_root"
    apps_dir = tmp_path / "Applications"
    src_dir = _write_python_app(
        tmp_path / "workspace" / "priv_app",
        app_id="dev.luvatrix.priv",
        required_capabilities=["window.write", "network.hosts:api.example.com"],
        optional_capabilities=["secrets.app"],
    )

    manager = InstallManager(install_root=install_root, applications_dir=apps_dir, compile_launcher=False)

    # Blocked without approval.
    with pytest.raises(CapabilityApprovalRequiredError) as exc_info:
        manager.install_app(src_dir)
    assert "network.hosts:api.example.com" in exc_info.value.capabilities
    assert "secrets.app" in exc_info.value.capabilities
    assert manager.list_apps() == []

    # Consent callback returning False blocks cleanly.
    seen: list[tuple[str, tuple[str, ...]]] = []

    def _deny_cb(app_id: str, caps: tuple[str, ...]) -> bool:
        seen.append((app_id, caps))
        return False

    with pytest.raises(CapabilityApprovalRequiredError):
        manager.install_app(src_dir, consent_callback=_deny_cb)
    assert len(seen) == 1
    assert seen[0][0] == "dev.luvatrix.priv"

    # Explicit approval succeeds and persists grants.
    installed = manager.install_app(src_dir, approve_capabilities=True)
    assert "network.hosts:api.example.com" in installed.approved_capabilities
    assert "secrets.app" in installed.approved_capabilities
    assert (
        manager.permission_store.get_decision(
            "dev.luvatrix.priv",
            installed.record.content_hash,
            "network.hosts:api.example.com",
        )
        == PermissionDecision.GRANTED
    )


def test_update_app_requires_reapproval_on_capability_expansion(tmp_path: Path) -> None:
    install_root = tmp_path / "install_root"
    apps_dir = tmp_path / "Applications"
    src_dir = _write_python_app(
        tmp_path / "workspace" / "upd_app",
        app_id="dev.luvatrix.upd",
        version="1.0.0",
        required_capabilities=["window.write"],
        body_marker="v1",
    )

    manager = InstallManager(install_root=install_root, applications_dir=apps_dir, compile_launcher=False)
    v1 = manager.install_app(src_dir)
    old_hash = v1.record.content_hash
    old_snap = Path(v1.record.snapshot_dir or "")

    # Same capabilities update succeeds without re-approval and swaps snapshot + bundle metadata.
    _write_python_app(
        src_dir,
        app_id="dev.luvatrix.upd",
        version="1.1.0",
        required_capabilities=["window.write"],
        body_marker="v2",
    )
    v2 = manager.update_app("dev.luvatrix.upd")
    assert isinstance(v2, UpdateAppResult)
    assert v2.record.version == "1.1.0"
    assert v2.record.content_hash != old_hash
    assert not old_snap.exists()
    assert v2.bundle is not None
    plist_v2 = plistlib.loads(v2.bundle.info_plist_path.read_bytes())
    assert plist_v2["CFBundleVersion"] == "1.1.0"
    assert plist_v2["LuvatrixAppContentHash"] == v2.record.content_hash

    # Expanding capabilities to add Tier 2 network.hosts requires re-approval.
    _write_python_app(
        src_dir,
        app_id="dev.luvatrix.upd",
        version="2.0.0",
        required_capabilities=["window.write", "network.hosts:updates.example.com"],
        body_marker="v3",
    )
    with pytest.raises(ReapprovalRequiredError) as exc_info:
        manager.update_app("dev.luvatrix.upd")
    assert "network.hosts:updates.example.com" in exc_info.value.plan.reapproval_capabilities

    # Approving unlocks the update and grants the new capability.
    v3 = manager.update_app("dev.luvatrix.upd", approve_capabilities=True)
    assert v3.record.version == "2.0.0"
    assert "network.hosts:updates.example.com" in v3.approved_capabilities
    assert (
        manager.permission_store.get_decision(
            "dev.luvatrix.upd",
            v3.record.content_hash,
            "network.hosts:updates.example.com",
        )
        == PermissionDecision.GRANTED
    )


# ---------------------------------------------------------------------------
# Signed .lvx archive install (fail-closed unsigned/tampered, pass when signed)
# ---------------------------------------------------------------------------


def test_install_from_lvx_archive_enforces_signature_and_tamper_checks(tmp_path: Path) -> None:
    install_root = tmp_path / "install_root"
    apps_dir = tmp_path / "Applications"
    src_dir = _write_python_app(
        tmp_path / "workspace" / "lvx_app",
        app_id="dev.luvatrix.lvxapp",
        version="1.0.0",
        display_name="LVX App",
    )
    signer = HmacSha256LvxSigner("release-key-1", b"super-secret-signing-key")
    verifier = HmacSha256LvxVerifier.from_key("release-key-1", b"super-secret-signing-key")
    wrong_verifier = HmacSha256LvxVerifier.from_key("release-key-1", b"wrong-key")

    unsigned_lvx = tmp_path / "unsigned.lvx"
    pack_lvx(src_dir, unsigned_lvx, allow_unsigned=True)

    signed_lvx = tmp_path / "signed.lvx"
    pack_lvx(src_dir, signed_lvx, signer=signer)

    # Create a tampered copy of the signed archive (flip payload bytes inside zip).
    tampered_lvx = tmp_path / "tampered.lvx"
    with zipfile.ZipFile(signed_lvx, "r") as zin, zipfile.ZipFile(tampered_lvx, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "app/app_main.py":
                data = data + b"\n# tampered\n"
            zout.writestr(info, data)

    manager = InstallManager(install_root=install_root, applications_dir=apps_dir, compile_launcher=False)

    # Rejects unsigned .lvx fail-closed.
    with pytest.raises(LvxSignatureError):
        manager.install_app(unsigned_lvx, lvx_verifier=verifier)

    # Rejects signed .lvx when no verifier is supplied.
    with pytest.raises(LvxSignatureError):
        manager.install_app(signed_lvx)

    # Rejects wrong verifier key.
    with pytest.raises(LvxSignatureError):
        manager.install_app(signed_lvx, lvx_verifier=wrong_verifier)

    # Rejects tampered payload fail-closed.
    with pytest.raises((LvxTamperError, LvxSignatureError)):
        manager.install_app(tampered_lvx, lvx_verifier=verifier)

    # Rejects --editable with .lvx archive.
    with pytest.raises(InstallManagerError):
        manager.install_app(signed_lvx, editable=True, lvx_verifier=verifier)

    assert manager.list_apps() == []

    # Succeeds with valid signed archive + matching verifier.
    installed = manager.install_app(signed_lvx, lvx_verifier=verifier)
    assert installed.from_lvx is True
    assert installed.lvx_verification is not None
    assert installed.lvx_verification.signature_verified is True
    assert installed.record.app_id == "dev.luvatrix.lvxapp"
    assert installed.record.mode == "snapshot"
    assert installed.bundle is not None and installed.bundle.bundle_path.is_dir()

    # Launch resolution succeeds and verifies snapshot integrity.
    launch_plan = manager.resolve_installed_launch("dev.luvatrix.lvxapp")
    assert launch_plan.integrity_verified is True
    assert launch_plan.sandbox_required is True

    # Uninstall cleans up snapshot & bundle while preserving original .lvx archive.
    manager.uninstall_app("dev.luvatrix.lvxapp")
    assert signed_lvx.is_file()


# ---------------------------------------------------------------------------
# CLI subcommands & run-app --installed end-to-end
# ---------------------------------------------------------------------------


def test_cli_help_and_run_app_installed_argument_validation() -> None:
    for subcmd in ("install-app", "list-apps", "update-app", "uninstall-app"):
        rc, out, _err = _run_cli_inproc([subcmd, "--help"])
        assert rc == 0
        assert subcmd in out

    rc_none, _out, err_none = _run_cli_inproc(["run-app", "--render", "headless"])
    assert rc_none != 0
    assert "--installed" in err_none or "app_dir" in err_none

    rc_both, _out, err_both = _run_cli_inproc(
        ["run-app", str(HELLO_WORLD_DIR), "--installed", "examples.hello_world", "--render", "headless"]
    )
    assert rc_both != 0
    assert "both" in err_both.lower()


def test_cli_full_lifecycle_install_list_run_update_tamper_uninstall(tmp_path: Path) -> None:
    install_root = tmp_path / "cli_install_root"
    apps_dir = tmp_path / "cli_apps"
    src_dir = _write_python_app(
        tmp_path / "workspace" / "cli_app",
        app_id="dev.luvatrix.e2ecli",
        version="1.0.0",
        display_name="E2E CLI App",
    )

    # 1. install-app
    rc, out, err = _run_cli_inproc(
        [
            "install-app",
            str(src_dir),
            "--install-root",
            str(install_root),
            "--applications-dir",
            str(apps_dir),
            "--json",
        ]
    )
    assert rc == 0, err
    install_payload = json.loads(out)
    assert install_payload["record"]["app_id"] == "dev.luvatrix.e2ecli"
    assert Path(install_payload["bundle"]["bundle_path"]).is_dir()

    # 2. list-apps
    rc, out, err = _run_cli_inproc(["list-apps", "--install-root", str(install_root), "--json"])
    assert rc == 0, err
    list_payload = json.loads(out)
    assert len(list_payload["apps"]) == 1
    assert list_payload["apps"][0]["record"]["app_id"] == "dev.luvatrix.e2ecli"
    assert list_payload["apps"][0]["integrity_ok"] is True

    # 3. run-app --installed
    run_proc = _run_cli_subprocess(
        [
            "run-app",
            "--installed",
            "dev.luvatrix.e2ecli",
            "--install-root",
            str(install_root),
            "--render",
            "headless",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
        ]
    )
    assert run_proc.returncode == 0, run_proc.stderr
    assert "run complete: ticks=1" in run_proc.stdout

    # 4. update-app with capability expansion fails without --yes, succeeds with --yes
    _write_python_app(
        src_dir,
        app_id="dev.luvatrix.e2ecli",
        version="2.0.0",
        display_name="E2E CLI App",
        required_capabilities=["window.write", "network.hosts:api.luvatrix.dev"],
        body_marker="v2",
    )
    rc_blocked, _out, err_blocked = _run_cli_inproc(
        [
            "update-app",
            "dev.luvatrix.e2ecli",
            "--source",
            str(src_dir),
            "--install-root",
            str(install_root),
            "--applications-dir",
            str(apps_dir),
        ]
    )
    assert rc_blocked != 0
    assert "re-approval" in err_blocked.lower() or "approve" in err_blocked.lower()

    rc_upd, out_upd, err_upd = _run_cli_inproc(
        [
            "update-app",
            "dev.luvatrix.e2ecli",
            "--source",
            str(src_dir),
            "--yes",
            "--install-root",
            str(install_root),
            "--applications-dir",
            str(apps_dir),
            "--json",
        ]
    )
    assert rc_upd == 0, err_upd
    upd_payload = json.loads(out_upd)
    assert upd_payload["record"]["version"] == "2.0.0"

    # 5. Tamper with snapshot -> run-app --installed MUST fail closed!
    snap_main = Path(upd_payload["record"]["snapshot_dir"]) / "app_main.py"
    snap_main.write_text("# corrupted snapshot\n", encoding="utf-8")
    tampered_proc = _run_cli_subprocess(
        [
            "run-app",
            "--installed",
            "dev.luvatrix.e2ecli",
            "--install-root",
            str(install_root),
            "--render",
            "headless",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
        ]
    )
    assert tampered_proc.returncode != 0
    assert "integrity" in tampered_proc.stderr.lower() or "mismatch" in tampered_proc.stderr.lower()

    # 6. uninstall-app removes snapshot & bundle while preserving source dir
    rc_un, out_un, err_un = _run_cli_inproc(
        ["uninstall-app", "dev.luvatrix.e2ecli", "--install-root", str(install_root), "--json"]
    )
    assert rc_un == 0, err_un
    un_payload = json.loads(out_un)
    assert un_payload["removed"] is True
    assert not Path(upd_payload["bundle"]["bundle_path"]).exists()
    assert src_dir.is_dir() and (src_dir / "app.toml").is_file()


# ---------------------------------------------------------------------------
# Dogfood Verification: Python (examples/hello_world) & Node (examples/polyglot_demo)
# ---------------------------------------------------------------------------


def test_dogfood_python_hello_world_install_run_uninstall(tmp_path: Path) -> None:
    install_root = tmp_path / "dogfood_py_root"
    apps_dir = tmp_path / "dogfood_py_apps"

    install_proc = _run_cli_subprocess(
        [
            "install-app",
            str(HELLO_WORLD_DIR),
            "--install-root",
            str(install_root),
            "--applications-dir",
            str(apps_dir),
            "--json",
        ]
    )
    assert install_proc.returncode == 0, install_proc.stderr
    installed = json.loads(install_proc.stdout)
    assert installed["record"]["app_id"] == "examples.hello_world"
    assert Path(installed["bundle"]["bundle_path"]).is_dir()

    list_proc = _run_cli_subprocess(["list-apps", "--install-root", str(install_root), "--json"])
    assert list_proc.returncode == 0, list_proc.stderr
    listed = json.loads(list_proc.stdout)
    assert [item["record"]["app_id"] for item in listed["apps"]] == ["examples.hello_world"]
    assert listed["apps"][0]["integrity_ok"] is True

    run_proc = _run_cli_subprocess(
        [
            "run-app",
            "--installed",
            "examples.hello_world",
            "--install-root",
            str(install_root),
            "--render",
            "headless",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
        ]
    )
    assert run_proc.returncode == 0, run_proc.stderr
    assert "run complete: ticks=1" in run_proc.stdout

    uninstall_proc = _run_cli_subprocess(
        ["uninstall-app", "examples.hello_world", "--install-root", str(install_root), "--json"]
    )
    assert uninstall_proc.returncode == 0, uninstall_proc.stderr
    assert json.loads(uninstall_proc.stdout)["removed"] is True
    assert HELLO_WORLD_DIR.is_dir() and (HELLO_WORLD_DIR / "app.toml").is_file()


def test_dogfood_polyglot_node_demo_install_run_uninstall(tmp_path: Path) -> None:
    if shutil.which("node") is None:
        pytest.skip("node runtime not available in PATH")

    install_root = tmp_path / "dogfood_node_root"
    apps_dir = tmp_path / "dogfood_node_apps"

    # examples/polyglot_demo declares optional Tier 1 capability secrets.app -> blocked without --yes.
    blocked_proc = _run_cli_subprocess(
        [
            "install-app",
            str(POLYGLOT_DEMO_DIR),
            "--install-root",
            str(install_root),
            "--applications-dir",
            str(apps_dir),
        ]
    )
    assert blocked_proc.returncode != 0
    assert "secrets.app" in blocked_proc.stderr

    # Approved install succeeds.
    install_proc = _run_cli_subprocess(
        [
            "install-app",
            str(POLYGLOT_DEMO_DIR),
            "--yes",
            "--install-root",
            str(install_root),
            "--applications-dir",
            str(apps_dir),
            "--json",
        ]
    )
    assert install_proc.returncode == 0, install_proc.stderr
    installed = json.loads(install_proc.stdout)
    assert installed["record"]["app_id"] == "examples.polyglot_demo"
    assert installed["record"]["runtime_kind"] == "process"
    assert Path(installed["bundle"]["bundle_path"]).is_dir()

    run_proc = _run_cli_subprocess(
        [
            "run-app",
            "--installed",
            "examples.polyglot_demo",
            "--install-root",
            str(install_root),
            "--render",
            "headless",
            "--ticks",
            "1",
            "--energy-safety",
            "off",
        ]
    )
    assert run_proc.returncode == 0, run_proc.stderr
    assert "run complete: ticks=1" in run_proc.stdout

    uninstall_proc = _run_cli_subprocess(
        ["uninstall-app", "examples.polyglot_demo", "--install-root", str(install_root), "--json"]
    )
    assert uninstall_proc.returncode == 0, uninstall_proc.stderr
    assert json.loads(uninstall_proc.stdout)["removed"] is True
    assert POLYGLOT_DEMO_DIR.is_dir() and (POLYGLOT_DEMO_DIR / "app.mjs").is_file()


# ---------------------------------------------------------------------------
# Import hygiene: zero eager torch or macOS platform imports
# ---------------------------------------------------------------------------


def test_install_manager_and_cli_have_zero_eager_torch_or_macos_imports() -> None:
    probe = (
        "import sys\n"
        "import luvatrix_core.install\n"
        "import luvatrix_core.install.manager\n"
        "import luvatrix_core.cli.commands.install\n"
        "import main\n"
        "main.build_parser()\n"
        "forbidden = [\n"
        "    'torch', 'AppKit', 'Quartz', 'Metal', 'objc',\n"
        "    'luvatrix_core.platform.macos', 'luvatrix_core.platform.ios', 'luvatrix_core.platform.web',\n"
        "]\n"
        "loaded = [m for m in forbidden if m in sys.modules]\n"
        "assert not loaded, f'unexpected eager imports: {loaded}'\n"
        "print('OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "OK"
