"""Drop-in ``export-app`` CLI plugin for standalone ``.app`` bundles and ``.lvx`` archives.

Registered automatically via ``CliCommandRegistry.discover_package`` so
``main.py`` stays minimal, fast, and free of eager runtime or torch imports.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from luvatrix_core.cli.registry import CliCommandRegistry


def _configure_export_app_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "app_dir",
        type=Path,
        help="Path to the app directory (containing app.toml) to export.",
    )
    parser.add_argument(
        "--standalone",
        action="store_true",
        help="Bundle a self-contained relocatable .app with a pruned torch-free Luvatrix runtime.",
    )
    parser.add_argument(
        "--format",
        dest="export_format",
        choices=["app", "lvx"],
        default="app",
        help="Output export format: 'app' (standalone macOS .app bundle) or 'lvx' (portable .lvx archive).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Destination path for the exported .app bundle, directory, or .lvx archive.",
    )
    parser.add_argument(
        "--allow-unsigned-lvx",
        action="store_true",
        help="Allow exporting an unsigned .lvx archive when --format lvx is selected (unsafe).",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )


def register_cli_commands(registry: CliCommandRegistry) -> None:
    """Register the ``export-app`` subcommand on the CLI registry."""
    registry.register_command(
        "export-app",
        help="Export a Luvatrix app as a standalone relocatable .app bundle or .lvx archive",
        configure_parser=_configure_export_app_parser,
        handler="luvatrix_core.cli.commands.export:handle_export_app_command",
    )


def _emit_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def handle_export_app_command(args: argparse.Namespace) -> int:
    """Execute ``luvatrix export-app <app_dir>``."""
    from luvatrix_core.install.exporter import (
        StandaloneExportError,
        export_standalone_app,
    )
    from luvatrix_core.install.lvx_archive import LvxArchiveError
    from luvatrix_core.install.macos_bundle import MacOSBundleError
    from luvatrix_core.install.package_sync import PackageSyncError
    from luvatrix_core.install.snapshot import SnapshotError

    export_format = str(args.export_format)
    if args.standalone and export_format != "app":
        print(
            "error: --standalone can only be used with --format app",
            file=sys.stderr,
        )
        return 2

    try:
        result = export_standalone_app(
            args.app_dir,
            args.out,
            format=export_format,  # type: ignore[arg-type]
            allow_unsigned_lvx=bool(args.allow_unsigned_lvx),
        )
    except (
        FileNotFoundError,
        NotADirectoryError,
        StandaloneExportError,
        PackageSyncError,
        SnapshotError,
        MacOSBundleError,
        LvxArchiveError,
        ValueError,
        PermissionError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json_output:
        _emit_json(result.to_dict())
    else:
        if result.format == "app":
            rt_files = result.runtime_manifest.file_count if result.runtime_manifest is not None else 0
            print(
                f"[luvatrix] Exported standalone {result.app_id} "
                f"(version={result.version}, hash={result.snapshot_sha256[:12]}, "
                f"runtime_files={rt_files}) -> {result.output_path}"
            )
        else:
            print(
                f"[luvatrix] Exported .lvx {result.app_id} "
                f"(version={result.version}, hash={result.snapshot_sha256[:12]}) -> {result.output_path}"
            )
    return 0
