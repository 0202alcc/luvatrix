from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from luvatrix_core.core.app_storage import AppStorageService, app_storage_dir_name
from luvatrix_core.core.capability_policy import (
    PermissionDecision,
    PermissionStore,
    SymlinkEscapeError,
    compute_app_content_hash,
)
from luvatrix_core.install import (
    INSTALL_METADATA_FILENAME,
    REGISTRY_SCHEMA_VERSION,
    SNAPSHOT_IGNORE_NAMES,
    SNAPSHOT_SCHEMA_VERSION,
    AppAlreadyInstalledError,
    AppNotInstalledError,
    InstalledAppRecord,
    InstallRegistry,
    InstallRegistryError,
    ReapprovalRequiredError,
    SnapshotError,
    SnapshotIntegrityError,
    SnapshotRecord,
    SnapshotVerificationResult,
    UninstallResult,
    UpdatePlan,
    create_editable_record,
    create_pinned_snapshot,
    default_install_root_dir,
    read_install_provenance,
    verify_snapshot_integrity,
)


def _write_app(
    app_dir: Path,
    *,
    app_id: str = "dev.luvatrix.sample",
    version: str | None = "1.0.0",
    required_capabilities: list[str] | None = None,
    optional_capabilities: list[str] | None = None,
    runtime_kind: str = "python_inproc",
    entrypoint: str | None = "app_main:create",
    process_command: list[str] | None = None,
    display_name: str | None = "Sample App",
    bundle_id: str | None = "dev.luvatrix.app.sample",
    sandbox_profile: str = "strict",
    allow_env: list[str] | None = None,
    extra_files: dict[str, str] | None = None,
) -> Path:
    app_dir.mkdir(parents=True, exist_ok=True)
    req_caps = ["window.write", "storage.app"] if required_capabilities is None else required_capabilities
    opt_caps = [] if optional_capabilities is None else optional_capabilities

    lines = [
        f'app_id = "{app_id}"',
        'protocol_version = "3"',
    ]
    if version is not None:
        lines.append(f'version = "{version}"')
    if entrypoint is not None:
        lines.append(f'entrypoint = "{entrypoint}"')
    lines.append(f"required_capabilities = {json.dumps(req_caps)}")
    lines.append(f"optional_capabilities = {json.dumps(opt_caps)}")
    lines.append("")
    lines.append("[runtime]")
    lines.append(f'kind = "{runtime_kind}"')
    if process_command is not None:
        lines.append(f"command = {json.dumps(process_command)}")
    lines.append("")
    lines.append("[runtime.sandbox]")
    lines.append(f'profile = "{sandbox_profile}"')
    if allow_env is not None:
        lines.append(f"allow_env = {json.dumps(allow_env)}")
    lines.append("")
    lines.append("[install]")
    if display_name is not None:
        lines.append(f'display_name = "{display_name}"')
    if bundle_id is not None:
        lines.append(f'bundle_id = "{bundle_id}"')

    (app_dir / "app.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if extra_files is None:
        (app_dir / "app_main.py").write_text(
            "def create():\n    return object()\n",
            encoding="utf-8",
        )
    else:
        for rel, content in extra_files.items():
            target = app_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
    return app_dir


# ---------------------------------------------------------------------------
# 1. Lazy stdlib-only imports (no torch or platform modules)
# ---------------------------------------------------------------------------


def test_install_package_imports_without_torch_or_platform_modules() -> None:
    code = (
        "import sys; "
        "import luvatrix_core.install; "
        "assert 'torch' not in sys.modules, 'torch imported eagerly'; "
        "plat = [m for m in sys.modules if m.startswith('luvatrix_core.platform')]; "
        "assert not plat, f'platform modules imported eagerly: {plat}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


# ---------------------------------------------------------------------------
# 2. Pinned snapshot creation, determinism, provenance, & exclusions
# ---------------------------------------------------------------------------


def test_create_pinned_snapshot_deterministic_excludes_junk_and_verifies_sha256(
    tmp_path: Path,
) -> None:
    src_a = _write_app(
        tmp_path / "workspace_a",
        app_id="dev.luvatrix.notes",
        version="1.2.0",
        required_capabilities=["window.write", "storage.app"],
        optional_capabilities=["desktop.notifications"],
        extra_files={
            "app_main.py": "def create():\n    return 'notes'\n",
            "assets/readme.txt": "hello snapshot\n",
        },
    )
    # Add ignored transient/dev directories that must NOT be copied or hashed.
    for ignored_rel in (
        ".git/HEAD",
        "__pycache__/app_main.cpython-314.pyc",
        ".luvatrix/mcp-session.json",
        ".venv/bin/python",
    ):
        junk = src_a / ignored_rel
        junk.parent.mkdir(parents=True, exist_ok=True)
        junk.write_text("transient-a", encoding="utf-8")

    src_b = _write_app(
        tmp_path / "workspace_b",
        app_id="dev.luvatrix.notes",
        version="1.2.0",
        required_capabilities=["window.write", "storage.app"],
        optional_capabilities=["desktop.notifications"],
        extra_files={
            "app_main.py": "def create():\n    return 'notes'\n",
            "assets/readme.txt": "hello snapshot\n",
        },
    )
    (src_b / ".venv").mkdir()
    (src_b / ".venv" / "different.txt").write_text("totally-different-venv", encoding="utf-8")

    snaps_root = tmp_path / "snapshots"
    rec_a = create_pinned_snapshot(src_a, snaps_root)
    rec_b = create_pinned_snapshot(src_b, tmp_path / "snapshots_b")

    assert isinstance(rec_a, SnapshotRecord)
    assert rec_a.mode == "snapshot"
    assert rec_a.app_id == "dev.luvatrix.notes"
    assert rec_a.version == "1.2.0"
    assert rec_a.content_hash == rec_b.content_hash
    assert len(rec_a.content_hash) == 64

    expected_dir = snaps_root / app_storage_dir_name("dev.luvatrix.notes") / rec_a.content_hash
    assert rec_a.snapshot_dir == expected_dir
    assert expected_dir.is_dir()
    assert (expected_dir / "app.toml").is_file()
    assert (expected_dir / "app_main.py").is_file()
    assert (expected_dir / "assets" / "readme.txt").read_text(encoding="utf-8") == "hello snapshot\n"

    # Ignored directories were NOT copied from source_dir.
    assert not (expected_dir / ".git").exists()
    assert not (expected_dir / "__pycache__").exists()
    assert not (expected_dir / ".venv").exists()
    assert not (expected_dir / ".luvatrix" / "mcp-session.json").exists()

    # Provenance install.json exists, is 0o600 on POSIX, and has all required fields.
    assert rec_a.provenance_path is not None
    assert rec_a.provenance_path.name == INSTALL_METADATA_FILENAME
    assert rec_a.provenance_path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(rec_a.provenance_path.stat().st_mode) == 0o600

    prov = read_install_provenance(rec_a.provenance_path)
    assert prov["schema_version"] == SNAPSHOT_SCHEMA_VERSION
    assert prov["app_id"] == "dev.luvatrix.notes"
    assert prov["version"] == "1.2.0"
    assert prov["content_hash"] == rec_a.content_hash
    assert prov["source_path"] == str(src_a.resolve())
    assert prov["mode"] == "snapshot"
    assert isinstance(prov["installed_at"], str) and prov["installed_at"].endswith("Z")
    assert prov["capabilities"] == {
        "required": ["window.write", "storage.app"],
        "optional": ["desktop.notifications"],
    }
    assert prov["runtime_kind"] == "python_inproc"
    assert prov["install_config"]["display_name"] == "Sample App"
    assert prov["install_config"]["bundle_id"] == "dev.luvatrix.app.sample"
    assert prov["sandbox_config"]["profile"] == "strict"

    # Both verify_snapshot_integrity AND default capability_policy.compute_app_content_hash match!
    check = verify_snapshot_integrity(expected_dir, rec_a.content_hash)
    assert isinstance(check, SnapshotVerificationResult)
    assert check.ok is True
    assert bool(check) is True
    assert check.actual_hash == rec_a.content_hash
    assert compute_app_content_hash(expected_dir) == rec_a.content_hash


def test_create_pinned_snapshot_process_app_without_entrypoint(tmp_path: Path) -> None:
    src = _write_app(
        tmp_path / "rust_tool",
        app_id="dev.luvatrix.json-tool",
        version=None,
        runtime_kind="process",
        entrypoint=None,
        process_command=["./bin/json-tool"],
        required_capabilities=["window.write"],
        sandbox_profile="standard",
        allow_env=["TERM"],
        extra_files={"bin/json-tool": "#!/bin/sh\necho ok\n"},
    )
    os.chmod(src / "bin" / "json-tool", 0o755)

    rec = create_pinned_snapshot(src, tmp_path / "snaps", app_id="dev.luvatrix.json-tool")
    assert rec.runtime_kind == "process"
    assert rec.version == "0.0.0"
    assert rec.sandbox_config["profile"] == "standard"
    assert rec.sandbox_config["allow_env"] == ["TERM"]
    assert rec.snapshot_dir is not None
    assert os.access(rec.snapshot_dir / "bin" / "json-tool", os.X_OK)
    assert verify_snapshot_integrity(rec.snapshot_dir, rec.content_hash).ok


def test_create_pinned_snapshot_preserves_internal_symlinks_without_source_escape(
    tmp_path: Path,
) -> None:
    src = _write_app(
        tmp_path / "symlink_ok",
        app_id="dev.luvatrix.linkok",
        extra_files={
            "app_main.py": "def create():\n    return 1\n",
            "assets/data.txt": "payload\n",
        },
    )
    (src / "assets" / "alias.txt").symlink_to("data.txt")

    rec = create_pinned_snapshot(src, tmp_path / "snaps")
    assert rec.snapshot_dir is not None
    snap_link = rec.snapshot_dir / "assets" / "alias.txt"
    assert snap_link.is_symlink()
    resolved = snap_link.resolve(strict=True)
    assert resolved.is_relative_to(rec.snapshot_dir.resolve())
    assert not resolved.is_relative_to(src.resolve())
    assert verify_snapshot_integrity(rec.snapshot_dir, rec.content_hash).ok


def test_create_pinned_snapshot_rejects_app_id_mismatch_and_invalid_manifest(
    tmp_path: Path,
) -> None:
    src = _write_app(tmp_path / "app_a", app_id="dev.luvatrix.real")
    snaps = tmp_path / "snaps"

    with pytest.raises(SnapshotError, match="app_id"):
        create_pinned_snapshot(src, snaps, app_id="dev.luvatrix.other")

    missing = tmp_path / "missing_manifest"
    missing.mkdir()
    with pytest.raises(FileNotFoundError):
        create_pinned_snapshot(missing, snaps)

    # No leftover snapshot dirs created on failure.
    assert not snaps.exists() or list(snaps.iterdir()) == []


# ---------------------------------------------------------------------------
# 3. Symlink-escape and special-file rejection
# ---------------------------------------------------------------------------


def test_snapshot_and_editable_reject_escaping_symlinks_and_special_files(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "secret.txt"
    outside.write_text("do-not-read", encoding="utf-8")

    src_escape = _write_app(tmp_path / "escape_app", app_id="dev.luvatrix.escape")
    (src_escape / "leak.txt").symlink_to(outside)

    snaps = tmp_path / "snaps"
    with pytest.raises(SymlinkEscapeError):
        create_pinned_snapshot(src_escape, snaps)
    with pytest.raises(SymlinkEscapeError):
        create_editable_record(src_escape)

    # Broken internal symlink rejected.
    src_broken = _write_app(tmp_path / "broken_app", app_id="dev.luvatrix.broken")
    (src_broken / "dangling.txt").symlink_to("does_not_exist.txt")
    with pytest.raises(ValueError, match="broken symlink"):
        create_pinned_snapshot(src_broken, snaps)

    # Special file (FIFO) rejected on POSIX.
    if hasattr(os, "mkfifo"):
        src_fifo = _write_app(tmp_path / "fifo_app", app_id="dev.luvatrix.fifo")
        os.mkfifo(src_fifo / "pipe.fifo")
        with pytest.raises(ValueError, match="special file"):
            create_pinned_snapshot(src_fifo, snaps)


# ---------------------------------------------------------------------------
# 4. Tamper detection (verify_snapshot_integrity)
# ---------------------------------------------------------------------------


def test_verify_snapshot_integrity_detects_post_install_tampering(tmp_path: Path) -> None:
    src = _write_app(tmp_path / "tamper_src", app_id="dev.luvatrix.tamper")
    rec = create_pinned_snapshot(src, tmp_path / "snaps")
    assert rec.snapshot_dir is not None
    snap = rec.snapshot_dir

    # Clean snapshot verifies OK.
    assert verify_snapshot_integrity(snap, rec.content_hash).ok is True

    # 1. Modifying an existing file is detected.
    original = (snap / "app_main.py").read_text(encoding="utf-8")
    (snap / "app_main.py").write_text(original + "\n# tampered\n", encoding="utf-8")
    res_mod = verify_snapshot_integrity(snap, rec.content_hash)
    assert res_mod.ok is False
    assert bool(res_mod) is False
    assert res_mod.actual_hash is not None
    assert res_mod.actual_hash != rec.content_hash
    (snap / "app_main.py").write_text(original, encoding="utf-8")
    assert verify_snapshot_integrity(snap, rec.content_hash).ok is True

    # 2. Injecting an extra file is detected.
    extra = snap / "backdoor.py"
    extra.write_text("import os\n", encoding="utf-8")
    assert verify_snapshot_integrity(snap, rec.content_hash).ok is False
    extra.unlink()
    assert verify_snapshot_integrity(snap, rec.content_hash).ok is True

    # 3. Injecting an escaping symlink post-install fails closed (ok=False).
    outside = tmp_path / "host_file.txt"
    outside.write_text("secret", encoding="utf-8")
    evil_link = snap / "evil_link"
    evil_link.symlink_to(outside)
    res_link = verify_snapshot_integrity(snap, rec.content_hash)
    assert res_link.ok is False
    assert res_link.reason is not None and "symlink" in res_link.reason.lower()
    evil_link.unlink()
    assert verify_snapshot_integrity(snap, rec.content_hash).ok is True

    # 4. Tampering with .luvatrix/install.json provenance is detected (corrupt JSON & hash mismatch).
    assert rec.provenance_path is not None
    orig_prov = rec.provenance_path.read_text(encoding="utf-8")
    rec.provenance_path.write_text("{not valid json", encoding="utf-8")
    assert verify_snapshot_integrity(snap, rec.content_hash).ok is False
    tampered_prov = json.loads(orig_prov)
    tampered_prov["content_hash"] = "0" * 64
    rec.provenance_path.write_text(json.dumps(tampered_prov), encoding="utf-8")
    assert verify_snapshot_integrity(snap, rec.content_hash).ok is False
    rec.provenance_path.write_text(orig_prov, encoding="utf-8")
    assert verify_snapshot_integrity(snap, rec.content_hash).ok is True

    # 5. Injecting a .venv directory post-install into a snapshot is detected.
    injected_venv = snap / ".venv" / "payload.py"
    injected_venv.parent.mkdir()
    injected_venv.write_text("print('pwn')\n", encoding="utf-8")
    assert verify_snapshot_integrity(snap, rec.content_hash).ok is False
    injected_venv.unlink()
    injected_venv.parent.rmdir()
    assert verify_snapshot_integrity(snap, rec.content_hash).ok is True

    # 6. Missing snapshot directory fails closed.
    assert verify_snapshot_integrity(tmp_path / "nonexistent", rec.content_hash).ok is False


def test_create_pinned_snapshot_idempotent_resnapshot_leaves_no_temp_dirs(tmp_path: Path) -> None:
    src = _write_app(tmp_path / "idempotent_src", app_id="dev.luvatrix.idem")
    snaps = tmp_path / "snaps"
    rec1 = create_pinned_snapshot(src, snaps)
    rec2 = create_pinned_snapshot(src, snaps)

    assert rec1.content_hash == rec2.content_hash
    assert rec1.snapshot_dir == rec2.snapshot_dir
    assert rec2.snapshot_dir is not None
    assert verify_snapshot_integrity(rec2.snapshot_dir, rec2.content_hash).ok
    app_snaps_dir = rec2.snapshot_dir.parent
    assert [p.name for p in app_snaps_dir.iterdir()] == [rec2.content_hash]


def test_editable_plan_and_apply_update_in_place_without_copy_or_mutation(tmp_path: Path) -> None:
    src = _write_app(
        tmp_path / "live_dev",
        app_id="dev.luvatrix.liveupd",
        version="0.1.0",
        required_capabilities=["window.write", "fs.read:~/docs/reports"],
        extra_files={"app_main.py": "REV = 1\n"},
    )
    reg = InstallRegistry(root_dir=tmp_path / "installed")
    rec1 = reg.register_install(
        src,
        editable=True,
        granted_capabilities=["window.write", "fs.read:~/docs/reports"],
    )

    # Expand fs.read scope in-place inside editable workspace.
    _write_app(
        src,
        app_id="dev.luvatrix.liveupd",
        version="0.2.0",
        required_capabilities=["window.write", "fs.read:~/docs"],
        extra_files={"app_main.py": "REV = 2\n"},
    )

    plan = reg.plan_update("dev.luvatrix.liveupd")
    assert plan.mode == "editable"
    assert plan.hash_changed is True
    assert plan.requires_reapproval is True
    assert plan.reapproval_capabilities == ("fs.read:~/docs",)
    assert "fs.read:~/docs/reports" in plan.removed_capabilities

    rec2 = reg.apply_update(
        "dev.luvatrix.liveupd",
        approved_capabilities=["fs.read:~/docs"],
    )
    assert rec2.mode == "editable"
    assert rec2.snapshot_dir is None
    assert rec2.version == "0.2.0"
    assert rec2.content_hash == plan.new_hash
    assert rec2.installed_at == rec1.installed_at
    assert not (src / ".luvatrix").exists()
    assert not reg.snapshots_root.exists() or list(reg.snapshots_root.iterdir()) == []


# ---------------------------------------------------------------------------
# 5. Editable mode & safe uninstall (workspace preservation)
# ---------------------------------------------------------------------------


def test_editable_record_does_not_copy_or_mutate_source_workspace(tmp_path: Path) -> None:
    src = _write_app(tmp_path / "dev_workspace", app_id="dev.luvatrix.live")
    before_entries = sorted(p.name for p in src.iterdir())

    rec = create_editable_record(src)
    assert rec.mode == "editable"
    assert rec.snapshot_dir is None
    assert rec.provenance_path is None
    assert rec.source_path == src.resolve()
    assert rec.app_dir == src.resolve()
    assert rec.content_hash == compute_app_content_hash(src, ignore_names=SNAPSHOT_IGNORE_NAMES)

    # Zero mutation of user source directory (no .luvatrix dir written into workspace).
    after_entries = sorted(p.name for p in src.iterdir())
    assert after_entries == before_entries
    assert not (src / ".luvatrix").exists()


def test_editable_install_and_uninstall_preserve_source_workspace(tmp_path: Path) -> None:
    src = _write_app(tmp_path / "my_workspace", app_id="dev.luvatrix.editable-app")
    registry = InstallRegistry(root_dir=tmp_path / "installed")

    installed = registry.register_install(src, mode="editable")
    assert installed.mode == "editable"
    assert installed.snapshot_dir is None
    assert installed.effective_app_dir == src.resolve()
    assert not registry.snapshots_root.exists() or list(registry.snapshots_root.iterdir()) == []

    result = registry.uninstall("dev.luvatrix.editable-app")
    assert isinstance(result, UninstallResult)
    assert result.removed is True
    assert result.mode == "editable"
    assert result.removed_snapshot_dir is None
    assert registry.get("dev.luvatrix.editable-app") is None

    # User's workspace MUST still be completely intact!
    assert src.is_dir()
    assert (src / "app.toml").is_file()
    assert (src / "app_main.py").is_file()


def test_snapshot_uninstall_removes_snapshot_preserves_source_and_honors_purge_data(
    tmp_path: Path,
) -> None:
    src = _write_app(tmp_path / "src_app", app_id="dev.luvatrix.snapapp")
    storage_dir = tmp_path / "app_data"
    storage = AppStorageService(base_dir=storage_dir)
    registry = InstallRegistry(root_dir=tmp_path / "installed", storage_service=storage)

    installed = registry.register_install(src)
    assert installed.snapshot_dir is not None
    snap_path = Path(installed.snapshot_dir)
    assert snap_path.is_dir()

    # Create persisted app data.
    storage.set("dev.luvatrix.snapapp", "theme", "dark", granted_capabilities=("storage.app",))
    app_data_root = storage.app_root("dev.luvatrix.snapapp")
    assert app_data_root.is_dir()

    # Uninstall WITHOUT purge_data: removes snapshot + registry + permissions, keeps app data & source.
    res1 = registry.uninstall("dev.luvatrix.snapapp", purge_data=False)
    assert res1.removed is True
    assert not snap_path.exists()
    assert registry.get("dev.luvatrix.snapapp") is None
    assert app_data_root.is_dir()
    assert src.is_dir() and (src / "app.toml").is_file()

    # Re-install and uninstall WITH purge_data=True: removes app data too, still preserves source.
    registry.register_install(src)
    res2 = registry.uninstall("dev.luvatrix.snapapp", purge_data=True)
    assert res2.removed is True
    assert res2.purged_data_dir == app_data_root
    assert not app_data_root.exists()
    assert src.is_dir() and (src / "app.toml").is_file()
    storage.close()


def test_uninstall_refuses_to_delete_snapshot_outside_snapshots_root(tmp_path: Path) -> None:
    src = _write_app(tmp_path / "precious_workspace", app_id="dev.luvatrix.precious")
    root = tmp_path / "installed"
    registry = InstallRegistry(root_dir=root)
    registry.register_install(src)

    # Tamper with registry.json so snapshot_dir points at the user's source workspace.
    raw = json.loads(registry.registry_path.read_text(encoding="utf-8"))
    raw["apps"]["dev.luvatrix.precious"]["snapshot_dir"] = str(src.resolve())
    registry.registry_path.write_text(json.dumps(raw), encoding="utf-8")

    reloaded = InstallRegistry(root_dir=root)
    with pytest.raises(InstallRegistryError, match="outside"):
        reloaded.uninstall("dev.luvatrix.precious")

    # Source workspace was NOT deleted!
    assert src.is_dir() and (src / "app.toml").is_file()


# ---------------------------------------------------------------------------
# 6. OS-appropriate default install root & atomic 0o600 registry persistence
# ---------------------------------------------------------------------------


def test_default_install_root_dir_across_platforms(tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert (
        default_install_root_dir(platform_name="darwin", env={}, home=home)
        == home / "Library" / "Application Support" / "Luvatrix" / "installed"
    )
    assert (
        default_install_root_dir(
            platform_name="linux",
            env={"XDG_DATA_HOME": str(tmp_path / "xdg")},
            home=home,
        )
        == tmp_path / "xdg" / "luvatrix" / "installed"
    )
    assert (
        default_install_root_dir(platform_name="linux", env={}, home=home)
        == home / ".local" / "share" / "luvatrix" / "installed"
    )
    assert (
        default_install_root_dir(
            platform_name="win32",
            env={"LOCALAPPDATA": str(tmp_path / "localappdata")},
            home=home,
        )
        == tmp_path / "localappdata" / "Luvatrix" / "installed"
    )
    assert (
        default_install_root_dir(
            platform_name="linux",
            env={"LUVATRIX_INSTALL_ROOT": str(tmp_path / "custom")},
            home=home,
        )
        == tmp_path / "custom"
    )


def test_registry_atomic_0600_persistence_and_crud_reloads(tmp_path: Path) -> None:
    src_a = _write_app(tmp_path / "app_a", app_id="dev.luvatrix.alpha", version="0.1.0")
    src_b = _write_app(tmp_path / "app_b", app_id="dev.luvatrix.beta", version="2.0.0")
    root = tmp_path / "installed"

    reg = InstallRegistry(root_dir=root)
    assert reg.list_installed() == []
    assert reg.get("dev.luvatrix.alpha") is None

    rec_a = reg.register_install(src_a)
    rec_b = reg.register_install(src_b, editable=True)

    assert reg.registry_path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(reg.registry_path.stat().st_mode) == 0o600
    assert not list(root.glob("*.tmp"))

    # Duplicate install rejected unless replace_existing=True.
    with pytest.raises(AppAlreadyInstalledError):
        reg.register_install(src_a)

    # Fresh reload recovers exact records.
    reg2 = InstallRegistry(root_dir=root)
    listed = reg2.list_installed()
    assert [r.app_id for r in listed] == ["dev.luvatrix.alpha", "dev.luvatrix.beta"]
    assert reg2.get("dev.luvatrix.alpha") == rec_a
    assert reg2.get("dev.luvatrix.beta") == rec_b

    with pytest.raises(AppNotInstalledError):
        reg2.uninstall("dev.luvatrix.nonexistent")


# ---------------------------------------------------------------------------
# 7. Update planning & capability-diffing
# ---------------------------------------------------------------------------


def test_update_plan_carries_over_unchanged_caps_and_allows_tier0_without_reapproval(
    tmp_path: Path,
) -> None:
    v1_dir = _write_app(
        tmp_path / "v1",
        app_id="dev.luvatrix.updater",
        version="1.0.0",
        required_capabilities=["window.write", "network.hosts:api.example.com"],
        extra_files={"app_main.py": "VERSION = 1\n"},
    )
    root = tmp_path / "installed"
    reg = InstallRegistry(root_dir=root)
    rec1 = reg.register_install(
        v1_dir,
        granted_capabilities=["window.write", "network.hosts:api.example.com"],
    )
    assert rec1.snapshot_dir is not None
    old_snap = Path(rec1.snapshot_dir)

    # v2 updates code and adds ONLY a Tier 0 capability (hdi.keyboard).
    v2_dir = _write_app(
        tmp_path / "v2",
        app_id="dev.luvatrix.updater",
        version="1.1.0",
        required_capabilities=["window.write", "hdi.keyboard", "network.hosts:api.example.com"],
        extra_files={"app_main.py": "VERSION = 2\n"},
    )

    plan = reg.plan_update("dev.luvatrix.updater", v2_dir)
    assert isinstance(plan, UpdatePlan)
    assert plan.old_hash == rec1.content_hash
    assert plan.new_hash != rec1.content_hash
    assert plan.hash_changed is True
    assert "network.hosts:api.example.com" in plan.capability_diff.carried_over_grants
    assert "window.write" in plan.capability_diff.carried_over_grants
    assert plan.capability_diff.added == ("hdi.keyboard",)
    assert plan.requires_reapproval is False
    assert plan.reapproval_capabilities == ()

    # Apply update succeeds without extra approvals, prunes old snapshot, preserves grants.
    rec2 = reg.apply_update("dev.luvatrix.updater", v2_dir)
    assert rec2.version == "1.1.0"
    assert rec2.content_hash == plan.new_hash
    assert rec2.installed_at == rec1.installed_at
    assert rec2.snapshot_dir is not None
    assert Path(rec2.snapshot_dir).is_dir()
    assert not old_snap.exists()
    assert (
        reg.permission_store.get_decision(
            "dev.luvatrix.updater", rec2.content_hash, "network.hosts:api.example.com"
        )
        == PermissionDecision.GRANTED
    )
    assert (
        reg.permission_store.get_decision("dev.luvatrix.updater", rec2.content_hash, "hdi.keyboard")
        == PermissionDecision.GRANTED
    )


def test_update_plan_flags_requires_reapproval_for_added_tier1_tier2_tier3_and_reverify_tier3(
    tmp_path: Path,
) -> None:
    v1_dir = _write_app(
        tmp_path / "v1",
        app_id="dev.luvatrix.escalate",
        version="1.0.0",
        required_capabilities=["window.write"],
        extra_files={"app_main.py": "V = 1\n"},
    )
    reg = InstallRegistry(root_dir=tmp_path / "installed")
    rec1 = reg.register_install(v1_dir)

    # Adding Tier 1 (desktop.notifications) and Tier 2 (network.hosts:evil.example) flags reapproval.
    v2_dir = _write_app(
        tmp_path / "v2",
        app_id="dev.luvatrix.escalate",
        version="2.0.0",
        required_capabilities=["window.write", "network.hosts:api.example.com"],
        optional_capabilities=["desktop.notifications"],
        extra_files={"app_main.py": "V = 2\n"},
    )
    plan2 = reg.plan_update("dev.luvatrix.escalate", v2_dir)
    assert plan2.requires_reapproval is True
    assert set(plan2.reapproval_capabilities) == {
        "desktop.notifications",
        "network.hosts:api.example.com",
    }

    # Applying without approvals fails closed and leaves v1 intact.
    with pytest.raises(ReapprovalRequiredError) as exc_info:
        reg.apply_update("dev.luvatrix.escalate", v2_dir)
    assert exc_info.value.plan.new_hash == plan2.new_hash
    assert reg.get("dev.luvatrix.escalate") == rec1

    # Applying WITH explicit approvals succeeds and persists grants.
    rec2 = reg.apply_update(
        "dev.luvatrix.escalate",
        v2_dir,
        approved_capabilities=["network.hosts:api.example.com", "desktop.notifications"],
    )
    assert rec2.content_hash == plan2.new_hash
    assert (
        reg.permission_store.get_decision(
            "dev.luvatrix.escalate", rec2.content_hash, "network.hosts:api.example.com"
        )
        == PermissionDecision.GRANTED
    )

    # Adding Tier 3 capability flags reapproval.
    v3_dir = _write_app(
        tmp_path / "v3",
        app_id="dev.luvatrix.escalate",
        version="3.0.0",
        required_capabilities=["window.write", "host.process.exec"],
        extra_files={"app_main.py": "V = 3\n"},
    )
    plan3 = reg.plan_update("dev.luvatrix.escalate", v3_dir)
    assert plan3.requires_reapproval is True
    assert plan3.reapproval_capabilities == ("host.process.exec",)
    rec3 = reg.apply_update(
        "dev.luvatrix.escalate",
        v3_dir,
        approved_capabilities=["host.process.exec"],
    )

    # Changing code while keeping the SAME Tier 3 cap still forces re-verification!
    v4_dir = _write_app(
        tmp_path / "v4",
        app_id="dev.luvatrix.escalate",
        version="3.0.1",
        required_capabilities=["window.write", "host.process.exec"],
        extra_files={"app_main.py": "V = 4\n"},
    )
    plan4 = reg.plan_update("dev.luvatrix.escalate", v4_dir)
    assert plan4.hash_changed is True
    assert plan4.capability_diff.reverify_required == ("host.process.exec",)
    assert plan4.requires_reapproval is True
    assert plan4.reapproval_capabilities == ("host.process.exec",)

    # Unchanged hash with Tier 3 cap does NOT require re-verification.
    plan_same = reg.plan_update("dev.luvatrix.escalate", v3_dir)
    assert plan_same.hash_changed is False
    assert plan_same.requires_reapproval is False
    assert rec3.content_hash == plan_same.new_hash


def test_update_rejects_app_id_mismatch_and_hash_toctou(tmp_path: Path) -> None:
    v1_dir = _write_app(tmp_path / "v1", app_id="dev.luvatrix.orig")
    other_dir = _write_app(tmp_path / "other", app_id="dev.luvatrix.hijack")

    reg = InstallRegistry(root_dir=tmp_path / "installed")
    reg.register_install(v1_dir)

    with pytest.raises(InstallRegistryError, match="app_id"):
        reg.plan_update("dev.luvatrix.orig", other_dir)

    v2_dir = _write_app(
        tmp_path / "v2",
        app_id="dev.luvatrix.orig",
        extra_files={"app_main.py": "X = 2\n"},
    )
    with pytest.raises(InstallRegistryError, match="hash"):
        reg.apply_update("dev.luvatrix.orig", v2_dir, expected_new_hash="0" * 64)


# ---------------------------------------------------------------------------
# 8. Corrupt registry fail-closed & concurrent safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_payload",
    [
        "{not valid json",
        json.dumps([1, 2, 3]),
        json.dumps({"schema_version": 999, "apps": {}}),
        json.dumps({"schema_version": REGISTRY_SCHEMA_VERSION, "apps": []}),
        json.dumps(
            {
                "schema_version": REGISTRY_SCHEMA_VERSION,
                "apps": {"../escape": {}},
            }
        ),
        json.dumps(
            {
                "schema_version": REGISTRY_SCHEMA_VERSION,
                "apps": {
                    "dev.luvatrix.bad": {
                        "app_id": "dev.luvatrix.bad",
                        "version": "1.0.0",
                        "protocol_version": "3",
                        "content_hash": "not-a-sha256",
                        "mode": "snapshot",
                        "source_path": "/tmp/src",
                        "snapshot_dir": "/tmp/snap",
                        "installed_at": "2026-12-01T00:00:00Z",
                        "updated_at": "2026-12-01T00:00:00Z",
                        "required_capabilities": [],
                        "optional_capabilities": [],
                        "runtime_kind": "python_inproc",
                        "install_config": {},
                        "sandbox_config": {},
                    }
                },
            }
        ),
    ],
)
def test_corrupt_registry_fails_closed_without_overwriting(
    tmp_path: Path, bad_payload: str
) -> None:
    root = tmp_path / "installed"
    root.mkdir(parents=True)
    reg_file = root / "registry.json"
    reg_file.write_text(bad_payload, encoding="utf-8")

    with pytest.raises(InstallRegistryError):
        InstallRegistry(root_dir=root)

    # Corrupt file must remain untouched on disk (never silently reset!).
    assert reg_file.read_text(encoding="utf-8") == bad_payload


def test_concurrent_install_registry_registrations_lose_no_entries(tmp_path: Path) -> None:
    root = tmp_path / "installed"
    app_dirs = [
        _write_app(
            tmp_path / f"app_{idx}",
            app_id=f"dev.luvatrix.worker-{idx}",
            extra_files={"app_main.py": f"WORKER = {idx}\n"},
        )
        for idx in range(8)
    ]

    def _install_one(app_dir: Path) -> InstalledAppRecord:
        # Each worker uses its own InstallRegistry instance against the same root_dir.
        reg = InstallRegistry(root_dir=root)
        return reg.register_install(app_dir)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        records = list(pool.map(_install_one, app_dirs))

    assert len(records) == 8
    reloaded = InstallRegistry(root_dir=root)
    installed_ids = [rec.app_id for rec in reloaded.list_installed()]
    assert installed_ids == sorted(f"dev.luvatrix.worker-{idx}" for idx in range(8))
    if os.name == "posix":
        assert stat.S_IMODE(reloaded.registry_path.stat().st_mode) == 0o600
    assert not list(root.glob("*.tmp"))
