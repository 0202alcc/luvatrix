"""Local ``luvatrix mcp-manager`` stdio MCP server with confirmation-gated installs.

Stdlib-only module with lazy internal imports and zero eager ``torch`` or
platform GUI imports.

Core security invariants:
- AI agents MUST NEVER silently install, expand capabilities during update, or
  uninstall apps without explicit human confirmation (via either an explicit
  host callback ``confirm_fn`` or a single-use, HMAC-bound, TTL-limited
  human-minted confirmation token).
- Unconfirmed mutating requests return a structured ``CONFIRMATION_REQUIRED``
  payload detailing ``app_id``, ``content_sha256``, and exact requested
  capabilities while performing ZERO filesystem or registry writes.
- ``attach_session`` fails closed with ``ATTACH_DISABLED`` unless the user has
  opted in via the app's attach toggle in ``McpSessionRegistry``.
- Bearer session tokens are scrubbed from ``list_apps`` and ``attach_session``
  responses and never emitted into audit logs or tool output.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import struct
import sys
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Any, Literal, TextIO
import zlib

from .mcp_protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    MCP_PROTOCOL_VERSION,
    McpToolSpec,
)

if TYPE_CHECKING:
    from luvatrix_core.core.mcp_sessions import McpSessionRegistry
    from luvatrix_core.install.manager import InstallManager

MCP_MANAGER_SERVER_NAME = "luvatrix-mcp-manager"
MCP_MANAGER_SERVER_VERSION = "1"

CONFIRMATION_REQUIRED_CODE = "CONFIRMATION_REQUIRED"
ATTACH_DISABLED_CODE = "ATTACH_DISABLED"
SESSION_NOT_FOUND_CODE = "SESSION_NOT_FOUND"
INVALID_PATH_CODE = "INVALID_PATH"
INVALID_ARGUMENT_CODE = "INVALID_ARGUMENT"
NOT_INSTALLED_CODE = "NOT_INSTALLED"

DEFAULT_CONFIRMATION_TTL_S = 300.0
_MAX_STDIO_LINE_BYTES = 4 * 1024 * 1024
_JSONRPC_PARSE_ERROR = -32700
_CONFIRMATION_PREFIX = "lvx_cfm_"

_VALID_CONFIRM_ACTIONS: frozenset[str] = frozenset(
    {"install_app", "update_app", "uninstall_app"}
)
_SLUG_RE = re.compile(r"[^a-z0-9_.-]+")

ConfirmFn = Callable[["ConfirmationRequest"], bool]
AuditCallback = Callable[[dict[str, Any]], None]


def _normalize_capabilities(capabilities: Iterable[str]) -> tuple[str, ...]:
    cleaned: set[str] = set()
    for item in capabilities:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("capabilities must contain non-empty strings")
        cleaned.add(item.strip())
    return tuple(sorted(cleaned))


@dataclass(frozen=True)
class ConfirmationRequest:
    """Structured human-confirmation request for mutating app lifecycle actions."""

    action: Literal["install_app", "update_app", "uninstall_app"]
    app_id: str
    content_sha256: str
    capabilities: tuple[str, ...] = ()
    required_capabilities: tuple[str, ...] = ()
    optional_capabilities: tuple[str, ...] = ()
    source_path: str | None = None
    reason: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "app_id": self.app_id,
            "content_sha256": self.content_sha256,
            "capabilities": list(self.capabilities),
            "required_capabilities": list(self.required_capabilities),
            "optional_capabilities": list(self.optional_capabilities),
            "source_path": self.source_path,
            "reason": self.reason,
            "details": dict(self.details),
        }


class ConfirmationRequiredError(PermissionError):
    """Raised when a mutating manager action lacks valid explicit human confirmation."""

    code: str = CONFIRMATION_REQUIRED_CODE

    def __init__(self, request: ConfirmationRequest, message: str | None = None) -> None:
        self.request = request
        msg = message or (
            f"explicit human confirmation required for {request.action} "
            f"on app_id={request.app_id!r}"
        )
        super().__init__(msg)

    def to_payload(self) -> dict[str, Any]:
        return {
            "status": "confirmation_required",
            "code": self.code,
            "message": str(self),
            "action": self.request.action,
            "app_id": self.request.app_id,
            "content_sha256": self.request.content_sha256,
            "capabilities": list(self.request.capabilities),
            "required_capabilities": list(self.request.required_capabilities),
            "optional_capabilities": list(self.request.optional_capabilities),
            "source_path": self.request.source_path,
            "reason": self.request.reason,
            "details": dict(self.request.details),
        }


@dataclass(frozen=True)
class _IssuedConfirmationToken:
    token_value: str
    action: str
    target_id: str
    content_sha256: str
    capabilities: tuple[str, ...]
    expires_at: float


class ConfirmationGate:
    """Enforces explicit human confirmation via callback or single-use HMAC tokens."""

    def __init__(
        self,
        *,
        confirm_fn: ConfirmFn | None = None,
        token_ttl_s: float = DEFAULT_CONFIRMATION_TTL_S,
        clock: Callable[[], float] | None = None,
        secret_key: bytes | None = None,
    ) -> None:
        if isinstance(token_ttl_s, bool) or not isinstance(token_ttl_s, (int, float)) or token_ttl_s <= 0:
            raise ValueError("token_ttl_s must be a positive number")
        self._confirm_fn = confirm_fn
        self._token_ttl_s = float(token_ttl_s)
        self._clock: Callable[[], float] = clock if clock is not None else time.time
        self._secret_key = bytes(secret_key) if secret_key is not None else secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._tokens: dict[str, _IssuedConfirmationToken] = {}

    @property
    def token_ttl_s(self) -> float:
        return self._token_ttl_s

    def _compute_tag(
        self,
        nonce: str,
        action: str,
        target_id: str,
        content_sha256: str,
        capabilities: tuple[str, ...],
    ) -> str:
        canonical = json.dumps(
            {
                "nonce": nonce,
                "action": action,
                "target_id": target_id,
                "content_sha256": content_sha256,
                "capabilities": list(capabilities),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hmac.new(self._secret_key, canonical, hashlib.sha256).hexdigest()

    def _prune_expired_unlocked(self, now: float) -> None:
        expired = [nonce for nonce, entry in self._tokens.items() if now >= entry.expires_at]
        for nonce in expired:
            del self._tokens[nonce]

    def issue_confirmation_token(
        self,
        action: str,
        target_id: str,
        content_sha256: str,
        capabilities: Iterable[str] = (),
        *,
        ttl_s: float | None = None,
    ) -> str:
        """Mint a single-use human confirmation token bound to action, app, hash, and caps."""
        if action not in _VALID_CONFIRM_ACTIONS:
            raise ValueError(f"unsupported confirmation action: {action!r}")
        if not isinstance(target_id, str) or not target_id.strip():
            raise ValueError("target_id must be a non-empty string")
        if not isinstance(content_sha256, str) or not content_sha256.strip():
            raise ValueError("content_sha256 must be a non-empty string")
        effective_ttl = self._token_ttl_s if ttl_s is None else float(ttl_s)
        if effective_ttl <= 0:
            raise ValueError("ttl_s must be positive")

        normalized_caps = _normalize_capabilities(capabilities)
        nonce = secrets.token_urlsafe(24)
        tag = self._compute_tag(nonce, action, target_id, content_sha256, normalized_caps)
        token_value = f"{_CONFIRMATION_PREFIX}{nonce}.{tag}"
        now = float(self._clock())
        entry = _IssuedConfirmationToken(
            token_value=token_value,
            action=action,
            target_id=target_id,
            content_sha256=content_sha256,
            capabilities=normalized_caps,
            expires_at=now + effective_ttl,
        )
        with self._lock:
            self._prune_expired_unlocked(now)
            self._tokens[nonce] = entry
        return token_value

    def verify_and_consume_token(
        self,
        token: str,
        *,
        action: str,
        target_id: str,
        content_sha256: str,
        capabilities: Iterable[str] = (),
    ) -> bool:
        """Verify HMAC binding + TTL and consume single-use token atomically."""
        if not isinstance(token, str) or not token.startswith(_CONFIRMATION_PREFIX):
            return False
        body = token.removeprefix(_CONFIRMATION_PREFIX)
        nonce, sep, provided_tag = body.partition(".")
        if sep != "." or not nonce or not provided_tag:
            return False

        try:
            normalized_caps = _normalize_capabilities(capabilities)
        except ValueError:
            return False

        now = float(self._clock())
        expected_tag = self._compute_tag(nonce, action, target_id, content_sha256, normalized_caps)

        with self._lock:
            self._prune_expired_unlocked(now)
            entry = self._tokens.get(nonce)
            if entry is None:
                return False
            if now >= entry.expires_at:
                del self._tokens[nonce]
                return False
            token_ok = hmac.compare_digest(entry.token_value, token)
            tag_ok = hmac.compare_digest(expected_tag, provided_tag)
            action_ok = hmac.compare_digest(entry.action, action)
            target_ok = hmac.compare_digest(entry.target_id, target_id)
            hash_ok = hmac.compare_digest(entry.content_sha256, content_sha256)
            caps_ok = entry.capabilities == normalized_caps
            if not (token_ok and tag_ok and action_ok and target_ok and hash_ok and caps_ok):
                return False
            del self._tokens[nonce]
            return True

    def require_confirmation(
        self,
        request: ConfirmationRequest,
        *,
        confirmation_token: str | None = None,
    ) -> Literal["token", "callback"]:
        """Enforce confirmation; return method used or raise ``ConfirmationRequiredError``."""
        normalized_caps = _normalize_capabilities(request.capabilities)
        if confirmation_token:
            if self.verify_and_consume_token(
                confirmation_token,
                action=request.action,
                target_id=request.app_id,
                content_sha256=request.content_sha256,
                capabilities=normalized_caps,
            ):
                return "token"
            raise ConfirmationRequiredError(
                request,
                message=(
                    f"invalid, expired, already used, or mismatched confirmation token for "
                    f"{request.action} on app_id={request.app_id!r}"
                ),
            )

        if self._confirm_fn is not None:
            approved = bool(self._confirm_fn(request))
            if approved:
                return "callback"
            raise ConfirmationRequiredError(
                request,
                message=f"human confirmation denied for {request.action} on app_id={request.app_id!r}",
            )

        raise ConfirmationRequiredError(request)


class _ToolPayloadError(Exception):
    """Structured tool error that serializes cleanly as JSON with ``isError=True``."""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": "error",
            "code": self.code,
            "message": self.message,
        }
        payload.update(self.extra)
        return payload


def _encode_rgba_png(width: int, height: int, rgba: bytes) -> bytes:
    """Encode an RGBA8 pixel buffer into a PNG byte stream using stdlib only."""
    if width <= 0 or height <= 0:
        raise ValueError("PNG dimensions must be positive")
    row_bytes = width * 4
    expected = row_bytes * height
    if len(rgba) != expected:
        raise ValueError(f"RGBA buffer length {len(rgba)} != expected {expected}")

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type)
        crc = zlib.crc32(data, crc) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + chunk_type + data + struct.pack("!I", crc)

    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # filter type 0 (None)
        start = y * row_bytes
        raw_rows.extend(rgba[start : start + row_bytes])

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _extract_rgba_bytes(frame_rgba: Any) -> bytes:
    if isinstance(frame_rgba, (bytes, bytearray, memoryview)):
        return bytes(frame_rgba)
    if hasattr(frame_rgba, "detach"):
        return frame_rgba.detach().cpu().contiguous().numpy().tobytes()
    if hasattr(frame_rgba, "tobytes"):
        return bytes(frame_rgba.tobytes())
    return bytes(frame_rgba)


def _derive_default_app_id(target_dir: Path) -> str:
    slug = _SLUG_RE.sub("_", target_dir.name.lower()).strip("._-")
    if not slug or not slug[0].isalnum():
        slug = "app"
    return f"dev.luvatrix.{slug}"[:120]


def _render_python_template_files(
    *,
    app_id: str,
    title: str,
    platform_support: tuple[str, ...],
) -> dict[str, str]:
    support_json = json.dumps(list(platform_support))
    safe_title = json.dumps(title)
    app_toml = "\n".join(
        [
            f'app_id = "{app_id}"',
            'protocol_version = "3"',
            'version = "0.1.0"',
            'entrypoint = "app_main:create"',
            f"platform_support = {support_json}",
            'required_capabilities = ["window.write"]',
            'optional_capabilities = ["hdi.keyboard", "hdi.mouse"]',
            "",
            "[display]",
            f"title = {safe_title}",
            "native_width = 160",
            "native_height = 120",
            "bar_color_rgba = [18, 22, 32, 255]",
            'default_coordinate_frame = "screen_tl"',
            "",
            "[render]",
            'preferred = "scene"',
            'fallbacks = ["scene", "matrix"]',
            "",
            "[runtime.sandbox]",
            'profile = "strict"',
            "allow_env = []",
            "",
            "[install]",
            f"display_name = {safe_title}",
            "",
            "[mcp]",
            "enabled = true",
            'allow = ["inspect", "input", "control", "app"]',
            "",
        ]
    )
    app_main = """from __future__ import annotations

