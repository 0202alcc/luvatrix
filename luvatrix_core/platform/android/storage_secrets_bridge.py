"""Android ``storage.app`` and ``secrets.app`` native bridge and Python host adapter.

Provides:
- ``Context.filesDir`` storage resolution (``<filesDir>/luvatrix/apps/<dir_name>``)
  reusing ``AppStorageService`` / ``sanitize_app_id`` / ``app_storage_dir_name``
  from ``luvatrix_core.core.app_storage`` (P2-PR1).
- Per-app isolated ``AndroidKeyStore`` / ``EncryptedSharedPreferences`` secret
  namespacing (``luvatrix_secrets_<dir_name>`` and
  ``luvatrix_master_key_<dir_name>``) with pluggable in-memory and Chaquopy /
  Kotlin native bridge backends (supporting both the dedicated
  ``LuvatrixStorageSecretsBridge`` and the legacy ``LuvatrixVulkanView``
  ``readSecureSecret`` / ``writeSecureSecret`` / ``deleteSecureSecret`` surface).
- Self-contained Kotlin bridge template (``LuvatrixStorageSecretsBridge.kt``)
  for Gradle / ``init-native --target android`` scaffolds.

Strictly lazy: imports zero Android SDK, Java/Chaquopy, torch, numpy, or iOS
modules at import time.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import re
import threading
from typing import Any

from luvatrix_core.core.app_storage import (
    AuditCallback,
    CapabilityGate,
    app_storage_dir_name,
)
from luvatrix_core.platform.mobile_storage_contract import (
    MobileStorageSecretsBridge,
    SecretsUnavailableError,
    validate_key_prefix,
    validate_secret_key,
    validate_secret_value,
)

ANDROID_STORAGE_SECRETS_BRIDGE_FILENAME = "LuvatrixStorageSecretsBridge.kt"
DEFAULT_ANDROID_BRIDGE_PACKAGE = "com.luvatrix.app"
_KOTLIN_PACKAGE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$", re.ASCII)


def android_storage_base_dir(
    files_dir: str | Path | None = None,
    *,
    native_bridge: object | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Resolve the Android ``Context.filesDir`` base directory for per-app storage."""
    if files_dir is not None:
        return Path(files_dir) / "luvatrix" / "apps"

    if native_bridge is not None:
        for attr in ("filesDirPath", "files_dir_path", "getFilesDir"):
            getter = getattr(native_bridge, attr, None)
            if callable(getter):
                try:
                    raw = getter()
                    if raw is not None:
                        abs_path = getattr(raw, "getAbsolutePath", None)
                        resolved = str(abs_path() if callable(abs_path) else raw).strip()
                        if resolved:
                            return Path(resolved) / "luvatrix" / "apps"
                except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
                    continue

    environ = env if env is not None else os.environ
    override = environ.get("LUVATRIX_ANDROID_FILES_DIR", "").strip()
    if override:
        return Path(override) / "luvatrix" / "apps"

    home_dir = Path(home) if home is not None else Path.home()
    return home_dir / ".local" / "share" / "luvatrix" / "apps"


def android_secrets_prefs_name(app_id: str) -> str:
    """Return the isolated per-app EncryptedSharedPreferences / prefs file name."""
    return f"luvatrix_secrets_{app_storage_dir_name(app_id)}"


def android_keystore_alias(app_id: str) -> str:
    """Return the isolated per-app AndroidKeyStore AES-256-GCM key alias."""
    return f"luvatrix_master_key_{app_storage_dir_name(app_id)}"


