"""Installed-app registry, update capability-diffing, and safe uninstall.

Stdlib-only module backed by an atomic ``0o600`` JSON registry (``registry.json``),
cross-thread/cross-process file locking, and ``PermissionStore.diff_capabilities``
integration.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from typing import Any, Iterator, Literal

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

from luvatrix_core.core.app_storage import (
    AppStorageService,
    InvalidAppIdError,
    app_storage_dir_name,
    default_storage_base_dir,
    sanitize_app_id,
)
from luvatrix_core.core.capability_policy import (
    CapabilityTier,
    CapabilityUpdateDiff,
    PermissionStore,
    canonicalize_capability,
    default_permissions_store_path,
    parse_capability,
)
from luvatrix_core.install.snapshot import (
    INSTALL_METADATA_DIRNAME,
    INSTALL_METADATA_FILENAME,
    InstallMode,
    SnapshotRecord,
    _validate_source_and_manifest,
    create_editable_record,
    create_pinned_snapshot,
    is_valid_sha256_hex,
)

REGISTRY_SCHEMA_VERSION = 1
REGISTRY_FILENAME = "registry.json"
SNAPSHOTS_DIRNAME = "snapshots"
_LOCK_FILENAME = ".registry.lock"

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}


class InstallRegistryError(ValueError):
    """Base error for corrupt registry state, invalid paths, or update mismatches."""


class AppAlreadyInstalledError(InstallRegistryError):
    """Raised when registering an ``app_id`` that is already present in the registry."""


class AppNotInstalledError(KeyError, InstallRegistryError):
    """Raised when querying, updating, or uninstalling an ``app_id`` not in the registry."""


class ReapprovalRequiredError(PermissionError, InstallRegistryError):
    """Raised when applying an update whose capability diff requires user re-approval."""

    def __init__(self, plan: "UpdatePlan") -> None:
        caps = ", ".join(plan.reapproval_capabilities)
        super().__init__(
            f"update for {plan.app_id!r} requires re-approval for capabilities: {caps}"
        )
        self.plan = plan


def _get_path_lock(root_dir: Path) -> threading.RLock:
    key = str(root_dir.resolve(strict=False))
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _remove_readonly_and_retry(func: Any, path: str, _exc: BaseException) -> None:
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    func(path)


def _safe_rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_remove_readonly_and_retry)


def default_install_root_dir(
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Resolve the OS-appropriate default directory for the installed-app registry."""
    environ = env if env is not None else os.environ
    env_override = environ.get("LUVATRIX_INSTALL_ROOT", "").strip()
    if env_override:
        return Path(env_override).expanduser()

    plat = (platform_name if platform_name is not None else sys.platform).lower()
    home_dir = Path(home) if home is not None else Path.home()

    if plat in ("darwin", "macos"):
        return home_dir / "Library" / "Application Support" / "Luvatrix" / "installed"

    if plat.startswith("win"):
        local_appdata = environ.get("LOCALAPPDATA", "").strip()
        if local_appdata:
            return Path(local_appdata) / "Luvatrix" / "installed"
        appdata = environ.get("APPDATA", "").strip()
        if appdata:
            return Path(appdata) / "Luvatrix" / "installed"
        return home_dir / "AppData" / "Local" / "Luvatrix" / "installed"

    xdg_data_home = environ.get("XDG_DATA_HOME", "").strip()
    if xdg_data_home and Path(xdg_data_home).is_absolute():
        return Path(xdg_data_home) / "luvatrix" / "installed"
    return home_dir / ".local" / "share" / "luvatrix" / "installed"