from luvatrix.app import App


class StarterApp(App):
    def init(self, ctx) -> None:
        super().init(ctx)
        self.ticks = 0

    def render(self) -> None:
        self.ticks += 1
        with self.frame(clear=(18, 22, 32, 255)) as frame:
            frame.rect(x=16.0, y=16.0, width=128.0, height=40.0, color=(40, 160, 240, 255))
            frame.rect(x=16.0, y=68.0, width=84.0, height=28.0, color=(70, 210, 140, 255))


def create() -> StarterApp:
    return StarterApp()
"""
    return {"app.toml": app_toml, "app_main.py": app_main}


def _render_node_template_files(
    *,
    app_id: str,
    title: str,
    platform_support: tuple[str, ...],
) -> dict[str, str]:
    support_json = json.dumps(list(platform_support))
    safe_title = json.dumps(title)
    app_toml = "\n".join(
        [
            f'app_id = "{app_id}"',
            'protocol_version = "3"',
            'version = "0.1.0"',
            f"platform_support = {support_json}",
            'required_capabilities = ["window.write"]',
            'optional_capabilities = ["hdi.keyboard", "hdi.mouse"]',
            "",
            "[display]",
            f"title = {safe_title}",
            "native_width = 160",
            "native_height = 120",
            "bar_color_rgba = [18, 22, 32, 255]",
            'default_coordinate_frame = "screen_tl"',
            "",
            "[render]",
            'preferred = "scene"',
            'fallbacks = ["scene", "matrix"]',
            "",
            "[runtime]",
            'kind = "process"',
            'transport = "stdio_jsonl"',
            'command = ["node", "app.mjs"]',
            "",
            "[runtime.sandbox]",
            'profile = "strict"',
            "allow_env = []",
            "",
            "[install]",
            f"display_name = {safe_title}",
            "",
            "[mcp]",
            "enabled = true",
            'allow = ["inspect", "input", "control", "app"]',
            "",
        ]
    )
    app_mjs = """import process from "node:process";
