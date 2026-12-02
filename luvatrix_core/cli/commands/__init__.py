"""Drop-in package for pluggable Luvatrix CLI subcommand modules.

Each non-private submodule in this package may define:

    def register_cli_commands(registry: CliCommandRegistry) -> None: ...

Submodules should keep top-level imports lightweight (stdlib + registry types)
and defer heavy or platform-specific imports until command dispatch (either via
lazy ``"module.path:callable"`` handler strings or function-local imports).
"""
