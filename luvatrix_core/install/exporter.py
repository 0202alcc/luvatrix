"""Standalone relocatable ``.app`` bundle exporter and ``.lvx`` archive export router.

Stdlib-only module with lazy internal imports and zero eager ``torch`` or platform imports.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from luvatrix_core.install.signing import CleanEnvVerificationResult, CodesignOptions

from luvatrix_core.install.lvx_archive import (
    LvxPackResult,
    LvxSigner,
    pack_lvx,
)
from luvatrix_core.install.macos_bundle import (
    DEFAULT_EXECUTABLE_NAME,
    DEFAULT_ICON_FILENAME,
    MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME,
    build_info_plist,
    resolve_macos_bundle_extra_args,
    serialize_info_plist,
    write_app_icon_icns,
)
from luvatrix_core.install.package_sync import (
    RUNTIME_MANIFEST_FILENAME,
    RuntimeManifest,
    stage_pruned_runtime,
    verify_pruned_runtime,
)
from luvatrix_core.install.snapshot import (
    INSTALL_METADATA_DIRNAME,
    create_pinned_snapshot,
    verify_snapshot_integrity,
)

ExportFormat = Literal["app", "lvx"]
STANDALONE_LAUNCHER_SCHEMA_VERSION = 1
STANDALONE_APP_RELPATH = "app"
STANDALONE_RUNTIME_RELPATH = "runtime"
STANDALONE_RUNTIME_ENTRYPOINT_RELPATH = "runtime/main.py"
STANDALONE_RUNTIME_MANIFEST_RELPATH = f"runtime/{RUNTIME_MANIFEST_FILENAME}"

CodesignHook = Callable[[Path, dict[str, Any]], Any]
PostExportHook = Callable[["StandaloneExportResult"], Any]


class StandaloneExportError(ValueError):
    """Raised when standalone bundle export configuration or target validation fails."""


@dataclass(frozen=True)
class StandaloneExportOptions:
    """Configuration options and extension hooks for ``export_standalone_app``."""

    runtime_source_root: Path | None = None
    display_name: str | None = None
    bundle_identifier: str | None = None
    version: str | None = None
    executable_name: str = DEFAULT_EXECUTABLE_NAME
    icon_filename: str = DEFAULT_ICON_FILENAME
    sandbox_required: bool = True
    extra_args: tuple[str, ...] = ()
    overwrite: bool = True
    codesign_hook: CodesignHook | None = None
    post_export_hook: PostExportHook | None = None
    codesign_options: CodesignOptions | None = None
    verify_clean_env: bool = False


@dataclass(frozen=True)
class StandaloneExportResult:
    """Structured result returned by ``export_standalone_app``."""

    format: ExportFormat
    standalone: bool
    app_id: str
    version: str
    snapshot_sha256: str
    output_path: Path
    bundle_path: Path | None = None
    bundle_id: str | None = None
    display_name: str | None = None
    info_plist_path: Path | None = None
    executable_path: Path | None = None
    launcher_config_path: Path | None = None
    icon_path: Path | None = None
    app_dir: Path | None = None
    runtime_dir: Path | None = None
    runtime_manifest_path: Path | None = None
    runtime_manifest: RuntimeManifest | None = None
    lvx_result: LvxPackResult | None = None
    codesign_metadata: Any = None
    post_export_metadata: Any = None
    clean_env_verification: CleanEnvVerificationResult | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "format": self.format,
            "standalone": self.standalone,
            "app_id": self.app_id,
            "version": self.version,
            "snapshot_sha256": self.snapshot_sha256,
            "output_path": str(self.output_path),
        }
        if self.format == "app":
            payload.update(
                {
                    "bundle_path": str(self.bundle_path) if self.bundle_path is not None else None,
                    "bundle_id": self.bundle_id,
                    "display_name": self.display_name,
                    "info_plist_path": str(self.info_plist_path) if self.info_plist_path is not None else None,
                    "executable_path": str(self.executable_path) if self.executable_path is not None else None,
                    "launcher_config_path": (
                        str(self.launcher_config_path) if self.launcher_config_path is not None else None
                    ),
                    "icon_path": str(self.icon_path) if self.icon_path is not None else None,
                    "app_dir": str(self.app_dir) if self.app_dir is not None else None,
                    "runtime_dir": str(self.runtime_dir) if self.runtime_dir is not None else None,
                    "runtime_manifest_path": (
                        str(self.runtime_manifest_path) if self.runtime_manifest_path is not None else None
                    ),
                    "runtime_file_count": (
                        self.runtime_manifest.file_count if self.runtime_manifest is not None else None
                    ),
                    "runtime_total_bytes": (
                        self.runtime_manifest.total_bytes if self.runtime_manifest is not None else None
                    ),
                }
            )
        elif self.lvx_result is not None:
            payload.update(
                {
                    "archive_size_bytes": self.lvx_result.archive_size_bytes,
                    "file_count": self.lvx_result.file_count,
                    "manifest_sha256": self.lvx_result.manifest_sha256,
                    "signed": self.lvx_result.signature is not None,
                }
            )
        if self.codesign_metadata is not None:
            payload["codesign_metadata"] = (
                self.codesign_metadata.to_dict()
                if hasattr(self.codesign_metadata, "to_dict")
                else self.codesign_metadata
            )
        if self.clean_env_verification is not None:
            payload["clean_env_verification"] = (
                self.clean_env_verification.to_dict()
                if hasattr(self.clean_env_verification, "to_dict")
                else self.clean_env_verification
            )
        if self.post_export_metadata is not None:
            payload["post_export_metadata"] = (
                self.post_export_metadata.to_dict()
                if hasattr(self.post_export_metadata, "to_dict")
                else self.post_export_metadata
            )
        return payload


def _remove_readonly_and_retry(func: Any, path: str, _exc: BaseException) -> None:
    if os.path.exists(path):
        os.chmod(path, 0o700)
    func(path)


def _safe_rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_remove_readonly_and_retry)


def _posix_single_quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


def _set_bundle_executable_mode(path: Path) -> None:
    # macOS .app LaunchServices convention requires 0o755 (rwxr-xr-x) on Contents/MacOS/<exec>;
    # group/other are never granted write permission (narrow accepted exception for B103).
    os.chmod(path, 0o755)  # nosec B103


_STANDALONE_LAUNCHER_PY_EXEC = (
    "import json, os, pathlib, stat, sys\n"
    "resources_dir = pathlib.Path(sys.argv[1]).resolve(strict=True)\n"
    "cfg_path = pathlib.Path(sys.argv[2])\n"
    "fwd_args = [a for a in sys.argv[3:] if not a.startswith('-psn_')]\n"
    "lst = os.lstat(cfg_path)\n"
    "if not stat.S_ISREG(lst.st_mode) or lst.st_size > 65536:\n"
    "    sys.stderr.write('luvatrix-launcher: invalid standalone launcher config\\n')\n"
    "    sys.exit(1)\n"
    "with open(cfg_path, 'r', encoding='utf-8') as fh:\n"
    "    cfg = json.load(fh)\n"
    "if not isinstance(cfg, dict) or cfg.get('standalone') is not True:\n"
    "    sys.stderr.write('luvatrix-launcher: config is not a standalone bundle descriptor\\n')\n"
    "    sys.exit(1)\n"
    "def _resolve_rel(rel, label):\n"
    "    if not isinstance(rel, str) or not rel or rel.startswith('/') or '\\\\' in rel or '\\x00' in rel:\n"
    "        sys.stderr.write(f'luvatrix-launcher: invalid {label}\\n')\n"
    "        sys.exit(1)\n"
    "    parts = rel.split('/')\n"
    "    if any(not p or p in ('.', '..') for p in parts):\n"
    "        sys.stderr.write(f'luvatrix-launcher: unsafe {label}\\n')\n"
    "        sys.exit(1)\n"
    "    resolved = (resources_dir.joinpath(*parts)).resolve(strict=True)\n"
    "    if not resolved.is_relative_to(resources_dir):\n"
    "        sys.stderr.write(f'luvatrix-launcher: {label} escapes bundle Resources\\n')\n"
    "        sys.exit(1)\n"
    "    return resolved\n"
    "app_dir = _resolve_rel(cfg.get('app_relpath', ''), 'app_relpath')\n"
    "runtime_dir = _resolve_rel(cfg.get('runtime_relpath', ''), 'runtime_relpath')\n"
    "runtime_main = (runtime_dir / 'main.py').resolve(strict=True)\n"
    "if not runtime_main.is_relative_to(runtime_dir) or not runtime_main.is_file():\n"
    "    sys.stderr.write('luvatrix-launcher: bundled runtime main.py missing\\n')\n"
    "    sys.exit(127)\n"
    "if not (app_dir / 'app.toml').is_file():\n"
    "    sys.stderr.write('luvatrix-launcher: bundled app.toml missing\\n')\n"
    "    sys.exit(1)\n"
    "extra_args = cfg.get('extra_args', [])\n"
    "if not isinstance(extra_args, list) or not all(isinstance(x, str) and '\\x00' not in x for x in extra_args):\n"
    "    sys.stderr.write('luvatrix-launcher: invalid extra_args\\n')\n"
    "    sys.exit(1)\n"
    "os.environ['PYTHONPATH'] = str(runtime_dir)\n"
    "os.environ['LUVATRIX_STANDALONE_BUNDLE'] = '1'\n"
    "if cfg.get('sandbox_required', True):\n"
    "    os.environ['LUVATRIX_SANDBOX_REQUIRED'] = '1'\n"
    "snap = cfg.get('snapshot_sha256')\n"
    "if isinstance(snap, str) and snap:\n"
    "    os.environ['LUVATRIX_APP_SNAPSHOT_SHA256'] = snap\n"
    "argv = [sys.executable, str(runtime_main), 'run-app', str(app_dir), *extra_args, *fwd_args]\n"
    "os.execv(sys.executable, argv)\n"
)


def _write_relocatable_launcher(output_path: Path) -> int:
    script = (
        "#!/bin/sh\n"
        "set -eu\n"
        'SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)"\n'
        'RESOURCES_DIR="$(CDPATH= cd -- "$SCRIPT_DIR/../Resources" && pwd -P)"\n'
        'CONFIG_PATH="$RESOURCES_DIR/'
        + MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME
        + '"\n'
        'if [ -L "$CONFIG_PATH" ] || [ ! -f "$CONFIG_PATH" ]; then\n'
        '  echo "luvatrix-launcher: invalid or missing launcher config" >&2\n'
        "  exit 1\n"
        "fi\n"
        'if [ -n "${LUVATRIX_PYTHON:-}" ] && [ -x "$LUVATRIX_PYTHON" ]; then\n'
        '  PY_BIN="$LUVATRIX_PYTHON"\n'
        'elif command -v python3.14 >/dev/null 2>&1; then\n'
        '  PY_BIN="$(command -v python3.14)"\n'
        'elif command -v python3 >/dev/null 2>&1; then\n'
        '  PY_BIN="$(command -v python3)"\n'
        'elif [ -x /usr/bin/python3 ]; then\n'
        '  PY_BIN="/usr/bin/python3"\n'
        "else\n"
        '  echo "luvatrix-launcher: python3 not found" >&2\n'
        "  exit 127\n"
        "fi\n"
        'exec "$PY_BIN" -c '
        + _posix_single_quote(_STANDALONE_LAUNCHER_PY_EXEC)
        + ' "$RESOURCES_DIR" "$CONFIG_PATH" "$@"\n'
    )
    output_path.write_text(script, encoding="utf-8")
    _set_bundle_executable_mode(output_path)
    return output_path.stat().st_size


def _load_manifest_lazy(app_dir: Path) -> Any:
    from luvatrix.app import load_app_manifest

    return load_app_manifest(app_dir)


def _extract_icon_relpath(manifest: Any) -> str | None:
    install = getattr(manifest, "install", None)
    icon = getattr(install, "icon", None) or getattr(manifest, "display_icon", None)
    return str(icon) if icon is not None else None


def _resolve_bundle_target_path(out_path: str | Path, display_name: str) -> Path:
    raw = Path(out_path)
    if ".." in raw.parts:
        raise StandaloneExportError(f"output path must not contain '..' traversal segments: {out_path}")
    if raw.suffix == ".app":
        bundle_path = raw
    else:
        bundle_path = raw / f"{display_name}.app"

    if bundle_path.is_symlink():
        raise StandaloneExportError(f"refusing to overwrite symlink output path: {bundle_path}")
    if bundle_path.exists() and not bundle_path.is_dir():
        raise StandaloneExportError(f"output bundle path exists and is not a directory: {bundle_path}")
    return bundle_path


def _validate_extra_args(extra_args: Sequence[str]) -> list[str]:
    cleaned: list[str] = []
    for idx, arg in enumerate(extra_args):
        if not isinstance(arg, str) or "\x00" in arg:
            raise StandaloneExportError(f"extra_args[{idx}] must be a string without null bytes")
        cleaned.append(arg)
    return cleaned


def _export_lvx_format(
    source_dir: str | Path,
    out_path: str | Path,
    *,
    signer: LvxSigner | None,
    allow_unsigned_lvx: bool,
    post_export_hook: PostExportHook | None,
) -> StandaloneExportResult:
    target = Path(out_path)
    if ".." in target.parts:
        raise StandaloneExportError(f"output path must not contain '..' traversal segments: {out_path}")
    if target.is_symlink():
        raise StandaloneExportError(f"refusing to write .lvx archive to symlink path: {target}")
    if target.exists() and target.is_dir():
        manifest = _load_manifest_lazy(Path(source_dir).resolve(strict=True))
        target = target / f"{manifest.app_id}.lvx"

    lvx_res = pack_lvx(
        source_dir,
        target,
        signer=signer,
        allow_unsigned=allow_unsigned_lvx,
    )
    result = StandaloneExportResult(
        format="lvx",
        standalone=False,
        app_id=lvx_res.manifest.app_id,
        version=lvx_res.manifest.version,
        snapshot_sha256=lvx_res.manifest.content_sha256,
        output_path=lvx_res.archive_path,
        lvx_result=lvx_res,
    )
    if post_export_hook is not None:
        post_meta = post_export_hook(result)
        result = StandaloneExportResult(
            format=result.format,
            standalone=result.standalone,
            app_id=result.app_id,
            version=result.version,
            snapshot_sha256=result.snapshot_sha256,
            output_path=result.output_path,
            lvx_result=result.lvx_result,
            post_export_metadata=post_meta,
        )
    return result


def export_standalone_app(
    source_dir: str | Path,
    out_path: str | Path,
    *,
    format: ExportFormat = "app",
    options: StandaloneExportOptions | None = None,
    signer: LvxSigner | None = None,
    allow_unsigned_lvx: bool = False,
    codesign_hook: CodesignHook | None = None,
    post_export_hook: PostExportHook | None = None,
    codesign_options: CodesignOptions | None = None,
    verify_clean_env: bool | None = None,
) -> StandaloneExportResult:
    """Export a Luvatrix app as a standalone relocatable ``.app`` bundle or ``.lvx`` archive."""
    if format not in ("app", "lvx"):
        raise StandaloneExportError(f"unsupported export format: {format!r} (expected 'app' or 'lvx')")

    opts = options if options is not None else StandaloneExportOptions()
    explicit_codesign_hook = codesign_hook if codesign_hook is not None else opts.codesign_hook
    effective_codesign_options = codesign_options if codesign_options is not None else opts.codesign_options
    effective_verify_clean_env = opts.verify_clean_env if verify_clean_env is None else bool(verify_clean_env)
    effective_post_export_hook = post_export_hook if post_export_hook is not None else opts.post_export_hook

    if format == "lvx":
        if effective_codesign_options is not None:
            raise StandaloneExportError("codesign_options is only supported for format='app'")
        if effective_verify_clean_env:
            raise StandaloneExportError("verify_clean_env is only supported for format='app'")
        return _export_lvx_format(
            source_dir,
            out_path,
            signer=signer,
            allow_unsigned_lvx=allow_unsigned_lvx,
            post_export_hook=effective_post_export_hook,
        )

    if explicit_codesign_hook is not None and effective_codesign_options is not None:
        raise StandaloneExportError("specify either codesign_hook or codesign_options, not both")

    if explicit_codesign_hook is not None:
        effective_codesign_hook: CodesignHook | None = explicit_codesign_hook
    elif effective_codesign_options is not None:
        from luvatrix_core.install.signing import build_codesign_hook

        effective_codesign_hook = build_codesign_hook(effective_codesign_options)
    else:
        effective_codesign_hook = None

    source_path = Path(source_dir)
    if not source_path.exists():
        raise FileNotFoundError(f"app source directory not found: {source_path}")
    if not source_path.is_dir():
        raise NotADirectoryError(f"app source path is not a directory: {source_path}")
    source_root = source_path.resolve(strict=True)

    manifest = _load_manifest_lazy(source_root)
    extra_args = resolve_macos_bundle_extra_args(_validate_extra_args(opts.extra_args))

    preview_plist = build_info_plist(
        manifest,
        display_name=opts.display_name,
        bundle_identifier=opts.bundle_identifier,
        version=opts.version,
        executable_name=opts.executable_name,
        icon_file=opts.icon_filename,
    )
    resolved_display_name = str(preview_plist["CFBundleDisplayName"])
    bundle_path = _resolve_bundle_target_path(out_path, resolved_display_name)

    if bundle_path.exists() and not opts.overwrite:
        raise StandaloneExportError(f"destination bundle already exists (overwrite=False): {bundle_path}")

    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    work_parent = Path(
        tempfile.mkdtemp(prefix=".luvatrix-export-", suffix=".tmp", dir=bundle_path.parent)
    )
    backup_parent: Path | None = None
    codesign_metadata: Any = None

    try:
        # Build deterministic pinned snapshot via P3-PR1 into an isolated temp area,
        # then move the clean app tree into Contents/Resources/app/ without host-path provenance.
        snap_stage_root = work_parent / "snap_stage"
        snap_record = create_pinned_snapshot(source_root, snap_stage_root)
        snapshot_sha256 = snap_record.content_hash
        resolved_version = opts.version or snap_record.version

        plist_dict = build_info_plist(
            manifest,
            snap_record,
            display_name=opts.display_name,
            bundle_identifier=opts.bundle_identifier,
            version=resolved_version,
            executable_name=opts.executable_name,
            icon_file=opts.icon_filename,
        )
        plist_dict["LuvatrixStandalone"] = True
        plist_dict["LuvatrixInstallMode"] = "standalone"
        plist_dict["LuvatrixAppContentHash"] = snapshot_sha256

        app_id = str(plist_dict["LuvatrixAppID"])
        resolved_bundle_id = str(plist_dict["CFBundleIdentifier"])
        safe_exec = str(plist_dict["CFBundleExecutable"])
        safe_icon = str(plist_dict["CFBundleIconFile"])

        assembled_bundle = work_parent / bundle_path.name
        contents_dir = assembled_bundle / "Contents"
        macos_dir = contents_dir / "MacOS"
        resources_dir = contents_dir / "Resources"
        macos_dir.mkdir(parents=True, exist_ok=True)
        resources_dir.mkdir(parents=True, exist_ok=True)

        (contents_dir / "PkgInfo").write_bytes(b"APPL????")
        (contents_dir / "Info.plist").write_bytes(serialize_info_plist(plist_dict))

        # Move pinned snapshot into Contents/Resources/app and strip host-bound .luvatrix/install.json.
        bundled_app_dir = resources_dir / STANDALONE_APP_RELPATH
        if snap_record.snapshot_dir is None or not snap_record.snapshot_dir.is_dir():
            raise StandaloneExportError("pinned snapshot did not produce an app directory")
        os.rename(snap_record.snapshot_dir, bundled_app_dir)
        snap_meta_dir = bundled_app_dir / INSTALL_METADATA_DIRNAME
        if snap_meta_dir.exists():
            _safe_rmtree(snap_meta_dir)
        _safe_rmtree(snap_stage_root)

        app_check = verify_snapshot_integrity(
            bundled_app_dir,
            snapshot_sha256,
            require_provenance=False,
        )
        if not app_check.ok:
            raise StandaloneExportError(
                f"bundled app snapshot failed SHA-256 verification: {app_check.reason}"
            )

        # Write bundle .icns icon using P3-PR2 from the clean bundled app snapshot.
        write_app_icon_icns(
            resources_dir / safe_icon,
            app_dir=bundled_app_dir,
            icon_rel_path=_extract_icon_relpath(manifest),
        )

        # Sync pruned, torch-free host runtime into Contents/Resources/runtime/.
        bundled_runtime_dir = resources_dir / STANDALONE_RUNTIME_RELPATH
        stage_pruned_runtime(
            bundled_runtime_dir,
            source_root=opts.runtime_source_root,
            overwrite=True,
            write_manifest=True,
        )

        # Emit strictly bundle-relative luvatrix-app.json (zero host absolute paths).
        launcher_config: dict[str, Any] = {
            "schema_version": STANDALONE_LAUNCHER_SCHEMA_VERSION,
            "standalone": True,
            "app_id": app_id,
            "bundle_id": resolved_bundle_id,
            "display_name": resolved_display_name,
            "version": resolved_version,
            "app_relpath": STANDALONE_APP_RELPATH,
            "runtime_relpath": STANDALONE_RUNTIME_RELPATH,
            "runtime_entrypoint_relpath": STANDALONE_RUNTIME_ENTRYPOINT_RELPATH,
            "runtime_manifest_relpath": STANDALONE_RUNTIME_MANIFEST_RELPATH,
            "snapshot_sha256": snapshot_sha256,
            "sandbox_required": bool(opts.sandbox_required),
            "extra_args": extra_args,
        }
        config_path = resources_dir / MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME
        config_path.write_text(
            json.dumps(launcher_config, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        # Write relocatable 0o755 launcher under Contents/MacOS/<Executable>.
        _write_relocatable_launcher(macos_dir / safe_exec)

        # Pre-promotion codesign extension slot (ready for Wave 7 P3-PR5).
        if effective_codesign_hook is not None:
            codesign_metadata = effective_codesign_hook(assembled_bundle, dict(launcher_config))

        # Atomically promote assembled bundle into bundle_path.
        if bundle_path.exists():
            backup_parent = Path(
                tempfile.mkdtemp(prefix=".luvatrix-export-old-", suffix=".tmp", dir=bundle_path.parent)
            )
            backup_target = backup_parent / "prev.app"
            os.rename(bundle_path, backup_target)
            try:
                os.rename(assembled_bundle, bundle_path)
            except OSError:
                if not bundle_path.exists() and backup_target.exists():
                    os.rename(backup_target, bundle_path)
                raise
            _safe_rmtree(backup_parent)
            backup_parent = None
        else:
            os.rename(assembled_bundle, bundle_path)
    finally:
        if work_parent.exists():
            _safe_rmtree(work_parent)
        if backup_parent is not None and backup_parent.exists():
            _safe_rmtree(backup_parent)

    final_runtime_dir = bundle_path / "Contents" / "Resources" / STANDALONE_RUNTIME_RELPATH
    final_runtime_manifest_path = final_runtime_dir / RUNTIME_MANIFEST_FILENAME
    verified_runtime = verify_pruned_runtime(
        final_runtime_dir,
        write_manifest=False,
        require_core_files=True,
    )
    final_runtime_manifest = RuntimeManifest(
        schema_version=verified_runtime.schema_version,
        torch_free=verified_runtime.torch_free,
        file_count=verified_runtime.file_count,
        total_bytes=verified_runtime.total_bytes,
        files=verified_runtime.files,
        manifest_path=final_runtime_manifest_path,
    )

    clean_env_verification: CleanEnvVerificationResult | None = None
    if effective_verify_clean_env:
        from luvatrix_core.install.signing import verify_clean_env_standalone_launch

        clean_env_verification = verify_clean_env_standalone_launch(bundle_path)

    result = StandaloneExportResult(
        format="app",
        standalone=True,
        app_id=app_id,
        version=resolved_version,
        snapshot_sha256=snapshot_sha256,
        output_path=bundle_path,
        bundle_path=bundle_path,
        bundle_id=resolved_bundle_id,
        display_name=resolved_display_name,
        info_plist_path=bundle_path / "Contents" / "Info.plist",
        executable_path=bundle_path / "Contents" / "MacOS" / safe_exec,
        launcher_config_path=bundle_path / "Contents" / "Resources" / MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME,
        icon_path=bundle_path / "Contents" / "Resources" / safe_icon,
        app_dir=bundle_path / "Contents" / "Resources" / STANDALONE_APP_RELPATH,
        runtime_dir=final_runtime_dir,
        runtime_manifest_path=final_runtime_manifest_path,
        runtime_manifest=final_runtime_manifest,
        codesign_metadata=codesign_metadata,
        clean_env_verification=clean_env_verification,
    )

    # Post-promotion extension slot (e.g., Wave 7 clean-env launch verification).
    if effective_post_export_hook is not None:
        post_meta = effective_post_export_hook(result)
        result = StandaloneExportResult(
            format=result.format,
            standalone=result.standalone,
            app_id=result.app_id,
            version=result.version,
            snapshot_sha256=result.snapshot_sha256,
            output_path=result.output_path,
            bundle_path=result.bundle_path,
            bundle_id=result.bundle_id,
            display_name=result.display_name,
            info_plist_path=result.info_plist_path,
            executable_path=result.executable_path,
            launcher_config_path=result.launcher_config_path,
            icon_path=result.icon_path,
            app_dir=result.app_dir,
            runtime_dir=result.runtime_dir,
            runtime_manifest_path=result.runtime_manifest_path,
            runtime_manifest=result.runtime_manifest,
            codesign_metadata=result.codesign_metadata,
            post_export_metadata=post_meta,
            clean_env_verification=result.clean_env_verification,
        )

    return result


__all__ = [
    "CodesignHook",
    "ExportFormat",
    "PostExportHook",
    "STANDALONE_APP_RELPATH",
    "STANDALONE_LAUNCHER_SCHEMA_VERSION",
    "STANDALONE_RUNTIME_ENTRYPOINT_RELPATH",
    "STANDALONE_RUNTIME_MANIFEST_RELPATH",
    "STANDALONE_RUNTIME_RELPATH",
    "StandaloneExportError",
    "StandaloneExportOptions",
    "StandaloneExportResult",
    "export_standalone_app",
]
