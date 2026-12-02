"""Capability security model, deterministic content hashing, and atomic permission store.

Implements the core primitives for Luvatrix's 4-tier capability policy:
- Deterministic SHA-256 content hashing over app directories with symlink-escape rejection.
- 4-tier capability classification and explicit scope parsing/normalization.
- Atomic ``permissions.json`` grant store keyed by ``(app_id, content_hash)`` with
  revocation and capability-diffing across app updates.
- ``PolicyCapabilityDecider`` compatible with ``AppRuntime`` / ``UnifiedRuntime``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum, StrEnum
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import sys
import tempfile
import threading
import time
import tomllib
from typing import Any, Callable, Collection, Iterable, Mapping

PERMISSIONS_SCHEMA_VERSION = 1

DEFAULT_HASH_IGNORE_NAMES: frozenset[str] = frozenset({".git", "__pycache__", ".luvatrix"})

_HASH_CHUNK_BYTES = 65536

_CAPABILITY_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(\.([a-z][a-z0-9_-]*|\*))*$")
_SENSOR_CAPABILITY_RE = re.compile(r"^sensor\.(\*|[a-z][a-z0-9_]*(\.[a-z0-9_]+)*)$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_MCP_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_AI_SCOPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

_TIER_0_EXACT: frozenset[str] = frozenset(
    {
        "window.write",
        "window.chrome",
        "hdi.keyboard",
        "hdi.mouse",
        "hdi.trackpad",
        "hdi.touch",
        "hdi.gamepad",
        "storage.app",
    }
)

_TIER_1_EXACT: frozenset[str] = frozenset(
    {
        "desktop.notifications",
        "desktop.tray",
        "desktop.shortcuts",
        "desktop.overlay",
        "desktop.clipboard.write",
        "secrets.app",
    }
)

_TIER_2_UNSCOPED: frozenset[str] = frozenset({"desktop.clipboard.read"})
_TIER_2_OPTIONAL_SCOPE: frozenset[str] = frozenset({"ai.sample"})
_TIER_2_REQUIRED_SCOPE: frozenset[str] = frozenset(
    {
        "fs.read",
        "fs.write",
        "network.hosts",
        "mcp.client",
    }
)

_TIER_3_EXACT: frozenset[str] = frozenset(
    {
        "host.fs.full",
        "host.process.exec",
        "host.pty",
        "network.any",
    }
)


class SymlinkEscapeError(ValueError):
    """Raised when a symlink inside an app directory resolves outside the app root."""


class InvalidCapabilityError(ValueError):
    """Raised when a capability string or its explicit scope is malformed."""


class PermissionStoreError(ValueError):
    """Raised when the persisted permissions store is corrupted or unsupported."""


class PolicyFileError(ValueError):
    """Raised when a capability policy file is missing, unreadable, or malformed."""


class CapabilityTier(IntEnum):
    """Four-tier capability risk classification defined by the locked architecture spec."""

    TIER_0 = 0
    TIER_1 = 1
    TIER_2 = 2
    TIER_3 = 3


class PermissionDecision(StrEnum):
    """Recorded decision for a capability under an ``(app_id, content_hash)`` key."""

    GRANTED = "granted"
    DENIED = "denied"
    UNDECIDED = "undecided"


@dataclass(frozen=True)
class ParsedCapability:
    """Normalized representation and security tier of a declared capability."""

    raw: str
    canonical: str
    name: str
    scope: str | None
    tier: CapabilityTier
    known: bool = True


@dataclass(frozen=True)
class CapabilityGrant:
    """Single persisted grant or denial entry for one canonical capability."""

    capability: str
    decision: PermissionDecision
    tier: CapabilityTier
    updated_at_ns: int
    source: str = "user"
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "decision": str(self.decision),
            "tier": int(self.tier),
            "updated_at_ns": int(self.updated_at_ns),
            "source": str(self.source),
        }
        if self.reason is not None:
            payload["reason"] = self.reason
        return payload

    @classmethod
    def from_dict(cls, capability: str, raw: dict[str, Any]) -> CapabilityGrant:
        if not isinstance(raw, dict):
            raise PermissionStoreError(f"invalid grant record for capability {capability!r}")
        decision_raw = raw.get("decision")
        if decision_raw not in (PermissionDecision.GRANTED, PermissionDecision.DENIED):
            raise PermissionStoreError(f"invalid decision {decision_raw!r} for capability {capability!r}")
        try:
            parsed = parse_capability(capability)
        except InvalidCapabilityError as exc:
            raise PermissionStoreError(f"invalid capability in store: {capability!r}: {exc}") from exc
        tier_raw = raw.get("tier", int(parsed.tier))
        if isinstance(tier_raw, bool) or not isinstance(tier_raw, int) or tier_raw not in (0, 1, 2, 3):
            raise PermissionStoreError(f"invalid tier {tier_raw!r} for capability {capability!r}")
        updated_at_ns = raw.get("updated_at_ns", 0)
        if isinstance(updated_at_ns, bool) or not isinstance(updated_at_ns, int):
            raise PermissionStoreError(f"invalid updated_at_ns for capability {capability!r}")
        source = raw.get("source", "user")
        if not isinstance(source, str) or not source:
            raise PermissionStoreError(f"invalid source for capability {capability!r}")
        reason = raw.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise PermissionStoreError(f"invalid reason for capability {capability!r}")
        return cls(
            capability=parsed.canonical,
            decision=PermissionDecision(decision_raw),
            tier=CapabilityTier(tier_raw),
            updated_at_ns=updated_at_ns,
            source=source,
            reason=reason,
        )


@dataclass(frozen=True)
class CapabilityUpdateDiff:
    """Capability delta computed when an app updates from one content hash to another."""

    app_id: str
    previous_content_hash: str | None
    new_content_hash: str
    carried_over_grants: tuple[str, ...]
    carried_over_denials: tuple[str, ...]
    added: tuple[str, ...]
    removed: tuple[str, ...]
    reverify_required: tuple[str, ...]
    escalated: tuple[str, ...]
    previous_max_tier: CapabilityTier | None
    new_max_tier: CapabilityTier | None
    tier_increased: bool

    @property
    def requires_reconsent(self) -> bool:
        return bool(self.escalated)


def compute_app_content_hash(
    app_dir: str | Path,
    *,
    ignore_names: Collection[str] | None = None,
) -> str:
    """Compute a deterministic SHA-256 hex digest over ``app_dir``.

    - Traverses entries in stable lexicographic order (POSIX relative paths).
    - Ignores directory/file names in ``ignore_names`` (defaults to
      ``.git``, ``__pycache__``, ``.luvatrix``).
    - Rejects symlinks whose resolved target escapes ``app_dir`` with
      ``SymlinkEscapeError``, broken internal symlinks with ``ValueError``,
      and special files (FIFOs, sockets, device nodes) with ``ValueError``.
    """
    app_path = Path(app_dir)
    if not app_path.exists():
        raise FileNotFoundError(f"app directory not found: {app_path}")
    if not app_path.is_dir():
        raise NotADirectoryError(f"app path is not a directory: {app_path}")

    root = app_path.resolve(strict=True)
    ignored = frozenset(DEFAULT_HASH_IGNORE_NAMES if ignore_names is None else ignore_names)
    hasher = hashlib.sha256()

    def _walk(current: Path) -> None:
        with os.scandir(current) as it:
            entries = sorted(it, key=lambda entry: entry.name)
        for entry in entries:
            if entry.name in ignored:
                continue
            entry_path = Path(entry.path)
            rel_posix = entry_path.relative_to(root).as_posix()
            lst = os.lstat(entry.path)
            mode = lst.st_mode

            if stat.S_ISLNK(mode):
                resolved = entry_path.resolve(strict=False)
                if not resolved.is_relative_to(root):
                    raise SymlinkEscapeError(f"symlink escapes app root: {rel_posix} -> {resolved}")
                if not resolved.exists():
                    raise ValueError(f"broken symlink in app directory: {rel_posix}")
                rel_target = resolved.relative_to(root).as_posix()
                hasher.update(b"L\x00")
                hasher.update(rel_posix.encode("utf-8"))
                hasher.update(b"\x00")
                hasher.update(rel_target.encode("utf-8"))
                hasher.update(b"\n")
            elif stat.S_ISDIR(mode):
                hasher.update(b"D\x00")
                hasher.update(rel_posix.encode("utf-8"))
                hasher.update(b"\x00\n")
                _walk(entry_path)
            elif stat.S_ISREG(mode):
                hasher.update(b"F\x00")
                hasher.update(rel_posix.encode("utf-8"))
                hasher.update(b"\x00")
                hasher.update(str(lst.st_size).encode("ascii"))
                hasher.update(b"\x00")
                with entry_path.open("rb") as fh:
                    while True:
                        chunk = fh.read(_HASH_CHUNK_BYTES)
                        if not chunk:
                            break
                        hasher.update(chunk)
                hasher.update(b"\n")
            else:
                raise ValueError(f"unsupported special file in app directory: {rel_posix}")

    _walk(root)
    return hasher.hexdigest()


def parse_capability(capability: str) -> ParsedCapability:
    """Parse, validate, normalize, and classify a capability declaration."""
    if not isinstance(capability, str) or not capability:
        raise InvalidCapabilityError("capability must be a non-empty string")
    if capability != capability.strip() or _CONTROL_CHARS_RE.search(capability):
        raise InvalidCapabilityError(f"capability contains invalid whitespace or control characters: {capability!r}")

    if ":" in capability:
        name, raw_scope = capability.split(":", 1)
    else:
        name, raw_scope = capability, None

    if not _CAPABILITY_NAME_RE.fullmatch(name):
        raise InvalidCapabilityError(f"invalid capability name: {name!r}")

    if name in _TIER_2_REQUIRED_SCOPE:
        if raw_scope is None or not raw_scope.strip():
            raise InvalidCapabilityError(f"capability {name!r} requires a non-empty ':scope'")
        if name in ("fs.read", "fs.write"):
            scope = _normalize_fs_scope(name, raw_scope)
            tier = CapabilityTier.TIER_3 if scope == "/" else CapabilityTier.TIER_2
            return ParsedCapability(
                raw=capability,
                canonical=f"{name}:{scope}",
                name=name,
                scope=scope,
                tier=tier,
                known=True,
            )
        if name == "network.hosts":
            scope = _normalize_network_host_scope(raw_scope)
            return ParsedCapability(
                raw=capability,
                canonical=f"{name}:{scope}",
                name=name,
                scope=scope,
                tier=CapabilityTier.TIER_2,
                known=True,
            )
        scope = _normalize_mcp_client_scope(raw_scope)
        return ParsedCapability(
            raw=capability,
            canonical=f"{name}:{scope}",
            name=name,
            scope=scope,
            tier=CapabilityTier.TIER_2,
            known=True,
        )

    if name in _TIER_2_OPTIONAL_SCOPE:
        if raw_scope is None:
            return ParsedCapability(
                raw=capability,
                canonical=name,
                name=name,
                scope=None,
                tier=CapabilityTier.TIER_2,
                known=True,
            )
        scope = _normalize_ai_scope(raw_scope)
        return ParsedCapability(
            raw=capability,
            canonical=f"{name}:{scope}",
            name=name,
            scope=scope,
            tier=CapabilityTier.TIER_2,
            known=True,
        )

    if name in _TIER_0_EXACT:
        _reject_unexpected_scope(name, raw_scope)
        return ParsedCapability(raw=capability, canonical=name, name=name, scope=None, tier=CapabilityTier.TIER_0, known=True)

    if name in _TIER_1_EXACT or _SENSOR_CAPABILITY_RE.fullmatch(name):
        _reject_unexpected_scope(name, raw_scope)
        return ParsedCapability(raw=capability, canonical=name, name=name, scope=None, tier=CapabilityTier.TIER_1, known=True)

    if name in _TIER_2_UNSCOPED:
        _reject_unexpected_scope(name, raw_scope)
        return ParsedCapability(raw=capability, canonical=name, name=name, scope=None, tier=CapabilityTier.TIER_2, known=True)

    if name in _TIER_3_EXACT:
        _reject_unexpected_scope(name, raw_scope)
        return ParsedCapability(raw=capability, canonical=name, name=name, scope=None, tier=CapabilityTier.TIER_3, known=True)

    # Unrecognized capabilities fail closed to Tier 3 so they are never silently granted.
    if raw_scope is not None:
        if not raw_scope.strip():
            raise InvalidCapabilityError(f"capability {name!r} has an empty scope")
        canonical = f"{name}:{raw_scope}"
    else:
        canonical = name
    return ParsedCapability(
        raw=capability,
        canonical=canonical,
        name=name,
        scope=raw_scope,
        tier=CapabilityTier.TIER_3,
        known=False,
    )


def classify_capability(capability: str) -> CapabilityTier:
    """Return the ``CapabilityTier`` (0–3) for a capability string."""
    return parse_capability(capability).tier


def canonicalize_capability(capability: str) -> str:
    """Return the validated canonical form of a capability string."""
    return parse_capability(capability).canonical


def _reject_unexpected_scope(name: str, raw_scope: str | None) -> None:
    if raw_scope is not None:
        raise InvalidCapabilityError(f"capability {name!r} does not accept a ':scope' suffix")


def _normalize_fs_scope(name: str, raw_scope: str) -> str:
    scope = raw_scope.strip()
    if not scope:
        raise InvalidCapabilityError(f"{name} scope must be non-empty")
    if scope == "*":
        raise InvalidCapabilityError(f"wildcard '*' is not allowed for {name}; use 'host.fs.full'")
    if "\\" in scope:
        raise InvalidCapabilityError(f"{name} scope must use POSIX '/' separators: {raw_scope!r}")
    parts = scope.split("/")
    if ".." in parts:
        raise InvalidCapabilityError(f"{name} scope must not contain '..' path traversal: {raw_scope!r}")
    if scope == "~":
        return "~"
    if scope.startswith("~/"):
        tail = posixpath.normpath(scope[2:])
        if tail == ".":
            return "~"
        if tail == ".." or tail.startswith("../"):
            raise InvalidCapabilityError(f"{name} scope must not traverse above '~': {raw_scope!r}")
        return f"~/{tail}"
    normalized = posixpath.normpath(scope)
    if normalized.startswith("//"):
        normalized = "/" + normalized.lstrip("/")
    if normalized == ".." or normalized.startswith("../"):
        raise InvalidCapabilityError(f"{name} scope must not contain '..' path traversal: {raw_scope!r}")
    return normalized


def _normalize_network_host_scope(raw_scope: str) -> str:
    scope = raw_scope.lower()
    if any(ch.isspace() for ch in scope):
        raise InvalidCapabilityError(f"network.hosts scope must not contain whitespace: {raw_scope!r}")
    if "://" in scope or "/" in scope or "@" in scope or "?" in scope or "#" in scope:
        raise InvalidCapabilityError(f"network.hosts scope must be a hostname (no scheme or path): {raw_scope!r}")
    if scope == "*":
        raise InvalidCapabilityError("wildcard '*' is not a valid network.hosts domain; use 'network.any'")

    host = scope
    port_suffix = ""
    if ":" in scope:
        host_part, port_part = scope.rsplit(":", 1)
        if not port_part.isdigit():
            raise InvalidCapabilityError(f"invalid port in network.hosts scope: {raw_scope!r}")
        port = int(port_part)
        if port < 1 or port > 65535:
            raise InvalidCapabilityError(f"port out of range in network.hosts scope: {raw_scope!r}")
        host = host_part
        port_suffix = f":{port}"

    if not host or len(host) > 253:
        raise InvalidCapabilityError(f"invalid hostname in network.hosts scope: {raw_scope!r}")

    wildcard = False
    check_host = host
    if host.startswith("*."):
        wildcard = True
        check_host = host[2:]
        if "." not in check_host:
            raise InvalidCapabilityError(f"wildcard domain must include at least two labels: {raw_scope!r}")

    labels = check_host.split(".")
    if any(not _DNS_LABEL_RE.fullmatch(label) for label in labels):
        raise InvalidCapabilityError(f"invalid hostname label in network.hosts scope: {raw_scope!r}")

    normalized_host = f"*.{check_host}" if wildcard else check_host
    return f"{normalized_host}{port_suffix}"


def _normalize_mcp_client_scope(raw_scope: str) -> str:
    if any(ch.isspace() for ch in raw_scope):
        raise InvalidCapabilityError(f"mcp.client scope must not contain whitespace: {raw_scope!r}")
    parts = raw_scope.split(":")
    if len(parts) > 2:
        raise InvalidCapabilityError(f"mcp.client scope accepts '<server>' or '<server>:<tool>': {raw_scope!r}")
    for segment in parts:
        if not segment or not _MCP_TOKEN_RE.fullmatch(segment):
            raise InvalidCapabilityError(f"invalid mcp.client scope segment {segment!r} in {raw_scope!r}")
    return ":".join(parts)


def _normalize_ai_scope(raw_scope: str) -> str:
    if not raw_scope or raw_scope.endswith(":") or not _AI_SCOPE_RE.fullmatch(raw_scope):
        raise InvalidCapabilityError(f"invalid ai.sample scope: {raw_scope!r}")
    return raw_scope.lower()


def default_permissions_store_path() -> Path:
    """Return the platform-appropriate default path for ``permissions.json``."""
    env_override = os.environ.get("LUVATRIX_PERMISSIONS_PATH")
    if env_override is not None and env_override.strip():
        return Path(env_override.strip()).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Luvatrix" / "permissions.json"
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "Luvatrix" / "permissions.json"
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "luvatrix" / "permissions.json"


class PermissionStore:
    """Atomic, thread-safe JSON grant store keyed by ``(app_id, content_hash)``."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._records: dict[str, dict[str, Any]] = {}
        self.reload()

    @property
    def path(self) -> Path:
        return self._path

    def reload(self) -> None:
        """Load the store from disk, failing closed on corruption or unsupported schema."""
        with self._lock:
            if not self._path.exists():
                self._records = {}
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise PermissionStoreError(f"failed to load permissions store {self._path}: {exc}") from exc
            self._records = _parse_store_payload(raw)

    def grant(
        self,
        app_id: str,
        content_hash: str,
        capability: str,
        *,
        source: str = "user",
        reason: str | None = None,
    ) -> CapabilityGrant:
        """Persist a ``GRANTED`` decision for ``(app_id, content_hash, capability)``."""
        return self._record_decision(
            app_id=app_id,
            content_hash=content_hash,
            capability=capability,
            decision=PermissionDecision.GRANTED,
            source=source,
            reason=reason,
        )

    def deny(
        self,
        app_id: str,
        content_hash: str,
        capability: str,
        *,
        source: str = "user",
        reason: str | None = None,
    ) -> CapabilityGrant:
        """Persist a ``DENIED`` decision for ``(app_id, content_hash, capability)``."""
        return self._record_decision(
            app_id=app_id,
            content_hash=content_hash,
            capability=capability,
            decision=PermissionDecision.DENIED,
            source=source,
            reason=reason,
        )

    def revoke(
        self,
        app_id: str,
        capability: str | None = None,
        *,
        content_hash: str | None = None,
    ) -> int:
        """Revoke one capability or all capabilities for an app / content hash.

        Returns the number of grant/denial entries removed.
        """
        _validate_non_empty(app_id, "app_id")
        if content_hash is not None:
            _validate_non_empty(content_hash, "content_hash")
        canonical = canonicalize_capability(capability) if capability is not None else None

        with self._lock:
            candidate = _clone_records(self._records)
            app_entry = candidate.get(app_id)
            if app_entry is None:
                return 0
            hashes: dict[str, dict[str, Any]] = app_entry["hashes"]
            removed = 0

            if canonical is None and content_hash is None:
                for hash_rec in hashes.values():
                    removed += len(hash_rec["grants"])
                del candidate[app_id]
            elif canonical is None and content_hash is not None:
                hash_rec = hashes.pop(content_hash, None)
                if hash_rec is not None:
                    removed += len(hash_rec["grants"])
                if not hashes:
                    del candidate[app_id]
                elif app_entry.get("latest_content_hash") == content_hash:
                    app_entry["latest_content_hash"] = _select_latest_hash(hashes)
            elif canonical is not None and content_hash is not None:
                hash_rec = hashes.get(content_hash)
                if hash_rec is not None and canonical in hash_rec["grants"]:
                    del hash_rec["grants"][canonical]
                    hash_rec["updated_at_ns"] = time.time_ns()
                    removed += 1
                    if not hash_rec["grants"]:
                        del hashes[content_hash]
                        if not hashes:
                            del candidate[app_id]
                        elif app_entry.get("latest_content_hash") == content_hash:
                            app_entry["latest_content_hash"] = _select_latest_hash(hashes)
            else:
                empty_hashes: list[str] = []
                for h_key, hash_rec in hashes.items():
                    if canonical in hash_rec["grants"]:
                        del hash_rec["grants"][canonical]
                        hash_rec["updated_at_ns"] = time.time_ns()
                        removed += 1
                    if not hash_rec["grants"]:
                        empty_hashes.append(h_key)
                for h_key in empty_hashes:
                    del hashes[h_key]
                if not hashes:
                    del candidate[app_id]
                elif app_entry.get("latest_content_hash") not in hashes:
                    app_entry["latest_content_hash"] = _select_latest_hash(hashes)

            if removed > 0:
                self._persist_atomic(candidate)
                self._records = candidate
            return removed

    def get_grant(self, app_id: str, content_hash: str, capability: str) -> CapabilityGrant | None:
        """Return the recorded ``CapabilityGrant`` for ``(app_id, content_hash, capability)``, or ``None``."""
        canonical = canonicalize_capability(capability)
        with self._lock:
            app_entry = self._records.get(app_id)
            if app_entry is None:
                return None
            hash_rec = app_entry["hashes"].get(content_hash)
            if hash_rec is None:
                return None
            return hash_rec["grants"].get(canonical)

    def get_decision(self, app_id: str, content_hash: str, capability: str) -> PermissionDecision:
        """Return ``GRANTED``, ``DENIED``, or ``UNDECIDED`` for ``(app_id, content_hash, capability)``."""
        grant = self.get_grant(app_id, content_hash, capability)
        if grant is None:
            return PermissionDecision.UNDECIDED
        return grant.decision

    def list_grants(
        self,
        app_id: str,
        *,
        content_hash: str | None = None,
    ) -> dict[str, CapabilityGrant]:
        """Return a copy of all grants for ``app_id`` (defaults to ``latest_content_hash``)."""
        with self._lock:
            app_entry = self._records.get(app_id)
            if app_entry is None:
                return {}
            target_hash = content_hash if content_hash is not None else app_entry.get("latest_content_hash")
            if not target_hash:
                return {}
            hash_rec = app_entry["hashes"].get(target_hash)
            if hash_rec is None:
                return {}
            return dict(hash_rec["grants"])

    def list_apps(self) -> list[str]:
        """Return sorted app IDs that have recorded permissions."""
        with self._lock:
            return sorted(self._records.keys())

    def latest_content_hash(self, app_id: str) -> str | None:
        """Return the most recently recorded content hash for ``app_id``, or ``None``."""
        with self._lock:
            app_entry = self._records.get(app_id)
            if app_entry is None:
                return None
            latest = app_entry.get("latest_content_hash")
            return str(latest) if isinstance(latest, str) and latest else None

    def diff_capabilities(
        self,
        app_id: str,
        new_content_hash: str,
        requested_capabilities: Iterable[str],
        *,
        previous_content_hash: str | None = None,
        reverify_tier3: bool = True,
    ) -> CapabilityUpdateDiff:
        """Compute capability carry-over and escalations for an app update without mutating state."""
        _validate_non_empty(app_id, "app_id")
        _validate_non_empty(new_content_hash, "new_content_hash")

        parsed_requested: dict[str, ParsedCapability] = {}
        for raw_cap in requested_capabilities:
            parsed = parse_capability(raw_cap)
            parsed_requested[parsed.canonical] = parsed
        requested_sorted = sorted(parsed_requested.keys())

        with self._lock:
            prev_hash = (
                previous_content_hash
                if previous_content_hash is not None
                else self.latest_content_hash(app_id)
            )
            prev_grants: dict[str, CapabilityGrant] = {}
            if prev_hash is not None:
                prev_grants = self.list_grants(app_id, content_hash=prev_hash)

        carried_over_grants: list[str] = []
        carried_over_denials: list[str] = []
        added: list[str] = []
        reverify_required: list[str] = []

        hash_changed = prev_hash != new_content_hash
        for cap in requested_sorted:
            parsed = parsed_requested[cap]
            prev = prev_grants.get(cap)
            if prev is not None and prev.decision == PermissionDecision.GRANTED:
                if reverify_tier3 and hash_changed and parsed.tier == CapabilityTier.TIER_3:
                    reverify_required.append(cap)
                else:
                    carried_over_grants.append(cap)
            elif prev is not None and prev.decision == PermissionDecision.DENIED:
                carried_over_denials.append(cap)
            else:
                added.append(cap)

        requested_set = set(requested_sorted)
        removed = sorted(cap for cap in prev_grants if cap not in requested_set)
        escalated = sorted(set(added) | set(reverify_required))

        prev_granted_tiers = [
            parse_capability(cap).tier
            for cap, grant in prev_grants.items()
            if grant.decision == PermissionDecision.GRANTED
        ]
        previous_max_tier = max(prev_granted_tiers) if prev_granted_tiers else None
        new_max_tier = max((p.tier for p in parsed_requested.values()), default=None)

        if new_max_tier is None:
            tier_increased = False
        elif previous_max_tier is None:
            tier_increased = new_max_tier > CapabilityTier.TIER_0
        else:
            tier_increased = new_max_tier > previous_max_tier

        return CapabilityUpdateDiff(
            app_id=app_id,
            previous_content_hash=prev_hash,
            new_content_hash=new_content_hash,
            carried_over_grants=tuple(carried_over_grants),
            carried_over_denials=tuple(carried_over_denials),
            added=tuple(added),
            removed=tuple(removed),
            reverify_required=tuple(reverify_required),
            escalated=tuple(escalated),
            previous_max_tier=previous_max_tier,
            new_max_tier=new_max_tier,
            tier_increased=tier_increased,
        )

    def apply_update(
        self,
        app_id: str,
        new_content_hash: str,
        requested_capabilities: Iterable[str],
        *,
        previous_content_hash: str | None = None,
        reverify_tier3: bool = True,
        prune_previous_hash: bool = False,
    ) -> CapabilityUpdateDiff:
        """Carry over unchanged grants/denials to ``new_content_hash`` and persist atomically.

        Newly added or escalated capabilities are NOT auto-granted; they remain
        ``UNDECIDED`` and are reported in ``diff.escalated``.
        """
        with self._lock:
            diff = self.diff_capabilities(
                app_id,
                new_content_hash,
                requested_capabilities,
                previous_content_hash=previous_content_hash,
                reverify_tier3=reverify_tier3,
            )
            prev_grants = (
                self.list_grants(app_id, content_hash=diff.previous_content_hash)
                if diff.previous_content_hash is not None
                else {}
            )

            candidate = _clone_records(self._records)
            app_entry = candidate.setdefault(
                app_id,
                {"latest_content_hash": new_content_hash, "hashes": {}},
            )
            now_ns = time.time_ns()
            new_grants: dict[str, CapabilityGrant] = {}
            for cap in diff.carried_over_grants:
                prev = prev_grants[cap]
                new_grants[cap] = CapabilityGrant(
                    capability=cap,
                    decision=PermissionDecision.GRANTED,
                    tier=prev.tier,
                    updated_at_ns=now_ns,
                    source=prev.source,
                    reason=prev.reason,
                )
            for cap in diff.carried_over_denials:
                prev = prev_grants[cap]
                new_grants[cap] = CapabilityGrant(
                    capability=cap,
                    decision=PermissionDecision.DENIED,
                    tier=prev.tier,
                    updated_at_ns=now_ns,
                    source=prev.source,
                    reason=prev.reason,
                )

            app_entry["hashes"][new_content_hash] = {
                "app_id": app_id,
                "content_hash": new_content_hash,
                "updated_at_ns": now_ns,
                "grants": new_grants,
            }
            app_entry["latest_content_hash"] = new_content_hash

            if (
                prune_previous_hash
                and diff.previous_content_hash is not None
                and diff.previous_content_hash != new_content_hash
            ):
                app_entry["hashes"].pop(diff.previous_content_hash, None)

            self._persist_atomic(candidate)
            self._records = candidate
            return diff

    def _record_decision(
        self,
        *,
        app_id: str,
        content_hash: str,
        capability: str,
        decision: PermissionDecision,
        source: str,
        reason: str | None,
    ) -> CapabilityGrant:
        _validate_non_empty(app_id, "app_id")
        _validate_non_empty(content_hash, "content_hash")
        _validate_non_empty(source, "source")
        parsed = parse_capability(capability)
        now_ns = time.time_ns()
        grant = CapabilityGrant(
            capability=parsed.canonical,
            decision=decision,
            tier=parsed.tier,
            updated_at_ns=now_ns,
            source=source,
            reason=reason,
        )
        with self._lock:
            candidate = _clone_records(self._records)
            app_entry = candidate.setdefault(
                app_id,
                {"latest_content_hash": content_hash, "hashes": {}},
            )
            hash_rec = app_entry["hashes"].setdefault(
                content_hash,
                {
                    "app_id": app_id,
                    "content_hash": content_hash,
                    "updated_at_ns": now_ns,
                    "grants": {},
                },
            )
            hash_rec["grants"][parsed.canonical] = grant
            hash_rec["updated_at_ns"] = now_ns
            app_entry["latest_content_hash"] = content_hash
            self._persist_atomic(candidate)
            self._records = candidate
            return grant

    def _persist_atomic(self, records: dict[str, dict[str, Any]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = _serialize_store_payload(records)
        fd, tmp_name = tempfile.mkstemp(
            dir=self._path.parent,
            prefix=".permissions.",
            suffix=".tmp",
        )
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self._path)
            if os.name != "nt":
                os.chmod(self._path, 0o600)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)