import readline from "node:readline";

const V = 3;
const CLEAR_RGBA = [18, 22, 32, 255];
let ticks = 0;
let supportsSceneGraph = true;

function send(msg) {
  process.stdout.write(`${JSON.stringify(msg)}\\n`);
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });

rl.on("line", (rawLine) => {
  const line = rawLine.trim();
  if (!line) return;
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    return;
  }

  if (msg.type === "host.hello") {
    supportsSceneGraph = Boolean(msg.render?.supports_scene_graph ?? true);
    send({
      v: V,
      type: "app.ready",
      protocol_version: "3",
      continuous_render: true,
      mcp_tools: [
        {
          name: "status",
          description: "Return starter app tick counter.",
          inputSchema: { type: "object", properties: {} },
        },
      ],
    });
    return;
  }

  if (msg.type === "host.tick") {
    ticks += 1;
    if (msg.render_permitted !== false) {
      if (supportsSceneGraph) {
        send({
          v: V,
          type: "scene.submit",
          clear_rgba: CLEAR_RGBA,
          retained: true,
          content_offset: [0, 0],
          adaptive_quality_tier: 0,
          nodes: [
            {
              type: "RectNode",
              x: 16,
              y: 16,
              width: 128,
              height: 40,
              color_rgba: [40, 160, 240, 255],
              z_index: 1,
            },
            {
              type: "TextNode",
              text: `ticks=${ticks}`,
              x: 16,
              y: 72,
              font_family: "Comic Mono",
              font_size_px: 12,
              color_rgba: [240, 244, 248, 255],
              z_index: 2,
              max_width_px: null,
              rotation_deg: 0,
              cache_key: null,
            },
          ],
        });
      } else {
        send({
          v: V,
          type: "matrix.submit",
          ops: [{ op: "solid_fill", rgba: CLEAR_RGBA }],
        });
      }
    }
    send({ v: V, type: "app.mcp_state_update", state: { ticks } });
    send({ v: V, type: "app.tick_done" });
    return;
  }

  if (msg.type === "host.mcp_call") {
    if (msg.name === "status") {
      send({ v: V, type: "app.mcp_result", req_id: msg.req_id, ok: true, result: { ticks } });
    } else {
      send({
        v: V,
        type: "app.mcp_result",
        req_id: msg.req_id,
        ok: false,
        error: { code: "MCP_TOOL_NOT_FOUND", message: `unknown tool: ${msg.name}` },
      });
    }
    return;
  }

  if (msg.type === "host.stop") {
    send({ v: V, type: "app.stop_ok" });
    rl.close();
  }
});
"""
    return {"app.toml": app_toml, "app.mjs": app_mjs}


def _jsonrpc_error(message_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": message}}


def _jsonrpc_result(message_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def _build_manager_tool_specs() -> list[McpToolSpec]:
    return [
        McpToolSpec(
            name="init_app",
            description=(
                "Scaffold a new Luvatrix app directory (Python or Node.js/polyglot IPC v3) "
                "with valid app.toml and starter code. Refuses path traversal and non-empty directories."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "app_dir": {
                        "type": "string",
                        "description": "Target directory for the new app (within workspace_root if configured).",
                    },
                    "template": {
                        "type": "string",
                        "enum": ["python", "basic", "node", "polyglot"],
                        "default": "python",
                        "description": "App starter template ('python' or 'node'/'polyglot').",
                    },
                    "app_id": {
                        "type": "string",
                        "description": "Optional sanitized app identifier (e.g. 'dev.luvatrix.my_app').",
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional display title for the app window and bundle.",
                    },
                    "platform_support": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of target platforms (default: ['macos', 'linux', 'windows']).",
                    },
                },
                "required": ["app_dir"],
            },
            capability="manager.author",
        ),
        McpToolSpec(
            name="validate_app",
            description=(
                "Validate an app directory's app.toml manifest, platform support, capabilities, "
                "optional dependencies, and deterministic content SHA-256 hash."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "app_dir": {"type": "string", "description": "Path to the app directory."},
                    "render": {
                        "type": "string",
                        "default": "headless",
                        "description": "Render target to validate against (default: 'headless').",
                    },
                    "host_os": {"type": "string", "description": "Optional host OS override."},
                    "host_arch": {"type": "string", "description": "Optional host arch override."},
                },
                "required": ["app_dir"],
            },
            capability="manager.author",
        ),
        McpToolSpec(
            name="run_preview",
            description=(
                "Run a safe, ephemeral headless preview of an app for a bounded number of ticks "
                "without modifying the installed-app registry."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "app_dir": {"type": "string", "description": "Path to the app directory."},
                    "ticks": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 300,
                        "default": 2,
                        "description": "Number of headless ticks to run (1..300).",
                    },
                    "capture_screenshot": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true, save the final rendered frame as a PNG.",
                    },
                    "screenshot_path": {
                        "type": "string",
                        "description": "Optional output path for the captured PNG screenshot.",
                    },
                    "width": {"type": "integer", "minimum": 1, "description": "Fallback width."},
                    "height": {"type": "integer", "minimum": 1, "description": "Fallback height."},
                },
                "required": ["app_dir"],
            },
            capability="manager.author",
        ),
        McpToolSpec(
            name="list_apps",
            description=(
                "List installed Luvatrix apps with integrity/bundle status and live MCP sessions "
                "(bearer tokens are always scrubbed)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "include_sessions": {
                        "type": "boolean",
                        "default": True,
                        "description": "Include live MCP sessions from McpSessionRegistry.",
                    },
                    "prune_stale": {
                        "type": "boolean",
                        "default": True,
                        "description": "Prune dead-PID or corrupt session files while listing.",
                    },
                },
            },
            capability="manager.inspect",
        ),
        McpToolSpec(
            name="install_app",
            description=(
                "Install a Luvatrix app into the managed install registry. Always requires explicit "
                "human confirmation (returns CONFIRMATION_REQUIRED with zero writes when unconfirmed)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "app_dir": {"type": "string", "description": "Path to the app directory."},
                    "editable": {
                        "type": "boolean",
                        "default": False,
                        "description": "Install in live editable workspace mode instead of pinned snapshot.",
                    },
                    "replace_existing": {
                        "type": "boolean",
                        "default": False,
                        "description": "Replace an existing installation with the same app_id.",
                    },
                    "create_bundle": {
                        "type": "boolean",
                        "default": True,
                        "description": "Generate desktop .app bundle launcher.",
                    },
                    "confirmation_token": {
                        "type": "string",
                        "description": "Single-use human-minted confirmation token bound to app_id, content_sha256, and capabilities.",
                    },
                },
                "required": ["app_dir"],
            },
            capability="manager.install",
        ),
        McpToolSpec(
            name="update_app",
            description=(
                "Update an installed Luvatrix app. Requires explicit human confirmation whenever "
                "capabilities expand or confirmation policy requires it."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "app_id": {"type": "string", "description": "Installed application identifier."},
                    "source": {
                        "type": "string",
                        "description": "Optional replacement app directory path.",
                    },
                    "regenerate_bundle": {
                        "type": "boolean",
                        "default": True,
                        "description": "Regenerate desktop .app bundle after updating.",
                    },
                    "confirmation_token": {
                        "type": "string",
                        "description": "Single-use human-minted confirmation token when confirmation is required.",
                    },
                },
                "required": ["app_id"],
            },
            capability="manager.install",
        ),
        McpToolSpec(
            name="uninstall_app",
            description=(
                "Uninstall an installed Luvatrix app while preserving its source workspace. "
                "Always requires explicit human confirmation."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "app_id": {"type": "string", "description": "Installed application identifier."},
                    "purge_data": {
                        "type": "boolean",
                        "default": False,
                        "description": "Also delete app-scoped storage data.",
                    },
                    "confirmation_token": {
                        "type": "string",
                        "description": "Single-use human-minted confirmation token bound to this app.",
                    },
                },
                "required": ["app_id"],
            },
            capability="manager.install",
        ),
        McpToolSpec(
            name="attach_session",
            description=(
                "Resolve an attachable live MCP session for an installed app. Fails closed with "
                "ATTACH_DISABLED until the user opts in via the app's attach toggle."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "app_id": {"type": "string", "description": "Running application identifier."},
                    "prune_stale": {
                        "type": "boolean",
                        "default": True,
                        "description": "Prune stale dead-PID session files if detected.",
                    },
                },
                "required": ["app_id"],
            },
            capability="manager.attach",
        ),
    ]


class LuvatrixMcpManagerServer:
    """Local JSON-RPC 2.0 / MCP stdio server for authoring and managing Luvatrix apps."""

    def __init__(
        self,
        *,
        install_manager: InstallManager | None = None,
        session_registry: McpSessionRegistry | None = None,
        confirmation_gate: ConfirmationGate | None = None,
        install_root: str | Path | None = None,
        applications_dir: str | Path | None = None,
        sessions_dir: str | Path | None = None,
        workspace_root: str | Path | None = None,
        confirm_all_updates: bool = False,
        audit_logger: AuditCallback | None = None,
    ) -> None:
        self._install_manager = install_manager
        self._session_registry = session_registry
        self._install_root = Path(install_root) if install_root is not None else None
        self._applications_dir = Path(applications_dir) if applications_dir is not None else None
        self._sessions_dir = Path(sessions_dir) if sessions_dir is not None else None
        self._workspace_root = Path(workspace_root) if workspace_root is not None else None
        self._confirmation_gate = (
            confirmation_gate if confirmation_gate is not None else ConfirmationGate()
        )
        self._confirm_all_updates = bool(confirm_all_updates)
        self._audit_logger = audit_logger
        self._tools = _build_manager_tool_specs()
        self._tools_by_name = {tool.name: tool for tool in self._tools}

    @property
    def confirmation_gate(self) -> ConfirmationGate:
        return self._confirmation_gate

    @property
    def workspace_root(self) -> Path | None:
        return self._workspace_root

    def _get_install_manager(self) -> InstallManager:
        if self._install_manager is None:
            from luvatrix_core.install.manager import InstallManager

            self._install_manager = InstallManager(
                install_root=self._install_root,
                applications_dir=self._applications_dir,
            )
        return self._install_manager

    def _get_session_registry(self) -> McpSessionRegistry:
        if self._session_registry is None:
            from luvatrix_core.core.mcp_sessions import McpSessionRegistry

            self._session_registry = McpSessionRegistry(sessions_dir=self._sessions_dir)
        return self._session_registry

    def _emit_audit(self, action: str, **fields: Any) -> None:
        if self._audit_logger is None:
            return
        entry: dict[str, Any] = {
            "ts_ns": time.time_ns(),
            "actor": "mcp_manager",
            "action": action,
        }
        entry.update(fields)
        self._audit_logger(entry)

    # ── Safe Path Resolution ────────────────────────────────────────────────

    def _resolve_workspace_path(
        self,
        raw_path: Any,
        *,
        field_name: str = "app_dir",
        must_exist: bool = False,
        must_be_dir: bool = False,
    ) -> Path:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise _ToolPayloadError(
                INVALID_PATH_CODE,
                f"{field_name} must be a non-empty path string",
            )
        text = raw_path.strip()
        if "\x00" in text or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise _ToolPayloadError(
                INVALID_PATH_CODE,
                f"{field_name} contains disallowed control characters",
            )
        raw_p = Path(text)
        if ".." in raw_p.parts:
            raise _ToolPayloadError(
                INVALID_PATH_CODE,
                f"{field_name} must not contain '..' path traversal segments",
            )

        if self._workspace_root is not None:
            ws_root = self._workspace_root.resolve(strict=False)
            candidate = raw_p if raw_p.is_absolute() else (ws_root / raw_p)
            # Reject symlinks anywhere along existing path prefix that escape workspace_root.
            resolved = candidate.resolve(strict=False)
            if not resolved.is_relative_to(ws_root):
                raise _ToolPayloadError(
                    INVALID_PATH_CODE,
                    f"{field_name} escapes configured workspace_root",
                )
        else:
            resolved = raw_p.expanduser().resolve(strict=False)

        if must_exist and not resolved.exists():
            raise _ToolPayloadError(
                INVALID_PATH_CODE,
                f"{field_name} does not exist: {resolved}",
            )
        if must_be_dir and not resolved.is_dir():
            raise _ToolPayloadError(
                INVALID_PATH_CODE,
                f"{field_name} is not a directory: {resolved}",
            )
        return resolved

    # ── JSON-RPC 2.0 / MCP Dispatch ─────────────────────────────────────────

    def handle_request(self, payload: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Dispatch one decoded JSON-RPC 2.0 payload (single message or batch)."""
        if isinstance(payload, list):
            if not payload:
                return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "empty batch")
            responses = [self._handle_message(item) for item in payload]
            filtered = [resp for resp in responses if resp is not None]
            return filtered if filtered else None
        return self._handle_message(payload)

    def _handle_message(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "message must be an object")
        message_id = message.get("id")
        is_notification = "id" not in message
        if message.get("jsonrpc") != "2.0":
            if is_notification:
                return None
            return _jsonrpc_error(message_id, JSONRPC_INVALID_REQUEST, 'jsonrpc must be "2.0"')
        method = message.get("method")
        if not isinstance(method, str):
            if is_notification:
                return None
            return _jsonrpc_error(message_id, JSONRPC_INVALID_REQUEST, "method must be a string")

        if method == "initialize":
            if is_notification:
                return None
            return _jsonrpc_result(
                message_id,
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "serverInfo": {
                        "name": MCP_MANAGER_SERVER_NAME,
                        "version": MCP_MANAGER_SERVER_VERSION,
                    },
                    "capabilities": {"tools": {"listChanged": False}},
                },
            )
        if method == "ping":
            return None if is_notification else _jsonrpc_result(message_id, {})
        if method == "tools/list":
            if is_notification:
                return None
            return _jsonrpc_result(
                message_id,
                {"tools": [tool.to_wire() for tool in self._tools]},
            )
        if method == "tools/call":
            if is_notification:
                return None
            return self._handle_tool_call(message_id, message.get("params"))
        if method.startswith("notifications/"):
            return None
        if is_notification:
            return None
        return _jsonrpc_error(message_id, JSONRPC_METHOD_NOT_FOUND, f"unknown method: {method}")

    def _handle_tool_call(self, message_id: Any, params: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            return _jsonrpc_error(
                message_id, JSONRPC_INVALID_PARAMS, "tools/call params must be an object"
            )
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _jsonrpc_error(
                message_id, JSONRPC_INVALID_PARAMS, "tools/call params.name must be a string"
            )
        if name not in self._tools_by_name:
            return _jsonrpc_error(message_id, JSONRPC_METHOD_NOT_FOUND, f"unknown tool: {name}")
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            return _jsonrpc_error(
                message_id, JSONRPC_INVALID_PARAMS, "tools/call params.arguments must be an object"
            )

        payload, is_error = self.call_tool(name, arguments)
        return _jsonrpc_result(
            message_id,
            {
                "content": [{"type": "text", "text": json.dumps(payload, sort_keys=True, default=str)}],
                "isError": is_error,
            },
        )

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> tuple[dict[str, Any], bool]:
        """Invoke a manager tool directly; returns ``(payload_dict, is_error)``."""
        args = dict(arguments or {})
        dispatch = {
            "init_app": self._tool_init_app,
            "validate_app": self._tool_validate_app,
            "run_preview": self._tool_run_preview,
            "list_apps": self._tool_list_apps,
            "install_app": self._tool_install_app,
            "update_app": self._tool_update_app,
            "uninstall_app": self._tool_uninstall_app,
            "attach_session": self._tool_attach_session,
        }
        handler = dispatch.get(name)
        if handler is None:
            return {"status": "error", "code": "UNKNOWN_TOOL", "message": f"unknown tool: {name}"}, True
        try:
            return handler(args), False
        except ConfirmationRequiredError as exc:
            self._emit_audit(
                "confirmation_required",
                tool=name,
                app_id=exc.request.app_id,
                content_sha256=exc.request.content_sha256,
            )
            return exc.to_payload(), False
        except _ToolPayloadError as exc:
            return exc.to_payload(), True
        except Exception as exc:  # noqa: BLE001 - structured MCP error surface
            return {
                "status": "error",
                "code": "TOOL_ERROR",
                "message": str(exc),
            }, True

    def serve_stdio(
        self,
        in_stream: TextIO | None = None,
        out_stream: TextIO | None = None,
    ) -> int:
        """Serve newline-delimited JSON-RPC 2.0 MCP requests over stdio until EOF."""
        reader = in_stream if in_stream is not None else sys.stdin
        writer = out_stream if out_stream is not None else sys.stdout

        def _emit(message: dict[str, Any] | list[dict[str, Any]]) -> None:
            writer.write(json.dumps(message, sort_keys=True) + "\n")
            writer.flush()

        for line in reader:
            if len(line) > _MAX_STDIO_LINE_BYTES:
                _emit(_jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "line too long"))
                continue
            stripped = line.strip()
            if not stripped:
                continue
            try:
                payload = json.loads(stripped)
            except ValueError:
                _emit(_jsonrpc_error(None, _JSONRPC_PARSE_ERROR, "parse error"))
                continue
            try:
                response = self.handle_request(payload)
            except Exception as exc:  # noqa: BLE001 - keep stdio loop alive on unexpected errors
                msg_id = payload.get("id") if isinstance(payload, dict) else None
                _emit(_jsonrpc_error(msg_id, JSONRPC_INTERNAL_ERROR, str(exc)))
                continue
            if response is not None:
                _emit(response)
        return 0

    # ── Tool 1: init_app ────────────────────────────────────────────────────

    def _tool_init_app(self, args: dict[str, Any]) -> dict[str, Any]:
        from luvatrix_core.core.app_storage import sanitize_app_id

        target_dir = self._resolve_workspace_path(args.get("app_dir"), field_name="app_dir")
        if target_dir.is_symlink():
            raise _ToolPayloadError(INVALID_PATH_CODE, f"app_dir must not be a symlink: {target_dir}")
        if target_dir.exists():
            if not target_dir.is_dir():
                raise _ToolPayloadError(
                    INVALID_PATH_CODE, f"app_dir exists and is not a directory: {target_dir}"
                )
            if any(target_dir.iterdir()):
                raise _ToolPayloadError(
                    INVALID_PATH_CODE,
                    f"refusing to overwrite non-empty directory: {target_dir}",
                )

        raw_template = args.get("template", "python")
        if not isinstance(raw_template, str):
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "template must be a string")
        template_key = raw_template.strip().lower()
        if template_key in ("python", "basic"):
            normalized_template = "python"
        elif template_key in ("node", "polyglot"):
            normalized_template = "node"
        else:
            raise _ToolPayloadError(
                INVALID_ARGUMENT_CODE,
                f"unsupported template {raw_template!r}; expected 'python' or 'node'/'polyglot'",
            )

        raw_app_id = args.get("app_id")
        if raw_app_id is None:
            app_id = sanitize_app_id(_derive_default_app_id(target_dir))
        else:
            if not isinstance(raw_app_id, str):
                raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "app_id must be a string")
            app_id = sanitize_app_id(raw_app_id.strip())

        raw_title = args.get("title")
        if raw_title is None:
            title = target_dir.name.replace("_", " ").replace("-", " ").title() or "Luvatrix App"
        elif isinstance(raw_title, str) and raw_title.strip():
            title = raw_title.strip()
        else:
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "title must be a non-empty string")

        raw_platforms = args.get("platform_support")
        if raw_platforms is None:
            platforms = ("macos", "linux", "windows")
        else:
            if not isinstance(raw_platforms, list) or not all(
                isinstance(p, str) and p.strip() for p in raw_platforms
            ):
                raise _ToolPayloadError(
                    INVALID_ARGUMENT_CODE, "platform_support must be an array of non-empty strings"
                )
            platforms = tuple(p.strip().lower() for p in raw_platforms)

        if normalized_template == "python":
            files = _render_python_template_files(
                app_id=app_id, title=title, platform_support=platforms
            )
        else:
            files = _render_node_template_files(
                app_id=app_id, title=title, platform_support=platforms
            )

        target_dir.mkdir(parents=True, exist_ok=True)
        created: list[str] = []
        for rel_name, content in files.items():
            dest = target_dir / rel_name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            created.append(rel_name)

        self._emit_audit("init_app", app_id=app_id, template=normalized_template, app_dir=str(target_dir))
        return {
            "status": "ok",
            "app_dir": str(target_dir),
            "app_id": app_id,
            "title": title,
            "template": normalized_template,
            "platform_support": list(platforms),
            "created_files": sorted(created),
        }

    # ── Tool 2: validate_app ────────────────────────────────────────────────

    def _tool_validate_app(self, args: dict[str, Any]) -> dict[str, Any]:
        from luvatrix.app import check_app_install
        from luvatrix_core.core.capability_policy import (
            canonicalize_capability,
            compute_app_content_hash,
            parse_capability,
        )
        from luvatrix_core.install.snapshot import SNAPSHOT_IGNORE_NAMES

        app_dir = self._resolve_workspace_path(
            args.get("app_dir"), field_name="app_dir", must_exist=True, must_be_dir=True
        )
        render = args.get("render", "headless")
        if not isinstance(render, str) or not render.strip():
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "render must be a non-empty string")
        host_os = args.get("host_os")
        host_arch = args.get("host_arch")

        try:
            validation = check_app_install(
                app_dir,
                render=render.strip(),
                host_os=host_os,
                host_arch=host_arch,
            )
        except Exception as exc:  # noqa: BLE001 - report manifest/platform validation failure cleanly
            return {
                "status": "invalid",
                "valid": False,
                "app_dir": str(app_dir),
                "render": render.strip(),
                "errors": [str(exc)],
            }

        manifest = validation.manifest
        errors: list[str] = []
        if not validation.ok:
            hint = f" ({validation.install_hint})" if validation.install_hint else ""
            errors.append(
                f"missing optional modules for render={validation.render}: "
                + ", ".join(validation.missing_modules)
                + hint
            )

        required_caps: list[str] = []
        optional_caps: list[str] = []
        capability_tiers: dict[str, int] = {}
        for raw_cap in manifest.required_capabilities:
            try:
                canon = canonicalize_capability(raw_cap)
                required_caps.append(canon)
                capability_tiers[canon] = int(parse_capability(canon).tier)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"invalid required capability {raw_cap!r}: {exc}")

        for raw_cap in manifest.optional_capabilities:
            try:
                canon = canonicalize_capability(raw_cap)
                optional_caps.append(canon)
                capability_tiers[canon] = int(parse_capability(canon).tier)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"invalid optional capability {raw_cap!r}: {exc}")

        content_sha256: str | None = None
        try:
            content_sha256 = compute_app_content_hash(app_dir, ignore_names=SNAPSHOT_IGNORE_NAMES)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"failed to hash app directory: {exc}")

        is_valid = len(errors) == 0
        return {
            "status": "ok" if is_valid else "invalid",
            "valid": is_valid,
            "app_dir": str(app_dir),
            "app_id": manifest.app_id,
            "protocol_version": manifest.protocol_version,
            "runtime_kind": manifest.runtime_kind,
            "render": validation.render,
            "target_platform": validation.target_platform,
            "variant_id": validation.resolved_variant.variant_id,
            "content_sha256": content_sha256,
            "required_capabilities": sorted(set(required_caps)),
            "optional_capabilities": sorted(set(optional_caps)),
            "capability_tiers": capability_tiers,
            "required_extras": list(validation.required_extras),
            "missing_modules": list(validation.missing_modules),
            "errors": errors,
        }

    # ── Tool 3: run_preview ─────────────────────────────────────────────────

    def _tool_run_preview(self, args: dict[str, Any]) -> dict[str, Any]:
        from luvatrix.app import validate_app_install
        from luvatrix_core.core.app_runtime import read_app_display_config
        from luvatrix_core.core.capability_policy import CapabilityTier, parse_capability
        from luvatrix_core.core.hdi_thread import HDIThread
        from luvatrix_core.core.sensor_manager import SensorManagerThread
        from luvatrix_core.core.unified_runtime import UnifiedRuntime
        from luvatrix_core.core.window_matrix import WindowMatrix
        from luvatrix_core.targets.base import DisplayFrame, RenderTarget
        from luvatrix_core.targets.cpu_scene_target import CpuSceneTarget

        app_dir = self._resolve_workspace_path(
            args.get("app_dir"), field_name="app_dir", must_exist=True, must_be_dir=True
        )
        raw_ticks = args.get("ticks", 2)
        if isinstance(raw_ticks, bool) or not isinstance(raw_ticks, int) or raw_ticks < 1 or raw_ticks > 300:
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "ticks must be an integer between 1 and 300")

        capture_screenshot = bool(args.get("capture_screenshot", False))
        raw_screenshot_path = args.get("screenshot_path")
        screenshot_dest: Path | None = None
        if raw_screenshot_path is not None:
            screenshot_dest = self._resolve_workspace_path(
                raw_screenshot_path, field_name="screenshot_path"
            )
            capture_screenshot = True

        validation = validate_app_install(app_dir, render="headless")
        native_w, native_h, _bar_color, _title, _icon = read_app_display_config(app_dir)

        fallback_w = args.get("width", 160)
        fallback_h = args.get("height", 120)
        if (
            isinstance(fallback_w, bool)
            or not isinstance(fallback_w, int)
            or fallback_w <= 0
            or isinstance(fallback_h, bool)
            or not isinstance(fallback_h, int)
            or fallback_h <= 0
        ):
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "width and height must be positive integers")

        width = int(native_w) if native_w is not None else fallback_w
        height = int(native_h) if native_h is not None else fallback_h

        class _NoopHDISource:
            def poll(self, window_active: bool, ts_ns: int):  # noqa: ARG002
                return []

        class _PreviewTarget(RenderTarget):
            def __init__(self) -> None:
                self.started = False
                self.last_frame: DisplayFrame | None = None
                self.frames = 0

            def start(self) -> None:
                self.started = True

            def present_frame(self, frame: DisplayFrame) -> None:
                self.last_frame = frame
                self.frames += 1

            def stop(self) -> None:
                self.started = False

            def pump_events(self) -> None:
                pass

            def should_close(self) -> bool:
                return False

        def _tier0_only_decider(capability: str) -> bool:
            try:
                return parse_capability(capability).tier == CapabilityTier.TIER_0
            except ValueError:
                return False

        target = _PreviewTarget()
        scene_target = CpuSceneTarget(target)
        matrix = WindowMatrix(height=height, width=width)
        hdi = HDIThread(
            source=_NoopHDISource(),
            window_geometry_provider=lambda: (0.0, 0.0, float(width), float(height)),
            target_extent_provider=lambda: (float(width), float(height)),
        )
        sensors = SensorManagerThread(providers={})
        sensors.start()
        try:
            runtime = UnifiedRuntime(
                matrix=matrix,
                target=target,
                hdi=hdi,
                sensor_manager=sensors,
                capability_decider=_tier0_only_decider,
                logical_width_px=float(width),
                logical_height_px=float(height),
                scene_target=scene_target,
                render_mode="auto",
                host_os=validation.target_platform,
                mcp_enabled=False,
            )
            run_result = runtime.run_app(app_dir, max_ticks=raw_ticks, target_fps=120)
        finally:
            sensors.stop()

        frame_width = width
        frame_height = height
        frame_sha256: str | None = None
        written_screenshot: str | None = None

        if target.last_frame is not None:
            frame_width = int(target.last_frame.width)
            frame_height = int(target.last_frame.height)
            rgba_bytes = _extract_rgba_bytes(target.last_frame.rgba)
            frame_sha256 = hashlib.sha256(rgba_bytes).hexdigest()
            if capture_screenshot:
                png_bytes = _encode_rgba_png(frame_width, frame_height, rgba_bytes)
                if screenshot_dest is None:
                    fd, tmp_path = tempfile.mkstemp(prefix="luvatrix-preview-", suffix=".png")
                    os.close(fd)
                    screenshot_dest = Path(tmp_path)
                else:
                    screenshot_dest.parent.mkdir(parents=True, exist_ok=True)
                screenshot_dest.write_bytes(png_bytes)
                written_screenshot = str(screenshot_dest)

        return {
            "status": "ok",
            "app_id": validation.manifest.app_id,
            "app_dir": str(app_dir),
            "runtime_kind": validation.manifest.runtime_kind,
            "ticks_run": run_result.ticks_run,
            "frames_presented": run_result.frames_presented,
            "stopped_by_target_close": run_result.stopped_by_target_close,
            "stopped_by_energy_safety": run_result.stopped_by_energy_safety,
            "width": frame_width,
            "height": frame_height,
            "frame_sha256": frame_sha256,
            "screenshot_path": written_screenshot,
        }

    # ── Tool 4: list_apps ───────────────────────────────────────────────────

    def _tool_list_apps(self, args: dict[str, Any]) -> dict[str, Any]:
        include_sessions = bool(args.get("include_sessions", True))
        prune_stale = bool(args.get("prune_stale", True))

        manager = self._get_install_manager()
        statuses = manager.list_apps()

        sessions_payload: list[dict[str, Any]] = []
        sessions_dir_str: str | None = None
        if include_sessions:
            registry = self._get_session_registry()
            sessions_dir_str = str(registry.sessions_dir)
            for rec in registry.list_sessions(prune_stale=prune_stale):
                sessions_payload.append(rec.to_dict(include_token=False))

        return {
            "status": "ok",
            "install_root": str(manager.install_root),
            "sessions_dir": sessions_dir_str,
            "apps": [status.to_dict() for status in statuses],
            "sessions": sessions_payload,
        }

    # ── Tool 5: install_app (Confirmation-Gated) ────────────────────────────

    def _tool_install_app(self, args: dict[str, Any]) -> dict[str, Any]:
        from luvatrix.app import load_app_manifest
        from luvatrix_core.core.app_storage import sanitize_app_id
        from luvatrix_core.core.capability_policy import (
            canonicalize_capability,
            compute_app_content_hash,
        )
        from luvatrix_core.install.snapshot import SNAPSHOT_IGNORE_NAMES

        app_dir = self._resolve_workspace_path(
            args.get("app_dir"), field_name="app_dir", must_exist=True, must_be_dir=True
        )
        editable = bool(args.get("editable", False))
        replace_existing = bool(args.get("replace_existing", False))
        create_bundle = bool(args.get("create_bundle", True))
        raw_token = args.get("confirmation_token")
        if raw_token is not None and not isinstance(raw_token, str):
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "confirmation_token must be a string")

        # Pure read-only inspection BEFORE confirmation check -> zero writes if unconfirmed!
        manifest = load_app_manifest(app_dir)
        app_id = sanitize_app_id(manifest.app_id)
        content_sha256 = compute_app_content_hash(app_dir, ignore_names=SNAPSHOT_IGNORE_NAMES)
        required_caps = tuple(sorted({canonicalize_capability(c) for c in manifest.required_capabilities}))
        optional_caps = tuple(sorted({canonicalize_capability(c) for c in manifest.optional_capabilities}))
        all_caps = tuple(sorted(set(required_caps) | set(optional_caps)))

        request = ConfirmationRequest(
            action="install_app",
            app_id=app_id,
            content_sha256=content_sha256,
            capabilities=all_caps,
            required_capabilities=required_caps,
            optional_capabilities=optional_caps,
            source_path=str(app_dir),
            reason="Installing a Luvatrix app requires explicit human confirmation.",
            details={
                "editable": editable,
                "replace_existing": replace_existing,
                "runtime_kind": manifest.runtime_kind,
            },
        )
        confirmation_method = self._confirmation_gate.require_confirmation(
            request, confirmation_token=raw_token
        )

        manager = self._get_install_manager()
        result = manager.install_app(
            app_dir,
            editable=editable,
            approve_capabilities=True,
            replace_existing=replace_existing,
            create_bundle=create_bundle,
        )
        self._emit_audit(
            "install_app",
            app_id=result.record.app_id,
            content_sha256=result.record.content_hash,
            confirmation_method=confirmation_method,
        )
        return {
            "status": "installed",
            "confirmation_method": confirmation_method,
            "app_id": result.record.app_id,
            "content_sha256": result.record.content_hash,
            **result.to_dict(),
        }

    # ── Tool 6: update_app (Confirmation-Gated on Capability Expansion) ─────

    def _tool_update_app(self, args: dict[str, Any]) -> dict[str, Any]:
        from luvatrix_core.core.app_storage import sanitize_app_id
        from luvatrix_core.install.registry import AppNotInstalledError

        raw_app_id = args.get("app_id")
        if not isinstance(raw_app_id, str) or not raw_app_id.strip():
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "app_id must be a non-empty string")
        app_id = sanitize_app_id(raw_app_id.strip())

        raw_source = args.get("source")
        source_dir: Path | None = None
        if raw_source is not None:
            source_dir = self._resolve_workspace_path(
                raw_source, field_name="source", must_exist=True, must_be_dir=True
            )

        regenerate_bundle = bool(args.get("regenerate_bundle", True))
        raw_token = args.get("confirmation_token")
        if raw_token is not None and not isinstance(raw_token, str):
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "confirmation_token must be a string")

        manager = self._get_install_manager()
        try:
            plan = manager.registry.plan_update(app_id, source_dir, reverify_tier3=True)
        except AppNotInstalledError as exc:
            raise _ToolPayloadError(NOT_INSTALLED_CODE, str(exc), app_id=app_id) from exc

        added_caps = set(plan.capability_diff.added)
        reapproval_caps = set(plan.reapproval_capabilities)
        expanded_caps = tuple(sorted(added_caps | reapproval_caps))
        needs_confirmation = bool(plan.requires_reapproval or added_caps or self._confirm_all_updates)

        confirmation_method: str | None = None
        approve_capabilities = False
        if needs_confirmation:
            confirm_caps = expanded_caps
            if not confirm_caps:
                existing = manager.registry.get(app_id)
                confirm_caps = existing.all_capabilities if existing is not None else ()
            reason = (
                "Updating this app expands or escalates requested capabilities and requires "
                "explicit human re-confirmation."
                if expanded_caps
                else "Update confirmation policy requires explicit human confirmation."
            )
            request = ConfirmationRequest(
                action="update_app",
                app_id=plan.app_id,
                content_sha256=plan.new_hash,
                capabilities=confirm_caps,
                source_path=str(plan.source_path),
                reason=reason,
                details={
                    "old_hash": plan.old_hash,
                    "new_hash": plan.new_hash,
                    "added_capabilities": list(plan.added_capabilities),
                    "removed_capabilities": list(plan.removed_capabilities),
                    "reapproval_capabilities": list(plan.reapproval_capabilities),
                },
            )
            confirmation_method = self._confirmation_gate.require_confirmation(
                request, confirmation_token=raw_token
            )
            approve_capabilities = True

        result = manager.update_app(
            app_id,
            source=source_dir,
            approve_capabilities=approve_capabilities,
            regenerate_bundle=regenerate_bundle,
        )
        self._emit_audit(
            "update_app",
            app_id=result.record.app_id,
            content_sha256=result.record.content_hash,
            confirmation_method=confirmation_method,
        )
        return {
            "status": "updated",
            "confirmation_method": confirmation_method,
            "app_id": result.record.app_id,
            "content_sha256": result.record.content_hash,
            **result.to_dict(),
        }

    # ── Tool 7: uninstall_app (Confirmation-Gated) ──────────────────────────

    def _tool_uninstall_app(self, args: dict[str, Any]) -> dict[str, Any]:
        from luvatrix_core.core.app_storage import sanitize_app_id

        raw_app_id = args.get("app_id")
        if not isinstance(raw_app_id, str) or not raw_app_id.strip():
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "app_id must be a non-empty string")
        app_id = sanitize_app_id(raw_app_id.strip())
        purge_data = bool(args.get("purge_data", False))
        raw_token = args.get("confirmation_token")
        if raw_token is not None and not isinstance(raw_token, str):
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "confirmation_token must be a string")

        manager = self._get_install_manager()
        existing = manager.registry.get(app_id)
        if existing is None:
            raise _ToolPayloadError(
                NOT_INSTALLED_CODE,
                f"app {app_id!r} is not installed",
                app_id=app_id,
            )

        request = ConfirmationRequest(
            action="uninstall_app",
            app_id=existing.app_id,
            content_sha256=existing.content_hash,
            capabilities=existing.all_capabilities,
            required_capabilities=existing.required_capabilities,
            optional_capabilities=existing.optional_capabilities,
            source_path=existing.source_path,
            reason="Uninstalling a Luvatrix app requires explicit human confirmation.",
            details={
                "purge_data": purge_data,
                "mode": existing.mode,
                "source_workspace_preserved": True,
            },
        )
        confirmation_method = self._confirmation_gate.require_confirmation(
            request, confirmation_token=raw_token
        )

        result = manager.uninstall_app(existing.app_id, purge_data=purge_data)
        self._emit_audit(
            "uninstall_app",
            app_id=result.app_id,
            purge_data=purge_data,
            confirmation_method=confirmation_method,
        )
        return {
            "status": "uninstalled",
            "confirmation_method": confirmation_method,
            **result.to_dict(),
        }

    # ── Tool 8: attach_session (Fail-Closed ATTACH_DISABLED) ────────────────

    def _tool_attach_session(self, args: dict[str, Any]) -> dict[str, Any]:
        from luvatrix_core.core.mcp_sessions import (
            InvalidMcpSessionError,
            McpAttachDisabledError,
            McpSessionNotFoundError,
            sanitize_session_app_id,
        )

        raw_app_id = args.get("app_id")
        if not isinstance(raw_app_id, str) or not raw_app_id.strip():
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, "app_id must be a non-empty string")
        try:
            app_id = sanitize_session_app_id(raw_app_id.strip())
        except InvalidMcpSessionError as exc:
            raise _ToolPayloadError(INVALID_ARGUMENT_CODE, str(exc)) from exc

        prune_stale = bool(args.get("prune_stale", True))
        registry = self._get_session_registry()
        try:
            record = registry.resolve_attachable_session(app_id, prune_stale=prune_stale)
        except McpAttachDisabledError as exc:
            self._emit_audit("attach_session_denied", app_id=app_id, reason="attach_disabled")
            raise _ToolPayloadError(
                ATTACH_DISABLED_CODE,
                str(exc),
                app_id=app_id,
                attach_enabled=False,
            ) from exc
        except McpSessionNotFoundError as exc:
            raise _ToolPayloadError(
                SESSION_NOT_FOUND_CODE,
                str(exc),
                app_id=app_id,
            ) from exc

        session_path = registry.session_path(record.app_id)
        self._emit_audit("attach_session_resolved", app_id=record.app_id, pid=record.pid)
        return {
            "status": "ok",
            "app_id": record.app_id,
            "endpoint": record.endpoint,
            "pid": record.pid,
            "mode": record.mode,
            "started_at": record.started_at,
            "attach_enabled": record.attach_enabled,
            "capabilities": list(record.capabilities),
            "protocol_version": record.protocol_version,
            "session_path": str(session_path),
            "proxy_command": ["luvatrix", "mcp-proxy", str(session_path)],
        }


__all__ = [
    "ATTACH_DISABLED_CODE",
    "CONFIRMATION_REQUIRED_CODE",
    "DEFAULT_CONFIRMATION_TTL_S",
    "INVALID_ARGUMENT_CODE",
    "INVALID_PATH_CODE",
    "MCP_MANAGER_SERVER_NAME",
    "MCP_MANAGER_SERVER_VERSION",
    "NOT_INSTALLED_CODE",
    "SESSION_NOT_FOUND_CODE",
    "AuditCallback",
    "ConfirmFn",
    "ConfirmationGate",
    "ConfirmationRequest",
    "ConfirmationRequiredError",
    "LuvatrixMcpManagerServer",
]