@dataclass(frozen=True)
class InstalledAppRecord:
    """Persisted metadata for one installed Luvatrix app."""

    app_id: str
    version: str
    protocol_version: str
    content_hash: str
    mode: InstallMode
    source_path: str
    snapshot_dir: str | None
    provenance_path: str | None
    installed_at: str
    updated_at: str
    required_capabilities: tuple[str, ...]
    optional_capabilities: tuple[str, ...]
    runtime_kind: Literal["python_inproc", "process"]
    install_config: dict[str, Any]
    sandbox_config: dict[str, Any]
    bundle_path: str | None = None

    @property
    def effective_app_dir(self) -> Path:
        if self.mode == "snapshot" and self.snapshot_dir is not None:
            return Path(self.snapshot_dir)
        return Path(self.source_path)

    @property
    def all_capabilities(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.required_capabilities) | set(self.optional_capabilities)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "app_id": self.app_id,
            "version": self.version,
            "protocol_version": self.protocol_version,
            "content_hash": self.content_hash,
            "mode": self.mode,
            "source_path": self.source_path,
            "snapshot_dir": self.snapshot_dir,
            "provenance_path": self.provenance_path,
            "installed_at": self.installed_at,
            "updated_at": self.updated_at,
            "required_capabilities": list(self.required_capabilities),
            "optional_capabilities": list(self.optional_capabilities),
            "runtime_kind": self.runtime_kind,
            "install_config": dict(self.install_config),
            "sandbox_config": dict(self.sandbox_config),
            "bundle_path": self.bundle_path,
        }

    @classmethod
    def from_snapshot_record(
        cls,
        snapshot: SnapshotRecord,
        *,
        installed_at: str | None = None,
        updated_at: str | None = None,
        bundle_path: str | None = None,
    ) -> "InstalledAppRecord":
        ts = snapshot.installed_at
        return cls(
            app_id=snapshot.app_id,
            version=snapshot.version,
            protocol_version=snapshot.protocol_version,
            content_hash=snapshot.content_hash,
            mode=snapshot.mode,
            source_path=str(snapshot.source_path),
            snapshot_dir=str(snapshot.snapshot_dir) if snapshot.snapshot_dir is not None else None,
            provenance_path=(
                str(snapshot.provenance_path) if snapshot.provenance_path is not None else None
            ),
            installed_at=installed_at if installed_at is not None else ts,
            updated_at=updated_at if updated_at is not None else ts,
            required_capabilities=snapshot.required_capabilities,
            optional_capabilities=snapshot.optional_capabilities,
            runtime_kind=snapshot.runtime_kind,
            install_config=dict(snapshot.install_config),
            sandbox_config=dict(snapshot.sandbox_config),
            bundle_path=bundle_path,
        )

    @classmethod
    def from_dict(cls, app_id_key: str, raw: Any) -> "InstalledAppRecord":
        try:
            safe_key = sanitize_app_id(app_id_key)
        except InvalidAppIdError as exc:
            raise InstallRegistryError(f"invalid app_id key in registry: {app_id_key!r}") from exc
        if not isinstance(raw, dict):
            raise InstallRegistryError(f"invalid record object for app {safe_key!r}")

        raw_app_id = raw.get("app_id")
        if raw_app_id != safe_key:
            raise InstallRegistryError(
                f"record app_id {raw_app_id!r} does not match registry key {safe_key!r}"
            )

        version = _require_non_empty_str(raw.get("version"), f"{safe_key}.version")
        protocol_version = _require_non_empty_str(
            raw.get("protocol_version"), f"{safe_key}.protocol_version"
        )
        content_hash = raw.get("content_hash")
        if not is_valid_sha256_hex(content_hash):
            raise InstallRegistryError(f"invalid content_hash for {safe_key!r}: {content_hash!r}")

        mode = raw.get("mode")
        if mode not in ("snapshot", "editable"):
            raise InstallRegistryError(f"invalid install mode for {safe_key!r}: {mode!r}")

        source_path = _require_non_empty_str(raw.get("source_path"), f"{safe_key}.source_path")
        snapshot_dir = _require_optional_str(raw.get("snapshot_dir"), f"{safe_key}.snapshot_dir")
        if mode == "snapshot" and not snapshot_dir:
            raise InstallRegistryError(f"snapshot mode requires snapshot_dir for {safe_key!r}")
        if mode == "editable" and snapshot_dir is not None:
            raise InstallRegistryError(f"editable mode must not declare snapshot_dir for {safe_key!r}")

        provenance_path = _require_optional_str(
            raw.get("provenance_path"), f"{safe_key}.provenance_path"
        )
        if mode == "snapshot" and provenance_path is None and snapshot_dir is not None:
            provenance_path = str(Path(snapshot_dir) / INSTALL_METADATA_DIRNAME / INSTALL_METADATA_FILENAME)

        installed_at = _require_non_empty_str(raw.get("installed_at"), f"{safe_key}.installed_at")
        updated_at = _require_non_empty_str(raw.get("updated_at"), f"{safe_key}.updated_at")
        required_caps = _require_str_tuple(
            raw.get("required_capabilities"), f"{safe_key}.required_capabilities"
        )
        optional_caps = _require_str_tuple(
            raw.get("optional_capabilities"), f"{safe_key}.optional_capabilities"
        )
        runtime_kind = raw.get("runtime_kind")
        if runtime_kind not in ("python_inproc", "process"):
            raise InstallRegistryError(
                f"invalid runtime_kind for {safe_key!r}: {runtime_kind!r}"
            )
        install_config = _require_dict(raw.get("install_config"), f"{safe_key}.install_config")
        sandbox_config = _require_dict(raw.get("sandbox_config"), f"{safe_key}.sandbox_config")
        bundle_path = _require_optional_str(raw.get("bundle_path"), f"{safe_key}.bundle_path")

        return cls(
            app_id=safe_key,
            version=version,
            protocol_version=protocol_version,
            content_hash=str(content_hash),
            mode=mode,
            source_path=source_path,
            snapshot_dir=snapshot_dir,
            provenance_path=provenance_path,
            installed_at=installed_at,
            updated_at=updated_at,
            required_capabilities=required_caps,
            optional_capabilities=optional_caps,
            runtime_kind=runtime_kind,
            install_config=install_config,
            sandbox_config=sandbox_config,
            bundle_path=bundle_path,
        )