_POLICY_RULE_KEYS: frozenset[str] = frozenset({"grant", "deny", "auto_grant_tier0", "deny_all"})
_POLICY_TOP_KEYS: frozenset[str] = _POLICY_RULE_KEYS | frozenset({"schema_version", "description", "apps"})
_PERMISSIONS_TOGGLE_PREFIX = "permissions.toggle."
PERMISSIONS_RESET_ACTION_ID = "permissions.reset"


@dataclass(frozen=True)
class CapabilityPolicyRule:
    """Declarative grant/deny rule block inside a capability policy file."""

    grant: frozenset[str] = frozenset()
    deny: frozenset[str] = frozenset()
    auto_grant_tier0: bool | None = None
    deny_all: bool | None = None


@dataclass(frozen=True)
class ResolvedAppPolicy:
    """Effective capability policy resolved for a single ``app_id``."""

    app_id: str
    grant: frozenset[str]
    deny: frozenset[str]
    auto_grant_tier0: bool
    deny_all: bool


@dataclass(frozen=True)
class CapabilityPolicyConfig:
    """Parsed JSON or TOML capability policy file."""

    default_rule: CapabilityPolicyRule
    app_rules: Mapping[str, CapabilityPolicyRule]
    source_path: Path | None = None

    def resolve_for_app(self, app_id: str) -> ResolvedAppPolicy:
        _validate_non_empty(app_id, "app_id")
        app_rule = self.app_rules.get(app_id)

        effective_deny_all = (
            app_rule.deny_all
            if (app_rule is not None and app_rule.deny_all is not None)
            else (self.default_rule.deny_all if self.default_rule.deny_all is not None else False)
        )
        effective_auto_tier0 = (
            app_rule.auto_grant_tier0
            if (app_rule is not None and app_rule.auto_grant_tier0 is not None)
            else (
                self.default_rule.auto_grant_tier0
                if self.default_rule.auto_grant_tier0 is not None
                else True
            )
        )

        # Fail closed on same-level conflict: default deny beats default grant.
        grants = set(self.default_rule.grant) - set(self.default_rule.deny)
        denies = set(self.default_rule.deny)

        if app_rule is not None:
            # App-specific grant overrides inherited default deny, then app-specific deny wins.
            grants |= set(app_rule.grant)
            denies -= set(app_rule.grant)
            denies |= set(app_rule.deny)
            grants -= set(app_rule.deny)

        return ResolvedAppPolicy(
            app_id=app_id,
            grant=frozenset(grants),
            deny=frozenset(denies),
            auto_grant_tier0=bool(effective_auto_tier0),
            deny_all=bool(effective_deny_all),
        )


