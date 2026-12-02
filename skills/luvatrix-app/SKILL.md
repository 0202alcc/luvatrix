---
name: luvatrix-app
description: Author, preview, visually inspect via MCP, package, and install polyglot Luvatrix desktop, mobile, and web applications using luvatrix mcp-manager and IPC v3.
---

# Luvatrix App Authoring & Install-as-App Skill

Use this skill when creating, testing, visually verifying, packaging, or installing **Luvatrix** applications (Python or any compiled/scripted language over IPC v3) from Cursor.

## 1. Runtime Modes

Luvatrix separates the **trusted native host runtime** (GPU rendering, native OS controls, HDI input, capability enforcement, storage/Keychain, MCP/AI brokering) from **OS-sandboxed app processes**.

### Python Mode (`app_main:create` + `RemoteAppContext`)

Standard Python apps declare an `entrypoint` in `app.toml` returning a `luvatrix.app.App` lifecycle object (`init(ctx)`, `loop(ctx, dt)`, `stop(ctx)`):

```toml
app_id = "dev.luvatrix.my_app"
protocol_version = "3"
entrypoint = "app_main:create"
platform_support = ["macos", "linux", "windows"]
required_capabilities = ["window.write"]
optional_capabilities = ["hdi.keyboard", "hdi.mouse"]
```

- When installed or run out-of-process, Luvatrix wraps Python apps unchanged through `RemoteAppContext` (`luvatrix_core/core/python_process_adapter.py`) via `luvatrix run-worker <app_dir>`.
- Prefer retained scene rendering (`self.frame(..., retained=True, content_offset=(x, y))` and `set_scene_content_offset(x, y)`) and `set_continuous_render(False)` + `invalidate()` for non-animating UIs.

### Polyglot Process-Lane Mode (IPC v3 over `stdio_jsonl`)

Apps in **Node.js/TypeScript, Rust, Go, Swift, Zig**, or any executable language omit `entrypoint` and declare `[runtime]` with `kind = "process"`:

```toml
app_id = "dev.luvatrix.polyglot_tool"
protocol_version = "3"
platform_support = ["macos", "linux", "windows"]
required_capabilities = ["window.write", "hdi.mouse", "hdi.keyboard", "storage.app"]

[runtime]
kind = "process"
transport = "stdio_jsonl"
command = ["node", "app.mjs"]

[runtime.sandbox]
profile = "strict"
allow_env = []
```

- **Wire protocol (IPC v3):** Newline-delimited UTF-8 JSON (`stdio_jsonl`) over stdin/stdout (stderr is captured for `app_logs`):
  - Handshake: `host.hello` -> `app.ready` (`continuous_render`, optional `mcp_tools`).
  - Frame loop: `host.tick` -> `scene.submit` / `scene.set_content_offset` / `matrix.submit` / `control.upsert` -> `app.tick_done`.
  - Host-mediated RPCs (correlated by `req_id`): `storage.*`, `secrets.*`, `sensor.read`, `desktop.*`, `fs.*`, `net.request`, `mcp.call`, `ai.sample`.
  - Inbound MCP & teardown: `host.mcp_call` -> `app.mcp_result`, `app.mcp_state_update`, and `host.stop` -> `app.stop_ok`.
- **Headless fallback rule:** Inspect `host.hello.render.supports_scene_graph`; submit `scene.submit` when `true` and fall back to `matrix.submit` when `false` so the app runs cleanly under matrix-only headless targets.
- **Per-OS/arch binaries:** Use `[[variants]]` with `os`, `arch`, and `command = [...]` to ship native executables inside one app directory.
- **Reference implementation:** See `examples/polyglot_demo/` (`examples/polyglot_demo/app.toml`, `app.mjs`, `luvatrix_ipc.mjs`).

---

## 2. Cursor MCP Manager Setup & Tool Reference

Configure `luvatrix mcp-manager` in `.cursor/mcp.json` (also bundled at `skills/luvatrix-app/mcp.json.example`):

