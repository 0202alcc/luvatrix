"""Pruned, torch-free host Luvatrix runtime sync and verification for standalone exports.

Stdlib-only module with zero eager ``torch`` or platform imports.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Any

RUNTIME_MANIFEST_FILENAME = "runtime-manifest.json"
RUNTIME_MANIFEST_SCHEMA_VERSION = 1

DEFAULT_RUNTIME_PAYLOAD_ITEMS: tuple[str, ...] = (
    "luvatrix",
    "luvatrix_core",
    "luvatrix_ui",
    "luvatrix_plot",
    "main.py",
    "pyproject.toml",
)
REQUIRED_RUNTIME_PAYLOAD_ITEMS: tuple[str, ...] = (
    "luvatrix",
    "luvatrix_core",
    "main.py",
)

FORBIDDEN_DIR_NAMES: frozenset[str] = frozenset(
    {
        "torch",
        "torchvision",
        "torchaudio",
        "tests",
        "examples",
        ".git",
        ".venv",
        "__pycache__",
        "docs",
        "tools",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".luvatrix",
    }
)

FORBIDDEN_FILE_NAMES: frozenset[str] = frozenset(
    {
        ".DS_Store",
        "torch.py",
        "torchvision.py",
        "torchaudio.py",
    }
)

FORBIDDEN_FILE_SUFFIXES: tuple[str, ...] = (".pyc", ".pyo")

FORBIDDEN_TORCH_PREFIXES: tuple[str, ...] = (
    "torch-",
    "torch_",
    "torchvision-",
    "torchvision_",
    "torchaudio-",
    "torchaudio_",
    "libtorch",
)

FORBIDDEN_RELATIVE_PREFIXES: tuple[str, ...] = (
    "luvatrix_core/platform/ios",
    "luvatrix_core/platform/android",
    "luvatrix_core/templates/native/ios",
    "luvatrix_core/templates/native/android",
)

_CHUNK_BYTES = 65_536


class PackageSyncError(ValueError):
    """Base error for pruned host runtime sync failures."""


class PrunedRuntimeVerificationError(PackageSyncError):
    """Raised when a target runtime directory contains forbidden bloat or fails verification."""

    def __init__(self, message: str, *, violations: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.violations = tuple(sorted(set(violations)))


@dataclass(frozen=True)
class RuntimeManifest:
    """Deterministic manifest describing a verified, pruned, torch-free runtime directory."""

    schema_version: int
    torch_free: bool
    file_count: int
    total_bytes: int
    files: dict[str, str]
    manifest_path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "torch_free": bool(self.torch_free),
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
            "files": {rel: self.files[rel] for rel in sorted(self.files)},
        }


@dataclass(frozen=True)
class StageRuntimeResult:
    """Outcome of ``stage_pruned_runtime``."""

    runtime_dir: Path
    source_root: Path
    manifest: RuntimeManifest
    manifest_path: Path | None
    excluded_entries: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "runtime_dir": str(self.runtime_dir),
            "manifest_path": str(self.manifest_path) if self.manifest_path is not None else None,
            "torch_free": self.manifest.torch_free,
            "file_count": self.manifest.file_count,
            "total_bytes": self.manifest.total_bytes,
            "excluded_count": len(self.excluded_entries),
        }


def _remove_readonly_and_retry(func: Any, path: str, _exc: BaseException) -> None:
    if os.path.exists(path):
        os.chmod(path, 0o700)
    func(path)


def _safe_rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_remove_readonly_and_retry)


def _is_forbidden_entry(rel_posix: str, name: str, *, is_dir: bool) -> bool:
    if name in FORBIDDEN_DIR_NAMES:
        return True
    lower_name = name.lower()
    if lower_name.startswith(FORBIDDEN_TORCH_PREFIXES):
        return True
    if not is_dir:
        if name in FORBIDDEN_FILE_NAMES:
            return True
        if lower_name.endswith(FORBIDDEN_FILE_SUFFIXES):
            return True
    for prefix in FORBIDDEN_RELATIVE_PREFIXES:
        if rel_posix == prefix or rel_posix.startswith(prefix + "/"):
            return True
    return False


def _sha256_file(path: Path) -> tuple[str, int]:
    hasher = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            hasher.update(chunk)
    return hasher.hexdigest(), total


def _write_json_atomic(path: Path, payload: dict[str, Any], *, prefix: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=".tmp")
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def detect_host_runtime_source() -> Path:
    """Locate the host Luvatrix runtime source tree containing ``luvatrix_core`` and ``main.py``."""
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "luvatrix_core").is_dir() and (candidate / "main.py").is_file():
        return candidate
    raise PackageSyncError(
        f"unable to locate Luvatrix host runtime source root from {Path(__file__).resolve()}"
    )


def verify_pruned_runtime(
    runtime_dir: str | Path,
    *,
    write_manifest: bool = True,
    manifest_filename: str = RUNTIME_MANIFEST_FILENAME,
    require_core_files: bool = False,
) -> RuntimeManifest:
    """Verify zero forbidden bloat exists in ``runtime_dir`` and emit deterministic ``runtime-manifest.json``."""
    target = Path(runtime_dir)
    if target.is_symlink():
        raise PackageSyncError(f"runtime directory must not be a symlink: {target}")
    if not target.exists():
        raise FileNotFoundError(f"runtime directory not found: {target}")
    if not target.is_dir():
        raise NotADirectoryError(f"runtime path is not a directory: {target}")

    resolved_root = target.resolve(strict=True)
    violations: list[str] = []
    files: dict[str, str] = {}
    total_bytes = 0

    def _walk(current: Path) -> None:
        nonlocal total_bytes
        with os.scandir(current) as it:
            entries = sorted(it, key=lambda entry: entry.name)
        for entry in entries:
            entry_path = Path(entry.path)
            rel_posix = entry_path.relative_to(resolved_root).as_posix()
            if rel_posix == manifest_filename:
                continue

            lst = os.lstat(entry.path)
            mode = lst.st_mode

            if stat.S_ISLNK(mode):
                resolved = entry_path.resolve(strict=False)
                if not resolved.is_relative_to(resolved_root):
                    raise PackageSyncError(
                        f"symlink in runtime directory escapes runtime root: {rel_posix} -> {resolved}"
                    )
                raise PackageSyncError(
                    f"symlinks are not permitted in pruned standalone runtime: {rel_posix}"
                )

            if stat.S_ISDIR(mode):
                if _is_forbidden_entry(rel_posix, entry.name, is_dir=True):
                    violations.append(rel_posix)
                    continue
                _walk(entry_path)
            elif stat.S_ISREG(mode):
                if _is_forbidden_entry(rel_posix, entry.name, is_dir=False):
                    violations.append(rel_posix)
                    continue
                digest, size = _sha256_file(entry_path)
                files[rel_posix] = digest
                total_bytes += size
            else:
                raise PackageSyncError(
                    f"unsupported special file in pruned standalone runtime: {rel_posix}"
                )

    _walk(resolved_root)

    if violations:
        ordered = sorted(set(violations))
        preview = ", ".join(ordered[:10])
        suffix = f" (+{len(ordered) - 10} more)" if len(ordered) > 10 else ""
        raise PrunedRuntimeVerificationError(
            f"pruned runtime contains forbidden bloat entries: {preview}{suffix}",
            violations=ordered,
        )

    if require_core_files:
        if "main.py" not in files:
            raise PrunedRuntimeVerificationError("pruned runtime is missing required 'main.py'")
        if not any(rel.startswith("luvatrix_core/") for rel in files):
            raise PrunedRuntimeVerificationError("pruned runtime is missing required 'luvatrix_core/' package")
        if not any(rel.startswith("luvatrix/") for rel in files):
            raise PrunedRuntimeVerificationError("pruned runtime is missing required 'luvatrix/' package")

    ordered_files = {rel: files[rel] for rel in sorted(files)}
    manifest_path = resolved_root / manifest_filename if write_manifest else None
    manifest = RuntimeManifest(
        schema_version=RUNTIME_MANIFEST_SCHEMA_VERSION,
        torch_free=True,
        file_count=len(ordered_files),
        total_bytes=total_bytes,
        files=ordered_files,
        manifest_path=manifest_path,
    )

    if write_manifest and manifest_path is not None:
        _write_json_atomic(manifest_path, manifest.to_dict(), prefix=".runtime-manifest.")

    return manifest


def _copy_pruned_item(
    source_root: Path,
    src_item: Path,
    dst_root: Path,
    excluded: list[str],
) -> None:
    rel_posix = src_item.relative_to(source_root).as_posix()
    lst = os.lstat(src_item)
    mode = lst.st_mode

    if stat.S_ISLNK(mode):
        resolved = src_item.resolve(strict=False)
        if not resolved.is_relative_to(source_root):
            raise PackageSyncError(f"symlink escapes host runtime source root: {rel_posix} -> {resolved}")
        excluded.append(rel_posix)
        return

    if stat.S_ISDIR(mode):
        if _is_forbidden_entry(rel_posix, src_item.name, is_dir=True):
            excluded.append(rel_posix)
            return
        dst_dir = dst_root / rel_posix
        dst_dir.mkdir(parents=True, exist_ok=True)
        with os.scandir(src_item) as it:
            entries = sorted(it, key=lambda entry: entry.name)
        for entry in entries:
            _copy_pruned_item(source_root, Path(entry.path), dst_root, excluded)
    elif stat.S_ISREG(mode):
        if _is_forbidden_entry(rel_posix, src_item.name, is_dir=False):
            excluded.append(rel_posix)
            return
        dst_file = dst_root / rel_posix
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_item, dst_file, follow_symlinks=False)
    else:
        raise PackageSyncError(f"unsupported special file in host runtime source: {rel_posix}")


def stage_pruned_runtime(
    target_runtime_dir: str | Path,
    *,
    source_root: str | Path | None = None,
    payload_items: Sequence[str] | None = None,
    overwrite: bool = True,
    write_manifest: bool = True,
) -> StageRuntimeResult:
    """Copy a pruned, torch-free host Luvatrix runtime into ``target_runtime_dir`` atomically."""
    src_root = (
        Path(source_root).resolve(strict=True)
        if source_root is not None
        else detect_host_runtime_source()
    )
    if not src_root.is_dir():
        raise NotADirectoryError(f"host runtime source root is not a directory: {src_root}")

    for req in REQUIRED_RUNTIME_PAYLOAD_ITEMS:
        if not (src_root / req).exists():
            raise PackageSyncError(f"host runtime source root is missing required {req!r}: {src_root}")

    items = tuple(payload_items) if payload_items is not None else DEFAULT_RUNTIME_PAYLOAD_ITEMS
    for item in items:
        if not isinstance(item, str) or not item or "/" in item or "\\" in item or item in (".", ".."):
            raise PackageSyncError(f"invalid runtime payload item name: {item!r}")

    target_dir = Path(target_runtime_dir)
    if target_dir.is_symlink():
        raise PackageSyncError(f"target runtime directory must not be a symlink: {target_dir}")
    if target_dir.exists():
        if not target_dir.is_dir():
            raise PackageSyncError(f"target runtime path exists and is not a directory: {target_dir}")
        if not overwrite:
            raise PackageSyncError(f"target runtime directory already exists: {target_dir}")

    target_dir.parent.mkdir(parents=True, exist_ok=True)
    work_dir = Path(
        tempfile.mkdtemp(prefix=".luvatrix-runtime-", suffix=".tmp", dir=target_dir.parent)
    )
    backup_dir: Path | None = None
    excluded: list[str] = []

    try:
        for item_name in items:
            src_item = src_root / item_name
            if not src_item.exists():
                continue
            _copy_pruned_item(src_root, src_item, work_dir, excluded)

        # Record top-level forbidden items present in source_root as excluded metadata.
        with os.scandir(src_root) as it:
            for entry in sorted(it, key=lambda e: e.name):
                if entry.name not in items and entry.name in FORBIDDEN_DIR_NAMES:
                    excluded.append(entry.name)

        verify_pruned_runtime(
            work_dir,
            write_manifest=write_manifest,
            require_core_files=True,
        )

        if target_dir.exists():
            backup_dir = Path(
                tempfile.mkdtemp(prefix=".luvatrix-runtime-old-", suffix=".tmp", dir=target_dir.parent)
            )
            backup_target = backup_dir / "prev"
            os.rename(target_dir, backup_target)
            try:
                os.rename(work_dir, target_dir)
            except OSError:
                if not target_dir.exists() and backup_target.exists():
                    os.rename(backup_target, target_dir)
                raise
            _safe_rmtree(backup_dir)
            backup_dir = None
        else:
            os.rename(work_dir, target_dir)
    finally:
        if work_dir.exists():
            _safe_rmtree(work_dir)
        if backup_dir is not None and backup_dir.exists():
            _safe_rmtree(backup_dir)

    final_manifest_path = target_dir / RUNTIME_MANIFEST_FILENAME if write_manifest else None
    final_manifest = verify_pruned_runtime(
        target_dir,
        write_manifest=False,
        require_core_files=True,
    )
    final_manifest_with_path = RuntimeManifest(
        schema_version=final_manifest.schema_version,
        torch_free=final_manifest.torch_free,
        file_count=final_manifest.file_count,
        total_bytes=final_manifest.total_bytes,
        files=final_manifest.files,
        manifest_path=final_manifest_path,
    )

    return StageRuntimeResult(
        runtime_dir=target_dir,
        source_root=src_root,
        manifest=final_manifest_with_path,
        manifest_path=final_manifest_path,
        excluded_entries=tuple(sorted(set(excluded))),
    )


__all__ = [
    "DEFAULT_RUNTIME_PAYLOAD_ITEMS",
    "FORBIDDEN_DIR_NAMES",
    "FORBIDDEN_FILE_NAMES",
    "FORBIDDEN_FILE_SUFFIXES",
    "FORBIDDEN_RELATIVE_PREFIXES",
    "FORBIDDEN_TORCH_PREFIXES",
    "REQUIRED_RUNTIME_PAYLOAD_ITEMS",
    "RUNTIME_MANIFEST_FILENAME",
    "RUNTIME_MANIFEST_SCHEMA_VERSION",
    "PackageSyncError",
    "PrunedRuntimeVerificationError",
    "RuntimeManifest",
    "StageRuntimeResult",
    "detect_host_runtime_source",
    "stage_pruned_runtime",
    "verify_pruned_runtime",
]
