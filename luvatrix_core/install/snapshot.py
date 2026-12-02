"""Pinned SHA-256 app snapshots, provenance metadata, and editable workspace records.

Stdlib-only module with zero eager platform or torch imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import tomllib
from typing import Any, Literal

from luvatrix_core.core.app_storage import app_storage_dir_name, sanitize_app_id
from luvatrix_core.core.capability_policy import (
    DEFAULT_HASH_IGNORE_NAMES,
    SymlinkEscapeError,
    canonicalize_capability,
    compute_app_content_hash,
)

SNAPSHOT_SCHEMA_VERSION = 1
INSTALL_METADATA_FILENAME = "install.json"
INSTALL_METADATA_DIRNAME = ".luvatrix"
SNAPSHOT_IGNORE_NAMES: frozenset[str] = DEFAULT_HASH_IGNORE_NAMES | frozenset({".venv"})

InstallMode = Literal["snapshot", "editable"]

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


class SnapshotError(ValueError):
    """Raised when creating or reading an app snapshot fails validation."""


class SnapshotIntegrityError(SnapshotError):
    """Raised when a snapshot's recomputed SHA-256 or provenance fails verification."""


@dataclass(frozen=True)
class SnapshotVerificationResult:
    """Outcome of verifying a pinned snapshot directory against an expected SHA-256."""

    ok: bool
    snapshot_dir: Path
    expected_hash: str
    actual_hash: str | None = None
    reason: str | None = None

    def __bool__(self) -> bool:
        return self.ok


@dataclass(frozen=True)
class SnapshotRecord:
    """Provenance and metadata produced by ``create_pinned_snapshot`` or ``create_editable_record``."""

    app_id: str
    version: str
    protocol_version: str
    content_hash: str
    source_path: Path
    snapshot_dir: Path | None
    provenance_path: Path | None
    mode: InstallMode
    installed_at: str
    required_capabilities: tuple[str, ...]
    optional_capabilities: tuple[str, ...]
    runtime_kind: Literal["python_inproc", "process"]
    install_config: dict[str, Any]
    sandbox_config: dict[str, Any]
    entrypoint: str | None = None
    process_command: tuple[str, ...] = ()
    platform_support: tuple[str, ...] = ()

    @property
    def app_dir(self) -> Path:
        if self.mode == "snapshot" and self.snapshot_dir is not None:
            return self.snapshot_dir
        return self.source_path

    @property
    def all_capabilities(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.required_capabilities) | set(self.optional_capabilities)))

    def to_provenance_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "app_id": self.app_id,
            "version": self.version,
            "protocol_version": self.protocol_version,
            "content_hash": self.content_hash,
            "source_path": str(self.source_path),
            "mode": self.mode,
            "installed_at": self.installed_at,
            "capabilities": {
                "required": list(self.required_capabilities),
                "optional": list(self.optional_capabilities),
            },
            "runtime_kind": self.runtime_kind,
            "entrypoint": self.entrypoint,
            "process_command": list(self.process_command),
            "platform_support": list(self.platform_support),
            "install_config": dict(self.install_config),
            "sandbox_config": dict(self.sandbox_config),
        }


def is_valid_sha256_hex(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA256_HEX_RE.fullmatch(value))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _chmod_private(path: Path, mode: int) -> None:
    if os.name == "posix":
        os.chmod(path, mode)


def _remove_readonly_and_retry(func: Any, path: str, _exc: BaseException) -> None:
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    func(path)


def _safe_rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_remove_readonly_and_retry)


def _load_manifest_and_version(source_root: Path) -> tuple[Any, str]:
    """Validate ``app.toml`` lazily without importing torch or platform packages."""
    from luvatrix.app import load_app_manifest

    manifest = load_app_manifest(source_root)
    manifest_path = source_root / "app.toml"
    with manifest_path.open("rb") as handle:
        raw = tomllib.load(handle)

    version_raw = raw.get("version")
    if version_raw is None and isinstance(raw.get("install"), dict):
        version_raw = raw["install"].get("version")

    if version_raw is None:
        version = "0.0.0"
    elif isinstance(version_raw, str) and version_raw.strip():
        version = version_raw.strip()
    else:
        raise SnapshotError("manifest version must be a non-empty string if provided")
    return manifest, version


def _serialize_install_config(config: Any) -> dict[str, Any]:
    return {
        "display_name": config.display_name,
        "bundle_id": config.bundle_id,
        "icon": config.icon,
        "categories": list(config.categories),
        "url_schemes": list(config.url_schemes),
        "background_agent": bool(config.background_agent),
        "titlebar_style": str(config.titlebar_style),
        "editable": bool(config.editable),
        "assets": list(config.assets),
    }


