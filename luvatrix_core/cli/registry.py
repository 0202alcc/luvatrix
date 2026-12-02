"""Pluggable CLI subcommand registry for Luvatrix.

Keeps ``main.py`` decoupled from downstream subcommand implementations while
preserving lazy imports per ``AGENTS.md``.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
import importlib
import pkgutil
import threading
from typing import Any

CliParserConfigurator = Callable[[argparse.ArgumentParser], None]
CliCommandHandler = Callable[[argparse.Namespace], int | None]


class CliCommandError(Exception):
    """Base error for CLI command registry operations."""


class DuplicateCliCommandError(CliCommandError, ValueError):
    """Raised when registering a command name or alias that already exists."""


class UnknownCliCommandError(CliCommandError, KeyError):
    """Raised when resolving or dispatching an unregistered CLI command."""


def _validate_command_token(token: str, *, kind: str) -> str:
    if not isinstance(token, str) or not token or token != token.strip() or any(ch.isspace() for ch in token):
        raise ValueError(f"CLI command {kind} must be a non-empty string without whitespace: {token!r}")
    return token


def _validate_handler_target(handler: CliCommandHandler | str) -> None:
    if callable(handler):
        return
    if isinstance(handler, str):
        module_name, sep, attr_path = handler.partition(":")
        if sep != ":" or not module_name.strip() or not attr_path.strip() or ":" in attr_path:
            raise ValueError(
                f"lazy CLI handler reference must have 'module.path:callable' format: {handler!r}"
            )
        return
    raise TypeError(f"CLI handler must be callable or a 'module:attr' string, got {type(handler).__name__}")


def _resolve_handler(handler: CliCommandHandler | str) -> CliCommandHandler:
    if callable(handler):
        return handler
    module_name, _, attr_path = handler.partition(":")
    module = importlib.import_module(module_name)
    obj: Any = module
    for part in attr_path.split("."):
        obj = getattr(obj, part)
    if not callable(obj):
        raise TypeError(f"resolved CLI handler {handler!r} is not callable")
    return obj


@dataclass(frozen=True)
class CliCommandSpec:
    """Declarative specification for a pluggable CLI subcommand."""

    name: str
    help: str
    handler: CliCommandHandler | str
    configure_parser: CliParserConfigurator | None = None
    aliases: tuple[str, ...] = ()
    description: str | None = None


class CliCommandRegistry:
    """Thread-safe registry for pluggable ``argparse`` CLI subcommands."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._specs: dict[str, CliCommandSpec] = {}
        self._lookup: dict[str, CliCommandSpec] = {}
        self._discovered_modules: set[str] = set()

    def register(self, spec: CliCommandSpec) -> CliCommandSpec:
        name = _validate_command_token(spec.name, kind="name")
        _validate_handler_target(spec.handler)
        if spec.configure_parser is not None and not callable(spec.configure_parser):
            raise TypeError("configure_parser must be callable or None")

        normalized_aliases: list[str] = []
        seen_tokens: set[str] = {name}
        for raw_alias in spec.aliases:
            alias = _validate_command_token(raw_alias, kind="alias")
            if alias in seen_tokens:
                raise DuplicateCliCommandError(f"duplicate CLI command name or alias: {alias!r}")
            seen_tokens.add(alias)
            normalized_aliases.append(alias)

        normalized = CliCommandSpec(
            name=name,
            help=spec.help,
            handler=spec.handler,
            configure_parser=spec.configure_parser,
            aliases=tuple(normalized_aliases),
            description=spec.description,
        )

        with self._lock:
            for token in (normalized.name, *normalized.aliases):
                if token in self._lookup:
                    raise DuplicateCliCommandError(f"CLI command or alias already registered: {token!r}")
            self._specs[normalized.name] = normalized
            self._lookup[normalized.name] = normalized
            for alias in normalized.aliases:
                self._lookup[alias] = normalized
        return normalized

    def register_command(
        self,
        name: str,
        *,
        help: str,
        handler: CliCommandHandler | str,
        configure_parser: CliParserConfigurator | None = None,
        aliases: Sequence[str] = (),
        description: str | None = None,
    ) -> CliCommandSpec:
        return self.register(
            CliCommandSpec(
                name=name,
                help=help,
                handler=handler,
                configure_parser=configure_parser,
                aliases=tuple(aliases),
                description=description,
            )
        )

    def unregister(self, name: str) -> CliCommandSpec:
        with self._lock:
            spec = self._specs.pop(name, None)
            if spec is None:
                raise UnknownCliCommandError(f"unknown CLI command: {name!r}")
            self._lookup.pop(spec.name, None)
            for alias in spec.aliases:
                self._lookup.pop(alias, None)
            return spec

    def get(self, name: str) -> CliCommandSpec | None:
        with self._lock:
            return self._lookup.get(name)

    def has(self, name: str) -> bool:
        with self._lock:
            return name in self._lookup

    def commands(self) -> tuple[CliCommandSpec, ...]:
        with self._lock:
            return tuple(self._specs.values())

    def command_names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._specs.keys())

    def clear(self) -> None:
        with self._lock:
            self._specs.clear()
            self._lookup.clear()
            self._discovered_modules.clear()

    def discover_package(
        self,
        package_name: str = "luvatrix_core.cli.commands",
        *,
        hook_name: str = "register_cli_commands",
    ) -> tuple[str, ...]:
        """Idempotently discover and invoke command registration hooks in a package."""
        package = importlib.import_module(package_name)
        package_paths = getattr(package, "__path__", None)
        if package_paths is None:
            return ()

        module_names = sorted(
            module_info.name
            for module_info in pkgutil.iter_modules(package_paths, prefix=f"{package_name}.")
            if not module_info.name.rsplit(".", 1)[-1].startswith("_")
        )

        newly_loaded: list[str] = []
        with self._lock:
            for full_name in module_names:
                if full_name in self._discovered_modules:
                    continue
                module = importlib.import_module(full_name)
                hook = getattr(module, hook_name, None)
                if callable(hook):
                    hook(self)
                self._discovered_modules.add(full_name)
                newly_loaded.append(full_name)
        return tuple(newly_loaded)

    def attach_subparsers(
        self,
        subparsers: argparse._SubParsersAction[Any],
        *,
        reserved_names: Collection[str] = (),
    ) -> dict[str, argparse.ArgumentParser]:
        """Attach all registered subcommands to an ``argparse`` subparsers group."""
        reserved = set(reserved_names)
        with self._lock:
            specs = tuple(self._specs.values())

        for spec in specs:
            for token in (spec.name, *spec.aliases):
                if token in reserved:
                    raise DuplicateCliCommandError(
                        f"CLI command or alias collides with reserved built-in command: {token!r}"
                    )

        attached: dict[str, argparse.ArgumentParser] = {}
        for spec in specs:
            parser_kwargs: dict[str, Any] = {"help": spec.help}
            if spec.description is not None:
                parser_kwargs["description"] = spec.description
            if spec.aliases:
                parser_kwargs["aliases"] = list(spec.aliases)
            subparser = subparsers.add_parser(spec.name, **parser_kwargs)
            if spec.configure_parser is not None:
                spec.configure_parser(subparser)
            subparser.set_defaults(_cli_command_spec=spec)
            attached[spec.name] = subparser
        return attached

    def dispatch(self, args: argparse.Namespace) -> int | None:
        """Resolve and execute the handler for parsed CLI arguments."""
        spec = getattr(args, "_cli_command_spec", None)
        if not isinstance(spec, CliCommandSpec):
            command_name = getattr(args, "command", None)
            spec = self.get(command_name) if isinstance(command_name, str) else None
        if spec is None:
            raise UnknownCliCommandError(f"unknown CLI command: {getattr(args, 'command', None)!r}")
        handler = _resolve_handler(spec.handler)
        return handler(args)


_DEFAULT_CLI_REGISTRY = CliCommandRegistry()


def get_default_cli_registry(*, discover: bool = True) -> CliCommandRegistry:
    """Return the process-wide CLI subcommand registry."""
    if discover:
        _DEFAULT_CLI_REGISTRY.discover_package("luvatrix_core.cli.commands")
    return _DEFAULT_CLI_REGISTRY


def register_cli_command(
    name: str,
    *,
    help: str,
    handler: CliCommandHandler | str,
    configure_parser: CliParserConfigurator | None = None,
    aliases: Sequence[str] = (),
    description: str | None = None,
) -> CliCommandSpec:
    """Register a subcommand on the default CLI registry."""
    return _DEFAULT_CLI_REGISTRY.register_command(
        name,
        help=help,
        handler=handler,
        configure_parser=configure_parser,
        aliases=aliases,
        description=description,
    )


def reset_default_cli_registry() -> None:
    """Clear the default CLI registry (intended for isolated tests)."""
    _DEFAULT_CLI_REGISTRY.clear()
