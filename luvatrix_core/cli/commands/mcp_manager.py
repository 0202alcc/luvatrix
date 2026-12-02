"""Auto-discovered ``luvatrix mcp-manager`` CLI plugin.

Registered automatically via ``CliCommandRegistry.discover_package`` so
``main.py`` stays minimal and free of eager runtime, torch, or platform imports.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from luvatrix_core.cli.registry import CliCommandRegistry


def _configure_mcp_manager_parser(parser: argparse.ArgumentParser) -> None:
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
        "--sessions-dir",
        type=Path,
        default=None,
        help="Override canonical installed-app MCP sessions directory.",
    )
    parser.add_argument(
        "--workspace-root",
        type=Path,
        default=None,
        help=(
            "Optional root directory scoping init_app, validate_app, run_preview, "
            "and install/update source paths."
        ),
    )
    parser.add_argument(
        "--confirm-all-updates",
        action="store_true",
        help="Require explicit human confirmation for all updates even without capability expansion.",
    )
    parser.add_argument(
        "--token-ttl",
        type=float,
        default=300.0,
        help="Confirmation token TTL in seconds (default: 300).",
    )


def register_cli_commands(registry: CliCommandRegistry) -> None:
    """Register the ``mcp-manager`` subcommand on the CLI registry."""
    registry.register_command(
        "mcp-manager",
        help="Run the local Luvatrix MCP manager stdio server",
        configure_parser=_configure_mcp_manager_parser,
        handler="luvatrix_core.cli.commands.mcp_manager:handle_mcp_manager_command",
    )


def handle_mcp_manager_command(args: argparse.Namespace) -> int:
    """Execute ``luvatrix mcp-manager`` over stdio NDJSON."""
    from luvatrix_core.core.mcp_manager import ConfirmationGate, LuvatrixMcpManagerServer

    gate = ConfirmationGate(token_ttl_s=float(args.token_ttl))
    server = LuvatrixMcpManagerServer(
        confirmation_gate=gate,
        install_root=args.install_root,
        applications_dir=args.applications_dir,
        sessions_dir=args.sessions_dir,
        workspace_root=args.workspace_root,
        confirm_all_updates=bool(args.confirm_all_updates),
    )
    return server.serve_stdio()