class InMemoryAndroidKeystoreBackend:
    """Deterministic in-memory model of Android Keystore + EncryptedSharedPreferences."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._prefs: dict[tuple[str, str], dict[str, str]] = {}

    def _bucket_key(self, app_id: str) -> tuple[str, str]:
        return (android_secrets_prefs_name(app_id), android_keystore_alias(app_id))

    def get_secret(self, app_id: str, key: str) -> str | None:
        bucket = self._bucket_key(app_id)
        valid_key = validate_secret_key(key)
        with self._lock:
            return self._prefs.get(bucket, {}).get(valid_key)

    def set_secret(self, app_id: str, key: str, value: str) -> None:
        bucket = self._bucket_key(app_id)
        valid_key = validate_secret_key(key)
        valid_value = validate_secret_value(value)
        with self._lock:
            self._prefs.setdefault(bucket, {})[valid_key] = valid_value

    def delete_secret(self, app_id: str, key: str) -> bool:
        bucket = self._bucket_key(app_id)
        valid_key = validate_secret_key(key)
        with self._lock:
            store = self._prefs.get(bucket)
            if store is None:
                return False
            return store.pop(valid_key, None) is not None

    def list_secret_keys(self, app_id: str, *, prefix: str | None = None) -> list[str]:
        bucket = self._bucket_key(app_id)
        valid_prefix = validate_key_prefix(prefix)
        with self._lock:
            keys = sorted(self._prefs.get(bucket, {}).keys())
        if valid_prefix:
            return [k for k in keys if k.startswith(valid_prefix)]
        return keys


class NativeAndroidKeystoreBackend:
    """Adapter bridging ``secrets.app`` to Kotlin ``LuvatrixStorageSecretsBridge`` or ``LuvatrixVulkanView``."""

    def __init__(self, native_bridge: object | None) -> None:
        self._native_bridge = native_bridge
        self._lock = threading.RLock()

    def _dedicated_methods(self):
        if self._native_bridge is None:
            return None
        getter = getattr(self._native_bridge, "getSecret", None) or getattr(self._native_bridge, "get_secret", None)
        setter = getattr(self._native_bridge, "setSecret", None) or getattr(self._native_bridge, "set_secret", None)
        deleter = getattr(self._native_bridge, "deleteSecret", None) or getattr(self._native_bridge, "delete_secret", None)
        lister = getattr(self._native_bridge, "listSecretKeys", None) or getattr(self._native_bridge, "list_secret_keys", None)
        if callable(getter) and callable(setter) and callable(deleter) and callable(lister):
            return getter, setter, deleter, lister
        return None

    def _legacy_view_methods(self):
        if self._native_bridge is None:
            return None
        reader = getattr(self._native_bridge, "readSecureSecret", None)
        writer = getattr(self._native_bridge, "writeSecureSecret", None)
        deleter = getattr(self._native_bridge, "deleteSecureSecret", None)
        if callable(reader) and callable(writer) and callable(deleter):
            return reader, writer, deleter
        return None

    @staticmethod
    def _legacy_secret_key(app_id: str, key: str) -> str:
        return f"luvatrix.secret::{app_storage_dir_name(app_id)}::{key}"

    @staticmethod
    def _legacy_index_key(app_id: str) -> str:
        return f"luvatrix.secret_index::{app_storage_dir_name(app_id)}"

    def _read_legacy_index(self, reader, app_id: str) -> set[str]:
        raw = reader(self._legacy_index_key(app_id))
        if raw is None:
            return set()
        try:
            parsed = json.loads(str(raw))
        except json.JSONDecodeError:
            return set()
        if not isinstance(parsed, list):
            return set()
        return {str(item) for item in parsed if isinstance(item, str)}

    def _write_legacy_index(self, writer, app_id: str, keys: set[str]) -> None:
        writer(self._legacy_index_key(app_id), json.dumps(sorted(keys), separators=(",", ":")))

    def get_secret(self, app_id: str, key: str) -> str | None:
        valid_key = validate_secret_key(key)
        dedicated = self._dedicated_methods()
        if dedicated is not None:
            getter = dedicated[0]
            try:
                raw = getter(android_secrets_prefs_name(app_id), android_keystore_alias(app_id), valid_key)
            except Exception:
                raise SecretsUnavailableError("Android Keystore read failed") from None
            return str(raw) if raw is not None else None

        legacy = self._legacy_view_methods()
        if legacy is not None:
            reader = legacy[0]
            try:
                raw = reader(self._legacy_secret_key(app_id, valid_key))
            except Exception:
                raise SecretsUnavailableError("Android Keystore read failed") from None
            return str(raw) if raw is not None else None

        raise SecretsUnavailableError("Android Keystore bridge is unavailable")

    def set_secret(self, app_id: str, key: str, value: str) -> None:
        valid_key = validate_secret_key(key)
        valid_value = validate_secret_value(value)
        dedicated = self._dedicated_methods()
        if dedicated is not None:
            setter = dedicated[1]
            try:
                setter(android_secrets_prefs_name(app_id), android_keystore_alias(app_id), valid_key, valid_value)
            except Exception:
                raise SecretsUnavailableError("Android Keystore write failed") from None
            return

        legacy = self._legacy_view_methods()
        if legacy is not None:
            reader, writer, _ = legacy
            with self._lock:
                try:
                    writer(self._legacy_secret_key(app_id, valid_key), valid_value)
                    keys = self._read_legacy_index(reader, app_id)
                    keys.add(valid_key)
                    self._write_legacy_index(writer, app_id, keys)
                except Exception:
                    raise SecretsUnavailableError("Android Keystore write failed") from None
            return

        raise SecretsUnavailableError("Android Keystore bridge is unavailable")

    def delete_secret(self, app_id: str, key: str) -> bool:
        valid_key = validate_secret_key(key)
        dedicated = self._dedicated_methods()
        if dedicated is not None:
            deleter = dedicated[2]
            try:
                return bool(deleter(android_secrets_prefs_name(app_id), android_keystore_alias(app_id), valid_key))
            except Exception:
                raise SecretsUnavailableError("Android Keystore delete failed") from None

        legacy = self._legacy_view_methods()
        if legacy is not None:
            reader, writer, deleter = legacy
            with self._lock:
                try:
                    scoped = self._legacy_secret_key(app_id, valid_key)
                    existed = reader(scoped) is not None
                    deleter(scoped)
                    keys = self._read_legacy_index(reader, app_id)
                    if valid_key in keys:
                        keys.discard(valid_key)
                        self._write_legacy_index(writer, app_id, keys)
                    return existed
                except Exception:
                    raise SecretsUnavailableError("Android Keystore delete failed") from None

        raise SecretsUnavailableError("Android Keystore bridge is unavailable")

    def list_secret_keys(self, app_id: str, *, prefix: str | None = None) -> list[str]:
        valid_prefix = validate_key_prefix(prefix)
        dedicated = self._dedicated_methods()
        if dedicated is not None:
            lister = dedicated[3]
            try:
                raw = lister(android_secrets_prefs_name(app_id), android_keystore_alias(app_id))
                parsed = json.loads(raw) if isinstance(raw, str) else list(raw)
            except Exception:
                raise SecretsUnavailableError("Android Keystore list_keys failed") from None
            keys = sorted(str(item) for item in parsed)
            if valid_prefix:
                return [k for k in keys if k.startswith(valid_prefix)]
            return keys

        legacy = self._legacy_view_methods()
        if legacy is not None:
            reader = legacy[0]
            with self._lock:
                try:
                    keys = sorted(self._read_legacy_index(reader, app_id))
                except Exception:
                    raise SecretsUnavailableError("Android Keystore list_keys failed") from None
            if valid_prefix:
                return [k for k in keys if k.startswith(valid_prefix)]
            return keys

        raise SecretsUnavailableError("Android Keystore bridge is unavailable")


class AndroidStorageSecretsBridge(MobileStorageSecretsBridge):
    """Android host-side bridge for ``storage.app`` (``filesDir``) and ``secrets.app`` (Keystore)."""

    platform = "android"

    def __init__(
        self,
        *,
        files_dir: str | Path | None = None,
        base_dir: str | Path | None = None,
        keystore_backend: Any | None = None,
        native_bridge: object | None = None,
        capability_gate: CapabilityGate | None = None,
        audit_logger: AuditCallback | None = None,
    ) -> None:
        resolved_base = (
            Path(base_dir)
            if base_dir is not None
            else android_storage_base_dir(files_dir=files_dir, native_bridge=native_bridge)
        )
        backend = (
            keystore_backend
            if keystore_backend is not None
            else NativeAndroidKeystoreBackend(native_bridge)
        )
        super().__init__(
            base_dir=resolved_base,
            secrets_backend=backend,
            capability_gate=capability_gate,
            audit_logger=audit_logger,
        )


def _validate_kotlin_package_name(package_name: str) -> str:
    if not isinstance(package_name, str) or not _KOTLIN_PACKAGE_RE.fullmatch(package_name):
        raise ValueError(f"invalid Android Kotlin package name: {package_name!r}")
    return package_name


def render_android_storage_secrets_kotlin_bridge(
    *,
    package_name: str = DEFAULT_ANDROID_BRIDGE_PACKAGE,
) -> str:
    """Render the self-contained Android Kotlin ``storage.app`` + ``secrets.app`` bridge."""
    valid_package = _validate_kotlin_package_name(package_name)
    return _ANDROID_KOTLIN_BRIDGE_TEMPLATE.replace("__PACKAGE_NAME__", valid_package)


def write_android_storage_secrets_bridge(
    project_dir: str | Path,
    *,
    package_name: str = DEFAULT_ANDROID_BRIDGE_PACKAGE,
) -> Path:
    """Write ``LuvatrixStorageSecretsBridge.kt`` into an Android project directory."""
    valid_package = _validate_kotlin_package_name(package_name)
    root = Path(project_dir)
    if root.is_symlink():
        raise ValueError(f"Android project directory must not be a symlink: {root}")
    target_dir = root / "app" / "src" / "main" / "java" / Path(*valid_package.split("."))
    current = root
    for part in ("app", "src", "main", "java", *valid_package.split(".")):
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Android bridge target contains symlink: {current}")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / ANDROID_STORAGE_SECRETS_BRIDGE_FILENAME
    if target.is_symlink():
        raise ValueError(f"Android storage bridge path must not be a symlink: {target}")
    target.write_text(
        render_android_storage_secrets_kotlin_bridge(package_name=valid_package),
        encoding="utf-8",
    )
    return target


_ANDROID_KOTLIN_BRIDGE_TEMPLATE = """package __PACKAGE_NAME__

