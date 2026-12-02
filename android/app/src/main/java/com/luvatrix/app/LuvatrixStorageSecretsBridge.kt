package com.luvatrix.app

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
        if (value.contains('\u0000')) {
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
                val wrapper = JSONObject("{\"v\":$rawJson}")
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
            val keySchemeClass = Class.forName("androidx.security.crypto.EncryptedSharedPreferences\$PrefKeyEncryptionScheme")
            val valSchemeClass = Class.forName("androidx.security.crypto.EncryptedSharedPreferences\$PrefValueEncryptionScheme")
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
        if (relPath.contains('\u0000') || relPath.contains('\\') || relPath.startsWith("/")) {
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
        if (key.isEmpty() || key.length > MAX_KEY_LEN || key.contains('\u0000')) {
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
        if (prefix.contains('\u0000')) {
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
