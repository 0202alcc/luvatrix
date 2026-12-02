"""Drop-in ``install-app``, ``list-apps``, ``update-app``, and ``uninstall-app`` CLI plugin.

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


def _configure_install_app_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "source",
        type=Path,
        help="Path to an app directory (containing app.toml) or a signed .lvx archive.",
    )
    parser.add_argument(
        "--editable",
        action="store_true",
        help="Install in live editable workspace mode instead of creating a pinned snapshot.",
    )
    parser.add_argument(
        "--yes",
        "--approve-capabilities",
        dest="approve_capabilities",
        action="store_true",
        help="Approve requested Tier 1-3 capabilities non-interactively.",
    )
    parser.add_argument(
        "--install-root",
        type=Path,
        default=None,
        help="Override installed-app root directory (default: OS Luvatrix installed dir).",
    )
    parser.add_argument(
        "--applications-dir",
        type=Path,
        default=None,
        help="Override directory where generated .app bundles are placed.",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Replace an existing installation with the same app_id.",
    )
    parser.add_argument(
        "--allow-unsigned-lvx",
        action="store_true",
        help="Allow installing an unsigned .lvx archive (unsafe; not recommended).",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )


def _configure_list_apps_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--install-root",
        type=Path,
        default=None,
        help="Override installed-app root directory.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )


def _configure_update_app_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("app_id", help="Installed application identifier to update.")
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="Optional replacement app directory or signed .lvx archive path.",
    )
    parser.add_argument(
        "--yes",
        "--approve-capabilities",
        dest="approve_capabilities",
        action="store_true",
        help="Approve newly added or escalated capabilities non-interactively.",
    )
    parser.add_argument(
        "--install-root",
        type=Path,
        default=None,
        help="Override installed-app root directory.",
    )
    parser.add_argument(
        "--applications-dir",
        type=Path,
        default=None,
        help="Override directory where generated .app bundles are placed.",
    )
    parser.add_argument(
        "--allow-unsigned-lvx",
        action="store_true",
        help="Allow updating from an unsigned .lvx archive (unsafe; not recommended).",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )


def _configure_uninstall_app_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("app_id", help="Installed application identifier to remove.")
    parser.add_argument(
        "--install-root",
        type=Path,
        default=None,
        help="Override installed-app root directory.",
    )
    parser.add_argument(
        "--purge-data",
        action="store_true",
        help="Also delete app-scoped storage data.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )


def register_cli_commands(registry: CliCommandRegistry) -> None:
    """Register install lifecycle subcommands on the CLI registry."""
    registry.register_command(
        "install-app",
        help="Install a Luvatrix app directory or signed .lvx archive",
        configure_parser=_configure_install_app_parser,
        handler="luvatrix_core.cli.commands.install:handle_install_app_command",
    )
    registry.register_command(
        "list-apps",
        help="List installed Luvatrix apps with integrity and bundle status",
        configure_parser=_configure_list_apps_parser,
        handler="luvatrix_core.cli.commands.install:handle_list_apps_command",
    )
    registry.register_command(
        "update-app",
        help="Update an installed Luvatrix app and diff capabilities",
        configure_parser=_configure_update_app_parser,
        handler="luvatrix_core.cli.commands.install:handle_update_app_command",
    )
    registry.register_command(
        "uninstall-app",
        help="Uninstall a Luvatrix app while preserving its source workspace",
        configure_parser=_configure_uninstall_app_parser,
        handler="luvatrix_core.cli.commands.install:handle_uninstall_app_command",
    )


def _emit_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def handle_install_app_command(args: argparse.Namespace) -> int:
    """Execute ``luvatrix install-app <source>``."""
    from luvatrix_core.install.lvx_archive import LvxArchiveError
    from luvatrix_core.install.macos_bundle import MacOSBundleError
    from luvatrix_core.install.manager import (
        CapabilityApprovalRequiredError,
        InstallManager,
        InstallManagerError,
    )
    from luvatrix_core.install.registry import InstallRegistryError
    from luvatrix_core.install.snapshot import SnapshotError

    manager = InstallManager(
        install_root=args.install_root,
        applications_dir=args.applications_dir,
    )
    try:
        result = manager.install_app(
            args.source,
            editable=bool(args.editable),
            approve_capabilities=bool(args.approve_capabilities),
            applications_dir=args.applications_dir,
            require_lvx_signature=not bool(args.allow_unsigned_lvx),
            replace_existing=bool(args.replace),
        )
    except CapabilityApprovalRequiredError as exc:
        print(
            f"error: {exc} (re-run with --yes / --approve-capabilities to approve)",
            file=sys.stderr,
        )
        return 2
    except (
        FileNotFoundError,
        NotADirectoryError,
        InstallManagerError,
        InstallRegistryError,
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
        bundle_info = f" bundle={result.bundle.bundle_path}" if result.bundle is not None else ""
        print(
            f"[luvatrix] Installed {result.record.app_id} "
            f"(version={result.record.version}, mode={result.record.mode}, "
            f"hash={result.record.content_hash[:12]}){bundle_info}"
        )
    return 0


def handle_list_apps_command(args: argparse.Namespace) -> int:
    """Execute ``luvatrix list-apps``."""
    from luvatrix_core.install.manager import InstallManager, InstallManagerError
    from luvatrix_core.install.registry import InstallRegistryError

    try:
        manager = InstallManager(install_root=args.install_root)
        statuses = manager.list_apps()
    except (InstallManagerError, InstallRegistryError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json_output:
        _emit_json(
            {
                "install_root": str(manager.install_root),
                "apps": [status.to_dict() for status in statuses],
            }
        )
        return 0

    if not statuses:
        print("No installed Luvatrix apps.")
        return 0

    for status in statuses:
        rec = status.record
        integrity = "ok" if status.integrity_ok else f"FAILED({status.integrity_reason})"
        bundle = "present" if status.bundle_exists else "missing"
        print(
            f"{rec.app_id} version={rec.version} mode={rec.mode} "
            f"hash={rec.content_hash[:12]} integrity={integrity} bundle={bundle}"
        )
    return 0


def handle_update_app_command(args: argparse.Namespace) -> int:
    """Execute ``luvatrix update-app <app_id>``."""
    from luvatrix_core.install.lvx_archive import LvxArchiveError
    from luvatrix_core.install.macos_bundle import MacOSBundleError
    from luvatrix_core.install.manager import InstallManager, InstallManagerError
    from luvatrix_core.install.registry import InstallRegistryError, ReapprovalRequiredError
    from luvatrix_core.install.snapshot import SnapshotError

    manager = InstallManager(
        install_root=args.install_root,
        applications_dir=args.applications_dir,
    )
    try:
        result = manager.update_app(
            args.app_id,
            source=args.source,
            approve_capabilities=bool(args.approve_capabilities),
            applications_dir=args.applications_dir,
            require_lvx_signature=not bool(args.allow_unsigned_lvx),
        )
    except ReapprovalRequiredError as exc:
        print(
            f"error: {exc} (re-run with --yes / --approve-capabilities to approve)",
            file=sys.stderr,
        )
        return 2
    except (
        FileNotFoundError,
        NotADirectoryError,
        InstallManagerError,
        InstallRegistryError,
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
        print(
            f"[luvatrix] Updated {result.record.app_id} "
            f"({result.plan.old_version} -> {result.record.version}, "
            f"hash={result.record.content_hash[:12]})"
        )
    return 0


def handle_uninstall_app_command(args: argparse.Namespace) -> int:
    """Execute ``luvatrix uninstall-app <app_id>``."""
    from luvatrix_core.install.macos_bundle import MacOSBundleError
    from luvatrix_core.install.manager import InstallManager, InstallManagerError
    from luvatrix_core.install.registry import InstallRegistryError

    manager = InstallManager(install_root=args.install_root)
    try:
        result = manager.uninstall_app(
            args.app_id,
            purge_data=bool(args.purge_data),
        )
    except (
        InstallManagerError,
        InstallRegistryError,
        MacOSBundleError,
        ValueError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json_output:
        _emit_json(result.to_dict())
    else:
        print(f"[luvatrix] Uninstalled {result.app_id} (source workspace preserved)")
    return 0
