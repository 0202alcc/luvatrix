"""Drop-in ``luvatrix run-worker`` CLI subcommand plugin.

Registered automatically via ``CliCommandRegistry.discover_package`` so
``main.py`` stays minimal, fast, and free of eager runtime or torch imports.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from luvatrix_core.cli.registry import CliCommandRegistry


def _configure_worker_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "app_dir",
        type=Path,
        help="Path to the Python Luvatrix app directory (containing app.toml)",
    )
    parser.add_argument(
        "--entrypoint",
        default=None,
        help="Optional entrypoint override in module:symbol format (defaults to app.toml)",
    )


def register_cli_commands(registry: CliCommandRegistry) -> None:
    """Register the ``run-worker`` subcommand on the given CLI registry."""
    registry.register_command(
        "run-worker",
        help="Run a Python Luvatrix app inside the IPC v3 process-lane worker",
        configure_parser=_configure_worker_parser,
        handler="luvatrix_core.cli.commands.worker:handle_run_worker_command",
    )


def handle_run_worker_command(args: argparse.Namespace) -> int:
    """Execute ``luvatrix run-worker <app_dir> [--entrypoint <mod:fn>]``."""
    from luvatrix_core.core.python_process_adapter import run_python_worker

    try:
        return run_python_worker(args.app_dir, entrypoint=args.entrypoint)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
