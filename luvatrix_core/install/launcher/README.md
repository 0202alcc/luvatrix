# Luvatrix Native Bundle Launcher

`launcher.c` is a tiny, zero-dependency C executable compiled on macOS with `clang -Os` (typically ~30 KB, strictly verified `< 100 KB`) and placed inside `<App>.app/Contents/MacOS/luvatrix-launcher`.

## Runtime Contract

1. Resolves its own executable path (`_NSGetExecutablePath` on macOS, `/proc/self/exe` on Linux) and opens `../Resources/luvatrix-app.json` with `O_NOFOLLOW` (rejecting symlinks and oversized files).
2. Validates `app_id` (strict ASCII `[A-Za-z0-9._-]`, no `..`) and `runtime_executable` (absolute path, no `..` traversal, regular executable file).
3. Sets `LUVATRIX_INSTALL_ROOT` (without overriding an existing env value) when `install_root` is declared.
4. Strips macOS LaunchServices `-psn_*` arguments and invokes `execv()` directly — never invoking a shell — with:

   ```
   <runtime_executable> [runtime_args...] run-app --installed <app_id> [extra_args...] [cli_args...]
   ```

On non-macOS hosts or when native compilation is disabled, `luvatrix_core.install.macos_bundle` emits a POSIX launcher stub that reads the exact same `../Resources/luvatrix-app.json` metadata and performs identical validation and `exec` argument forwarding.