import android.content.ContentValues
import android.content.Context
import android.content.SharedPreferences
import android.database.sqlite.SQLiteDatabase
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.nio.file.Files
import java.security.KeyStore
import java.security.MessageDigest
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Native Android bridge for Luvatrix `storage.app` (Context.filesDir SQLite/files)
 * and `secrets.app` (AndroidKeyStore / EncryptedSharedPreferences) with P2-PR1 parity.
 *
 * Never logs secret values in audit output or exceptions.
 */
class LuvatrixStorageSecretsBridge(
    private val context: Context,
    private val encryptedPrefsProvider: ((Context, String, String) -> SharedPreferences?)? = null,
) {
    companion object {
        const val STORAGE_CAPABILITY = "storage.app"
        const val SECRETS_CAPABILITY = "secrets.app"

        const val ERROR_DENIED = "DENIED"
        const val ERROR_INVALID_PARAM = "INVALID_PARAM"
        const val ERROR_NOT_FOUND = "NOT_FOUND"
        const val ERROR_PATH_ESCAPE = "PATH_ESCAPE"
        const val ERROR_UNAVAILABLE = "UNAVAILABLE"

        val SUPPORTED_METHODS: Set<String> = setOf(
            "storage.kv.get",
            "storage.kv.set",
            "storage.kv.delete",
            "storage.kv.list",
            "storage.file.read",
            "storage.file.write",
            "storage.file.delete",
            "storage.file.list",
            "secrets.get",
            "secrets.set",
            "secrets.delete",
            "secrets.list_keys",
        )

        private const val MAX_APP_ID_LEN = 128
        private const val MAX_KEY_LEN = 1024
        private const val GCM_IV_BYTES = 12
        private const val GCM_TAG_BITS = 128
        private val APP_ID_REGEX = Regex("^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?$")
        private val WINDOWS_RESERVED_NAMES = setOf(
            "CON", "PRN", "AUX", "NUL",
            "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
            "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
        )

        fun sanitizeAppId(appId: String): String {
            if (appId.isEmpty() || appId.length > MAX_APP_ID_LEN || appId.contains("..") || !APP_ID_REGEX.matches(appId)) {
                throw BridgeFailure(ERROR_INVALID_PARAM, "invalid app_id")
            }
            val head = appId.substringBefore('.').uppercase()
            if (WINDOWS_RESERVED_NAMES.contains(appId.uppercase()) || WINDOWS_RESERVED_NAMES.contains(head)) {
                throw BridgeFailure(ERROR_INVALID_PARAM, "app_id uses reserved OS device name")
            }
            return appId
        }

        fun appStorageDirName(appId: String): String {
            val safe = sanitizeAppId(appId)
            val digest = MessageDigest.getInstance("SHA-256").digest(safe.toByteArray(Charsets.UTF_8))
            val hexPrefix = digest.take(6).joinToString("") { "%02x".format(it) }
            return "${safe.lowercase()}--$hexPrefix"
        }

        fun secretsPrefsName(appId: String): String = "luvatrix_secrets_${appStorageDirName(appId)}"

        fun keystoreAlias(appId: String): String = "luvatrix_master_key_${appStorageDirName(appId)}"
    }

    private val lock = Any()

    fun filesDirPath(): String = context.filesDir.absolutePath

    fun storageBaseDir(): File = File(context.filesDir, "luvatrix/apps")

    // ------------------------------------------------------------------
    // Direct Chaquopy / Kotlin Secrets Bridge (never logs secret values)
    // ------------------------------------------------------------------

    fun setSecret(prefsName: String, keyAlias: String, key: String, value: String) {
        validateKey(key)
        if (value.contains('\\u0000')) {
            throw BridgeFailure(ERROR_INVALID_PARAM, "secret value must not contain NUL bytes")
        }
        synchronized(lock) {
            val encryptedPrefs = openEncryptedSharedPreferencesOrNull(prefsName, keyAlias)
            if (encryptedPrefs != null) {
                encryptedPrefs.edit().putString(key, value).apply()
                return
            }
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, getOrCreateSecretKey(keyAlias))
            val ciphertext = cipher.doFinal(value.toByteArray(Charsets.UTF_8))
            val encoded = Base64.encodeToString(cipher.iv + ciphertext, Base64.NO_WRAP)
            context.getSharedPreferences(prefsName, Context.MODE_PRIVATE).edit().putString(key, encoded).apply()
        }
    }

    fun getSecret(prefsName: String, keyAlias: String, key: String): String? {
        validateKey(key)
        synchronized(lock) {
            val encryptedPrefs = openEncryptedSharedPreferencesOrNull(prefsName, keyAlias)
            if (encryptedPrefs != null) {
                return encryptedPrefs.getString(key, null)
            }
            val encoded = context.getSharedPreferences(prefsName, Context.MODE_PRIVATE).getString(key, null)
                ?: return null
            return try {
                val payload = Base64.decode(encoded, Base64.NO_WRAP)
                if (payload.size <= GCM_IV_BYTES) return null
                val iv = payload.copyOfRange(0, GCM_IV_BYTES)
                val ciphertext = payload.copyOfRange(GCM_IV_BYTES, payload.size)
                val cipher = Cipher.getInstance("AES/GCM/NoPadding")
                cipher.init(Cipher.DECRYPT_MODE, getOrCreateSecretKey(keyAlias), GCMParameterSpec(GCM_TAG_BITS, iv))
                String(cipher.doFinal(ciphertext), Charsets.UTF_8)
            } catch (_: Throwable) {
                throw BridgeFailure(ERROR_UNAVAILABLE, "Android Keystore decrypt failed")
            }
        }
    }

    fun deleteSecret(prefsName: String, keyAlias: String, key: String): Boolean {
        validateKey(key)
        synchronized(lock) {
            val prefs = openEncryptedSharedPreferencesOrNull(prefsName, keyAlias)
                ?: context.getSharedPreferences(prefsName, Context.MODE_PRIVATE)
            val existed = prefs.contains(key)
            prefs.edit().remove(key).apply()
            return existed
        }
    }

    fun listSecretKeys(prefsName: String, keyAlias: String): List<String> {
        synchronized(lock) {
            val prefs = openEncryptedSharedPreferencesOrNull(prefsName, keyAlias)
                ?: context.getSharedPreferences(prefsName, Context.MODE_PRIVATE)
            return prefs.all.keys.sorted()
        }
    }

    // ------------------------------------------------------------------
    // Fail-Closed JSON RPC Dispatch
    // ------------------------------------------------------------------

    fun dispatch(requestJson: String, grantedCapabilities: Set<String>): String {
        val request = try {
            JSONObject(requestJson)
        } catch (_: Throwable) {
            return encodeResult("ERROR", STORAGE_CAPABILITY, JSONObject.NULL, ERROR_INVALID_PARAM, "malformed JSON request")
        }

        val method = request.optString("method", "")
        if (!SUPPORTED_METHODS.contains(method)) {
            return encodeResult("ERROR", STORAGE_CAPABILITY, JSONObject.NULL, ERROR_INVALID_PARAM, "unknown mobile storage/secrets method")
        }
        val capability = if (method.startsWith("secrets.")) SECRETS_CAPABILITY else STORAGE_CAPABILITY
        val rawAppId = request.opt("app_id")
        if (rawAppId !is String) {
            return encodeResult("ERROR", capability, JSONObject.NULL, ERROR_INVALID_PARAM, "app_id must be a string")
        }

        return try {
            val safeAppId = sanitizeAppId(rawAppId)
            if (!grantedCapabilities.contains(capability)) {
                return encodeResult("DENIED", capability, JSONObject.NULL, ERROR_DENIED, "missing capability $capability")
            }
            val params = request.optJSONObject("params") ?: JSONObject()
            execute(method, safeAppId, params, capability)
        } catch (failure: BridgeFailure) {
            val status = when (failure.code) {
                ERROR_DENIED -> "DENIED"
                ERROR_NOT_FOUND -> "NOT_FOUND"
                else -> "ERROR"
            }
            encodeResult(status, capability, JSONObject.NULL, failure.code, failure.message)
        } catch (_: Throwable) {
            encodeResult("ERROR", capability, JSONObject.NULL, ERROR_UNAVAILABLE, "Android storage/secrets backend unavailable")
        }
    }

    private fun execute(
        method: String,
        appId: String,
        params: JSONObject,
        capability: String,
    ): String = synchronized(lock) {
        when (method) {
            "secrets.get" -> {
                val key = requireKey(params)
                val secret = getSecret(secretsPrefsName(appId), keystoreAlias(appId), key)
                    ?: throw BridgeFailure(ERROR_NOT_FOUND, "secret not found")
                encodeResult("OK", capability, secret, null, null)
            }
            "secrets.set" -> {
                val key = requireKey(params)
                val value = params.opt("value") as? String
                    ?: throw BridgeFailure(ERROR_INVALID_PARAM, "secret value must be a string")
                setSecret(secretsPrefsName(appId), keystoreAlias(appId), key, value)
                encodeResult("OK", capability, JSONObject().put("key", key), null, null)
            }
            "secrets.delete" -> {
                val key = requireKey(params)
                val deleted = deleteSecret(secretsPrefsName(appId), keystoreAlias(appId), key)
                encodeResult("OK", capability, JSONObject().put("deleted", deleted), null, null)
            }
            "secrets.list_keys" -> {
                val prefix = optionalPrefix(params)
                var keys = listSecretKeys(secretsPrefsName(appId), keystoreAlias(appId))
                if (!prefix.isNullOrEmpty()) {
                    keys = keys.filter { it.startsWith(prefix) }
                }
                encodeResult("OK", capability, JSONObject().put("keys", JSONArray(keys)), null, null)
            }
            "storage.kv.get" -> {
                val key = requireKey(params)
                val rawJson = kvGetJson(appId, key) ?: throw BridgeFailure(ERROR_NOT_FOUND, "storage key not found")
                val wrapper = JSONObject("{\\"v\\":$rawJson}")
                encodeResult("OK", capability, wrapper.get("v"), null, null)
            }
            "storage.kv.set" -> {
                val key = requireKey(params)
                if (!params.has("value")) {
                    throw BridgeFailure(ERROR_INVALID_PARAM, "missing required parameter: 'value'")
                }
                val wrapped = try {
                    JSONObject().put("v", params.get("value")).toString()
                } catch (_: Throwable) {
                    throw BridgeFailure(ERROR_INVALID_PARAM, "value is not JSON serializable")
                }
                val rawValueJson = wrapped.substring(5, wrapped.length - 1)
                kvSetJson(appId, key, rawValueJson)
                encodeResult("OK", capability, JSONObject().put("key", key), null, null)
            }
            "storage.kv.delete" -> {
                val key = requireKey(params)
                val deleted = kvDelete(appId, key)
                encodeResult("OK", capability, JSONObject().put("deleted", deleted), null, null)
            }
            "storage.kv.list" -> {
                val prefix = optionalPrefix(params)
                val keys = kvList(appId, prefix)
                encodeResult("OK", capability, JSONObject().put("keys", JSONArray(keys)), null, null)
            }
            "storage.file.read" -> {
                val relPath = params.opt("path") as? String ?: throw BridgeFailure(ERROR_PATH_ESCAPE, "file path must be a string")
                val encoding = params.optString("encoding", "base64").lowercase()
                val (_, target) = resolveScopedFile(appId, relPath, allowRoot = false, createRoot = false)
                if (!target.exists()) throw BridgeFailure(ERROR_NOT_FOUND, "file not found")
                if (target.isDirectory) throw BridgeFailure(ERROR_INVALID_PARAM, "target is a directory")
                val raw = target.readBytes()
                val encoded = if (encoding == "base64") {
                    Base64.encodeToString(raw, Base64.NO_WRAP)
                } else {
                    String(raw, Charsets.UTF_8)
                }
                val out = JSONObject().put("path", relPath).put("encoding", encoding).put("data", encoded)
                encodeResult("OK", capability, out, null, null)
            }
            "storage.file.write" -> {
                val relPath = params.opt("path") as? String ?: throw BridgeFailure(ERROR_PATH_ESCAPE, "file path must be a string")
                val rawData = params.opt("data") as? String ?: throw BridgeFailure(ERROR_INVALID_PARAM, "missing required parameter: 'data'")
                val encoding = params.optString("encoding", "utf-8").lowercase()
                val bytes = if (encoding == "base64") {
                    try {
                        Base64.decode(rawData, Base64.DEFAULT)
                    } catch (_: Throwable) {
                        throw BridgeFailure(ERROR_INVALID_PARAM, "invalid base64 payload")
                    }
                } else {
                    rawData.toByteArray(Charsets.UTF_8)
                }
                val (_, target) = resolveScopedFile(appId, relPath, allowRoot = false, createRoot = true)
                if (target.exists() && target.isDirectory) {
                    throw BridgeFailure(ERROR_INVALID_PARAM, "target is a directory")
                }
                target.parentFile?.mkdirs()
                val tmp = File.createTempFile(".luvatrix-tmp-", ".part", target.parentFile)
                try {
                    tmp.writeBytes(bytes)
                    if (!tmp.renameTo(target)) {
                        target.writeBytes(bytes)
                        tmp.delete()
                    }
                } catch (exc: Throwable) {
                    tmp.delete()
                    throw exc
                }
                val out = JSONObject().put("path", relPath).put("bytes_written", bytes.size)
                encodeResult("OK", capability, out, null, null)
            }
            "storage.file.delete" -> {
                val relPath = params.opt("path") as? String ?: throw BridgeFailure(ERROR_PATH_ESCAPE, "file path must be a string")
                val (_, target) = resolveScopedFile(appId, relPath, allowRoot = false, createRoot = false)
                if (target.exists() && target.isDirectory) {
                    throw BridgeFailure(ERROR_INVALID_PARAM, "target is a directory")
                }
                val deleted = if (target.exists() && target.isFile) target.delete() else false
                encodeResult("OK", capability, JSONObject().put("deleted", deleted), null, null)
            }
            "storage.file.list" -> {
                val rawPrefix = if (params.has("prefix") && !params.isNull("prefix")) params.opt("prefix") else ""
                val prefix = rawPrefix as? String ?: throw BridgeFailure(ERROR_INVALID_PARAM, "prefix must be a string")
                val (filesRoot, startDir) = resolveScopedFile(appId, prefix, allowRoot = true, createRoot = false)
                val collected = mutableListOf<String>()
                if (startDir.exists() && startDir.isDirectory) {
                    collectRegularFiles(filesRoot, startDir, collected)
                }
                collected.sort()
                encodeResult("OK", capability, JSONObject().put("files", JSONArray(collected)), null, null)
            }
            else -> throw BridgeFailure(ERROR_INVALID_PARAM, "unknown method")
        }
    }

    // ------------------------------------------------------------------
    // SQLite KV, Scoped Files, and AndroidKeyStore Helpers
    // ------------------------------------------------------------------

    private fun openEncryptedSharedPreferencesOrNull(prefsName: String, keyAlias: String): SharedPreferences? {
        encryptedPrefsProvider?.let { provider ->
            return provider(context, prefsName, keyAlias)
        }
        // Optional reflective integration with androidx.security.crypto.EncryptedSharedPreferences
        // when present in an app's Gradle dependencies; falls back to direct AndroidKeyStore AES-GCM.
        return try {
            val clazz = Class.forName("androidx.security.crypto.EncryptedSharedPreferences")
            val keySchemeClass = Class.forName("androidx.security.crypto.EncryptedSharedPreferences\\$PrefKeyEncryptionScheme")
            val valSchemeClass = Class.forName("androidx.security.crypto.EncryptedSharedPreferences\\$PrefValueEncryptionScheme")
            val keyScheme = keySchemeClass.getField("AES256_SIV").get(null)
            val valScheme = valSchemeClass.getField("AES256_GCM").get(null)
            val create = clazz.getMethod(
                "create",
                String::class.java,
                String::class.java,
                Context::class.java,
                keySchemeClass,
                valSchemeClass,
            )
            create.invoke(null, prefsName, keyAlias, context, keyScheme, valScheme) as? SharedPreferences
        } catch (_: Throwable) {
            null
        }
    }

    private fun getOrCreateSecretKey(keyAlias: String): SecretKey {
        val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (keyStore.getKey(keyAlias, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").run {
            init(
                KeyGenParameterSpec.Builder(
                    keyAlias,
                    KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
                )
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .setKeySize(256)
                    .build()
            )
            generateKey()
        }
    }

    private fun appRootDir(appId: String, create: Boolean): File {
        val root = File(storageBaseDir(), appStorageDirName(appId))
        if (create) root.mkdirs()
        return root
    }

    private fun openKvDb(appId: String, create: Boolean): SQLiteDatabase? {
        val dbFile = File(appRootDir(appId, create), "kv.sqlite3")
        if (!create && !dbFile.exists()) return null
        val db = SQLiteDatabase.openOrCreateDatabase(dbFile, null)
        db.enableWriteAheadLogging()
        db.execSQL("PRAGMA synchronous=FULL")
        db.execSQL(
            "CREATE TABLE IF NOT EXISTS kv_store (" +
                "key TEXT PRIMARY KEY, " +
                "value_json TEXT NOT NULL, " +
                "updated_ns INTEGER NOT NULL)"
        )
        return db
    }

    private fun kvGetJson(appId: String, key: String): String? {
        val db = openKvDb(appId, create = false) ?: return null
        db.use { conn ->
            conn.rawQuery("SELECT value_json FROM kv_store WHERE key = ?", arrayOf(key)).use { cursor ->
                return if (cursor.moveToFirst()) cursor.getString(0) else null
            }
        }
    }

    private fun kvSetJson(appId: String, key: String, valueJson: String) {
        val db = openKvDb(appId, create = true) ?: throw BridgeFailure(ERROR_UNAVAILABLE, "failed to open KV database")
        db.use { conn ->
            val values = ContentValues().apply {
                put("key", key)
                put("value_json", valueJson)
                put("updated_ns", System.currentTimeMillis() * 1_000_000L)
            }
            conn.insertWithOnConflict("kv_store", null, values, SQLiteDatabase.CONFLICT_REPLACE)
        }
    }

    private fun kvDelete(appId: String, key: String): Boolean {
        val db = openKvDb(appId, create = false) ?: return false
        db.use { conn ->
            return conn.delete("kv_store", "key = ?", arrayOf(key)) > 0
        }
    }

    private fun kvList(appId: String, prefix: String?): List<String> {
        val db = openKvDb(appId, create = false) ?: return emptyList()
        val out = mutableListOf<String>()
        db.use { conn ->
            conn.rawQuery("SELECT key FROM kv_store ORDER BY key ASC", emptyArray()).use { cursor ->
                while (cursor.moveToNext()) {
                    val key = cursor.getString(0)
                    if (prefix.isNullOrEmpty() || key.startsWith(prefix)) {
                        out.add(key)
                    }
                }
            }
        }
        return out
    }

    private fun resolveScopedFile(
        appId: String,
        relPath: String,
        allowRoot: Boolean,
        createRoot: Boolean,
    ): Pair<File, File> {
        if (relPath.contains('\\u0000') || relPath.contains('\\\\') || relPath.startsWith("/")) {
            throw BridgeFailure(ERROR_PATH_ESCAPE, "invalid relative storage path")
        }
        if (relPath.length >= 2 && relPath[1] == ':') {
            throw BridgeFailure(ERROR_PATH_ESCAPE, "drive-qualified paths are forbidden")
        }
        val filesRoot = File(appRootDir(appId, createRoot), "files")
        if (Files.isSymbolicLink(filesRoot.toPath())) {
            throw BridgeFailure(ERROR_PATH_ESCAPE, "files root must not be a symlink")
        }
        if (createRoot) filesRoot.mkdirs()
        val canonicalRoot = filesRoot.canonicalFile
        if (relPath.isEmpty() || relPath == "." || relPath == "./") {
            if (allowRoot) return canonicalRoot to canonicalRoot
            throw BridgeFailure(ERROR_PATH_ESCAPE, "file path must reference a file inside app storage")
        }
        if (!allowRoot && relPath.endsWith("/")) {
            throw BridgeFailure(ERROR_PATH_ESCAPE, "file path must not end with '/'")
        }
        val trimmed = if (allowRoot) relPath.trimEnd('/') else relPath
        val parts = trimmed.split('/')
        for (part in parts) {
            if (part.isEmpty() || part == "." || part == "..") {
                throw BridgeFailure(ERROR_PATH_ESCAPE, "path traversal segment rejected")
            }
        }
        var current = canonicalRoot
        for (part in parts) {
            current = File(current, part)
            if (Files.isSymbolicLink(current.toPath())) {
                throw BridgeFailure(ERROR_PATH_ESCAPE, "symlink escape rejected")
            }
            val canonical = current.canonicalFile
            if (!canonical.path.startsWith(canonicalRoot.path + File.separator)) {
                throw BridgeFailure(ERROR_PATH_ESCAPE, "canonical path escapes app storage root")
            }
        }
        return canonicalRoot to current
    }

    private fun collectRegularFiles(filesRoot: File, dir: File, out: MutableList<String>) {
        val entries = dir.listFiles() ?: return
        val prefix = filesRoot.canonicalPath + File.separator
        for (entry in entries) {
            if (Files.isSymbolicLink(entry.toPath())) continue
            if (entry.isDirectory) {
                collectRegularFiles(filesRoot, entry, out)
            } else if (entry.isFile) {
                val full = entry.canonicalPath
                if (full.startsWith(prefix)) {
                    out.add(full.removePrefix(prefix).replace(File.separatorChar, '/'))
                }
            }
        }
    }

    private fun validateKey(key: String) {
        if (key.isEmpty() || key.length > MAX_KEY_LEN || key.contains('\\u0000')) {
            throw BridgeFailure(ERROR_INVALID_PARAM, "key must be a non-empty string")
        }
    }

    private fun requireKey(params: JSONObject): String {
        val key = params.opt("key") as? String ?: throw BridgeFailure(ERROR_INVALID_PARAM, "key must be a non-empty string")
        validateKey(key)
        return key
    }

    private fun optionalPrefix(params: JSONObject): String? {
        if (!params.has("prefix") || params.isNull("prefix")) return null
        val prefix = params.opt("prefix") as? String
            ?: throw BridgeFailure(ERROR_INVALID_PARAM, "prefix must be a string or null")
        if (prefix.contains('\\u0000')) {
            throw BridgeFailure(ERROR_INVALID_PARAM, "prefix must not contain NUL bytes")
        }
        return prefix
    }

    private fun encodeResult(
        status: String,
        capability: String,
        value: Any,
        errorCode: String?,
        error: String?,
    ): String {
        val obj = JSONObject()
            .put("status", status)
            .put("capability", capability)
            .put("value", value)
        if (errorCode != null) obj.put("error_code", errorCode)
        if (error != null) obj.put("error", error)
        return obj.toString()
    }

    private class BridgeFailure(val code: String, override val message: String) : RuntimeException(message)
}
"""


__all__ = [
    "ANDROID_STORAGE_SECRETS_BRIDGE_FILENAME",
    "AndroidStorageSecretsBridge",
    "DEFAULT_ANDROID_BRIDGE_PACKAGE",
    "InMemoryAndroidKeystoreBackend",
    "NativeAndroidKeystoreBackend",
    "android_keystore_alias",
    "android_secrets_prefs_name",
    "android_storage_base_dir",
    "render_android_storage_secrets_kotlin_bridge",
    "write_android_storage_secrets_bridge",
]
