"""High-level installed-app manager, shared managed runtime descriptor, and launch resolver.

Coordinates:
- Shared torch-free managed runtime resolution (``<install_root>/runtime/runtime.json``).
- Pinned SHA-256 snapshots & editable installs via ``InstallRegistry`` (P3-PR1).
- Signed ``.lvx`` archive verification & unpacking via ``lvx_archive`` (P5-PR7).
- macOS ``.app`` bundle generation & removal via ``macos_bundle`` (P3-PR2).
- Capability approval / update re-approval enforcement via ``capability_policy``.
- Fail-closed installed-app launch resolution with Phase 1 OS ``SandboxPolicy``.

Stdlib-only module with lazy internal imports and zero eager ``torch`` or platform imports.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any, Literal

from luvatrix_core.core.app_storage import app_storage_dir_name, sanitize_app_id
from luvatrix_core.core.capability_policy import (
    CapabilityTier,
    PermissionDecision,
    canonicalize_capability,
    compute_app_content_hash,
    parse_capability,
)
from luvatrix_core.core.sandbox import SandboxPolicy
from luvatrix_core.install.lvx_archive import (
    LvxVerificationResult,
    LvxVerifier,
    unpack_lvx,
)
from luvatrix_core.install.macos_bundle import (
    MacOSBundleResult,
    build_info_plist,
    default_macos_applications_dir,
    generate_macos_app_bundle,
    remove_macos_app_bundle,
)
from luvatrix_core.install.registry import (
    AppAlreadyInstalledError,
    AppNotInstalledError,
    InstalledAppRecord,
    InstallRegistry,
    ReapprovalRequiredError,
    UninstallResult,
    UpdatePlan,
    default_install_root_dir,
)
from luvatrix_core.install.snapshot import (
    SNAPSHOT_IGNORE_NAMES,
    SnapshotIntegrityError,
    verify_snapshot_integrity,
)

MANAGED_RUNTIME_SCHEMA_VERSION = 1
MANAGED_RUNTIME_DIRNAME = "runtime"
MANAGED_RUNTIME_FILENAME = "runtime.json"

ConsentCallback = Callable[[str, tuple[str, ...]], bool | Collection[str]]


class InstallManagerError(ValueError):
    """Base error for managed runtime resolution and install orchestration failures."""


class CapabilityApprovalRequiredError(PermissionError, InstallManagerError):
    """Raised when an app requests privileged (Tier >= 1) capabilities without approval."""

    def __init__(
        self,
        app_id: str,
        capabilities: Sequence[str],
        *,
        required_capabilities: Sequence[str] = (),
        optional_capabilities: Sequence[str] = (),
    ) -> None:
        ordered = tuple(sorted(set(capabilities)))
        caps_text = ", ".join(ordered)
        super().__init__(
            f"installing {app_id!r} requires explicit approval for privileged capabilities: {caps_text}"
        )
        self.app_id = app_id
        self.capabilities = ordered
        self.required_capabilities = tuple(sorted(set(required_capabilities)))
        self.optional_capabilities = tuple(sorted(set(optional_capabilities)))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _package_version() -> str:
    try:
        return importlib.metadata.version("luvatrix")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0"


def _validate_abs_executable(raw: str | Path, field_name: str = "executable") -> Path:
    text = str(raw)
    if not text or "\x00" in text:
        raise InstallManagerError(f"{field_name} must be a non-empty path without null bytes")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise InstallManagerError(f"{field_name} must not contain control characters")
    path = Path(text)
    if not path.is_absolute():
        raise InstallManagerError(f"{field_name} must be an absolute path: {text!r}")
    if ".." in path.parts:
        raise InstallManagerError(f"{field_name} must not contain '..' segments: {text!r}")
    return path


def _validate_args_tuple(args: Sequence[str], field_name: str = "args") -> tuple[str, ...]:
    cleaned: list[str] = []
    for idx, item in enumerate(args):
        if not isinstance(item, str) or "\x00" in item:
            raise InstallManagerError(f"{field_name}[{idx}] must be a string without null bytes")
        cleaned.append(item)
    return tuple(cleaned)


def _write_json_atomic_private(path: Path, payload: Mapping[str, Any], *, prefix: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=".tmp")
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(dict(payload), handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        if os.name == "posix":
            os.chmod(path, 0o600)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _remove_readonly_and_retry(func: Any, path: str, _exc: BaseException) -> None:
    if os.path.exists(path):
        os.chmod(path, 0o700)
    func(path)


def _safe_rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_remove_readonly_and_retry)


@dataclass(frozen=True)
class ManagedRuntimeInfo:
    """Descriptor for the shared torch-free Luvatrix host runtime."""

    executable: Path
    args: tuple[str, ...] = ()
    python_version: str = ""
    runtime_version: str = "0.0.0"
    torch_free: bool = True
    descriptor_path: Path | None = None
    source: Literal["override", "descriptor", "detected"] = "detected"
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": MANAGED_RUNTIME_SCHEMA_VERSION,
            "executable": str(self.executable),
            "args": list(self.args),
            "python_version": self.python_version,
            "runtime_version": self.runtime_version,
            "torch_free": bool(self.torch_free),
            "source": self.source,
            "descriptor_path": str(self.descriptor_path) if self.descriptor_path is not None else None,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(
        cls,
        raw: Mapping[str, Any],
        *,
        descriptor_path: Path | None = None,
        source: Literal["override", "descriptor", "detected"] = "descriptor",
    ) -> "ManagedRuntimeInfo":
        if not isinstance(raw, Mapping):
            raise InstallManagerError("managed runtime descriptor must be a JSON object")
        schema = raw.get("schema_version", MANAGED_RUNTIME_SCHEMA_VERSION)
        if isinstance(schema, bool) or schema != MANAGED_RUNTIME_SCHEMA_VERSION:
            raise InstallManagerError(f"unsupported managed runtime schema_version: {schema!r}")
        raw_exe = raw.get("executable")
        if not isinstance(raw_exe, str) or not raw_exe.strip():
            raise InstallManagerError("managed runtime descriptor requires non-empty 'executable'")
        executable = _validate_abs_executable(raw_exe.strip(), "executable")

        raw_args = raw.get("args", ())
        if not isinstance(raw_args, list) or not all(isinstance(x, str) for x in raw_args):
            raise InstallManagerError("managed runtime descriptor 'args' must be a list of strings")
        args = _validate_args_tuple(raw_args, "args")

        py_ver = raw.get("python_version")
        if py_ver is None:
            py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        elif not isinstance(py_ver, str):
            raise InstallManagerError("managed runtime descriptor 'python_version' must be a string")

        rt_ver = raw.get("runtime_version")
        if rt_ver is None:
            rt_ver = _package_version()
        elif not isinstance(rt_ver, str):
            raise InstallManagerError("managed runtime descriptor 'runtime_version' must be a string")

        torch_free = raw.get("torch_free", True)
        if not isinstance(torch_free, bool):
            raise InstallManagerError("managed runtime descriptor 'torch_free' must be a boolean")

        updated_at = raw.get("updated_at", "")
        if not isinstance(updated_at, str):
            updated_at = ""

        return cls(
            executable=executable,
            args=args,
            python_version=py_ver,
            runtime_version=rt_ver,
            torch_free=torch_free,
            descriptor_path=descriptor_path,
            source=source,
            updated_at=updated_at,
        )


def _detect_shared_runtime() -> tuple[Path, tuple[str, ...]]:
    venv_cli = Path(sys.executable).resolve().parent / "luvatrix"
    if venv_cli.is_file() and os.access(venv_cli, os.X_OK):
        return venv_cli, ()
    path_cli = shutil.which("luvatrix")
    if path_cli:
        return Path(path_cli).resolve(), ()
    repo_main = Path(__file__).resolve().parents[2] / "main.py"
    if repo_main.is_file():
        return Path(sys.executable).resolve(), (str(repo_main),)
    return Path(sys.executable).resolve(), ("-m", "main")


def resolve_managed_runtime(
    *,
    install_root: str | Path | None = None,
    runtime_override: ManagedRuntimeInfo | Mapping[str, Any] | str | Path | None = None,
    runtime_args: Sequence[str] | None = None,
    persist: bool = True,
    env: Mapping[str, str] | None = None,
) -> ManagedRuntimeInfo:
    """Resolve the shared torch-free managed runtime descriptor for installed apps.

    Checks (in order): explicit ``runtime_override``, ``LUVATRIX_MANAGED_RUNTIME``
    env override, ``<install_root>/runtime/runtime.json``, and automatic detection.
    """
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    rt_ver = _package_version()
    now_iso = _utc_now_iso()

    if runtime_override is not None:
        if isinstance(runtime_override, ManagedRuntimeInfo):
            exe = _validate_abs_executable(runtime_override.executable, "runtime_override.executable")
            args = _validate_args_tuple(
                runtime_args if runtime_args is not None else runtime_override.args,
                "runtime_args",
            )
            return ManagedRuntimeInfo(
                executable=exe,
                args=args,
                python_version=runtime_override.python_version or py_ver,
                runtime_version=runtime_override.runtime_version or rt_ver,
                torch_free=runtime_override.torch_free,
                descriptor_path=runtime_override.descriptor_path,
                source="override",
                updated_at=runtime_override.updated_at or now_iso,
            )
        if isinstance(runtime_override, Mapping):
            return ManagedRuntimeInfo.from_dict(runtime_override, source="override")
        exe_path = _validate_abs_executable(Path(runtime_override).expanduser().resolve(strict=False), "runtime_override")
        args = _validate_args_tuple(runtime_args or (), "runtime_args")
        return ManagedRuntimeInfo(
            executable=exe_path,
            args=args,
            python_version=py_ver,
            runtime_version=rt_ver,
            torch_free=True,
            descriptor_path=None,
            source="override",
            updated_at=now_iso,
        )

    environ = env if env is not None else os.environ
    env_override = environ.get("LUVATRIX_MANAGED_RUNTIME", "").strip()
    if env_override:
        override_path = Path(env_override).expanduser()
        if override_path.suffix.lower() == ".json" and override_path.is_file():
            try:
                raw = json.loads(override_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise InstallManagerError(f"failed to load LUVATRIX_MANAGED_RUNTIME descriptor {override_path}: {exc}") from exc
            return ManagedRuntimeInfo.from_dict(raw, descriptor_path=override_path, source="override")
        exe_path = _validate_abs_executable(override_path.resolve(strict=False), "LUVATRIX_MANAGED_RUNTIME")
        args = _validate_args_tuple(runtime_args or (), "runtime_args")
        return ManagedRuntimeInfo(
            executable=exe_path,
            args=args,
            python_version=py_ver,
            runtime_version=rt_ver,
            torch_free=True,
            descriptor_path=None,
            source="override",
            updated_at=now_iso,
        )

    root_dir = Path(install_root) if install_root is not None else default_install_root_dir(env=environ)
    descriptor_path = root_dir / MANAGED_RUNTIME_DIRNAME / MANAGED_RUNTIME_FILENAME

    if descriptor_path.is_symlink():
        raise InstallManagerError(f"managed runtime descriptor must not be a symlink: {descriptor_path}")
    if descriptor_path.exists():
        try:
            raw = json.loads(descriptor_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InstallManagerError(f"corrupt managed runtime descriptor {descriptor_path}: {exc}") from exc
        loaded = ManagedRuntimeInfo.from_dict(raw, descriptor_path=descriptor_path, source="descriptor")
        if loaded.executable.is_file() and os.access(loaded.executable, os.X_OK):
            return loaded

    detected_exe, detected_args = _detect_shared_runtime()
    effective_args = _validate_args_tuple(runtime_args, "runtime_args") if runtime_args is not None else detected_args
    info = ManagedRuntimeInfo(
        executable=detected_exe,
        args=effective_args,
        python_version=py_ver,
        runtime_version=rt_ver,
        torch_free=True,
        descriptor_path=descriptor_path if persist else None,
        source="detected",
        updated_at=now_iso,
    )
    if persist:
        descriptor_payload = {
            "schema_version": MANAGED_RUNTIME_SCHEMA_VERSION,
            "executable": str(info.executable),
            "args": list(info.args),
            "python_version": info.python_version,
            "runtime_version": info.runtime_version,
            "torch_free": info.torch_free,
            "updated_at": info.updated_at,
        }
        _write_json_atomic_private(descriptor_path, descriptor_payload, prefix=".runtime.")
    return info


@dataclass(frozen=True)
class InstalledAppStatus:
    """Installed app record paired with live snapshot integrity and bundle status."""

    record: InstalledAppRecord
    integrity_ok: bool
    integrity_reason: str | None
    bundle_exists: bool
    effective_app_dir_exists: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "record": self.record.to_dict(),
            "integrity_ok": self.integrity_ok,
            "integrity_reason": self.integrity_reason,
            "bundle_exists": self.bundle_exists,
            "effective_app_dir_exists": self.effective_app_dir_exists,
        }


def _bundle_result_to_dict(bundle: MacOSBundleResult | None) -> dict[str, Any] | None:
    if bundle is None:
        return None
    return {
        "app_id": bundle.app_id,
        "bundle_id": bundle.bundle_id,
        "display_name": bundle.display_name,
        "bundle_path": str(bundle.bundle_path),
        "info_plist_path": str(bundle.info_plist_path),
        "executable_path": str(bundle.executable_path),
        "launcher_config_path": str(bundle.launcher_config_path),
        "icon_path": str(bundle.icon_path),
        "pkginfo_path": str(bundle.pkginfo_path),
        "launcher_kind": bundle.launcher_kind,
        "launcher_size_bytes": bundle.launcher_size_bytes,
    }


@dataclass(frozen=True)
class InstallAppResult:
    """Outcome of ``InstallManager.install_app``."""

    record: InstalledAppRecord
    bundle: MacOSBundleResult | None
    runtime: ManagedRuntimeInfo
    approved_capabilities: tuple[str, ...]
    from_lvx: bool = False
    lvx_verification: LvxVerificationResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "record": self.record.to_dict(),
            "bundle": _bundle_result_to_dict(self.bundle),
            "runtime": self.runtime.to_dict(),
            "approved_capabilities": list(self.approved_capabilities),
            "from_lvx": self.from_lvx,
            "lvx_signature_verified": (
                self.lvx_verification.signature_verified if self.lvx_verification is not None else None
            ),
        }


@dataclass(frozen=True)
class UpdateAppResult:
    """Outcome of ``InstallManager.update_app``."""

    record: InstalledAppRecord
    plan: UpdatePlan
    bundle: MacOSBundleResult | None
    approved_capabilities: tuple[str, ...]
    from_lvx: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "record": self.record.to_dict(),
            "plan": self.plan.to_dict(),
            "bundle": _bundle_result_to_dict(self.bundle),
            "approved_capabilities": list(self.approved_capabilities),
            "from_lvx": self.from_lvx,
        }


@dataclass(frozen=True)
class UninstallAppResult:
    """Outcome of ``InstallManager.uninstall_app``."""

    app_id: str
    removed: bool
    registry_result: UninstallResult
    removed_bundle_path: Path | None
    bundle_removed: bool
    source_path_preserved: Path | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "app_id": self.app_id,
            "removed": self.removed,
            "mode": self.registry_result.mode,
            "removed_snapshot_dir": (
                str(self.registry_result.removed_snapshot_dir)
                if self.registry_result.removed_snapshot_dir is not None
                else None
            ),
            "revoked_permissions": self.registry_result.revoked_permissions,
            "purged_data_dir": (
                str(self.registry_result.purged_data_dir)
                if self.registry_result.purged_data_dir is not None
                else None
            ),
            "removed_bundle_path": (
                str(self.removed_bundle_path) if self.removed_bundle_path is not None else None
            ),
            "bundle_removed": self.bundle_removed,
            "source_path_preserved": (
                str(self.source_path_preserved) if self.source_path_preserved is not None else None
            ),
        }


@dataclass(frozen=True)
class InstalledLaunchPlan:
    """Verified launch metadata and Phase 1 OS sandbox policy for an installed app."""

    record: InstalledAppRecord
    app_dir: Path
    content_hash: str
    permissions_store_path: Path
    integrity_verified: bool
    sandbox_required: bool
    sandbox_policy: SandboxPolicy
    sandbox_config: dict[str, Any]
    granted_capabilities: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "app_id": self.record.app_id,
            "mode": self.record.mode,
            "app_dir": str(self.app_dir),
            "content_hash": self.content_hash,
            "permissions_store_path": str(self.permissions_store_path),
            "integrity_verified": self.integrity_verified,
            "sandbox_required": self.sandbox_required,
            "sandbox_profile": self.sandbox_policy.profile,
            "sandbox_fail_closed": self.sandbox_policy.fail_closed,
            "sandbox_config": dict(self.sandbox_config),
            "granted_capabilities": list(self.granted_capabilities),
        }


def _is_lvx_archive_path(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() == ".lvx"


def _load_manifest_lazy(app_dir: Path) -> Any:
    from luvatrix.app import load_app_manifest

    return load_app_manifest(app_dir)


def _canonicalize_unique(capabilities: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    ordered: list[str] = []
    for raw in capabilities:
        canonical = canonicalize_capability(raw)
        if canonical not in seen:
            seen.add(canonical)
            ordered.append(canonical)
    return tuple(ordered)


class InstallManager:
    """Orchestrates installing, listing, updating, uninstalling, and launching Luvatrix apps."""

    def __init__(
        self,
        install_root: str | Path | None = None,
        *,
        applications_dir: str | Path | None = None,
        runtime_override: ManagedRuntimeInfo | Mapping[str, Any] | str | Path | None = None,
        runtime_args: Sequence[str] | None = None,
        registry: InstallRegistry | None = None,
        permission_store_path: str | Path | None = None,
        storage_base_dir: str | Path | None = None,
        compile_launcher: bool | None = None,
        clang_path: str | Path | None = None,
        platform_name: str | None = None,
    ) -> None:
        custom_root = install_root is not None
        if registry is not None:
            self._registry = registry
            self._install_root = registry.root_dir
        else:
            self._install_root = Path(install_root) if install_root is not None else default_install_root_dir()
            self._registry = InstallRegistry(
                root_dir=self._install_root if custom_root else None,
                permission_store_path=permission_store_path,
                storage_base_dir=storage_base_dir,
            )

        if applications_dir is not None:
            self._applications_dir = Path(applications_dir)
        elif custom_root or registry is not None:
            self._applications_dir = self._install_root / "Applications"
        else:
            self._applications_dir = default_macos_applications_dir()

        self._runtime_override = runtime_override
        self._runtime_args = tuple(runtime_args) if runtime_args is not None else None
        self._compile_launcher = compile_launcher
        self._clang_path = clang_path
        self._platform_name = platform_name

    @property
    def install_root(self) -> Path:
        return self._install_root

    @property
    def applications_dir(self) -> Path:
        return self._applications_dir

    @property
    def registry(self) -> InstallRegistry:
        return self._registry

    @property
    def permission_store(self):
        return self._registry.permission_store

    @property
    def permissions_store_path(self) -> Path:
        return self._registry.permission_store.path

    def resolve_runtime(self, *, persist: bool = True) -> ManagedRuntimeInfo:
        return resolve_managed_runtime(
            install_root=self._install_root,
            runtime_override=self._runtime_override,
            runtime_args=self._runtime_args,
            persist=persist,
        )

    def _prepare_source_dir(
        self,
        source: str | Path,
        *,
        editable: bool,
        lvx_verifier: LvxVerifier | None,
        require_lvx_signature: bool,
    ) -> tuple[Path, bool, LvxVerificationResult | None, Path | None]:
        src_path = Path(source)
        if not src_path.exists():
            raise FileNotFoundError(f"install source not found: {src_path}")

        if _is_lvx_archive_path(src_path):
            if editable:
                raise InstallManagerError("cannot install a .lvx archive in --editable mode")
            self._install_root.mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                os.chmod(self._install_root, 0o700)
            stage_parent = Path(
                tempfile.mkdtemp(prefix=".lvx-stage-", suffix=".tmp", dir=self._install_root)
            )
            if os.name == "posix":
                os.chmod(stage_parent, 0o700)
            stage_app_dir = stage_parent / "app"
            try:
                unpacked = unpack_lvx(
                    src_path,
                    stage_app_dir,
                    verifier=lvx_verifier,
                    require_signature=require_lvx_signature,
                )
            except Exception:
                _safe_rmtree(stage_parent)
                raise
            return unpacked.dest_dir, True, unpacked.verification, stage_parent

        if not src_path.is_dir():
            raise NotADirectoryError(
                f"install source must be an app directory or .lvx archive: {src_path}"
            )
        return src_path.resolve(strict=True), False, None, None

    def _evaluate_install_capabilities(
        self,
        manifest: Any,
        *,
        approve_capabilities: bool,
        consent_callback: ConsentCallback | None,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        app_id = sanitize_app_id(manifest.app_id)
        required_caps = _canonicalize_unique(manifest.required_capabilities)
        optional_caps = _canonicalize_unique(manifest.optional_capabilities)
        all_caps = tuple(sorted(set(required_caps) | set(optional_caps)))

        tier0_caps = tuple(cap for cap in all_caps if parse_capability(cap).tier == CapabilityTier.TIER_0)
        priv_required = tuple(
            cap for cap in required_caps if parse_capability(cap).tier >= CapabilityTier.TIER_1
        )
        priv_optional = tuple(
            cap for cap in optional_caps if parse_capability(cap).tier >= CapabilityTier.TIER_1
        )
        privileged_all = tuple(sorted(set(priv_required) | set(priv_optional)))

        if not privileged_all:
            return tier0_caps, ()

        if approve_capabilities:
            granted = tuple(sorted(set(tier0_caps) | set(privileged_all)))
            return granted, privileged_all

        if consent_callback is not None:
            decision = consent_callback(app_id, privileged_all)
            if decision is True:
                granted = tuple(sorted(set(tier0_caps) | set(privileged_all)))
                return granted, privileged_all
            if decision is False or decision is None:
                raise CapabilityApprovalRequiredError(
                    app_id,
                    privileged_all,
                    required_capabilities=priv_required,
                    optional_capabilities=priv_optional,
                )
            approved_subset = {canonicalize_capability(cap) for cap in decision}
            missing_required = tuple(cap for cap in priv_required if cap not in approved_subset)
            if missing_required:
                raise CapabilityApprovalRequiredError(
                    app_id,
                    missing_required,
                    required_capabilities=missing_required,
                    optional_capabilities=priv_optional,
                )
            approved_priv = tuple(sorted(approved_subset & set(privileged_all)))
            granted = tuple(sorted(set(tier0_caps) | set(approved_priv)))
            return granted, approved_priv

        raise CapabilityApprovalRequiredError(
            app_id,
            privileged_all,
            required_capabilities=priv_required,
            optional_capabilities=priv_optional,
        )

    def install_app(
        self,
        source: str | Path,
        *,
        editable: bool = False,
        approve_capabilities: bool = False,
        consent_callback: ConsentCallback | None = None,
        applications_dir: str | Path | None = None,
        lvx_verifier: LvxVerifier | None = None,
        require_lvx_signature: bool = True,
        replace_existing: bool = False,
        create_bundle: bool = True,
        extra_args: Sequence[str] | None = None,
    ) -> InstallAppResult:
        """Install an app from a directory or verified ``.lvx`` archive."""
        stage_parent: Path | None = None
        try:
            source_dir, from_lvx, lvx_verification, stage_parent = self._prepare_source_dir(
                source,
                editable=editable,
                lvx_verifier=lvx_verifier,
                require_lvx_signature=require_lvx_signature,
            )
            manifest = _load_manifest_lazy(source_dir)
            app_id = sanitize_app_id(manifest.app_id)

            if not replace_existing and self._registry.get(app_id) is not None:
                raise AppAlreadyInstalledError(
                    f"app {app_id!r} is already installed; use update-app or replace_existing=True"
                )

            granted_caps, approved_priv = self._evaluate_install_capabilities(
                manifest,
                approve_capabilities=approve_capabilities,
                consent_callback=consent_callback,
            )

            runtime_info = self.resolve_runtime(persist=True)
            target_apps_dir = (
                Path(applications_dir) if applications_dir is not None else self._applications_dir
            )

            expected_bundle_path: Path | None = None
            if create_bundle:
                preview_plist = build_info_plist(manifest)
                display_name = str(preview_plist["CFBundleDisplayName"])
                expected_bundle_path = target_apps_dir.resolve(strict=False) / f"{display_name}.app"

            existed_before = self._registry.get(app_id) is not None
            record = self._registry.register_install(
                source_dir,
                editable=editable,
                app_id=app_id,
                bundle_path=expected_bundle_path,
                replace_existing=replace_existing,
                granted_capabilities=granted_caps,
            )

            bundle_result: MacOSBundleResult | None = None
            if create_bundle:
                try:
                    bundle_result = generate_macos_app_bundle(
                        manifest,
                        record,
                        applications_dir=target_apps_dir,
                        runtime_executable=runtime_info.executable,
                        runtime_args=runtime_info.args,
                        extra_args=extra_args,
                        install_root=self._install_root,
                        app_dir=record.effective_app_dir,
                        compile_launcher=self._compile_launcher,
                        clang_path=self._clang_path,
                        platform_name=self._platform_name,
                    )
                except Exception:
                    if not existed_before:
                        self._registry.uninstall(app_id, missing_ok=True)
                    raise

            return InstallAppResult(
                record=record,
                bundle=bundle_result,
                runtime=runtime_info,
                approved_capabilities=approved_priv,
                from_lvx=from_lvx,
                lvx_verification=lvx_verification,
            )
        finally:
            if stage_parent is not None:
                _safe_rmtree(stage_parent)

    def list_apps(self) -> list[InstalledAppStatus]:
        """Return installed app records with live snapshot integrity and bundle status."""
        statuses: list[InstalledAppStatus] = []
        for record in self._registry.list_installed():
            app_dir = record.effective_app_dir
            dir_exists = app_dir.is_dir()

            if record.mode == "snapshot":
                check = verify_snapshot_integrity(app_dir, record.content_hash, require_provenance=True)
                integrity_ok = check.ok
                integrity_reason = check.reason
            else:
                manifest_exists = dir_exists and (app_dir / "app.toml").is_file()
                integrity_ok = manifest_exists
                integrity_reason = (
                    None if manifest_exists else f"editable workspace or app.toml missing: {app_dir}"
                )

            bundle_exists = False
            if record.bundle_path:
                bpath = Path(record.bundle_path)
                bundle_exists = bpath.is_dir() and (bpath / "Contents" / "Info.plist").is_file()

            statuses.append(
                InstalledAppStatus(
                    record=record,
                    integrity_ok=integrity_ok,
                    integrity_reason=integrity_reason,
                    bundle_exists=bundle_exists,
                    effective_app_dir_exists=dir_exists,
                )
            )
        return statuses

    def update_app(
        self,
        app_id: str,
        source: str | Path | None = None,
        *,
        approve_capabilities: bool = False,
        approved_capabilities: Collection[str] | None = None,
        deny_capabilities: Collection[str] | None = None,
        consent_callback: ConsentCallback | None = None,
        applications_dir: str | Path | None = None,
        lvx_verifier: LvxVerifier | None = None,
        require_lvx_signature: bool = True,
        prune_old_snapshot: bool = True,
        reverify_tier3: bool = True,
        regenerate_bundle: bool = True,
        extra_args: Sequence[str] | None = None,
    ) -> UpdateAppResult:
        """Plan and apply an update, enforcing re-approval on capability expansion."""
        safe_id = sanitize_app_id(app_id)
        existing = self._registry.get(safe_id)
        if existing is None:
            raise AppNotInstalledError(f"app {safe_id!r} is not installed")

        stage_parent: Path | None = None
        from_lvx = False
        try:
            candidate_source_dir: Path | None = None
            if source is not None:
                candidate_source_dir, from_lvx, _lvx_ver, stage_parent = self._prepare_source_dir(
                    source,
                    editable=(existing.mode == "editable"),
                    lvx_verifier=lvx_verifier,
                    require_lvx_signature=require_lvx_signature,
                )

            plan = self._registry.plan_update(
                safe_id,
                candidate_source_dir,
                reverify_tier3=reverify_tier3,
            )

            effective_approved: set[str] = {
                canonicalize_capability(cap) for cap in (approved_capabilities or ())
            }
            if plan.requires_reapproval:
                if approve_capabilities:
                    effective_approved.update(plan.reapproval_capabilities)
                elif consent_callback is not None:
                    decision = consent_callback(plan.app_id, plan.reapproval_capabilities)
                    if decision is True:
                        effective_approved.update(plan.reapproval_capabilities)
                    elif decision is not False and decision is not None:
                        effective_approved.update(canonicalize_capability(cap) for cap in decision)

            updated_record = self._registry.apply_update(
                safe_id,
                candidate_source_dir,
                approved_capabilities=effective_approved,
                deny_capabilities=deny_capabilities,
                prune_old_snapshot=prune_old_snapshot,
                reverify_tier3=reverify_tier3,
                expected_new_hash=plan.new_hash,
            )

            bundle_result: MacOSBundleResult | None = None
            if regenerate_bundle:
                runtime_info = self.resolve_runtime(persist=True)
                updated_manifest = _load_manifest_lazy(updated_record.effective_app_dir)
                if applications_dir is not None:
                    target_apps_dir = Path(applications_dir)
                elif existing.bundle_path:
                    target_apps_dir = Path(existing.bundle_path).parent
                else:
                    target_apps_dir = self._applications_dir

                bundle_result = generate_macos_app_bundle(
                    updated_manifest,
                    updated_record,
                    applications_dir=target_apps_dir,
                    runtime_executable=runtime_info.executable,
                    runtime_args=runtime_info.args,
                    extra_args=extra_args,
                    install_root=self._install_root,
                    app_dir=updated_record.effective_app_dir,
                    compile_launcher=self._compile_launcher,
                    clang_path=self._clang_path,
                    platform_name=self._platform_name,
                )
                if existing.bundle_path:
                    old_bundle = Path(existing.bundle_path).resolve(strict=False)
                    new_bundle = bundle_result.bundle_path.resolve(strict=False)
                    if old_bundle != new_bundle and old_bundle.exists():
                        remove_macos_app_bundle(old_bundle, missing_ok=True)

            return UpdateAppResult(
                record=updated_record,
                plan=plan,
                bundle=bundle_result,
                approved_capabilities=tuple(sorted(effective_approved)),
                from_lvx=from_lvx,
            )
        finally:
            if stage_parent is not None:
                _safe_rmtree(stage_parent)

    def uninstall_app(
        self,
        app_id: str,
        *,
        purge_data: bool = False,
        missing_ok: bool = False,
    ) -> UninstallAppResult:
        """Remove `.app` bundle, managed snapshot, and registry entry without touching user source."""
        safe_id = sanitize_app_id(app_id)
        existing = self._registry.get(safe_id)
        if existing is None:
            reg_res = self._registry.uninstall(safe_id, purge_data=purge_data, missing_ok=missing_ok)
            return UninstallAppResult(
                app_id=safe_id,
                removed=False,
                registry_result=reg_res,
                removed_bundle_path=None,
                bundle_removed=False,
                source_path_preserved=None,
            )

        bundle_path_str = existing.bundle_path
        source_path = Path(existing.source_path).resolve(strict=False)

        reg_res = self._registry.uninstall(safe_id, purge_data=purge_data, missing_ok=missing_ok)

        removed_bundle_path: Path | None = None
        bundle_removed = False
        if bundle_path_str:
            bundle_path = Path(bundle_path_str)
            resolved_bundle = bundle_path.resolve(strict=False)
            if source_path == resolved_bundle or source_path.is_relative_to(resolved_bundle):
                raise InstallManagerError(
                    f"refusing to delete bundle path overlapping user source workspace: {bundle_path}"
                )
            bundle_removed = remove_macos_app_bundle(bundle_path, missing_ok=True)
            removed_bundle_path = bundle_path

        return UninstallAppResult(
            app_id=safe_id,
            removed=reg_res.removed,
            registry_result=reg_res,
            removed_bundle_path=removed_bundle_path,
            bundle_removed=bundle_removed,
            source_path_preserved=reg_res.source_path_preserved,
        )

    def resolve_installed_launch(
        self,
        app_id: str,
        *,
        verify_integrity: bool = True,
        sandbox_required: bool = True,
    ) -> InstalledLaunchPlan:
        """Resolve an installed app for launch, verifying SHA-256 snapshot integrity and sandbox policy."""
        safe_id = sanitize_app_id(app_id)
        record = self._registry.get(safe_id)
        if record is None:
            raise AppNotInstalledError(f"app {safe_id!r} is not installed")

        app_dir = record.effective_app_dir
        if verify_integrity:
            if record.mode == "snapshot":
                check = verify_snapshot_integrity(app_dir, record.content_hash, require_provenance=True)
                if not check.ok:
                    raise SnapshotIntegrityError(
                        f"installed snapshot integrity verification failed for {record.app_id!r}: {check.reason}"
                    )
                effective_hash = record.content_hash
            else:
                if not app_dir.is_dir() or not (app_dir / "app.toml").is_file():
                    raise SnapshotIntegrityError(
                        f"editable app workspace is missing or invalid for {record.app_id!r}: {app_dir}"
                    )
                effective_hash = compute_app_content_hash(app_dir, ignore_names=SNAPSHOT_IGNORE_NAMES)
        else:
            if not app_dir.is_dir():
                raise FileNotFoundError(f"installed app directory not found: {app_dir}")
            effective_hash = record.content_hash

        self._registry.permission_store.reload()
        stored_grants = self._registry.permission_store.list_grants(
            record.app_id,
            content_hash=record.content_hash,
        )
        granted_caps = tuple(
            sorted(
                cap
                for cap, grant in stored_grants.items()
                if grant.decision == PermissionDecision.GRANTED
            )
        )

        raw_sandbox = dict(record.sandbox_config)
        profile_val = raw_sandbox.get("profile", "strict")
        profile: Literal["strict", "standard"] = "standard" if profile_val == "standard" else "strict"
        allow_env = tuple(str(v) for v in raw_sandbox.get("allow_env", ()) if isinstance(v, str))
        allow_subproc = bool(raw_sandbox.get("allow_subprocess_exec", False))
        effective_sandbox_cfg = dict(raw_sandbox)
        effective_sandbox_cfg["enabled"] = True if sandbox_required else bool(raw_sandbox.get("enabled", True))
        effective_sandbox_cfg["profile"] = profile
        effective_sandbox_cfg["fail_closed"] = bool(sandbox_required)

        app_dir_token = app_storage_dir_name(record.app_id)
        sandbox_policy = SandboxPolicy.from_capabilities(
            app_id=record.app_id,
            app_dir=app_dir,
            granted_capabilities=granted_caps,
            profile=profile,
            fail_closed=bool(sandbox_required),
            temp_dir=self._install_root / "tmp" / app_dir_token,
            cache_dir=self._install_root / "cache" / app_dir_token,
            allow_env=allow_env,
            allow_subprocess_exec=allow_subproc,
        )

        return InstalledLaunchPlan(
            record=record,
            app_dir=app_dir,
            content_hash=effective_hash,
            permissions_store_path=self._registry.permission_store.path,
            integrity_verified=bool(verify_integrity),
            sandbox_required=bool(sandbox_required),
            sandbox_policy=sandbox_policy,
            sandbox_config=effective_sandbox_cfg,
            granted_capabilities=granted_caps,
        )


__all__ = [
    "CapabilityApprovalRequiredError",
    "ConsentCallback",
    "InstallAppResult",
    "InstallManager",
    "InstallManagerError",
    "InstalledAppStatus",
    "InstalledLaunchPlan",
    "MANAGED_RUNTIME_DIRNAME",
    "MANAGED_RUNTIME_FILENAME",
    "MANAGED_RUNTIME_SCHEMA_VERSION",
    "ManagedRuntimeInfo",
    "ReapprovalRequiredError",
    "UninstallAppResult",
    "UpdateAppResult",
    "resolve_managed_runtime",
]
