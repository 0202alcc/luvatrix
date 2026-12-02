"""Portable, deterministic, signed ``.lvx`` shareable app archive format.

Stdlib-only module with zero eager platform or torch imports.

Archive layout:
- ``LVX-MANIFEST.json``: canonical sorted JSON containing ``format_version``,
  ``app_id``, ``version``, ``platform_support``, ``capabilities``,
  ``content_sha256`` (matching ``compute_app_content_hash``), and ``files``
  (sorted ``{relpath: sha256}`` map for every file under ``app/``).
- ``LVX-SIGNATURE.json`` (optional only when ``allow_unsigned=True``):
  canonical sorted JSON containing ``algorithm``, ``key_id``,
  ``manifest_sha256``, ``signature`` (standard base64), and ``signed_at``.
- ``app/<relpath>``: deterministic deflated regular-file entries in sorted
  POSIX path order with fixed normalized timestamp ``(2026, 1, 1, 0, 0, 0)``.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import tomllib
from typing import Any, Protocol, runtime_checkable
import zipfile

from luvatrix_core.core.app_storage import InvalidAppIdError, sanitize_app_id
from luvatrix_core.core.capability_policy import (
    DEFAULT_HASH_IGNORE_NAMES,
    InvalidCapabilityError,
    canonicalize_capability,
    compute_app_content_hash,
)
from luvatrix_core.install.snapshot import SNAPSHOT_IGNORE_NAMES, is_valid_sha256_hex

LVX_FORMAT_VERSION = 1
LVX_MANIFEST_ENTRY = "LVX-MANIFEST.json"
LVX_SIGNATURE_ENTRY = "LVX-SIGNATURE.json"
LVX_APP_PREFIX = "app/"
LVX_FIXED_ZIP_TIMESTAMP: tuple[int, int, int, int, int, int] = (2026, 1, 1, 0, 0, 0)
LVX_DEFAULT_SIGNED_AT = "2026-01-01T00:00:00Z"
LVX_SIGNING_DOMAIN = "lvx-archive-v1"
LVX_HMAC_SHA256_ALGORITHM = "hmac-sha256"

LVX_DEFAULT_IGNORE_NAMES: frozenset[str] = SNAPSHOT_IGNORE_NAMES | frozenset(
    {
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".DS_Store",
        "node_modules",
    }
)

DEFAULT_MAX_FILES = 10_000
DEFAULT_MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024  # 256 MiB
MAX_METADATA_BYTES = 4 * 1024 * 1024  # 4 MiB cap on manifest/signature JSON

_CHUNK_BYTES = 65_536
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_MANIFEST_KEYS: frozenset[str] = frozenset(
    {
        "format_version",
        "app_id",
        "version",
        "platform_support",
        "capabilities",
        "content_sha256",
        "files",
    }
)
_SIGNATURE_KEYS: frozenset[str] = frozenset(
    {
        "algorithm",
        "key_id",
        "manifest_sha256",
        "signature",
        "signed_at",
    }
)


# ---------------------------------------------------------------------------
# Typed exceptions
# ---------------------------------------------------------------------------


class LvxArchiveError(ValueError):
    """Base error for malformed, unreadable, or invalid ``.lvx`` archives."""


class LvxSecurityError(LvxArchiveError):
    """Raised on path traversal, symlink, unlisted entry, duplicate, or zip-bomb violations."""


class LvxSignatureError(LvxArchiveError):
    """Raised when signature presence, metadata, key lookup, or cryptographic verification fails."""


class LvxTamperError(LvxArchiveError):
    """Raised when payload files or digests do not match the signed manifest."""


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LvxManifest:
    """Parsed ``LVX-MANIFEST.json`` metadata."""

    format_version: int
    app_id: str
    version: str
    platform_support: tuple[str, ...]
    required_capabilities: tuple[str, ...]
    optional_capabilities: tuple[str, ...]
    content_sha256: str
    files: dict[str, str]

    @property
    def capabilities(self) -> dict[str, list[str]]:
        return {
            "required": list(self.required_capabilities),
            "optional": list(self.optional_capabilities),
        }

    @property
    def all_capabilities(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.required_capabilities) | set(self.optional_capabilities)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "format_version": self.format_version,
            "app_id": self.app_id,
            "version": self.version,
            "platform_support": list(self.platform_support),
            "capabilities": {
                "required": list(self.required_capabilities),
                "optional": list(self.optional_capabilities),
            },
            "content_sha256": self.content_sha256,
            "files": {rel: self.files[rel] for rel in sorted(self.files)},
        }


@dataclass(frozen=True)
class LvxSignature:
    """Parsed ``LVX-SIGNATURE.json`` metadata."""

    algorithm: str
    key_id: str
    manifest_sha256: str
    signature: str
    signed_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "algorithm": self.algorithm,
            "key_id": self.key_id,
            "manifest_sha256": self.manifest_sha256,
            "signature": self.signature,
            "signed_at": self.signed_at,
        }


@dataclass(frozen=True)
class LvxPackResult:
    """Outcome of ``pack_lvx``."""

    archive_path: Path
    manifest: LvxManifest
    signature: LvxSignature | None
    manifest_sha256: str
    file_count: int
    archive_size_bytes: int


@dataclass(frozen=True)
class LvxInspectionResult:
    """Outcome of ``inspect_lvx`` (metadata only, no payload extraction)."""

    archive_path: Path
    manifest: LvxManifest
    signature: LvxSignature | None
    manifest_sha256: str
    entry_count: int
    total_uncompressed_bytes: int

    @property
    def is_signed(self) -> bool:
        return self.signature is not None


@dataclass(frozen=True)
class LvxVerificationResult:
    """Outcome of ``verify_lvx``."""

    archive_path: Path
    manifest: LvxManifest
    signature: LvxSignature | None
    manifest_sha256: str
    signature_verified: bool
    file_count: int
    total_uncompressed_bytes: int


@dataclass(frozen=True)
class LvxUnpackResult:
    """Outcome of ``unpack_lvx``."""

    archive_path: Path
    dest_dir: Path
    verification: LvxVerificationResult
    extracted_files: tuple[str, ...]


# ---------------------------------------------------------------------------
# Pluggable signing & verification protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class LvxSigner(Protocol):
    """Protocol for pluggable ``.lvx`` archive signers."""

    @property
    def algorithm(self) -> str:
        """Canonical signature algorithm identifier (e.g., ``'hmac-sha256'``, ``'ed25519'``)."""
        ...

    @property
    def key_id(self) -> str:
        """Stable key identifier stored in ``LVX-SIGNATURE.json``."""
        ...

    def sign(self, payload: bytes) -> bytes:
        """Compute raw signature bytes over ``payload``."""
        ...


@runtime_checkable
class LvxVerifier(Protocol):
    """Protocol for pluggable ``.lvx`` archive verifiers."""

    def verify(
        self,
        payload: bytes,
        signature: bytes,
        *,
        algorithm: str,
        key_id: str,
    ) -> bool:
        """Return ``True`` iff ``signature`` is valid for ``payload`` under ``(algorithm, key_id)``."""
        ...


def _canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")


def _validate_token(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or _CONTROL_CHARS_RE.search(value):
        raise ValueError(f"{field_name} must be a non-empty string without leading/trailing whitespace or control characters")
    return value


def _coerce_secret(secret: bytes | str, field_name: str = "secret") -> bytes:
    if isinstance(secret, str):
        raw = secret.encode("utf-8")
    elif isinstance(secret, (bytes, bytearray)):
        raw = bytes(secret)
    else:
        raise TypeError(f"{field_name} must be bytes or str")
    if not raw:
        raise ValueError(f"{field_name} must not be empty")
    return raw


def build_signing_payload(
    *,
    manifest_bytes: bytes,
    algorithm: str,
    key_id: str,
    signed_at: str,
) -> bytes:
    """Build the domain-separated canonical signing envelope for ``LVX-MANIFEST.json``.

    Binds domain tag, ``algorithm``, ``key_id``, ``signed_at``, and
    ``sha256(manifest_bytes)`` so neither the manifest nor signature envelope
    fields can be altered without invalidating the signature.
    """
    _validate_token(algorithm, "algorithm")
    _validate_token(key_id, "key_id")
    _validate_token(signed_at, "signed_at")
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    return _canonical_json_bytes(
        {
            "domain": LVX_SIGNING_DOMAIN,
            "algorithm": algorithm,
            "key_id": key_id,
            "manifest_sha256": manifest_sha256,
            "signed_at": signed_at,
        }
    )


class HmacSha256LvxSigner:
    """Stdlib HMAC-SHA256 signer implementing ``LvxSigner``."""

    def __init__(self, key_id: str, secret: bytes | str) -> None:
        self._key_id = _validate_token(key_id, "key_id")
        self._secret = _coerce_secret(secret)

    @property
    def algorithm(self) -> str:
        return LVX_HMAC_SHA256_ALGORITHM

    @property
    def key_id(self) -> str:
        return self._key_id

    def sign(self, payload: bytes) -> bytes:
        return hmac.new(self._secret, payload, hashlib.sha256).digest()

    def __repr__(self) -> str:
        return f"HmacSha256LvxSigner(algorithm={self.algorithm!r}, key_id={self._key_id!r})"


class HmacSha256LvxVerifier:
    """Stdlib HMAC-SHA256 multi-key verifier implementing ``LvxVerifier``."""

    def __init__(self, keys: Mapping[str, bytes | str]) -> None:
        if not isinstance(keys, Mapping) or not keys:
            raise ValueError("keys must be a non-empty mapping of key_id -> secret")
        validated: dict[str, bytes] = {}
        for raw_key_id, raw_secret in keys.items():
            key_id = _validate_token(raw_key_id, "key_id")
            validated[key_id] = _coerce_secret(raw_secret, f"keys[{key_id!r}]")
        self._keys = validated

    @classmethod
    def from_key(cls, key_id: str, secret: bytes | str) -> HmacSha256LvxVerifier:
        return cls({key_id: secret})

    @property
    def key_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._keys.keys()))

    def verify(
        self,
        payload: bytes,
        signature: bytes,
        *,
        algorithm: str,
        key_id: str,
    ) -> bool:
        if algorithm != LVX_HMAC_SHA256_ALGORITHM:
            return False
        secret = self._keys.get(key_id)
        if secret is None:
            return False
        expected = hmac.new(secret, payload, hashlib.sha256).digest()
        return hmac.compare_digest(expected, signature)

    def __repr__(self) -> str:
        return f"HmacSha256LvxVerifier(key_ids={list(self.key_ids)!r})"


class CallbackLvxSigner:
    """Pluggable callback-backed signer for Ed25519, codesign, HSM, or custom backends."""

    def __init__(
        self,
        *,
        algorithm: str,
        key_id: str,
        sign_fn: Callable[[bytes], bytes],
    ) -> None:
        self._algorithm = _validate_token(algorithm, "algorithm")
        self._key_id = _validate_token(key_id, "key_id")
        if not callable(sign_fn):
            raise TypeError("sign_fn must be callable")
        self._sign_fn = sign_fn

    @property
    def algorithm(self) -> str:
        return self._algorithm

    @property
    def key_id(self) -> str:
        return self._key_id

    def sign(self, payload: bytes) -> bytes:
        result = self._sign_fn(payload)
        if not isinstance(result, (bytes, bytearray)) or not result:
            raise LvxSignatureError("signer callback must return non-empty signature bytes")
        return bytes(result)

    def __repr__(self) -> str:
        return f"CallbackLvxSigner(algorithm={self._algorithm!r}, key_id={self._key_id!r})"


class CallbackLvxVerifier:
    """Pluggable callback-backed verifier for Ed25519, codesign, or future public-key verifiers."""

    def __init__(
        self,
        verify_fn: Callable[[bytes, bytes, str, str], bool],
        *,
        allowed_algorithms: Collection[str] | None = None,
        allowed_key_ids: Collection[str] | None = None,
    ) -> None:
        if not callable(verify_fn):
            raise TypeError("verify_fn must be callable")
        self._verify_fn = verify_fn
        self._allowed_algorithms: frozenset[str] | None = (
            frozenset(_validate_token(a, "allowed_algorithms") for a in allowed_algorithms)
            if allowed_algorithms is not None
            else None
        )
        self._allowed_key_ids: frozenset[str] | None = (
            frozenset(_validate_token(k, "allowed_key_ids") for k in allowed_key_ids)
            if allowed_key_ids is not None
            else None
        )

    def verify(
        self,
        payload: bytes,
        signature: bytes,
        *,
        algorithm: str,
        key_id: str,
    ) -> bool:
        if self._allowed_algorithms is not None and algorithm not in self._allowed_algorithms:
            return False
        if self._allowed_key_ids is not None and key_id not in self._allowed_key_ids:
            return False
        return bool(self._verify_fn(payload, signature, algorithm, key_id))


class KeyringLvxVerifier:
    """Composite keyring dispatching verification by ``key_id`` (or fallback ``algorithm``)."""

    def __init__(
        self,
        verifiers_by_key_id: Mapping[str, LvxVerifier] | None = None,
        *,
        verifiers_by_algorithm: Mapping[str, LvxVerifier] | None = None,
    ) -> None:
        self._by_key_id: dict[str, LvxVerifier] = {}
        if verifiers_by_key_id is not None:
            for raw_key_id, verifier in verifiers_by_key_id.items():
                key_id = _validate_token(raw_key_id, "key_id")
                self._by_key_id[key_id] = verifier
        self._by_algorithm: dict[str, LvxVerifier] = {}
        if verifiers_by_algorithm is not None:
            for raw_alg, verifier in verifiers_by_algorithm.items():
                alg = _validate_token(raw_alg, "algorithm")
                self._by_algorithm[alg] = verifier

    @property
    def key_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._by_key_id.keys()))

    def verify(
        self,
        payload: bytes,
        signature: bytes,
        *,
        algorithm: str,
        key_id: str,
    ) -> bool:
        verifier = self._by_key_id.get(key_id)
        if verifier is not None:
            return bool(verifier.verify(payload, signature, algorithm=algorithm, key_id=key_id))
        alg_verifier = self._by_algorithm.get(algorithm)
        if alg_verifier is not None:
            return bool(alg_verifier.verify(payload, signature, algorithm=algorithm, key_id=key_id))
        return False

    def __repr__(self) -> str:
        return (
            f"KeyringLvxVerifier(key_ids={list(self.key_ids)!r}, "
            f"algorithms={sorted(self._by_algorithm.keys())!r})"
        )


# ---------------------------------------------------------------------------
# Internal helpers (manifest loading, path safety, deterministic hashing)
# ---------------------------------------------------------------------------


def _load_manifest_and_version(source_root: Path) -> tuple[Any, str]:
    """Lazily load and validate ``app.toml`` without eager torch or platform imports."""
    from luvatrix.app import load_app_manifest

    manifest = load_app_manifest(source_root)
    manifest_path = source_root / "app.toml"
    with manifest_path.open("rb") as handle:
        raw = tomllib.load(handle)

    version_raw = raw.get("version")
    if version_raw is None and isinstance(raw.get("install"), dict):
        version_raw = raw["install"].get("version")

    if version_raw is None:
        version = "0.0.0"
    elif isinstance(version_raw, str) and version_raw.strip():
        version = version_raw.strip()
    else:
        raise LvxArchiveError("manifest version must be a non-empty string if provided")
    return manifest, version


def _dedupe_canonical_capabilities(capabilities: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    ordered: list[str] = []
    for raw_cap in capabilities:
        canonical = canonicalize_capability(raw_cap)
        if canonical not in seen:
            seen.add(canonical)
            ordered.append(canonical)
    return tuple(ordered)


def _validate_relative_posix_path(relpath: str, *, context: str) -> str:
    if not isinstance(relpath, str) or not relpath:
        raise LvxSecurityError(f"empty path in {context}")
    if _CONTROL_CHARS_RE.search(relpath):
        raise LvxSecurityError(f"control character in {context}: {relpath!r}")
    if "\\" in relpath:
        raise LvxSecurityError(f"backslash path separator not permitted in {context}: {relpath!r}")
    if relpath.startswith("/") or relpath.endswith("/"):
        raise LvxSecurityError(f"absolute or trailing-slash path not permitted in {context}: {relpath!r}")
    segments = relpath.split("/")
    if ":" in segments[0]:
        raise LvxSecurityError(f"drive or colon prefix not permitted in {context}: {relpath!r}")
    for seg in segments:
        if not seg or seg in (".", ".."):
            raise LvxSecurityError(f"unsafe path segment {seg!r} in {context}: {relpath!r}")
    return relpath


def _check_zip_entry_safety(info: zipfile.ZipInfo) -> str | None:
    """Validate one ``ZipInfo`` entry for safety.

    Returns the validated relative path under ``app/`` for payload entries,
    or ``None`` for ``LVX-MANIFEST.json`` and ``LVX-SIGNATURE.json``.
    """
    filename = info.filename
    if not filename or _CONTROL_CHARS_RE.search(filename):
        raise LvxSecurityError(f"invalid zip entry filename: {filename!r}")
    if info.flag_bits & 0x1:
        raise LvxSecurityError(f"encrypted zip entry is not supported: {filename!r}")

    unix_mode = info.external_attr >> 16
    file_type = stat.S_IFMT(unix_mode)
    if file_type != 0:
        if stat.S_ISLNK(unix_mode):
            raise LvxSecurityError(f"symlink entry is not permitted in .lvx archive: {filename!r}")
        if not stat.S_ISREG(unix_mode):
            raise LvxSecurityError(
                f"non-regular file entry (mode {oct(unix_mode)}) is not permitted in .lvx archive: {filename!r}"
            )
    if info.is_dir():
        raise LvxSecurityError(f"directory entry is not permitted in .lvx archive: {filename!r}")

    if filename in (LVX_MANIFEST_ENTRY, LVX_SIGNATURE_ENTRY):
        return None

    if "\\" in filename or filename.startswith("/"):
        raise LvxSecurityError(f"unsafe archive entry path: {filename!r}")
    first_seg = filename.split("/", 1)[0]
    if ":" in first_seg or ".." in filename.split("/"):
        raise LvxSecurityError(f"unsafe archive entry path: {filename!r}")

    if not filename.startswith(LVX_APP_PREFIX):
        raise LvxSecurityError(f"unlisted top-level entry in .lvx archive: {filename!r}")

    relpath = filename[len(LVX_APP_PREFIX) :]
    return _validate_relative_posix_path(relpath, context="archive entry")


def _build_file_tree(relpaths: Collection[str]) -> dict[str, Any]:
    """Build a nested directory tree from validated relative POSIX file paths.

    Raises ``LvxSecurityError`` if any file collides with a parent directory name.
    """
    root: dict[str, Any] = {}
    for relpath in sorted(relpaths):
        parts = relpath.split("/")
        cursor = root
        for part in parts[:-1]:
            existing = cursor.get(part)
            if existing is None:
                nxt: dict[str, Any] = {}
                cursor[part] = nxt
                cursor = nxt
            elif isinstance(existing, dict):
                cursor = existing
            else:
                raise LvxSecurityError(f"path collision between file and directory: {relpath!r}")
        leaf = parts[-1]
        if leaf in cursor:
            raise LvxSecurityError(f"path collision between file and directory: {relpath!r}")
        cursor[leaf] = relpath
    return root


def _read_zip_entry_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_bytes: int,
) -> bytes:
    if info.file_size < 0 or info.file_size > max_bytes:
        raise LvxSecurityError(
            f"archive entry {info.filename!r} exceeds size limit ({info.file_size} > {max_bytes})"
        )
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise LvxSecurityError(
                    f"archive entry {info.filename!r} decompressed size exceeds limit ({max_bytes} bytes)"
                )
            chunks.append(chunk)
    return b"".join(chunks)


def _parse_manifest_bytes(raw_bytes: bytes) -> LvxManifest:
    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LvxArchiveError(f"corrupt {LVX_MANIFEST_ENTRY}: {exc}") from exc

    if not isinstance(raw, dict):
        raise LvxArchiveError(f"{LVX_MANIFEST_ENTRY} root must be a JSON object")

    unknown = sorted(set(raw.keys()) - _MANIFEST_KEYS)
    if unknown:
        raise LvxArchiveError(f"unknown field(s) in {LVX_MANIFEST_ENTRY}: {', '.join(unknown)}")
    missing = sorted(_MANIFEST_KEYS - set(raw.keys()))
    if missing:
        raise LvxArchiveError(f"missing required field(s) in {LVX_MANIFEST_ENTRY}: {', '.join(missing)}")

    fmt = raw["format_version"]
    if isinstance(fmt, bool) or not isinstance(fmt, int) or fmt != LVX_FORMAT_VERSION:
        raise LvxArchiveError(f"unsupported .lvx format_version: {fmt!r}")

    app_id_raw = raw["app_id"]
    if not isinstance(app_id_raw, str):
        raise LvxArchiveError("manifest app_id must be a string")
    try:
        app_id = sanitize_app_id(app_id_raw)
    except InvalidAppIdError as exc:
        raise LvxArchiveError(f"invalid app_id in {LVX_MANIFEST_ENTRY}: {exc}") from exc

    version_raw = raw["version"]
    if not isinstance(version_raw, str) or not version_raw.strip():
        raise LvxArchiveError("manifest version must be a non-empty string")
    version = version_raw.strip()

    plat_raw = raw["platform_support"]
    if not isinstance(plat_raw, list) or not all(isinstance(p, str) and p.strip() for p in plat_raw):
        raise LvxArchiveError("manifest platform_support must be a list of non-empty strings")
    platform_support = tuple(plat_raw)

    caps_raw = raw["capabilities"]
    if not isinstance(caps_raw, dict):
        raise LvxArchiveError("manifest capabilities must be an object with 'required' and 'optional'")
    unknown_cap_keys = sorted(set(caps_raw.keys()) - {"required", "optional"})
    if unknown_cap_keys:
        raise LvxArchiveError(f"unknown keys in manifest capabilities: {', '.join(unknown_cap_keys)}")
    req_raw = caps_raw.get("required")
    opt_raw = caps_raw.get("optional")
    if not isinstance(req_raw, list) or not all(isinstance(c, str) for c in req_raw):
        raise LvxArchiveError("manifest capabilities.required must be a list of strings")
    if not isinstance(opt_raw, list) or not all(isinstance(c, str) for c in opt_raw):
        raise LvxArchiveError("manifest capabilities.optional must be a list of strings")
    try:
        required_caps = _dedupe_canonical_capabilities(req_raw)
        optional_caps = _dedupe_canonical_capabilities(opt_raw)
    except InvalidCapabilityError as exc:
        raise LvxArchiveError(f"invalid capability in {LVX_MANIFEST_ENTRY}: {exc}") from exc

    content_sha256 = raw["content_sha256"]
    if not is_valid_sha256_hex(content_sha256):
        raise LvxArchiveError("manifest content_sha256 must be a 64-character lowercase SHA-256 hex digest")

    files_raw = raw["files"]
    if not isinstance(files_raw, dict) or not files_raw:
        raise LvxArchiveError("manifest files must be a non-empty object mapping relative paths to SHA-256 digests")
    parsed_files: dict[str, str] = {}
    for rel_key, digest in files_raw.items():
        if not isinstance(rel_key, str):
            raise LvxArchiveError("manifest files keys must be strings")
        safe_rel = _validate_relative_posix_path(rel_key, context=f"{LVX_MANIFEST_ENTRY}.files")
        if not is_valid_sha256_hex(digest):
            raise LvxArchiveError(f"invalid SHA-256 digest for {safe_rel!r} in {LVX_MANIFEST_ENTRY}")
        parsed_files[safe_rel] = digest

    if "app.toml" not in parsed_files:
        raise LvxArchiveError(f"{LVX_MANIFEST_ENTRY}.files must include 'app.toml'")

    # Verify there are no file/directory collisions among declared paths.
    _build_file_tree(parsed_files.keys())

    return LvxManifest(
        format_version=fmt,
        app_id=app_id,
        version=version,
        platform_support=platform_support,
        required_capabilities=required_caps,
        optional_capabilities=optional_caps,
        content_sha256=content_sha256,
        files={k: parsed_files[k] for k in sorted(parsed_files)},
    )


def _parse_signature_bytes(raw_bytes: bytes) -> tuple[LvxSignature, bytes]:
    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LvxSignatureError(f"corrupt {LVX_SIGNATURE_ENTRY}: {exc}") from exc

    if not isinstance(raw, dict):
        raise LvxSignatureError(f"{LVX_SIGNATURE_ENTRY} root must be a JSON object")

    unknown = sorted(set(raw.keys()) - _SIGNATURE_KEYS)
    if unknown:
        raise LvxSignatureError(f"unknown field(s) in {LVX_SIGNATURE_ENTRY}: {', '.join(unknown)}")
    missing = sorted(_SIGNATURE_KEYS - set(raw.keys()))
    if missing:
        raise LvxSignatureError(f"missing required field(s) in {LVX_SIGNATURE_ENTRY}: {', '.join(missing)}")

    try:
        algorithm = _validate_token(raw["algorithm"], "algorithm")
        key_id = _validate_token(raw["key_id"], "key_id")
        signed_at = _validate_token(raw["signed_at"], "signed_at")
    except ValueError as exc:
        raise LvxSignatureError(f"invalid field in {LVX_SIGNATURE_ENTRY}: {exc}") from exc

    manifest_sha256 = raw["manifest_sha256"]
    if not is_valid_sha256_hex(manifest_sha256):
        raise LvxSignatureError(f"invalid manifest_sha256 in {LVX_SIGNATURE_ENTRY}")

    sig_b64 = raw["signature"]
    if not isinstance(sig_b64, str) or not sig_b64:
        raise LvxSignatureError(f"signature in {LVX_SIGNATURE_ENTRY} must be a non-empty base64 string")
    try:
        sig_bytes = base64.b64decode(sig_b64.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise LvxSignatureError(f"signature in {LVX_SIGNATURE_ENTRY} is not valid base64: {exc}") from exc
    if not sig_bytes:
        raise LvxSignatureError(f"decoded signature in {LVX_SIGNATURE_ENTRY} must not be empty")

    return (
        LvxSignature(
            algorithm=algorithm,
            key_id=key_id,
            manifest_sha256=manifest_sha256,
            signature=sig_b64,
            signed_at=signed_at,
        ),
        sig_bytes,
    )


def _scan_zip_structure(
    zf: zipfile.ZipFile,
    *,
    max_files: int,
    max_uncompressed_bytes: int,
) -> tuple[zipfile.ZipInfo, zipfile.ZipInfo | None, dict[str, zipfile.ZipInfo], int, int]:
    if isinstance(max_files, bool) or not isinstance(max_files, int) or max_files < 1:
        raise ValueError("max_files must be a positive integer")
    if isinstance(max_uncompressed_bytes, bool) or not isinstance(max_uncompressed_bytes, int) or max_uncompressed_bytes < 1:
        raise ValueError("max_uncompressed_bytes must be a positive integer")

    infos = zf.infolist()
    if len(infos) > max_files:
        raise LvxSecurityError(
            f"archive entry count exceeds max_files limit ({len(infos)} > {max_files})"
        )

    seen_names: set[str] = set()
    manifest_info: zipfile.ZipInfo | None = None
    signature_info: zipfile.ZipInfo | None = None
    payload_infos: dict[str, zipfile.ZipInfo] = {}
    declared_total_bytes = 0

    for info in infos:
        if info.filename in seen_names:
            raise LvxSecurityError(f"duplicate zip entry not permitted: {info.filename!r}")
        seen_names.add(info.filename)

        relpath = _check_zip_entry_safety(info)
        if info.file_size < 0:
            raise LvxSecurityError(f"negative uncompressed size for entry: {info.filename!r}")
        declared_total_bytes += info.file_size
        if declared_total_bytes > max_uncompressed_bytes:
            raise LvxSecurityError(
                f"archive uncompressed size exceeds limit ({declared_total_bytes} > {max_uncompressed_bytes})"
            )

        if info.filename == LVX_MANIFEST_ENTRY:
            manifest_info = info
        elif info.filename == LVX_SIGNATURE_ENTRY:
            signature_info = info
        elif relpath is not None:
            payload_infos[relpath] = info

    if manifest_info is None:
        raise LvxArchiveError(f"archive is missing required {LVX_MANIFEST_ENTRY}")

    return manifest_info, signature_info, payload_infos, len(infos), declared_total_bytes


def _collect_source_files(
    source_root: Path,
    *,
    ignore_names: frozenset[str],
) -> tuple[dict[str, tuple[Path, int, int]], dict[str, str], str]:
    """Collect clean regular files under ``source_root`` and compute per-file + tree SHA-256."""
    collected: dict[str, tuple[Path, int, int]] = {}
    file_digests: dict[str, str] = {}

    def _walk(current: Path) -> None:
        with os.scandir(current) as it:
            entries = sorted(it, key=lambda entry: entry.name)
        for entry in entries:
            if entry.name in ignore_names:
                continue
            entry_path = Path(entry.path)
            rel_posix = entry_path.relative_to(source_root).as_posix()
            lst = os.lstat(entry.path)
            mode = lst.st_mode

            if stat.S_ISLNK(mode):
                resolved = entry_path.resolve(strict=False)
                if not resolved.is_relative_to(source_root):
                    raise LvxSecurityError(f"symlink escapes source directory: {rel_posix} -> {resolved}")
                if not resolved.exists():
                    raise LvxSecurityError(f"broken symlink in source directory: {rel_posix}")
                raise LvxSecurityError(f"symlinks are not permitted in portable .lvx archives: {rel_posix}")
            elif stat.S_ISDIR(mode):
                _walk(entry_path)
            elif stat.S_ISREG(mode):
                _validate_relative_posix_path(rel_posix, context="source tree")
                collected[rel_posix] = (entry_path, lst.st_size, mode)
            else:
                raise LvxSecurityError(f"unsupported special file in source directory: {rel_posix}")

    _walk(source_root)
    if "app.toml" not in collected:
        raise LvxArchiveError(f"source directory is missing required app.toml: {source_root}")

    tree = _build_file_tree(collected.keys())
    content_hasher = hashlib.sha256()

    def _hash_tree(node: dict[str, Any], prefix: str) -> None:
        for name in sorted(node.keys()):
            child = node[name]
            rel_posix = f"{prefix}/{name}" if prefix else name
            if isinstance(child, dict):
                content_hasher.update(b"D\x00")
                content_hasher.update(rel_posix.encode("utf-8"))
                content_hasher.update(b"\x00\n")
                _hash_tree(child, rel_posix)
            else:
                file_path, file_size, _mode = collected[rel_posix]
                file_hasher = hashlib.sha256()
                content_hasher.update(b"F\x00")
                content_hasher.update(rel_posix.encode("utf-8"))
                content_hasher.update(b"\x00")
                content_hasher.update(str(file_size).encode("ascii"))
                content_hasher.update(b"\x00")
                actual_size = 0
                with file_path.open("rb") as fh:
                    while True:
                        chunk = fh.read(_CHUNK_BYTES)
                        if not chunk:
                            break
                        actual_size += len(chunk)
                        file_hasher.update(chunk)
                        content_hasher.update(chunk)
                if actual_size != file_size:
                    raise LvxArchiveError(f"source file modified during pack: {rel_posix}")
                content_hasher.update(b"\n")
                file_digests[rel_posix] = file_hasher.hexdigest()

    _hash_tree(tree, "")
    ordered_digests = {rel: file_digests[rel] for rel in sorted(file_digests)}
    return collected, ordered_digests, content_hasher.hexdigest()


def _make_deterministic_zipinfo(
    filename: str,
    *,
    executable: bool = False,
) -> zipfile.ZipInfo:
    zinfo = zipfile.ZipInfo(filename=filename, date_time=LVX_FIXED_ZIP_TIMESTAMP)
    zinfo.compress_type = zipfile.ZIP_DEFLATED
    zinfo.create_system = 3  # Unix
    zinfo.create_version = 20
    zinfo.extract_version = 20
    perm = 0o755 if executable else 0o644
    zinfo.external_attr = (stat.S_IFREG | perm) << 16
    return zinfo


def _entry_is_owner_executable(info: zipfile.ZipInfo) -> bool:
    unix_mode = info.external_attr >> 16
    return bool(unix_mode & stat.S_IXUSR)


def _remove_readonly_and_retry(func: Any, path: str, _exc: BaseException) -> None:
    if os.path.exists(path):
        os.chmod(path, 0o700)
    func(path)


def _safe_rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_remove_readonly_and_retry)


# ---------------------------------------------------------------------------
# Public API: pack_lvx, inspect_lvx, verify_lvx, unpack_lvx
# ---------------------------------------------------------------------------


def pack_lvx(
    source_dir: str | Path,
    out_path: str | Path,
    *,
    signer: LvxSigner | None = None,
    allow_unsigned: bool = False,
    signed_at: str | None = None,
    ignore_names: Collection[str] | None = None,
    compresslevel: int = 6,
) -> LvxPackResult:
    """Pack ``source_dir`` into a portable, deterministic, signed ``.lvx`` archive.

    Fails closed when ``signer`` is omitted unless ``allow_unsigned=True`` is
    explicitly set. Excludes VCS/cache/venv junk, rejects symlink escapes and
    special files, and writes ``out_path`` atomically.
    """
    if signer is None and not allow_unsigned:
        raise LvxSignatureError("signer is required to pack .lvx archive unless allow_unsigned=True")

    source_path = Path(source_dir)
    if not source_path.exists():
        raise FileNotFoundError(f"app source directory not found: {source_path}")
    if not source_path.is_dir():
        raise NotADirectoryError(f"app source path is not a directory: {source_path}")

    source_root = source_path.resolve(strict=True)
    app_manifest, version = _load_manifest_and_version(source_root)
    safe_app_id = sanitize_app_id(app_manifest.app_id)
    required_caps = _dedupe_canonical_capabilities(app_manifest.required_capabilities)
    optional_caps = _dedupe_canonical_capabilities(app_manifest.optional_capabilities)

    ignored = (
        LVX_DEFAULT_IGNORE_NAMES
        if ignore_names is None
        else frozenset(ignore_names)
    )
    collected, file_digests, content_sha256 = _collect_source_files(
        source_root,
        ignore_names=ignored,
    )

    lvx_manifest = LvxManifest(
        format_version=LVX_FORMAT_VERSION,
        app_id=safe_app_id,
        version=version,
        platform_support=tuple(app_manifest.platform_support),
        required_capabilities=required_caps,
        optional_capabilities=optional_caps,
        content_sha256=content_sha256,
        files=file_digests,
    )
    manifest_bytes = _canonical_json_bytes(lvx_manifest.to_dict())
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

    lvx_signature: LvxSignature | None = None
    signature_bytes: bytes | None = None
    if signer is not None:
        algorithm = _validate_token(signer.algorithm, "signer.algorithm")
        key_id = _validate_token(signer.key_id, "signer.key_id")
        effective_signed_at = (
            LVX_DEFAULT_SIGNED_AT
            if signed_at is None
            else _validate_token(signed_at, "signed_at")
        )
        signing_payload = build_signing_payload(
            manifest_bytes=manifest_bytes,
            algorithm=algorithm,
            key_id=key_id,
            signed_at=effective_signed_at,
        )
        raw_sig = signer.sign(signing_payload)
        if not isinstance(raw_sig, (bytes, bytearray)) or not raw_sig:
            raise LvxSignatureError("signer returned empty signature bytes")
        sig_b64 = base64.b64encode(bytes(raw_sig)).decode("ascii")
        lvx_signature = LvxSignature(
            algorithm=algorithm,
            key_id=key_id,
            manifest_sha256=manifest_sha256,
            signature=sig_b64,
            signed_at=effective_signed_at,
        )
        signature_bytes = _canonical_json_bytes(lvx_signature.to_dict())

    dest_file = Path(out_path)
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest_file.parent, prefix=".lvx-", suffix=".tmp")
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as raw_handle:
            with zipfile.ZipFile(
                raw_handle,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=compresslevel,
            ) as zf:
                zf.writestr(
                    _make_deterministic_zipinfo(LVX_MANIFEST_ENTRY),
                    manifest_bytes,
                    compress_type=zipfile.ZIP_DEFLATED,
                    compresslevel=compresslevel,
                )
                if signature_bytes is not None:
                    zf.writestr(
                        _make_deterministic_zipinfo(LVX_SIGNATURE_ENTRY),
                        signature_bytes,
                        compress_type=zipfile.ZIP_DEFLATED,
                        compresslevel=compresslevel,
                    )
                for rel_posix in sorted(collected.keys()):
                    src_file, _size, src_mode = collected[rel_posix]
                    is_exec = bool(src_mode & stat.S_IXUSR)
                    zinfo = _make_deterministic_zipinfo(
                        f"{LVX_APP_PREFIX}{rel_posix}",
                        executable=is_exec,
                    )
                    zf.writestr(
                        zinfo,
                        src_file.read_bytes(),
                        compress_type=zipfile.ZIP_DEFLATED,
                        compresslevel=compresslevel,
                    )
            raw_handle.flush()
            os.fsync(raw_handle.fileno())
        os.replace(tmp_name, dest_file)
        if os.name == "posix":
            os.chmod(dest_file, 0o644)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)

    return LvxPackResult(
        archive_path=dest_file,
        manifest=lvx_manifest,
        signature=lvx_signature,
        manifest_sha256=manifest_sha256,
        file_count=len(file_digests),
        archive_size_bytes=dest_file.stat().st_size,
    )


def inspect_lvx(
    archive_path: str | Path,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
) -> LvxInspectionResult:
    """Inspect ``LVX-MANIFEST.json`` and ``LVX-SIGNATURE.json`` without extracting payload."""
    path = Path(archive_path)
    if not path.is_file():
        raise LvxArchiveError(f".lvx archive not found: {path}")

    try:
        zf = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise LvxArchiveError(f"invalid .lvx archive {path}: {exc}") from exc

    with zf:
        manifest_info, signature_info, _payload_infos, entry_count, declared_total_bytes = (
            _scan_zip_structure(
                zf,
                max_files=max_files,
                max_uncompressed_bytes=max_uncompressed_bytes,
            )
        )
        meta_limit = min(MAX_METADATA_BYTES, max_uncompressed_bytes)
        manifest_bytes = _read_zip_entry_bounded(zf, manifest_info, max_bytes=meta_limit)
        manifest = _parse_manifest_bytes(manifest_bytes)
        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

        signature: LvxSignature | None = None
        if signature_info is not None:
            sig_bytes_raw = _read_zip_entry_bounded(zf, signature_info, max_bytes=meta_limit)
            signature, _decoded = _parse_signature_bytes(sig_bytes_raw)

    return LvxInspectionResult(
        archive_path=path,
        manifest=manifest,
        signature=signature,
        manifest_sha256=manifest_sha256,
        entry_count=entry_count,
        total_uncompressed_bytes=declared_total_bytes,
    )


def verify_lvx(
    archive_path: str | Path,
    *,
    verifier: LvxVerifier | None = None,
    require_signature: bool = True,
    max_files: int = DEFAULT_MAX_FILES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
) -> LvxVerificationResult:
    """Fail-closed verification of archive safety, manifest digests, ``content_sha256``, and signature."""
    path = Path(archive_path)
    if not path.is_file():
        raise LvxArchiveError(f".lvx archive not found: {path}")

    try:
        zf = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise LvxArchiveError(f"invalid .lvx archive {path}: {exc}") from exc

    with zf:
        manifest_info, signature_info, payload_infos, _entry_count, _declared_total = (
            _scan_zip_structure(
                zf,
                max_files=max_files,
                max_uncompressed_bytes=max_uncompressed_bytes,
            )
        )

        meta_limit = min(MAX_METADATA_BYTES, max_uncompressed_bytes)
        manifest_bytes = _read_zip_entry_bounded(zf, manifest_info, max_bytes=meta_limit)
        actual_total_bytes = len(manifest_bytes)
        if actual_total_bytes > max_uncompressed_bytes:
            raise LvxSecurityError(
                f"archive decompressed size exceeds limit ({max_uncompressed_bytes} bytes)"
            )

        manifest = _parse_manifest_bytes(manifest_bytes)
        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

        # Check payload entry set strictly matches manifest.files (fail closed on unlisted or missing).
        declared_set = set(manifest.files.keys())
        present_set = set(payload_infos.keys())

        unlisted = sorted(present_set - declared_set)
        if unlisted:
            raise LvxSecurityError(
                f"unlisted file(s) in .lvx archive: {', '.join(LVX_APP_PREFIX + p for p in unlisted)}"
            )

        missing = sorted(declared_set - present_set)
        if missing:
            raise LvxTamperError(
                f"declared file(s) missing from .lvx archive: {', '.join(LVX_APP_PREFIX + p for p in missing)}"
            )

        # Signature verification (fail closed by default).
        signature: LvxSignature | None = None
        signature_verified = False
        if signature_info is not None:
            sig_bytes_raw = _read_zip_entry_bounded(zf, signature_info, max_bytes=meta_limit)
            actual_total_bytes += len(sig_bytes_raw)
            if actual_total_bytes > max_uncompressed_bytes:
                raise LvxSecurityError(
                    f"archive decompressed size exceeds limit ({max_uncompressed_bytes} bytes)"
                )
            signature, sig_raw_bytes = _parse_signature_bytes(sig_bytes_raw)
            if not hmac.compare_digest(signature.manifest_sha256, manifest_sha256):
                raise LvxSignatureError(
                    f"{LVX_SIGNATURE_ENTRY} manifest_sha256 does not match {LVX_MANIFEST_ENTRY}"
                )
            if verifier is not None:
                signing_payload = build_signing_payload(
                    manifest_bytes=manifest_bytes,
                    algorithm=signature.algorithm,
                    key_id=signature.key_id,
                    signed_at=signature.signed_at,
                )
                verified_ok = bool(
                    verifier.verify(
                        signing_payload,
                        sig_raw_bytes,
                        algorithm=signature.algorithm,
                        key_id=signature.key_id,
                    )
                )
                if not verified_ok:
                    raise LvxSignatureError(
                        f"archive signature verification failed "
                        f"(algorithm={signature.algorithm!r}, key_id={signature.key_id!r})"
                    )
                signature_verified = True
            elif require_signature:
                raise LvxSignatureError(
                    "verifier is required to verify signed .lvx archive when require_signature=True"
                )
        elif require_signature:
            raise LvxSignatureError(f"archive is unsigned (missing {LVX_SIGNATURE_ENTRY})")

        # Stream-verify every payload file's SHA-256 and recompute content_sha256 in tree order.
        tree = _build_file_tree(manifest.files.keys())
        content_hasher = hashlib.sha256()

        def _verify_tree(node: dict[str, Any], prefix: str) -> None:
            nonlocal actual_total_bytes
            for name in sorted(node.keys()):
                child = node[name]
                rel_posix = f"{prefix}/{name}" if prefix else name
                if isinstance(child, dict):
                    content_hasher.update(b"D\x00")
                    content_hasher.update(rel_posix.encode("utf-8"))
                    content_hasher.update(b"\x00\n")
                    _verify_tree(child, rel_posix)
                else:
                    info = payload_infos[rel_posix]
                    file_hasher = hashlib.sha256()
                    content_hasher.update(b"F\x00")
                    content_hasher.update(rel_posix.encode("utf-8"))
                    content_hasher.update(b"\x00")
                    content_hasher.update(str(info.file_size).encode("ascii"))
                    content_hasher.update(b"\x00")
                    actual_file_size = 0
                    with zf.open(info, "r") as stream:
                        while True:
                            chunk = stream.read(_CHUNK_BYTES)
                            if not chunk:
                                break
                            actual_file_size += len(chunk)
                            actual_total_bytes += len(chunk)
                            if actual_total_bytes > max_uncompressed_bytes:
                                raise LvxSecurityError(
                                    f"archive decompressed size exceeds limit ({max_uncompressed_bytes} bytes)"
                                )
                            file_hasher.update(chunk)
                            content_hasher.update(chunk)
                    if actual_file_size != info.file_size:
                        raise LvxTamperError(
                            f"decompressed size mismatch for {rel_posix}: "
                            f"header={info.file_size}, actual={actual_file_size}"
                        )
                    content_hasher.update(b"\n")
                    actual_file_digest = file_hasher.hexdigest()
                    expected_file_digest = manifest.files[rel_posix]
                    if not hmac.compare_digest(actual_file_digest, expected_file_digest):
                        raise LvxTamperError(
                            f"payload SHA-256 mismatch for {rel_posix}: "
                            f"expected {expected_file_digest}, got {actual_file_digest}"
                        )

        _verify_tree(tree, "")
        computed_content_sha256 = content_hasher.hexdigest()
        if not hmac.compare_digest(computed_content_sha256, manifest.content_sha256):
            raise LvxTamperError(
                f"archive content_sha256 mismatch: expected {manifest.content_sha256}, "
                f"got {computed_content_sha256}"
            )

    return LvxVerificationResult(
        archive_path=path,
        manifest=manifest,
        signature=signature,
        manifest_sha256=manifest_sha256,
        signature_verified=signature_verified,
        file_count=len(manifest.files),
        total_uncompressed_bytes=actual_total_bytes,
    )


def unpack_lvx(
    archive_path: str | Path,
    dest_dir: str | Path,
    *,
    verifier: LvxVerifier | None = None,
    require_signature: bool = True,
    overwrite: bool = False,
    max_files: int = DEFAULT_MAX_FILES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
) -> LvxUnpackResult:
    """Verify ``archive_path`` fail-closed, extract into a clean work dir, and finalize atomically."""
    verification = verify_lvx(
        archive_path,
        verifier=verifier,
        require_signature=require_signature,
        max_files=max_files,
        max_uncompressed_bytes=max_uncompressed_bytes,
    )

    dest_path = Path(dest_dir)
    if dest_path.is_symlink():
        raise LvxSecurityError(f"destination path must not be a symlink: {dest_path}")
    if dest_path.exists():
        if not dest_path.is_dir():
            raise LvxArchiveError(f"destination exists and is not a directory: {dest_path}")
        if not overwrite and any(dest_path.iterdir()):
            raise LvxArchiveError(f"destination directory is not empty: {dest_path}")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(
        tempfile.mkdtemp(
            prefix=".lvx-unpack-",
            suffix=".tmp",
            dir=dest_path.parent,
        )
    )
    backup_dir: Path | None = None
    extracted: list[str] = []

    try:
        if os.name == "posix":
            os.chmod(stage_dir, 0o700)
        stage_root = stage_dir.resolve(strict=True)
        manifest = verification.manifest
        extracted_total_bytes = 0

        with zipfile.ZipFile(verification.archive_path, "r") as zf:
            _m_info, _s_info, payload_infos, _count, _decl = _scan_zip_structure(
                zf,
                max_files=max_files,
                max_uncompressed_bytes=max_uncompressed_bytes,
            )
            for rel_posix in sorted(manifest.files.keys()):
                info = payload_infos.get(rel_posix)
                if info is None:
                    raise LvxTamperError(f"archive modified during unpack; missing {rel_posix}")

                target = stage_root / rel_posix
                resolved_target = target.resolve(strict=False)
                if not resolved_target.is_relative_to(stage_root) or resolved_target == stage_root:
                    raise LvxSecurityError(f"extracted path escapes work directory: {rel_posix}")

                target.parent.mkdir(parents=True, exist_ok=True)
                if os.name == "posix":
                    curr = target.parent
                    while curr != stage_root and curr.is_relative_to(stage_root):
                        os.chmod(curr, 0o700)
                        curr = curr.parent

                file_hasher = hashlib.sha256()
                with zf.open(info, "r") as src_stream, target.open("wb") as dst_stream:
                    while True:
                        chunk = src_stream.read(_CHUNK_BYTES)
                        if not chunk:
                            break
                        extracted_total_bytes += len(chunk)
                        if extracted_total_bytes > max_uncompressed_bytes:
                            raise LvxSecurityError(
                                f"extracted size exceeds limit ({max_uncompressed_bytes} bytes)"
                            )
                        file_hasher.update(chunk)
                        dst_stream.write(chunk)

                expected_digest = manifest.files[rel_posix]
                actual_digest = file_hasher.hexdigest()
                if not hmac.compare_digest(actual_digest, expected_digest):
                    raise LvxTamperError(
                        f"TOCTOU digest mismatch while extracting {rel_posix}: "
                        f"expected {expected_digest}, got {actual_digest}"
                    )

                if os.name == "posix":
                    os.chmod(target, 0o700 if _entry_is_owner_executable(info) else 0o600)
                extracted.append(rel_posix)

        # Final post-extraction SHA-256 content-hash verification against P1-PR4 hasher.
        unpacked_hash = compute_app_content_hash(stage_root, ignore_names=DEFAULT_HASH_IGNORE_NAMES)
        if not hmac.compare_digest(unpacked_hash, manifest.content_sha256):
            raise LvxTamperError(
                f"unpacked content_sha256 mismatch: expected {manifest.content_sha256}, got {unpacked_hash}"
            )

        if dest_path.exists():
            backup_dir = Path(
                tempfile.mkdtemp(
                    prefix=".lvx-old-",
                    suffix=".tmp",
                    dir=dest_path.parent,
                )
            )
            backup_target = backup_dir / "prev"
            os.rename(dest_path, backup_target)
            try:
                os.rename(stage_dir, dest_path)
            except OSError:
                if not dest_path.exists() and backup_target.exists():
                    os.rename(backup_target, dest_path)
                raise
            _safe_rmtree(backup_dir)
            backup_dir = None
        else:
            os.rename(stage_dir, dest_path)
    finally:
        if stage_dir.exists():
            _safe_rmtree(stage_dir)
        if backup_dir is not None and backup_dir.exists():
            _safe_rmtree(backup_dir)

    return LvxUnpackResult(
        archive_path=verification.archive_path,
        dest_dir=dest_path,
        verification=verification,
        extracted_files=tuple(extracted),
    )


__all__ = [
    "DEFAULT_MAX_FILES",
    "DEFAULT_MAX_UNCOMPRESSED_BYTES",
    "LVX_APP_PREFIX",
    "LVX_DEFAULT_IGNORE_NAMES",
    "LVX_DEFAULT_SIGNED_AT",
    "LVX_FIXED_ZIP_TIMESTAMP",
    "LVX_FORMAT_VERSION",
    "LVX_HMAC_SHA256_ALGORITHM",
    "LVX_MANIFEST_ENTRY",
    "LVX_SIGNATURE_ENTRY",
    "LVX_SIGNING_DOMAIN",
    "MAX_METADATA_BYTES",
    "CallbackLvxSigner",
    "CallbackLvxVerifier",
    "HmacSha256LvxSigner",
    "HmacSha256LvxVerifier",
    "KeyringLvxVerifier",
    "LvxArchiveError",
    "LvxInspectionResult",
    "LvxManifest",
    "LvxPackResult",
    "LvxSecurityError",
    "LvxSignature",
    "LvxSignatureError",
    "LvxSigner",
    "LvxTamperError",
    "LvxUnpackResult",
    "LvxVerificationResult",
    "LvxVerifier",
    "build_signing_payload",
    "inspect_lvx",
    "pack_lvx",
    "unpack_lvx",
    "verify_lvx",
]