def _parse_policy_cap_list(raw: Any, field_name: str) -> frozenset[str]:
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise PolicyFileError(f"policy field {field_name!r} must be a list of capability strings")
    canonical: set[str] = set()
    for cap in raw:
        try:
            canonical.add(canonicalize_capability(cap))
        except InvalidCapabilityError as exc:
            raise PolicyFileError(f"invalid capability in {field_name!r}: {cap!r}: {exc}") from exc
    return frozenset(canonical)


def _parse_policy_rule_block(raw: Any, *, context: str, allowed_keys: frozenset[str]) -> CapabilityPolicyRule:
    if not isinstance(raw, dict):
        raise PolicyFileError(f"{context} must be a mapping/object")
    unknown = sorted(set(raw.keys()) - allowed_keys)
    if unknown:
        raise PolicyFileError(f"unknown key(s) in {context}: {', '.join(unknown)}")

    auto_tier0 = raw.get("auto_grant_tier0")
    if auto_tier0 is not None and not isinstance(auto_tier0, bool):
        raise PolicyFileError(f"{context}.auto_grant_tier0 must be a boolean")

    deny_all = raw.get("deny_all")
    if deny_all is not None and not isinstance(deny_all, bool):
        raise PolicyFileError(f"{context}.deny_all must be a boolean")

    grant_caps = _parse_policy_cap_list(raw.get("grant"), f"{context}.grant")
    deny_caps = _parse_policy_cap_list(raw.get("deny"), f"{context}.deny")
    return CapabilityPolicyRule(
        grant=grant_caps,
        deny=deny_caps,
        auto_grant_tier0=auto_tier0,
        deny_all=deny_all,
    )