def _serialize_sandbox_config(config: Any) -> dict[str, Any]:
    return {
        "enabled": bool(config.enabled),
        "profile": str(config.profile),
        "allow_read": list(config.allow_read),
        "allow_write": list(config.allow_write),
        "allow_env": list(config.allow_env),
        "allow_network": bool(config.allow_network),
        "allow_subprocess_exec": bool(config.allow_subprocess_exec),
    }


def _dedupe_canonical_capabilities(capabilities: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    ordered: list[str] = []
    for raw_cap in capabilities:
        canonical = canonicalize_capability(raw_cap)
        if canonical not in seen:
            seen.add(canonical)
            ordered.append(canonical)
    return tuple(ordered)


def _validate_source_and_manifest(
    source_dir: str | Path,
    *,
    app_id: str | None = None,
) -> tuple[Path, Any, str, str, tuple[str, ...], tuple[str, ...]]:
    source_path = Path(source_dir)
    if not source_path.exists():
        raise FileNotFoundError(f"app source directory not found: {source_path}")
    if not source_path.is_dir():
        raise NotADirectoryError(f"app source path is not a directory: {source_path}")

    source_root = source_path.resolve(strict=True)
    manifest, version = _load_manifest_and_version(source_root)
    safe_manifest_id = sanitize_app_id(manifest.app_id)

    if app_id is not None:
        safe_expected_id = sanitize_app_id(app_id)
        if safe_expected_id != safe_manifest_id:
            raise SnapshotError(
                f"app_id mismatch: expected {safe_expected_id!r}, manifest declares {safe_manifest_id!r}"
            )

    required_caps = _dedupe_canonical_capabilities(manifest.required_capabilities)
    optional_caps = _dedupe_canonical_capabilities(manifest.optional_capabilities)
    content_hash = compute_app_content_hash(source_root, ignore_names=SNAPSHOT_IGNORE_NAMES)
    return source_root, manifest, version, content_hash, required_caps, optional_caps


def _copy_clean_tree(source_root: Path, work_root: Path) -> None:
    """Copy clean files from ``source_root`` into ``work_root`` with symlink/special-file guards."""
    pending_symlinks: list[tuple[Path, Path]] = []

    def _walk(src_dir: Path, dst_dir: Path) -> None:
        with os.scandir(src_dir) as it:
            entries = sorted(it, key=lambda entry: entry.name)
        for entry in entries:
            if entry.name in SNAPSHOT_IGNORE_NAMES:
                continue
            src_entry = Path(entry.path)
            rel_posix = src_entry.relative_to(source_root).as_posix()
            dst_entry = dst_dir / entry.name
            lst = os.lstat(entry.path)
            mode = lst.st_mode

            if stat.S_ISLNK(mode):
                resolved = src_entry.resolve(strict=False)
                if not resolved.is_relative_to(source_root):
                    raise SymlinkEscapeError(f"symlink escapes app root: {rel_posix} -> {resolved}")
                if not resolved.exists():
                    raise ValueError(f"broken symlink in app directory: {rel_posix}")
                rel_target = resolved.relative_to(source_root)
                pending_symlinks.append((dst_entry, work_root / rel_target))
            elif stat.S_ISDIR(mode):
                dst_entry.mkdir(parents=True, exist_ok=True)
                if os.name == "posix":
                    os.chmod(dst_entry, stat.S_IMODE(mode) | 0o700)
                _walk(src_entry, dst_entry)
            elif stat.S_ISREG(mode):
                shutil.copy2(src_entry, dst_entry, follow_symlinks=False)
            else:
                raise ValueError(f"unsupported special file in app directory: {rel_posix}")

    _walk(source_root, work_root)

    for link_path, target_path in pending_symlinks:
        rel_link_target = os.path.relpath(target_path, link_path.parent)
        os.symlink(rel_link_target, link_path)


def _write_json_atomic(path: Path, payload: dict[str, Any], *, prefix: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=".tmp")
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        _chmod_private(path, 0o600)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def read_install_provenance(provenance_path: str | Path) -> dict[str, Any]:
    """Read and validate an ``install.json`` provenance file (fail-closed)."""
    path = Path(provenance_path)
    if not path.is_file():
        raise SnapshotIntegrityError(f"install provenance file not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SnapshotIntegrityError(f"corrupt install provenance {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise SnapshotIntegrityError(f"install provenance root must be an object: {path}")
    if raw.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
        raise SnapshotIntegrityError(
            f"unsupported install provenance schema_version: {raw.get('schema_version')!r}"
        )
    if not is_valid_sha256_hex(raw.get("content_hash")):
        raise SnapshotIntegrityError(f"invalid content_hash in install provenance: {path}")
    if raw.get("mode") not in ("snapshot", "editable"):
        raise SnapshotIntegrityError(f"invalid mode in install provenance: {raw.get('mode')!r}")
    return raw


def verify_snapshot_integrity(
    snapshot_dir: str | Path,
    expected_hash: str,
    *,
    require_provenance: bool = False,
) -> SnapshotVerificationResult:
    """Verify that ``snapshot_dir`` matches ``expected_hash`` with no post-install tampering."""
    snap_path = Path(snapshot_dir)
    if not is_valid_sha256_hex(expected_hash):
        return SnapshotVerificationResult(
            ok=False,
            snapshot_dir=snap_path,
            expected_hash=str(expected_hash),
            actual_hash=None,
            reason="expected_hash must be a 64-character lowercase SHA-256 hex digest",
        )
    if not snap_path.exists():
        return SnapshotVerificationResult(
            ok=False,
            snapshot_dir=snap_path,
            expected_hash=expected_hash,
            actual_hash=None,
            reason=f"snapshot directory not found: {snap_path}",
        )
    if snap_path.is_symlink() or not snap_path.is_dir():
        return SnapshotVerificationResult(
            ok=False,
            snapshot_dir=snap_path,
            expected_hash=expected_hash,
            actual_hash=None,
            reason=f"snapshot path is not a real directory: {snap_path}",
        )

    provenance_path = snap_path / INSTALL_METADATA_DIRNAME / INSTALL_METADATA_FILENAME
    if provenance_path.exists() or provenance_path.is_symlink():
        if provenance_path.is_symlink():
            return SnapshotVerificationResult(
                ok=False,
                snapshot_dir=snap_path,
                expected_hash=expected_hash,
                actual_hash=None,
                reason="install provenance file must not be a symlink",
            )
        try:
            prov = read_install_provenance(provenance_path)
        except SnapshotIntegrityError as exc:
            return SnapshotVerificationResult(
                ok=False,
                snapshot_dir=snap_path,
                expected_hash=expected_hash,
                actual_hash=None,
                reason=str(exc),
            )
        if not hmac.compare_digest(str(prov.get("content_hash", "")), expected_hash):
            return SnapshotVerificationResult(
                ok=False,
                snapshot_dir=snap_path,
                expected_hash=expected_hash,
                actual_hash=None,
                reason="install.json provenance content_hash does not match expected_hash",
            )
    elif require_provenance:
        return SnapshotVerificationResult(
            ok=False,
            snapshot_dir=snap_path,
            expected_hash=expected_hash,
            actual_hash=None,
            reason=f"missing install provenance file: {provenance_path}",
        )

    try:
        actual_hash = compute_app_content_hash(snap_path, ignore_names=DEFAULT_HASH_IGNORE_NAMES)
    except (SymlinkEscapeError, ValueError, OSError) as exc:
        return SnapshotVerificationResult(
            ok=False,
            snapshot_dir=snap_path,
            expected_hash=expected_hash,
            actual_hash=None,
            reason=str(exc),
        )

    if not hmac.compare_digest(actual_hash, expected_hash):
        return SnapshotVerificationResult(
            ok=False,
            snapshot_dir=snap_path,
            expected_hash=expected_hash,
            actual_hash=actual_hash,
            reason=f"snapshot hash mismatch: expected {expected_hash}, got {actual_hash}",
        )

    return SnapshotVerificationResult(
        ok=True,
        snapshot_dir=snap_path,
        expected_hash=expected_hash,
        actual_hash=actual_hash,
        reason=None,
    )


def create_pinned_snapshot(
    source_dir: str | Path,
    snapshots_root: str | Path,
    *,
    app_id: str | None = None,
) -> SnapshotRecord:
    """Create an atomic, SHA-256-verified pinned snapshot of ``source_dir``.

    Copies clean app files (excluding ``.git``, ``__pycache__``, ``.luvatrix``,
    ``.venv``) into ``<snapshots_root>/<app_dir_name>/<content_hash>/``, writes
    atomic ``0o600`` ``.luvatrix/install.json`` provenance, and verifies the
    recomputed SHA-256 matches ``content_hash``.
    """
    source_root, manifest, version, content_hash, required_caps, optional_caps = (
        _validate_source_and_manifest(source_dir, app_id=app_id)
    )

    canonical_snaps_root = Path(snapshots_root).resolve(strict=False)
    app_dir_name = app_storage_dir_name(manifest.app_id)
    app_snaps_dir = canonical_snaps_root / app_dir_name
    dest_dir = app_snaps_dir / content_hash
    resolved_dest = dest_dir.resolve(strict=False)
    if not resolved_dest.is_relative_to(canonical_snaps_root) or resolved_dest == canonical_snaps_root:
        raise SnapshotError(f"resolved snapshot destination escapes snapshots_root: {dest_dir}")

    app_snaps_dir.mkdir(parents=True, exist_ok=True)
    _chmod_private(app_snaps_dir, 0o700)

    installed_at = _utc_now_iso()
    record = SnapshotRecord(
        app_id=manifest.app_id,
        version=version,
        protocol_version=manifest.protocol_version,
        content_hash=content_hash,
        source_path=source_root,
        snapshot_dir=dest_dir,
        provenance_path=dest_dir / INSTALL_METADATA_DIRNAME / INSTALL_METADATA_FILENAME,
        mode="snapshot",
        installed_at=installed_at,
        required_capabilities=required_caps,
        optional_capabilities=optional_caps,
        runtime_kind=manifest.runtime_kind,
        install_config=_serialize_install_config(manifest.install),
        sandbox_config=_serialize_sandbox_config(manifest.sandbox),
        entrypoint=manifest.entrypoint,
        process_command=tuple(manifest.process_command),
        platform_support=tuple(manifest.platform_support),
    )

    work_dir = Path(
        tempfile.mkdtemp(
            prefix=f".{content_hash[:12]}-",
            suffix=".tmp",
            dir=app_snaps_dir,
        )
    )
    backup_dir: Path | None = None
    try:
        _chmod_private(work_dir, 0o700)
        _copy_clean_tree(source_root, work_dir)
        staged_prov_path = work_dir / INSTALL_METADATA_DIRNAME / INSTALL_METADATA_FILENAME
        _write_json_atomic(staged_prov_path, record.to_provenance_dict(), prefix=".install.")

        staged_check = verify_snapshot_integrity(
            work_dir,
            content_hash,
            require_provenance=True,
        )
        if not staged_check.ok:
            raise SnapshotIntegrityError(
                staged_check.reason or "staged snapshot failed SHA-256 verification"
            )

        if dest_dir.exists():
            backup_dir = Path(
                tempfile.mkdtemp(
                    prefix=f".{content_hash[:12]}-old-",
                    suffix=".tmp",
                    dir=app_snaps_dir,
                )
            )
            backup_target = backup_dir / "prev"
            os.rename(dest_dir, backup_target)
            try:
                os.rename(work_dir, dest_dir)
            except OSError:
                if not dest_dir.exists() and backup_target.exists():
                    os.rename(backup_target, dest_dir)
                raise
            _safe_rmtree(backup_dir)
            backup_dir = None
        else:
            os.rename(work_dir, dest_dir)
    finally:
        if work_dir.exists():
            _safe_rmtree(work_dir)
        if backup_dir is not None and backup_dir.exists():
            _safe_rmtree(backup_dir)

    final_check = verify_snapshot_integrity(dest_dir, content_hash, require_provenance=True)
    if not final_check.ok:
        raise SnapshotIntegrityError(
            final_check.reason or "installed snapshot failed post-promotion SHA-256 verification"
        )
    return record


def create_editable_record(
    source_dir: str | Path,
    *,
    app_id: str | None = None,
) -> SnapshotRecord:
    """Create an ``--editable`` install record pointing directly at ``source_dir``.

    Validates ``app.toml`` and computes the initial SHA-256 content hash without
    copying or mutating any files in ``source_dir``.
    """
    source_root, manifest, version, content_hash, required_caps, optional_caps = (
        _validate_source_and_manifest(source_dir, app_id=app_id)
    )
    return SnapshotRecord(
        app_id=manifest.app_id,
        version=version,
        protocol_version=manifest.protocol_version,
        content_hash=content_hash,
        source_path=source_root,
        snapshot_dir=None,
        provenance_path=None,
        mode="editable",
        installed_at=_utc_now_iso(),
        required_capabilities=required_caps,
        optional_capabilities=optional_caps,
        runtime_kind=manifest.runtime_kind,
        install_config=_serialize_install_config(manifest.install),
        sandbox_config=_serialize_sandbox_config(manifest.sandbox),
        entrypoint=manifest.entrypoint,
        process_command=tuple(manifest.process_command),
        platform_support=tuple(manifest.platform_support),
    )


__all__ = [
    "INSTALL_METADATA_DIRNAME",
    "INSTALL_METADATA_FILENAME",
    "InstallMode",
    "SNAPSHOT_IGNORE_NAMES",
    "SNAPSHOT_SCHEMA_VERSION",
    "SnapshotError",
    "SnapshotIntegrityError",
    "SnapshotRecord",
    "SnapshotVerificationResult",
    "create_editable_record",
    "create_pinned_snapshot",
    "is_valid_sha256_hex",
    "read_install_provenance",
    "verify_snapshot_integrity",
]