```json
{
  "mcpServers": {
    "luvatrix": {
      "command": "uv",
      "args": ["run", "luvatrix", "mcp-manager"]
    }
  }
}
```

If `luvatrix` is installed directly on `PATH`, you may replace `"command": "uv", "args": ["run", "luvatrix", "mcp-manager"]` with `"command": "luvatrix", "args": ["mcp-manager"]`. Optional CLI flags include `--workspace-root`, `--install-root`, `--applications-dir`, `--sessions-dir`, `--confirm-all-updates`, and `--token-ttl`.

### All 8 `luvatrix mcp-manager` Tools

| Tool | Purpose | Mutates Registry? | Human Confirmation Gate |
| --- | --- | --- | --- |
| `init_app` | Scaffold a new `python`/`basic` or `node`/`polyglot` IPC v3 app directory (refuses path traversal and non-empty directories). | No | Not required |
| `validate_app` | Validate `app.toml`, platform support, capability tiers, optional extras, and deterministic `content_sha256`. | No | Not required |
| `run_preview` | Run an ephemeral Tier-0-only headless preview (`ticks`: 1..300) with optional PNG `capture_screenshot`. | No | Not required |
| `list_apps` | List installed apps (integrity & bundle status) and live MCP sessions (bearer tokens scrubbed). | No | Not required |
| `install_app` | Install an app into the managed install registry (pinned SHA-256 snapshot by default, or `editable=true`). | Yes | **Always required** (`CONFIRMATION_REQUIRED`) |
| `update_app` | Update an installed app and diff requested capabilities. | Yes | **Required on capability expansion/escalation** (or all updates if configured) |
| `uninstall_app` | Remove an installed app's snapshot/bundle while preserving the user's source workspace (`purge_data=false` default). | Yes | **Always required** (`CONFIRMATION_REQUIRED`) |
| `attach_session` | Resolve a live installed-app MCP session endpoint and `mcp-proxy` command. | No | **Fails closed (`ATTACH_DISABLED`)** unless user enabled `attach_enabled` |

---

## 3. Headless Visual & Interactive Verification Loop

Always verify UI rendering and interaction headlessly before proposing installation.

1. Opt in inside `app.toml`:

   ```toml
   [mcp]
   enabled = true
   allow = ["inspect", "input", "control", "app"]
   ```

2. Run the app in headless MCP mode (works identically for Python and `kind = "process"` apps):

   ```bash
   uv run luvatrix run-app <app_dir> --render headless --mcp
   ```

   - The runtime binds loopback HTTP only and writes an atomic `0600` session file to `<app_dir>/.luvatrix/mcp-session.json` with a per-run bearer token.
   - For stdio MCP clients, bridge via `uv run luvatrix mcp-proxy <app_dir>` (or pass the session JSON path).

3. Drive the live verification loop using the built-in `--mcp` tools:
   - `app_state` — verify `app_id`, runtime telemetry, gate state, and merged `mcp_state()`.
   - `app_scene_tree` — inspect serialized retained scene nodes (`ClearNode`, `RectNode`, `TextNode`, etc.).
   - `app_screenshot` — capture the current frame (`raw_rgba` base64 from retained scene or matrix) to verify layout and pixels.
   - `app_input` — inject synthetic mouse, keyboard, or touch HDI events through real normalization and re-check state/rendering.
   - `app_logs` — inspect recent ring-buffer logs and process stderr diagnostics.
   - `app_pause`, `app_step`, `app_resume` — deterministically step ticks while inspecting frames.
   - `app_stop` — shut down cleanly and remove `.luvatrix/mcp-session.json`.

For quick non-interactive smoke checks and PNG capture without launching an HTTP session, use `run_preview` with `capture_screenshot: true`.

---

## 4. Security, Sandbox & Capability Model

### Fail-Closed OS Sandbox

Every installed app runs out-of-process under `luvatrix_core/core/sandbox.py` with scrubbed environment variables (host secrets such as `AWS_*`, `OPENAI_*`, `GITHUB_*`, `SSH_AUTH_SOCK` are stripped), deny-by-default filesystem and network rules, and isolated process-group (`pgid`) teardown:

- **macOS:** Seatbelt (`sandbox-exec` SBPL profile compiler)
- **Linux:** `bwrap` (`bubblewrap`) namespaces + Landlock/seccomp
- **Windows:** AppContainer + Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`)

Sandbox enforcement is **fail-closed**: never silently run an installed app unsandboxed when sandbox isolation is unavailable.

### Capability Tiers

Declare the minimum capabilities needed in `required_capabilities` and `optional_capabilities`:

- **Tier 0 (Safe UI defaults):** `window.write`, `window.chrome`, `hdi.keyboard`, `hdi.mouse`, `hdi.trackpad`, `hdi.touch`, `hdi.gamepad`, `storage.app`.
- **Tier 1 (Desktop hooks, sensors & per-app secrets):** `desktop.notifications`, `desktop.tray`, `desktop.shortcuts`, `desktop.overlay`, `desktop.clipboard.write`, `secrets.app`, `sensor.*`.
- **Tier 2 (Scoped external & brokered access):** `fs.read:<scope>`, `fs.write:<scope>`, `network.hosts:<domain>`, `mcp.client:<server>`, `ai.sample`, `desktop.clipboard.read`.
- **Tier 3 (Unrestricted host access — high friction, re-verified on hash change):** `host.fs.full`, `host.process.exec`, `host.pty`, `network.any`.

### Agent Safety Invariants (Non-Negotiable)

1. **No silent installs or uninstalls:** Calling `install_app`, capability-expanding `update_app`, or `uninstall_app` without explicit human confirmation returns `CONFIRMATION_REQUIRED` with `app_id`, `content_sha256`, and exact requested capabilities while performing **zero** filesystem or registry writes. Present those details to the user and proceed only with explicit human approval (callback or single-use, TTL-limited HMAC `confirmation_token`).
2. **Explicit opt-in session attachment:** Installed apps default to `attach_enabled = false`. `attach_session` fails closed with `ATTACH_DISABLED` until the user explicitly enables **Allow Cursor / Agent Attachment** in the app menu. Bearer tokens are always scrubbed from `list_apps`, `attach_session`, and audit logs.
3. **Host-brokered outbound `mcp.call` & BYOK `ai.sample` (zero secret leakage):** Sandboxed apps never read `~/.cursor/mcp.json`, host environment variables, or provider API keys. Outbound `mcp.list_servers` / `mcp.list_tools` / `mcp.call` require explicit server opt-in plus per-`(app_id, server, tool)` consent, and `ai.sample` routes through the host broker's Keychain BYOK store (`anthropic`, `openai`, `openrouter`), local models (`ollama`, `lmstudio`), or a native sampling adapter — keeping all secrets strictly inside the trusted host process.

---

## 5. Packaging, Lifecycle & Sharing

### Managed Local Install Lifecycle

```bash
# Install pinned SHA-256 snapshot (add --editable for live workspace dev)
luvatrix install-app <app_dir>

# Inspect installed apps & integrity status
luvatrix list-apps

# Launch an installed app (verifies snapshot integrity & sandbox policy)
luvatrix run-app --installed <app_id>

# Update snapshot and diff capabilities (re-prompts only on expanded/escalated scopes)
luvatrix update-app <app_id>

# Uninstall bundle & snapshot while preserving source workspace (add --purge-data to clear storage)
luvatrix uninstall-app <app_id>
```

### Standalone Distribution & Signed `.lvx` Archives

- **Self-contained macOS `.app` bundle** (pruned torch-free host runtime + app snapshot, preserving sandboxed process-lane execution):

  ```bash
  luvatrix export-app <app_dir> --standalone --out dist/MyApp.app
  ```

- **Portable signed `.lvx` archive** (tamper-evident SHA-256 + signature verification; unsigned `.lvx` archives are rejected by default):

  ```bash
  luvatrix export-app <app_dir> --format lvx --out dist/my-app.lvx
  luvatrix install-app dist/my-app.lvx
  ```