@dataclass(frozen=True)
class UpdatePlan:
    """Structured plan comparing an installed app against a candidate source directory."""

    app_id: str
    mode: InstallMode
    source_path: Path
    old_version: str
    new_version: str
    old_hash: str
    new_hash: str
    hash_changed: bool
    capability_diff: CapabilityUpdateDiff
    requires_reapproval: bool
    reapproval_capabilities: tuple[str, ...]

    @property
    def added_capabilities(self) -> tuple[str, ...]:
        return self.capability_diff.added

    @property
    def removed_capabilities(self) -> tuple[str, ...]:
        return self.capability_diff.removed

    @property
    def carried_over_capabilities(self) -> tuple[str, ...]:
        return self.capability_diff.carried_over_grants

    def to_dict(self) -> dict[str, Any]:
        return {
            "app_id": self.app_id,
            "mode": self.mode,
            "source_path": str(self.source_path),
            "old_version": self.old_version,
            "new_version": self.new_version,
            "old_hash": self.old_hash,
            "new_hash": self.new_hash,
            "hash_changed": self.hash_changed,
            "requires_reapproval": self.requires_reapproval,
            "reapproval_capabilities": list(self.reapproval_capabilities),
            "capability_diff": {
                "carried_over_grants": list(self.capability_diff.carried_over_grants),
                "carried_over_denials": list(self.capability_diff.carried_over_denials),
                "added": list(self.capability_diff.added),
                "removed": list(self.capability_diff.removed),
                "reverify_required": list(self.capability_diff.reverify_required),
                "escalated": list(self.capability_diff.escalated),
                "tier_increased": self.capability_diff.tier_increased,
            },
        }


@dataclass(frozen=True)
class UninstallResult:
    """Structured outcome returned by ``InstallRegistry.uninstall``."""

    app_id: str
    removed: bool
    mode: InstallMode | None
    removed_snapshot_dir: Path | None
    revoked_permissions: int
    purged_data_dir: Path | None
    source_path_preserved: Path | None