def load_capability_policy_file(path: str | Path) -> CapabilityPolicyConfig:
    """Load and validate a JSON or TOML capability policy file (fail-closed)."""
    policy_path = Path(path)
    if not policy_path.exists():
        raise PolicyFileError(f"policy file not found: {policy_path}")
    if not policy_path.is_file():
        raise PolicyFileError(f"policy path is not a file: {policy_path}")

    try:
        text = policy_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PolicyFileError(f"failed to read policy file {policy_path}: {exc}") from exc

    try:
        if policy_path.suffix.lower() == ".toml":
            raw = tomllib.loads(text)
        else:
            raw = json.loads(text)
    except (json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PolicyFileError(f"failed to parse policy file {policy_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise PolicyFileError("policy file root must be an object/table")

    schema_version = raw.get("schema_version")
    if schema_version is not None and (isinstance(schema_version, bool) or schema_version != 1):
        raise PolicyFileError(f"unsupported policy file schema_version: {schema_version!r}")

    description = raw.get("description")
    if description is not None and not isinstance(description, str):
        raise PolicyFileError("policy file 'description' must be a string")

    default_rule = _parse_policy_rule_block(raw, context="policy", allowed_keys=_POLICY_TOP_KEYS)

    app_rules: dict[str, CapabilityPolicyRule] = {}
    apps_raw = raw.get("apps")
    if apps_raw is not None:
        if not isinstance(apps_raw, dict):
            raise PolicyFileError("policy file 'apps' must be an object/table mapping app_id to rules")
        for app_id, rule_raw in apps_raw.items():
            if not isinstance(app_id, str) or not app_id.strip():
                raise PolicyFileError(f"invalid app_id key in policy.apps: {app_id!r}")
            app_rules[app_id] = _parse_policy_rule_block(
                rule_raw,
                context=f"policy.apps.{app_id}",
                allowed_keys=_POLICY_RULE_KEYS,
            )

    return CapabilityPolicyConfig(
        default_rule=default_rule,
        app_rules=app_rules,
        source_path=policy_path,
    )


class PolicyCapabilityDecider:
    """Capability decider backed by ``PermissionStore`` and 4-tier classification.

    Callable directly as ``capability_decider(capability: str) -> bool`` in
    ``AppRuntime`` and ``UnifiedRuntime``.
    """

    def __init__(
        self,
        *,
        app_id: str,
        content_hash: str,
        store: PermissionStore,
        auto_grant_tier0: bool = True,
        deny_all: bool = False,
        prompt_callback: Callable[[ParsedCapability], bool] | None = None,
        persist_decisions: bool = True,
        audit_logger: Callable[[dict[str, object]], None] | None = None,
        policy_grants: Collection[str] | None = None,
        policy_denies: Collection[str] | None = None,
        cli_grants: Collection[str] | None = None,
    ) -> None:
        _validate_non_empty(app_id, "app_id")
        _validate_non_empty(content_hash, "content_hash")
        self._app_id = app_id
        self._content_hash = content_hash
        self._store = store
        self._auto_grant_tier0 = bool(auto_grant_tier0)
        self._deny_all = bool(deny_all)
        self._prompt_callback = prompt_callback
        self._persist_decisions = bool(persist_decisions)
        self._audit_logger = audit_logger
        self._policy_grants: frozenset[str] = frozenset(
            canonicalize_capability(cap) for cap in (policy_grants or ())
        )
        self._policy_denies: frozenset[str] = frozenset(
            canonicalize_capability(cap) for cap in (policy_denies or ())
        )
        self._cli_grants: frozenset[str] = frozenset(
            canonicalize_capability(cap) for cap in (cli_grants or ())
        )

    @property
    def app_id(self) -> str:
        return self._app_id

    @property
    def content_hash(self) -> str:
        return self._content_hash

    @property
    def store(self) -> PermissionStore:
        return self._store

    @property
    def deny_all(self) -> bool:
        return self._deny_all

    def decide(self, capability: str) -> bool:
        parsed = parse_capability(capability)

        if self._deny_all:
            self._audit("policy_denied", parsed, source="deny_all")
            return False

        if parsed.canonical in self._policy_denies:
            self._audit("policy_denied", parsed, source="policy_file")
            return False

        if parsed.canonical in self._policy_grants:
            self._audit("policy_granted", parsed, source="policy_file")
            return True

        if parsed.canonical in self._cli_grants:
            self._audit("policy_granted", parsed, source="cli_grant")
            return True

        decision = self._store.get_decision(self._app_id, self._content_hash, parsed.canonical)
        if decision == PermissionDecision.GRANTED:
            self._audit("policy_granted", parsed, source="store")
            return True
        if decision == PermissionDecision.DENIED:
            self._audit("policy_denied", parsed, source="store")
            return False

        if parsed.tier == CapabilityTier.TIER_0 and self._auto_grant_tier0:
            if self._persist_decisions:
                self._store.grant(
                    self._app_id,
                    self._content_hash,
                    parsed.canonical,
                    source="auto_tier0",
                )
            self._audit("policy_granted", parsed, source="auto_tier0")
            return True

        if self._prompt_callback is not None:
            approved = bool(self._prompt_callback(parsed))
            if self._persist_decisions:
                if approved:
                    self._store.grant(
                        self._app_id,
                        self._content_hash,
                        parsed.canonical,
                        source="prompt",
                    )
                else:
                    self._store.deny(
                        self._app_id,
                        self._content_hash,
                        parsed.canonical,
                        source="prompt",
                    )
            self._audit("policy_granted" if approved else "policy_denied", parsed, source="prompt")
            return approved

        self._audit("policy_denied", parsed, source="default_deny")
        return False

    def __call__(self, capability: str) -> bool:
        return self.decide(capability)

    def _audit(self, action: str, parsed: ParsedCapability, *, source: str) -> None:
        if self._audit_logger is None:
            return
        self._audit_logger(
            {
                "ts_ns": time.time_ns(),
                "action": action,
                "actor": "capability_policy",
                "app_id": self._app_id,
                "content_hash": self._content_hash,
                "capability": parsed.canonical,
                "tier": int(parsed.tier),
                "source": source,
                "sensor_type": parsed.canonical if parsed.name.startswith("sensor.") else "",
            }
        )


def build_runtime_capability_decider(
    *,
    app_id: str,
    app_dir: str | Path,
    declared_capabilities: Iterable[str] = (),
    store_path: str | Path | None = None,
    policy_file: str | Path | None = None,
    deny_all: bool = False,
    cli_grants: Collection[str] | None = None,
    prompt_callback: Callable[[ParsedCapability], bool] | None = None,
    audit_logger: Callable[[dict[str, object]], None] | None = None,
) -> PolicyCapabilityDecider:
    """Build a ``PolicyCapabilityDecider`` for a CLI/runtime app launch.

    - Computes the deterministic SHA-256 content hash for ``app_dir``.
    - Loads ``policy_file`` when supplied (ephemeral; does not mutate ``permissions.json``).
    - Carries over unchanged-scope grants across content-hash updates on store-backed runs,
      while leaving newly added, expanded-scope, or Tier 3 capabilities undecided (fail-closed).
    """
    _validate_non_empty(app_id, "app_id")
    content_hash = compute_app_content_hash(app_dir)
    resolved_store_path = Path(store_path) if store_path is not None else default_permissions_store_path()
    store = PermissionStore(resolved_store_path)

    resolved_policy: ResolvedAppPolicy | None = None
    if policy_file is not None:
        policy_cfg = load_capability_policy_file(policy_file)
        resolved_policy = policy_cfg.resolve_for_app(app_id)

    effective_deny_all = bool(deny_all) or (resolved_policy.deny_all if resolved_policy is not None else False)
    effective_auto_tier0 = resolved_policy.auto_grant_tier0 if resolved_policy is not None else True
    policy_grants = resolved_policy.grant if resolved_policy is not None else ()
    policy_denies = resolved_policy.deny if resolved_policy is not None else ()
    persist_decisions = (policy_file is None) and (not effective_deny_all)

    if persist_decisions:
        prev_hash = store.latest_content_hash(app_id)
        if prev_hash is not None and prev_hash != content_hash:
            prev_grants = store.list_grants(app_id, content_hash=prev_hash)
            if prev_grants:
                store.apply_update(app_id, content_hash, declared_capabilities)

    return PolicyCapabilityDecider(
        app_id=app_id,
        content_hash=content_hash,
        store=store,
        auto_grant_tier0=effective_auto_tier0,
        deny_all=effective_deny_all,
        prompt_callback=prompt_callback,
        persist_decisions=persist_decisions,
        audit_logger=audit_logger,
        policy_grants=policy_grants,
        policy_denies=policy_denies,
        cli_grants=cli_grants,
    )


@dataclass(frozen=True)
class PermissionsMenuAction:
    """Platform-agnostic menu item descriptor for ``<App> > Permissions`` UI integration."""

    action_id: str
    kind: str
    label: str
    capability: str | None = None
    tier: CapabilityTier | None = None
    decision: PermissionDecision | None = None
    checked: bool = False
    enabled: bool = True
    required: bool = False
    source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "kind": self.kind,
            "label": self.label,
            "capability": self.capability,
            "tier": int(self.tier) if self.tier is not None else None,
            "decision": str(self.decision) if self.decision is not None else None,
            "checked": self.checked,
            "enabled": self.enabled,
            "required": self.required,
            "source": self.source,
        }


@dataclass(frozen=True)
class PermissionsMenuToggleResult:
    """Result emitted after toggling or resetting a permission via the menu hook."""

    app_id: str
    content_hash: str
    action_id: str
    capability: str | None = None
    previous_decision: PermissionDecision | None = None
    new_decision: PermissionDecision | None = None
    removed_count: int = 0


@dataclass(frozen=True)
class PermissionsMenuModel:
    """Immutable view model for rendering an app's ``Permissions`` menu."""

    title: str
    app_id: str
    content_hash: str
    actions: tuple[PermissionsMenuAction, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "app_id": self.app_id,
            "content_hash": self.content_hash,
            "actions": [action.to_dict() for action in self.actions],
        }


def build_permissions_menu_model(
    store: PermissionStore,
    app_id: str,
    content_hash: str | None = None,
    *,
    declared_capabilities: Iterable[str] = (),
    required_capabilities: Collection[str] = (),
    include_reset_action: bool = True,
    title: str = "Permissions",
) -> PermissionsMenuModel:
    """Build a platform-agnostic ``PermissionsMenuModel`` for ``<App> > Permissions``."""
    _validate_non_empty(app_id, "app_id")
    target_hash = content_hash if content_hash is not None else (store.latest_content_hash(app_id) or "")
    stored_grants = store.list_grants(app_id, content_hash=target_hash) if target_hash else {}

    required_canonical: set[str] = {canonicalize_capability(cap) for cap in required_capabilities}
    parsed_by_cap: dict[str, ParsedCapability] = {}
    for cap in (*stored_grants.keys(), *declared_capabilities, *required_canonical):
        parsed = parse_capability(cap)
        parsed_by_cap[parsed.canonical] = parsed

    ordered_caps = sorted(parsed_by_cap.values(), key=lambda p: (int(p.tier), p.canonical))
    actions: list[PermissionsMenuAction] = []
    for parsed in ordered_caps:
        grant = stored_grants.get(parsed.canonical)
        decision = grant.decision if grant is not None else PermissionDecision.UNDECIDED
        is_required = parsed.canonical in required_canonical
        suffix = " [required]" if is_required else ""
        actions.append(
            PermissionsMenuAction(
                action_id=f"{_PERMISSIONS_TOGGLE_PREFIX}{parsed.canonical}",
                kind="toggle",
                label=f"{parsed.canonical} (Tier {int(parsed.tier)}){suffix}",
                capability=parsed.canonical,
                tier=parsed.tier,
                decision=decision,
                checked=decision == PermissionDecision.GRANTED,
                enabled=True,
                required=is_required,
                source=grant.source if grant is not None else None,
            )
        )

    if include_reset_action:
        actions.append(
            PermissionsMenuAction(
                action_id=PERMISSIONS_RESET_ACTION_ID,
                kind="reset",
                label="Reset Permissions",
                enabled=bool(stored_grants),
            )
        )

    return PermissionsMenuModel(
        title=title,
        app_id=app_id,
        content_hash=target_hash,
        actions=tuple(actions),
    )


class PermissionsMenuHook:
    """Decoupled controller bridging native OS menus to ``PermissionStore`` + audit sinks."""

    def __init__(
        self,
        *,
        store: PermissionStore,
        app_id: str,
        content_hash: str,
        declared_capabilities: Iterable[str] = (),
        required_capabilities: Collection[str] = (),
        on_change: Callable[[PermissionsMenuToggleResult], None] | None = None,
        audit_logger: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        _validate_non_empty(app_id, "app_id")
        _validate_non_empty(content_hash, "content_hash")
        self._store = store
        self._app_id = app_id
        self._content_hash = content_hash
        self._declared = tuple(declared_capabilities)
        self._required = frozenset(required_capabilities)
        self._on_change = on_change
        self._audit_logger = audit_logger

    def build_model(self, *, include_reset_action: bool = True) -> PermissionsMenuModel:
        return build_permissions_menu_model(
            self._store,
            self._app_id,
            self._content_hash,
            declared_capabilities=self._declared,
            required_capabilities=self._required,
            include_reset_action=include_reset_action,
        )

    def toggle(self, capability: str, *, grant: bool | None = None) -> PermissionsMenuToggleResult:
        parsed = parse_capability(capability)
        previous = self._store.get_decision(self._app_id, self._content_hash, parsed.canonical)
        should_grant = (previous != PermissionDecision.GRANTED) if grant is None else bool(grant)
        if should_grant:
            self._store.grant(self._app_id, self._content_hash, parsed.canonical, source="menu")
            new_decision = PermissionDecision.GRANTED
            audit_action = "permissions_menu_granted"
        else:
            self._store.deny(self._app_id, self._content_hash, parsed.canonical, source="menu")
            new_decision = PermissionDecision.DENIED
            audit_action = "permissions_menu_denied"

        result = PermissionsMenuToggleResult(
            app_id=self._app_id,
            content_hash=self._content_hash,
            action_id=f"{_PERMISSIONS_TOGGLE_PREFIX}{parsed.canonical}",
            capability=parsed.canonical,
            previous_decision=previous,
            new_decision=new_decision,
        )
        if self._audit_logger is not None:
            self._audit_logger(
                {
                    "ts_ns": time.time_ns(),
                    "action": audit_action,
                    "actor": "permissions_menu",
                    "app_id": self._app_id,
                    "content_hash": self._content_hash,
                    "capability": parsed.canonical,
                    "tier": int(parsed.tier),
                    "previous_decision": str(previous),
                    "new_decision": str(new_decision),
                    "source": "menu",
                }
            )
        if self._on_change is not None:
            self._on_change(result)
        return result

    def reset(self) -> PermissionsMenuToggleResult:
        removed = self._store.revoke(self._app_id, content_hash=self._content_hash)
        result = PermissionsMenuToggleResult(
            app_id=self._app_id,
            content_hash=self._content_hash,
            action_id=PERMISSIONS_RESET_ACTION_ID,
            removed_count=removed,
        )
        if self._audit_logger is not None:
            self._audit_logger(
                {
                    "ts_ns": time.time_ns(),
                    "action": "permissions_menu_reset",
                    "actor": "permissions_menu",
                    "app_id": self._app_id,
                    "content_hash": self._content_hash,
                    "removed": removed,
                    "source": "menu",
                }
            )
        if self._on_change is not None:
            self._on_change(result)
        return result

    def dispatch(self, action_id: str) -> PermissionsMenuToggleResult:
        if action_id == PERMISSIONS_RESET_ACTION_ID:
            return self.reset()
        if action_id.startswith(_PERMISSIONS_TOGGLE_PREFIX):
            capability = action_id[len(_PERMISSIONS_TOGGLE_PREFIX) :]
            if capability:
                return self.toggle(capability)
        raise KeyError(f"unknown permissions menu action_id: {action_id!r}")


def _validate_non_empty(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")


def _select_latest_hash(hashes: dict[str, dict[str, Any]]) -> str | None:
    if not hashes:
        return None
    best = max(hashes.items(), key=lambda item: (int(item[1].get("updated_at_ns", 0)), item[0]))
    return best[0]


def _clone_records(records: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    cloned: dict[str, dict[str, Any]] = {}
    for app_id, app_entry in records.items():
        cloned_hashes: dict[str, dict[str, Any]] = {}
        for content_hash, hash_rec in app_entry["hashes"].items():
            cloned_hashes[content_hash] = {
                "app_id": hash_rec["app_id"],
                "content_hash": hash_rec["content_hash"],
                "updated_at_ns": hash_rec["updated_at_ns"],
                "grants": dict(hash_rec["grants"]),
            }
        cloned[app_id] = {
            "latest_content_hash": app_entry.get("latest_content_hash"),
            "hashes": cloned_hashes,
        }
    return cloned


def _serialize_store_payload(records: dict[str, dict[str, Any]]) -> dict[str, Any]:
    serialized_records: dict[str, Any] = {}
    for app_id in sorted(records):
        app_entry = records[app_id]
        hashes_out: dict[str, Any] = {}
        for content_hash in sorted(app_entry["hashes"]):
            hash_rec = app_entry["hashes"][content_hash]
            grants_out = {
                cap: grant.to_dict()
                for cap, grant in sorted(hash_rec["grants"].items())
            }
            hashes_out[content_hash] = {
                "app_id": app_id,
                "content_hash": content_hash,
                "updated_at_ns": int(hash_rec["updated_at_ns"]),
                "grants": grants_out,
            }
        serialized_records[app_id] = {
            "latest_content_hash": app_entry.get("latest_content_hash"),
            "hashes": hashes_out,
        }
    return {
        "schema_version": PERMISSIONS_SCHEMA_VERSION,
        "records": serialized_records,
    }


def _parse_store_payload(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        raise PermissionStoreError("permissions store root must be a JSON object")
    schema_version = raw.get("schema_version")
    if schema_version != PERMISSIONS_SCHEMA_VERSION:
        raise PermissionStoreError(f"unsupported permissions store schema_version: {schema_version!r}")
    records_raw = raw.get("records")
    if not isinstance(records_raw, dict):
        raise PermissionStoreError("permissions store 'records' must be a JSON object")

    parsed_records: dict[str, dict[str, Any]] = {}
    for app_id, app_entry_raw in records_raw.items():
        if not isinstance(app_id, str) or not app_id.strip():
            raise PermissionStoreError(f"invalid app_id key: {app_id!r}")
        if not isinstance(app_entry_raw, dict):
            raise PermissionStoreError(f"invalid app record for {app_id!r}")
        hashes_raw = app_entry_raw.get("hashes")
        if not isinstance(hashes_raw, dict):
            raise PermissionStoreError(f"invalid 'hashes' map for {app_id!r}")
        parsed_hashes: dict[str, dict[str, Any]] = {}
        for content_hash, hash_rec_raw in hashes_raw.items():
            if not isinstance(content_hash, str) or not content_hash.strip():
                raise PermissionStoreError(f"invalid content_hash key for {app_id!r}")
            if not isinstance(hash_rec_raw, dict):
                raise PermissionStoreError(f"invalid hash record for ({app_id!r}, {content_hash!r})")
            grants_raw = hash_rec_raw.get("grants", {})
            if not isinstance(grants_raw, dict):
                raise PermissionStoreError(f"invalid grants map for ({app_id!r}, {content_hash!r})")
            parsed_grants: dict[str, CapabilityGrant] = {}
            for cap_key, grant_raw in grants_raw.items():
                if not isinstance(cap_key, str):
                    raise PermissionStoreError(f"invalid capability key in ({app_id!r}, {content_hash!r})")
                grant = CapabilityGrant.from_dict(cap_key, grant_raw)
                parsed_grants[grant.capability] = grant
            updated_at_ns = hash_rec_raw.get("updated_at_ns", 0)
            if isinstance(updated_at_ns, bool) or not isinstance(updated_at_ns, int):
                raise PermissionStoreError(f"invalid updated_at_ns for ({app_id!r}, {content_hash!r})")
            parsed_hashes[content_hash] = {
                "app_id": app_id,
                "content_hash": content_hash,
                "updated_at_ns": updated_at_ns,
                "grants": parsed_grants,
            }
        latest_hash = app_entry_raw.get("latest_content_hash")
        if latest_hash is not None and not isinstance(latest_hash, str):
            raise PermissionStoreError(f"invalid latest_content_hash for {app_id!r}")
        if latest_hash is None or latest_hash not in parsed_hashes:
            latest_hash = _select_latest_hash(parsed_hashes)
        parsed_records[app_id] = {
            "latest_content_hash": latest_hash,
            "hashes": parsed_hashes,
        }
    return parsed_records


__all__ = [
    "PERMISSIONS_SCHEMA_VERSION",
    "DEFAULT_HASH_IGNORE_NAMES",
    "PERMISSIONS_RESET_ACTION_ID",
    "SymlinkEscapeError",
    "InvalidCapabilityError",
    "PermissionStoreError",
    "PolicyFileError",
    "CapabilityTier",
    "PermissionDecision",
    "ParsedCapability",
    "CapabilityGrant",
    "CapabilityUpdateDiff",
    "CapabilityPolicyRule",
    "ResolvedAppPolicy",
    "CapabilityPolicyConfig",
    "PermissionsMenuAction",
    "PermissionsMenuToggleResult",
    "PermissionsMenuModel",
    "PermissionsMenuHook",
    "compute_app_content_hash",
    "parse_capability",
    "classify_capability",
    "canonicalize_capability",
    "default_permissions_store_path",
    "load_capability_policy_file",
    "build_runtime_capability_decider",
    "build_permissions_menu_model",
    "PermissionStore",
    "PolicyCapabilityDecider",
]
