"""Pluggable CLI subcommand registration for Luvatrix."""
from __future__ import annotations

from .registry import (
    CliCommandError,
    CliCommandHandler,
    CliCommandRegistry,
    CliCommandSpec,
    CliParserConfigurator,
    DuplicateCliCommandError,
    UnknownCliCommandError,
    get_default_cli_registry,
    register_cli_command,
    reset_default_cli_registry,
)

__all__ = [
    "CliCommandError",
    "CliCommandHandler",
    "CliCommandRegistry",
    "CliCommandSpec",
    "CliParserConfigurator",
    "DuplicateCliCommandError",
    "UnknownCliCommandError",
    "get_default_cli_registry",
    "register_cli_command",
    "reset_default_cli_registry",
]