class InstallRegistry:
    """Atomic, fail-closed ``0o600`` JSON registry for installed Luvatrix apps."""

    def __init__(
        self,
        root_dir: str | Path | None = None,
        *,
        permission_store: PermissionStore | None = None,
        permission_store_path: str | Path | None = None,
        storage_service: AppStorageService | None = None,
        storage_base_dir: str | Path | None = None,
    ) -> None:
        custom_root = root_dir is not None
        self._root_dir = Path(root_dir) if root_dir is not None else default_install_root_dir()
        self._registry_path = self._root_dir / REGISTRY_FILENAME
        self._snapshots_root = self._root_dir / SNAPSHOTS_DIRNAME
        self._lock_path = self._root_dir / _LOCK_FILENAME
        self._thread_lock = _get_path_lock(self._root_dir)

        if permission_store is not None:
            self._permission_store = permission_store
        elif permission_store_path is not None:
            self._permission_store = PermissionStore(permission_store_path)
        elif custom_root:
            self._permission_store = PermissionStore(self._root_dir / "permissions.json")
        else:
            self._permission_store = PermissionStore(default_permissions_store_path())

        self._storage_service = storage_service
        if storage_base_dir is not None:
            self._storage_base_dir: Path | None = Path(storage_base_dir)
        elif storage_service is not None:
            self._storage_base_dir = storage_service.base_dir
        elif custom_root:
            self._storage_base_dir = self._root_dir / "data"
        else:
            self._storage_base_dir = default_storage_base_dir()

        self._records: dict[str, InstalledAppRecord] = {}
        self.reload()

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    @property
    def registry_path(self) -> Path:
        return self._registry_path

    @property
    def snapshots_root(self) -> Path:
        return self._snapshots_root

    @property
    def permission_store(self) -> PermissionStore:
        return self._permission_store

    @contextmanager
    def _exclusive_lock(self) -> Iterator[None]:
        with self._thread_lock:
            self._root_dir.mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                os.chmod(self._root_dir, 0o700)
            fd = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                if hasattr(os, "fchmod"):
                    os.fchmod(fd, 0o600)
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                try:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

    def _read_records_from_disk(self) -> dict[str, InstalledAppRecord]:
        if not self._registry_path.exists():
            return {}
        try:
            raw = json.loads(self._registry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InstallRegistryError(
                f"failed to load install registry {self._registry_path}: {exc}"
            ) from exc
        return _parse_registry_payload(raw)

    def _persist_atomic(self, records: Mapping[str, InstalledAppRecord]) -> None:
        self._root_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(self._root_dir, 0o700)
        payload = {
            "schema_version": REGISTRY_SCHEMA_VERSION,
            "apps": {app_id: records[app_id].to_dict() for app_id in sorted(records)},
        }
        fd, tmp_name = tempfile.mkstemp(
            dir=self._root_dir,
            prefix=".registry.",
            suffix=".tmp",
        )
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self._registry_path)
            if os.name == "posix":
                os.chmod(self._registry_path, 0o600)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def reload(self) -> None:
        """Reload registry state from disk, failing closed on corruption."""
        with self._thread_lock:
            self._records = self._read_records_from_disk()

    def get(self, app_id: str) -> InstalledAppRecord | None:
        """Return the ``InstalledAppRecord`` for ``app_id``, or ``None`` if not installed."""
        safe_id = sanitize_app_id(app_id)
        with self._thread_lock:
            self._records = self._read_records_from_disk()
            return self._records.get(safe_id)

    def list_installed(self) -> list[InstalledAppRecord]:
        """Return all installed apps sorted deterministically by ``app_id``."""
        with self._thread_lock:
            self._records = self._read_records_from_disk()
            return [self._records[app_id] for app_id in sorted(self._records)]

    def register_install(
        self,
        source_dir: str | Path,
        *,
        mode: InstallMode = "snapshot",
        editable: bool | None = None,
        app_id: str | None = None,
        bundle_path: str | Path | None = None,
        replace_existing: bool = False,
        granted_capabilities: Collection[str] | None = None,
        auto_grant_tier0: bool = True,
    ) -> InstalledAppRecord:
        """Install an app in pinned ``snapshot`` or live ``editable`` mode."""
        if editable is not None:
            resolved_mode: InstallMode = "editable" if editable else "snapshot"
            if mode != "snapshot" and mode != resolved_mode:
                raise ValueError(f"conflicting mode={mode!r} and editable={editable!r}")
            effective_mode: InstallMode = resolved_mode
        else:
            if mode not in ("snapshot", "editable"):
                raise ValueError(f"unsupported install mode: {mode!r}")
            effective_mode = mode

        with self._exclusive_lock():
            records = self._read_records_from_disk()
            self._permission_store.reload()

            _, manifest, _, _, _, _ = _validate_source_and_manifest(source_dir, app_id=app_id)
            target_app_id = sanitize_app_id(manifest.app_id)

            existing = records.get(target_app_id)
            if existing is not None and not replace_existing:
                raise AppAlreadyInstalledError(
                    f"app {target_app_id!r} is already installed; use apply_update or replace_existing=True"
                )

            if effective_mode == "snapshot":
                snap = create_pinned_snapshot(source_dir, self._snapshots_root, app_id=target_app_id)
            else:
                snap = create_editable_record(source_dir, app_id=target_app_id)

            record = InstalledAppRecord.from_snapshot_record(
                snap,
                bundle_path=str(Path(bundle_path)) if bundle_path is not None else None,
            )

            self._record_initial_grants(
                record,
                granted_capabilities=granted_capabilities,
                auto_grant_tier0=auto_grant_tier0,
            )

            candidate = dict(records)
            candidate[record.app_id] = record
            self._persist_atomic(candidate)
            self._records = candidate

            if (
                existing is not None
                and existing.mode == "snapshot"
                and existing.snapshot_dir is not None
                and existing.snapshot_dir != record.snapshot_dir
            ):
                self._remove_snapshot_dir_if_contained(
                    Path(existing.snapshot_dir),
                    source_path=Path(existing.source_path),
                )

            return record

    def plan_update(
        self,
        app_id: str,
        new_source_dir: str | Path | None = None,
        *,
        reverify_tier3: bool = True,
    ) -> UpdatePlan:
        """Compute the content-hash and capability diff for updating an installed app."""
        safe_id = sanitize_app_id(app_id)
        with self._thread_lock:
            records = self._read_records_from_disk()
            self._records = records
            existing = records.get(safe_id)
            if existing is None:
                raise AppNotInstalledError(f"app {safe_id!r} is not installed")
            self._permission_store.reload()
            return self._build_update_plan_unlocked(
                existing,
                new_source_dir=new_source_dir,
                reverify_tier3=reverify_tier3,
            )

    def apply_update(
        self,
        app_id: str,
        new_source_dir: str | Path | None = None,
        *,
        approved_capabilities: Collection[str] | None = None,
        deny_capabilities: Collection[str] | None = None,
        allow_reapproval_required: bool = False,
        auto_grant_tier0: bool = True,
        prune_old_snapshot: bool = True,
        reverify_tier3: bool = True,
        expected_new_hash: str | None = None,
    ) -> InstalledAppRecord:
        """Apply a validated update, carrying over unchanged grants and enforcing re-approval."""
        safe_id = sanitize_app_id(app_id)
        approved_set = {canonicalize_capability(cap) for cap in (approved_capabilities or ())}
        denied_set = {canonicalize_capability(cap) for cap in (deny_capabilities or ())}
        overlap = approved_set & denied_set
        if overlap:
            raise InstallRegistryError(
                f"capabilities cannot be both approved and denied: {', '.join(sorted(overlap))}"
            )

        with self._exclusive_lock():
            records = self._read_records_from_disk()
            existing = records.get(safe_id)
            if existing is None:
                raise AppNotInstalledError(f"app {safe_id!r} is not installed")
            self._permission_store.reload()

            plan = self._build_update_plan_unlocked(
                existing,
                new_source_dir=new_source_dir,
                reverify_tier3=reverify_tier3,
            )

            if expected_new_hash is not None and plan.new_hash != expected_new_hash:
                raise InstallRegistryError(
                    f"source content hash changed before apply_update: "
                    f"expected {expected_new_hash}, got {plan.new_hash}"
                )

            decided_caps = approved_set | denied_set
            undecided_reapproval = tuple(
                cap for cap in plan.reapproval_capabilities if cap not in decided_caps
            )
            if undecided_reapproval and not allow_reapproval_required:
                raise ReapprovalRequiredError(plan)

            if existing.mode == "snapshot":
                snap = create_pinned_snapshot(
                    plan.source_path,
                    self._snapshots_root,
                    app_id=existing.app_id,
                )
            else:
                snap = create_editable_record(plan.source_path, app_id=existing.app_id)

            if snap.content_hash != plan.new_hash:
                raise InstallRegistryError(
                    f"source content hash mutated during snapshot creation: "
                    f"planned {plan.new_hash}, captured {snap.content_hash}"
                )

            now_iso = _utc_now_iso()
            updated_record = InstalledAppRecord.from_snapshot_record(
                snap,
                installed_at=existing.installed_at,
                updated_at=now_iso,
                bundle_path=existing.bundle_path,
            )

            self._permission_store.apply_update(
                existing.app_id,
                updated_record.content_hash,
                updated_record.all_capabilities,
                previous_content_hash=existing.content_hash,
                reverify_tier3=reverify_tier3,
                prune_previous_hash=True,
            )

            if auto_grant_tier0:
                for cap in plan.capability_diff.added:
                    if cap not in denied_set and parse_capability(cap).tier == CapabilityTier.TIER_0:
                        self._permission_store.grant(
                            existing.app_id,
                            updated_record.content_hash,
                            cap,
                            source="update_auto_tier0",
                        )

            for cap in sorted(approved_set):
                self._permission_store.grant(
                    existing.app_id,
                    updated_record.content_hash,
                    cap,
                    source="update_approved",
                )
            for cap in sorted(denied_set):
                self._permission_store.deny(
                    existing.app_id,
                    updated_record.content_hash,
                    cap,
                    source="update_denied",
                )

            candidate = dict(records)
            candidate[existing.app_id] = updated_record
            self._persist_atomic(candidate)
            self._records = candidate

            if (
                prune_old_snapshot
                and existing.mode == "snapshot"
                and existing.snapshot_dir is not None
                and existing.snapshot_dir != updated_record.snapshot_dir
            ):
                self._remove_snapshot_dir_if_contained(
                    Path(existing.snapshot_dir),
                    source_path=Path(existing.source_path),
                )

            return updated_record

    def uninstall(
        self,
        app_id: str,
        *,
        purge_data: bool = False,
        missing_ok: bool = False,
    ) -> UninstallResult:
        """Remove an installed app's snapshot, registry entry, and permissions.

        NEVER deletes the user's source workspace (especially in ``editable`` mode).
        """
        safe_id = sanitize_app_id(app_id)
        with self._exclusive_lock():
            records = self._read_records_from_disk()
            existing = records.get(safe_id)
            if existing is None:
                if missing_ok:
                    return UninstallResult(
                        app_id=safe_id,
                        removed=False,
                        mode=None,
                        removed_snapshot_dir=None,
                        revoked_permissions=0,
                        purged_data_dir=None,
                        source_path_preserved=None,
                    )
                raise AppNotInstalledError(f"app {safe_id!r} is not installed")

            source_path = Path(existing.source_path)
            removed_snapshot_dir: Path | None = None

            if existing.mode == "snapshot":
                if not existing.snapshot_dir:
                    raise InstallRegistryError(
                        f"snapshot install record for {safe_id!r} is missing snapshot_dir"
                    )
                snap_path = Path(existing.snapshot_dir)
                self._assert_snapshot_path_contained(snap_path, source_path=source_path)
                removed_snapshot_dir = snap_path

            candidate = dict(records)
            del candidate[safe_id]
            self._persist_atomic(candidate)
            self._records = candidate

            if removed_snapshot_dir is not None:
                self._remove_snapshot_dir_if_contained(removed_snapshot_dir, source_path=source_path)

            self._permission_store.reload()
            revoked_count = self._permission_store.revoke(safe_id)

            purged_data_dir: Path | None = None
            if purge_data:
                purged_data_dir = self._purge_app_data(safe_id, source_path=source_path)

            return UninstallResult(
                app_id=safe_id,
                removed=True,
                mode=existing.mode,
                removed_snapshot_dir=removed_snapshot_dir,
                revoked_permissions=revoked_count,
                purged_data_dir=purged_data_dir,
                source_path_preserved=source_path,
            )

    def _record_initial_grants(
        self,
        record: InstalledAppRecord,
        *,
        granted_capabilities: Collection[str] | None,
        auto_grant_tier0: bool,
    ) -> None:
        if granted_capabilities is not None:
            for raw_cap in granted_capabilities:
                canonical = canonicalize_capability(raw_cap)
                self._permission_store.grant(
                    record.app_id,
                    record.content_hash,
                    canonical,
                    source="install",
                )
        elif auto_grant_tier0:
            for cap in record.all_capabilities:
                if parse_capability(cap).tier == CapabilityTier.TIER_0:
                    self._permission_store.grant(
                        record.app_id,
                        record.content_hash,
                        cap,
                        source="install_auto_tier0",
                    )

    def _build_update_plan_unlocked(
        self,
        existing: InstalledAppRecord,
        *,
        new_source_dir: str | Path | None,
        reverify_tier3: bool,
    ) -> UpdatePlan:
        candidate_dir = Path(new_source_dir) if new_source_dir is not None else Path(existing.source_path)
        source_root, manifest, new_version, new_hash, required_caps, optional_caps = (
            _validate_source_and_manifest(candidate_dir)
        )
        manifest_app_id = sanitize_app_id(manifest.app_id)
        if manifest_app_id != existing.app_id:
            raise InstallRegistryError(
                f"update app_id mismatch: installed {existing.app_id!r}, candidate declares {manifest_app_id!r}"
            )

        all_new_caps = tuple(sorted(set(required_caps) | set(optional_caps)))
        capability_diff = self._permission_store.diff_capabilities(
            existing.app_id,
            new_hash,
            all_new_caps,
            previous_content_hash=existing.content_hash,
            reverify_tier3=reverify_tier3,
        )

        added_requiring_approval = [
            cap
            for cap in capability_diff.added
            if parse_capability(cap).tier >= CapabilityTier.TIER_1
        ]
        reapproval_caps = tuple(
            sorted(set(added_requiring_approval) | set(capability_diff.reverify_required))
        )

        return UpdatePlan(
            app_id=existing.app_id,
            mode=existing.mode,
            source_path=source_root,
            old_version=existing.version,
            new_version=new_version,
            old_hash=existing.content_hash,
            new_hash=new_hash,
            hash_changed=(existing.content_hash != new_hash),
            capability_diff=capability_diff,
            requires_reapproval=bool(reapproval_caps),
            reapproval_capabilities=reapproval_caps,
        )

    def _assert_snapshot_path_contained(self, snapshot_dir: Path, *, source_path: Path) -> Path:
        if snapshot_dir.is_symlink():
            raise InstallRegistryError(
                f"refusing to delete symlink snapshot path outside snapshots root: {snapshot_dir}"
            )
        resolved_snaps = self._snapshots_root.resolve(strict=False)
        resolved_snap = snapshot_dir.resolve(strict=False)
        if not resolved_snap.is_relative_to(resolved_snaps) or resolved_snap == resolved_snaps:
            raise InstallRegistryError(
                f"refusing to delete snapshot path outside snapshots root: {snapshot_dir}"
            )
        resolved_source = source_path.resolve(strict=False)
        if resolved_source == resolved_snap or resolved_source.is_relative_to(resolved_snap):
            raise InstallRegistryError(
                f"refusing to delete path containing user source workspace: {snapshot_dir}"
            )
        return resolved_snap

    def _remove_snapshot_dir_if_contained(self, snapshot_dir: Path, *, source_path: Path) -> None:
        resolved_snap = self._assert_snapshot_path_contained(snapshot_dir, source_path=source_path)
        _safe_rmtree(resolved_snap)

        resolved_snaps = self._snapshots_root.resolve(strict=False)
        parent = resolved_snap.parent
        if (
            parent != resolved_snaps
            and parent.is_relative_to(resolved_snaps)
            and parent.exists()
            and not any(parent.iterdir())
        ):
            parent.rmdir()

    def _purge_app_data(self, app_id: str, *, source_path: Path) -> Path | None:
        if self._storage_service is not None:
            self._storage_service.close_app(app_id)
            data_root = self._storage_service.app_root(app_id)
            base_dir = self._storage_service.base_dir
        elif self._storage_base_dir is not None:
            base_dir = self._storage_base_dir
            data_root = base_dir.resolve(strict=False) / app_storage_dir_name(app_id)
        else:
            return None

        resolved_base = base_dir.resolve(strict=False)
        resolved_data = data_root.resolve(strict=False)
        if not resolved_data.is_relative_to(resolved_base) or resolved_data == resolved_base:
            raise InstallRegistryError(
                f"refusing to purge app data outside storage base: {data_root}"
            )
        resolved_source = source_path.resolve(strict=False)
        if resolved_source == resolved_data or resolved_source.is_relative_to(resolved_data):
            raise InstallRegistryError(
                f"refusing to purge data directory overlapping source workspace: {data_root}"
            )
        if resolved_data.exists():
            _safe_rmtree(resolved_data)
            return resolved_data
        return None


def _parse_registry_payload(raw: Any) -> dict[str, InstalledAppRecord]:
    if not isinstance(raw, dict):
        raise InstallRegistryError("install registry root must be a JSON object")
    schema_version = raw.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != REGISTRY_SCHEMA_VERSION:
        raise InstallRegistryError(
            f"unsupported install registry schema_version: {schema_version!r}"
        )
    apps_raw = raw.get("apps")
    if not isinstance(apps_raw, dict):
        raise InstallRegistryError("install registry 'apps' must be a JSON object")

    parsed: dict[str, InstalledAppRecord] = {}
    for app_id_key, entry_raw in apps_raw.items():
        if not isinstance(app_id_key, str):
            raise InstallRegistryError(f"invalid app_id key type: {type(app_id_key).__name__}")
        record = InstalledAppRecord.from_dict(app_id_key, entry_raw)
        parsed[record.app_id] = record
    return parsed


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InstallRegistryError(f"invalid or missing {field_name}: {value!r}")
    return value


def _require_optional_str(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise InstallRegistryError(f"invalid {field_name}: {value!r}")
    return value


def _require_str_tuple(value: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InstallRegistryError(f"{field_name} must be a list of strings")
    return tuple(value)


def _require_dict(value: Any, field_name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InstallRegistryError(f"{field_name} must be a JSON object")
    return dict(value)


__all__ = [
    "AppAlreadyInstalledError",
    "AppNotInstalledError",
    "InstallRegistry",
    "InstallRegistryError",
    "InstalledAppRecord",
    "REGISTRY_FILENAME",
    "REGISTRY_SCHEMA_VERSION",
    "ReapprovalRequiredError",
    "SNAPSHOTS_DIRNAME",
    "UninstallResult",
    "UpdatePlan",
    "default_install_root_dir",
]
