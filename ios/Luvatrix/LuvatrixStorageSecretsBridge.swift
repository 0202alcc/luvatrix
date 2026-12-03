import CryptoKit
import Foundation
import Security
import SQLite3

/// Native iOS bridge for Luvatrix `storage.app` (App Support SQLite/files)
/// and `secrets.app` (Keychain Services) with P2-PR1 parity.
@objc(LuvatrixStorageSecretsBridge)
public final class LuvatrixStorageSecretsBridge: NSObject {
    @objc public static let shared = LuvatrixStorageSecretsBridge()

    public static let storageCapability = "storage.app"
    public static let secretsCapability = "secrets.app"
    public static let defaultServicePrefix = "dev.luvatrix.secrets"

    public static let supportedMethods: Set<String> = [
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
    ]

    public enum ErrorCode: String {
        case denied = "DENIED"
        case invalidParam = "INVALID_PARAM"
        case notFound = "NOT_FOUND"
        case pathEscape = "PATH_ESCAPE"
        case unavailable = "UNAVAILABLE"
    }

    private static let windowsReservedNames: Set<String> = [
        "CON", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    ]
    private static let maxAppIdLength = 128
    private static let maxKeyLength = 1024
    private static let sqliteTransient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)

    private let servicePrefix: String
    private let accessGroup: String?
    private let baseDirectoryOverride: URL?
    private let lock = NSRecursiveLock()

    public init(
        servicePrefix: String = LuvatrixStorageSecretsBridge.defaultServicePrefix,
        accessGroup: String? = nil,
        baseDirectoryOverride: URL? = nil
    ) {
        self.servicePrefix = servicePrefix
        self.accessGroup = accessGroup
        self.baseDirectoryOverride = baseDirectoryOverride
        super.init()
    }

    // MARK: - App ID & Namespace Isolation (P2-PR1 Parity)

    public static func sanitizeAppId(_ appId: String) throws -> String {
        guard !appId.isEmpty, appId.count <= maxAppIdLength, !appId.contains("..") else {
            throw BridgeFailure(.invalidParam, "invalid app_id")
        }
        let scalars = Array(appId.unicodeScalars)
        guard let first = scalars.first, let last = scalars.last,
              isAsciiAlnum(first), isAsciiAlnum(last) else {
            throw BridgeFailure(.invalidParam, "invalid app_id")
        }
        for scalar in scalars {
            let valid = isAsciiAlnum(scalar) || scalar == "." || scalar == "_" || scalar == "-"
            if !valid {
                throw BridgeFailure(.invalidParam, "invalid app_id")
            }
        }
        let head = appId.split(separator: ".", maxSplits: 1, omittingEmptySubsequences: false)
            .first.map { String($0).uppercased() } ?? ""
        if windowsReservedNames.contains(appId.uppercased()) || windowsReservedNames.contains(head) {
            throw BridgeFailure(.invalidParam, "app_id uses reserved OS device name")
        }
        return appId
    }

    public static func appStorageDirName(_ appId: String) throws -> String {
        let safe = try sanitizeAppId(appId)
        let digest = SHA256.hash(data: Data(safe.utf8))
        let hexPrefix = digest.prefix(6).map { String(format: "%02x", $0) }.joined()
        return "\(safe.lowercased())--\(hexPrefix)"
    }

    public func keychainServiceName(for appId: String) throws -> String {
        let dirName = try Self.appStorageDirName(appId)
        return "\(servicePrefix).\(dirName)"
    }

    public func storageBaseDirectory() throws -> URL {
        if let override = baseDirectoryOverride {
            return override
        }
        guard let appSupport = FileManager.default.urls(
            for: .applicationSupportDirectory,
            in: .userDomainMask
        ).first else {
            throw BridgeFailure(.unavailable, "iOS Application Support directory unavailable")
        }
        return appSupport
            .appendingPathComponent("Luvatrix", isDirectory: true)
            .appendingPathComponent("apps", isDirectory: true)
    }

    // MARK: - Direct @objc Keychain Bridge (never logs secret values)

    /// Last SecItem OSStatus from ``keychainSet`` / ``keychainGet`` / ``keychainDelete``.
    /// Exposed for Rubicon diagnostics — never includes secret values.
    @objc public private(set) var keychainLastStatus: Int32 = 0

    @objc public func keychainSet(_ service: String, account: String, value: String) -> Bool {
        guard !service.isEmpty, !account.isEmpty, account.count <= Self.maxKeyLength,
              !account.contains("\u{0}"), !value.contains("\u{0}") else {
            keychainLastStatus = errSecParam
            return false
        }
        let encoded = Data(value.utf8)
        var query = baseKeychainQuery(service: service, account: account)
        // Update value only. Including ``kSecAttrAccessible`` in SecItemUpdate
        // attributes commonly returns ``errSecParam`` on existing items.
        let updateStatus = SecItemUpdate(
            query as CFDictionary,
            [kSecValueData as String: encoded] as CFDictionary
        )
        keychainLastStatus = updateStatus
        if updateStatus == errSecSuccess {
            return true
        }
        if updateStatus != errSecItemNotFound {
            // Incompatible existing item (accessibility / class mismatch): replace.
            _ = SecItemDelete(query as CFDictionary)
        }
        query[kSecValueData as String] = encoded
        query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        let addStatus = SecItemAdd(query as CFDictionary, nil)
        keychainLastStatus = addStatus
        return addStatus == errSecSuccess
    }

    @objc public func keychainGet(_ service: String, account: String) -> String? {
        guard !service.isEmpty, !account.isEmpty else {
            keychainLastStatus = errSecParam
            return nil
        }
        var query = baseKeychainQuery(service: service, account: account)
        query[kSecReturnData as String] = kCFBooleanTrue
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        keychainLastStatus = status
        guard status == errSecSuccess, let data = result as? Data else {
            return nil
        }
        return String(data: data, encoding: .utf8)
    }

    @objc public func keychainDelete(_ service: String, account: String) -> Bool {
        guard !service.isEmpty, !account.isEmpty else {
            keychainLastStatus = errSecParam
            return false
        }
        let query = baseKeychainQuery(service: service, account: account)
        let status = SecItemDelete(query as CFDictionary)
        keychainLastStatus = status
        return status == errSecSuccess || status == errSecItemNotFound
    }

    @objc public func keychainListKeys(_ service: String) -> [String] {
        guard !service.isEmpty else {
            return []
        }
        var query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecReturnAttributes as String: kCFBooleanTrue as Any,
            kSecMatchLimit as String: kSecMatchLimitAll,
        ]
        if let group = accessGroup {
            query[kSecAttrAccessGroup as String] = group
        }
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        guard status == errSecSuccess, let rows = result as? [[String: Any]] else {
            return []
        }
        let accounts = rows.compactMap { $0[kSecAttrAccount as String] as? String }
        return Array(Set(accounts)).sorted()
    }

    // MARK: - Fail-Closed JSON RPC Dispatch

    @objc public func dispatch(requestJson: String, grantedCapabilities: [String]) -> String {
        let granted = Set(grantedCapabilities)
        guard let data = requestJson.data(using: .utf8),
              let raw = try? JSONSerialization.jsonObject(with: data, options: []),
              let request = raw as? [String: Any] else {
            return encodeResult(
                status: "ERROR",
                capability: Self.storageCapability,
                value: NSNull(),
                errorCode: .invalidParam,
                error: "malformed JSON request"
            )
        }

        guard let method = request["method"] as? String,
              Self.supportedMethods.contains(method) else {
            return encodeResult(
                status: "ERROR",
                capability: Self.storageCapability,
                value: NSNull(),
                errorCode: .invalidParam,
                error: "unknown mobile storage/secrets method"
            )
        }

        let capability = method.hasPrefix("secrets.") ? Self.secretsCapability : Self.storageCapability
        guard let appId = request["app_id"] as? String else {
            return encodeResult(
                status: "ERROR",
                capability: capability,
                value: NSNull(),
                errorCode: .invalidParam,
                error: "app_id must be a string"
            )
        }

        do {
            let safeAppId = try Self.sanitizeAppId(appId)
            guard granted.contains(capability) else {
                return encodeResult(
                    status: "DENIED",
                    capability: capability,
                    value: NSNull(),
                    errorCode: .denied,
                    error: "missing capability \(capability)"
                )
            }
            let params = (request["params"] as? [String: Any]) ?? [:]
            return try execute(method: method, appId: safeAppId, params: params, capability: capability)
        } catch let failure as BridgeFailure {
            let status = failure.code == .notFound ? "NOT_FOUND" : (failure.code == .denied ? "DENIED" : "ERROR")
            return encodeResult(
                status: status,
                capability: capability,
                value: NSNull(),
                errorCode: failure.code,
                error: failure.message
            )
        } catch {
            return encodeResult(
                status: "ERROR",
                capability: capability,
                value: NSNull(),
                errorCode: .unavailable,
                error: "iOS storage/secrets backend unavailable"
            )
        }
    }

    // MARK: - Execution Helpers

    private func execute(
        method: String,
        appId: String,
        params: [String: Any],
        capability: String
    ) throws -> String {
        lock.lock()
        defer { lock.unlock() }

        switch method {
        case "secrets.get":
            let key = try requireValidKey(params["key"])
            let service = try keychainServiceName(for: appId)
            guard let secret = keychainGet(service, account: key) else {
                throw BridgeFailure(.notFound, "secret not found")
            }
            return encodeResult(status: "OK", capability: capability, value: secret, errorCode: nil, error: nil)

        case "secrets.set":
            let key = try requireValidKey(params["key"])
            guard let value = params["value"] as? String, !value.contains("\u{0}") else {
                throw BridgeFailure(.invalidParam, "secret value must be a valid string")
            }
            let service = try keychainServiceName(for: appId)
            guard keychainSet(service, account: key, value: value) else {
                throw BridgeFailure(.unavailable, "iOS Keychain write failed")
            }
            return encodeResult(status: "OK", capability: capability, value: ["key": key], errorCode: nil, error: nil)

        case "secrets.delete":
            let key = try requireValidKey(params["key"])
            let service = try keychainServiceName(for: appId)
            let deleted = keychainDelete(service, account: key)
            return encodeResult(status: "OK", capability: capability, value: ["deleted": deleted], errorCode: nil, error: nil)

        case "secrets.list_keys":
            let prefix = try optionalPrefix(params["prefix"])
            let service = try keychainServiceName(for: appId)
            var keys = keychainListKeys(service)
            if let p = prefix, !p.isEmpty {
                keys = keys.filter { $0.hasPrefix(p) }
            }
            return encodeResult(status: "OK", capability: capability, value: ["keys": keys], errorCode: nil, error: nil)

        case "storage.kv.get":
            let key = try requireValidKey(params["key"])
            guard let jsonValue = try kvGetJson(appId: appId, key: key) else {
                throw BridgeFailure(.notFound, "storage key not found")
            }
            let decoded = try JSONSerialization.jsonObject(with: Data(jsonValue.utf8), options: [.fragmentsAllowed])
            return encodeResult(status: "OK", capability: capability, value: decoded, errorCode: nil, error: nil)

        case "storage.kv.set":
            let key = try requireValidKey(params["key"])
            guard let rawVal = params["value"] else {
                throw BridgeFailure(.invalidParam, "missing required parameter: 'value'")
            }
            let serialized = try serializeJsonFragment(rawVal)
            try kvSetJson(appId: appId, key: key, valueJson: serialized)
            return encodeResult(status: "OK", capability: capability, value: ["key": key], errorCode: nil, error: nil)

        case "storage.kv.delete":
            let key = try requireValidKey(params["key"])
            let deleted = try kvDelete(appId: appId, key: key)
            return encodeResult(status: "OK", capability: capability, value: ["deleted": deleted], errorCode: nil, error: nil)

        case "storage.kv.list":
            let prefix = try optionalPrefix(params["prefix"])
            let keys = try kvList(appId: appId, prefix: prefix)
            return encodeResult(status: "OK", capability: capability, value: ["keys": keys], errorCode: nil, error: nil)

        case "storage.file.read":
            guard let relPath = params["path"] as? String else {
                throw BridgeFailure(.pathEscape, "file path must be a string")
            }
            let encoding = ((params["encoding"] as? String) ?? "base64").lowercased()
            let (_, target) = try resolveScopedFileURL(appId: appId, relPath: relPath, allowRoot: false, createRoot: false)
            guard FileManager.default.fileExists(atPath: target.path) else {
                throw BridgeFailure(.notFound, "file not found")
            }
            let rawBytes = try Data(contentsOf: target)
            let encoded: String
            if encoding == "base64" {
                encoded = rawBytes.base64EncodedString()
            } else if encoding == "utf-8" || encoding == "utf8", let text = String(data: rawBytes, encoding: .utf8) {
                encoded = text
            } else {
                throw BridgeFailure(.invalidParam, "unsupported file encoding")
            }
            return encodeResult(
                status: "OK",
                capability: capability,
                value: ["path": relPath, "encoding": encoding, "data": encoded],
                errorCode: nil,
                error: nil
            )

        case "storage.file.write":
            guard let relPath = params["path"] as? String else {
                throw BridgeFailure(.pathEscape, "file path must be a string")
            }
            guard let dataStr = params["data"] as? String else {
                throw BridgeFailure(.invalidParam, "missing required parameter: 'data'")
            }
            let encoding = ((params["encoding"] as? String) ?? "utf-8").lowercased()
            let payload: Data
            if encoding == "base64" {
                guard let decoded = Data(base64Encoded: dataStr) else {
                    throw BridgeFailure(.invalidParam, "invalid base64 payload")
                }
                payload = decoded
            } else {
                payload = Data(dataStr.utf8)
            }
            let (_, target) = try resolveScopedFileURL(appId: appId, relPath: relPath, allowRoot: false, createRoot: true)
            var isDir: ObjCBool = false
            if FileManager.default.fileExists(atPath: target.path, isDirectory: &isDir), isDir.boolValue {
                throw BridgeFailure(.invalidParam, "target path is a directory")
            }
            try FileManager.default.createDirectory(at: target.deletingLastPathComponent(), withIntermediateDirectories: true)
            try payload.write(to: target, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            return encodeResult(
                status: "OK",
                capability: capability,
                value: ["path": relPath, "bytes_written": payload.count],
                errorCode: nil,
                error: nil
            )

        case "storage.file.delete":
            guard let relPath = params["path"] as? String else {
                throw BridgeFailure(.pathEscape, "file path must be a string")
            }
            let (_, target) = try resolveScopedFileURL(appId: appId, relPath: relPath, allowRoot: false, createRoot: false)
            var deleted = false
            var isDir: ObjCBool = false
            if FileManager.default.fileExists(atPath: target.path, isDirectory: &isDir) {
                if isDir.boolValue {
                    throw BridgeFailure(.invalidParam, "target path is a directory")
                }
                try FileManager.default.removeItem(at: target)
                deleted = true
            }
            return encodeResult(status: "OK", capability: capability, value: ["deleted": deleted], errorCode: nil, error: nil)

        case "storage.file.list":
            let prefix = (params["prefix"] as? String) ?? ""
            let (filesRoot, startDir) = try resolveScopedFileURL(appId: appId, relPath: prefix, allowRoot: true, createRoot: false)
            var out: [String] = []
            if FileManager.default.fileExists(atPath: startDir.path),
               let enumerator = FileManager.default.enumerator(
                   at: startDir,
                   includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey],
                   options: []
               ) {
                let rootPrefix = filesRoot.standardizedFileURL.path + "/"
                for case let fileURL as URL in enumerator {
                    let values = try? fileURL.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
                    if values?.isSymbolicLink == true {
                        continue
                    }
                    if values?.isRegularFile == true {
                        let full = fileURL.standardizedFileURL.path
                        if full.hasPrefix(rootPrefix) {
                            out.append(String(full.dropFirst(rootPrefix.count)))
                        }
                    }
                }
            }
            out.sort()
            return encodeResult(status: "OK", capability: capability, value: ["files": out], errorCode: nil, error: nil)

        default:
            throw BridgeFailure(.invalidParam, "unknown method")
        }
    }

    // MARK: - SQLite KV & Scoped File Helpers

    private func appRootURL(appId: String, create: Bool) throws -> URL {
        let base = try storageBaseDirectory()
        let dirName = try Self.appStorageDirName(appId)
        let root = base.appendingPathComponent(dirName, isDirectory: true)
        if create {
            try FileManager.default.createDirectory(
                at: root,
                withIntermediateDirectories: true,
                attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication]
            )
        }
        return root
    }

    private func openKvDatabase(appId: String, create: Bool) throws -> OpaquePointer? {
        let root = try appRootURL(appId: appId, create: create)
        let dbURL = root.appendingPathComponent("kv.sqlite3", isDirectory: false)
        if !create && !FileManager.default.fileExists(atPath: dbURL.path) {
            return nil
        }
        var db: OpaquePointer?
        guard sqlite3_open(dbURL.path, &db) == SQLITE_OK, let handle = db else {
            if let handle = db { sqlite3_close(handle) }
            throw BridgeFailure(.unavailable, "failed to open SQLite KV database")
        }
        sqlite3_exec(handle, "PRAGMA journal_mode=WAL;", nil, nil, nil)
        sqlite3_exec(handle, "PRAGMA synchronous=FULL;", nil, nil, nil)
        sqlite3_exec(
            handle,
            "CREATE TABLE IF NOT EXISTS kv_store (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_ns INTEGER NOT NULL);",
            nil,
            nil,
            nil
        )
        return handle
    }

    private func kvGetJson(appId: String, key: String) throws -> String? {
        guard let db = try openKvDatabase(appId: appId, create: false) else { return nil }
        defer { sqlite3_close(db) }
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, "SELECT value_json FROM kv_store WHERE key = ?;", -1, &stmt, nil) == SQLITE_OK else {
            throw BridgeFailure(.unavailable, "failed to query KV store")
        }
        defer { sqlite3_finalize(stmt) }
        sqlite3_bind_text(stmt, 1, key, -1, Self.sqliteTransient)
        guard sqlite3_step(stmt) == SQLITE_ROW, let ptr = sqlite3_column_text(stmt, 0) else {
            return nil
        }
        return String(cString: ptr)
    }

    private func kvSetJson(appId: String, key: String, valueJson: String) throws {
        guard let db = try openKvDatabase(appId: appId, create: true) else {
            throw BridgeFailure(.unavailable, "failed to open KV store")
        }
        defer { sqlite3_close(db) }
        var stmt: OpaquePointer?
        let sql = "INSERT INTO kv_store (key, value_json, updated_ns) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_ns = excluded.updated_ns;"
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else {
            throw BridgeFailure(.unavailable, "failed to prepare KV upsert")
        }
        defer { sqlite3_finalize(stmt) }
        sqlite3_bind_text(stmt, 1, key, -1, Self.sqliteTransient)
        sqlite3_bind_text(stmt, 2, valueJson, -1, Self.sqliteTransient)
        sqlite3_bind_int64(stmt, 3, Int64(Date().timeIntervalSince1970 * 1_000_000_000))
        guard sqlite3_step(stmt) == SQLITE_DONE else {
            throw BridgeFailure(.unavailable, "failed to persist KV value")
        }
    }

    private func kvDelete(appId: String, key: String) throws -> Bool {
        guard let db = try openKvDatabase(appId: appId, create: false) else { return false }
        defer { sqlite3_close(db) }
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, "DELETE FROM kv_store WHERE key = ?;", -1, &stmt, nil) == SQLITE_OK else {
            throw BridgeFailure(.unavailable, "failed to prepare KV delete")
        }
        defer { sqlite3_finalize(stmt) }
        sqlite3_bind_text(stmt, 1, key, -1, Self.sqliteTransient)
        guard sqlite3_step(stmt) == SQLITE_DONE else {
            throw BridgeFailure(.unavailable, "failed to delete KV value")
        }
        return sqlite3_changes(db) > 0
    }

    private func kvList(appId: String, prefix: String?) throws -> [String] {
        guard let db = try openKvDatabase(appId: appId, create: false) else { return [] }
        defer { sqlite3_close(db) }
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, "SELECT key FROM kv_store ORDER BY key ASC;", -1, &stmt, nil) == SQLITE_OK else {
            throw BridgeFailure(.unavailable, "failed to list KV keys")
        }
        defer { sqlite3_finalize(stmt) }
        var out: [String] = []
        while sqlite3_step(stmt) == SQLITE_ROW {
            if let ptr = sqlite3_column_text(stmt, 0) {
                let key = String(cString: ptr)
                if let p = prefix, !p.isEmpty, !key.hasPrefix(p) {
                    continue
                }
                out.append(key)
            }
        }
        return out
    }

    private func resolveScopedFileURL(
        appId: String,
        relPath: String,
        allowRoot: Bool,
        createRoot: Bool
    ) throws -> (URL, URL) {
        if relPath.contains("\u{0}") || relPath.contains("\\") || relPath.hasPrefix("/") {
            throw BridgeFailure(.pathEscape, "invalid relative storage path")
        }
        if relPath.count >= 2 && relPath[relPath.index(after: relPath.startIndex)] == ":" {
            throw BridgeFailure(.pathEscape, "drive-qualified paths are forbidden")
        }
        let appRoot = try appRootURL(appId: appId, create: createRoot)
        let filesRoot = appRoot.appendingPathComponent("files", isDirectory: true)
        if createRoot {
            try FileManager.default.createDirectory(at: filesRoot, withIntermediateDirectories: true)
        }
        let canonicalRoot = filesRoot.resolvingSymlinksInPath().standardizedFileURL
        if relPath.isEmpty || relPath == "." || relPath == "./" {
            if allowRoot { return (canonicalRoot, canonicalRoot) }
            throw BridgeFailure(.pathEscape, "file path must reference a file inside app storage")
        }
        if !allowRoot && relPath.hasSuffix("/") {
            throw BridgeFailure(.pathEscape, "file path must not end with '/'")
        }
        let trimmed = allowRoot ? relPath.trimmingCharacters(in: CharacterSet(charactersIn: "/")) : relPath
        let parts = trimmed.split(separator: "/", omittingEmptySubsequences: false).map(String.init)
        for part in parts {
            if part.isEmpty || part == "." || part == ".." {
                throw BridgeFailure(.pathEscape, "path traversal segment rejected")
            }
        }
        var current = canonicalRoot
        for part in parts {
            current = current.appendingPathComponent(part, isDirectory: false)
            if let attrs = try? FileManager.default.attributesOfItem(atPath: current.path),
               (attrs[.type] as? FileAttributeType) == .typeSymbolicLink {
                throw BridgeFailure(.pathEscape, "symlink escape rejected")
            }
            let resolved = current.resolvingSymlinksInPath().standardizedFileURL
            if !resolved.path.hasPrefix(canonicalRoot.path + "/") {
                throw BridgeFailure(.pathEscape, "canonical path escapes app storage root")
            }
        }
        return (canonicalRoot, current)
    }

    private func baseKeychainQuery(service: String, account: String) -> [String: Any] {
        var query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        if let group = accessGroup {
            query[kSecAttrAccessGroup as String] = group
        }
        return query
    }

    private func requireValidKey(_ raw: Any?) throws -> String {
        guard let key = raw as? String, !key.isEmpty, key.count <= Self.maxKeyLength, !key.contains("\u{0}") else {
            throw BridgeFailure(.invalidParam, "key must be a non-empty string")
        }
        return key
    }

    private func optionalPrefix(_ raw: Any?) throws -> String? {
        guard let value = raw, !(value is NSNull) else { return nil }
        guard let str = value as? String, !str.contains("\u{0}") else {
            throw BridgeFailure(.invalidParam, "prefix must be a string or null")
        }
        return str
    }

    private func serializeJsonFragment(_ value: Any) throws -> String {
        let data = try JSONSerialization.data(withJSONObject: value, options: [.fragmentsAllowed, .sortedKeys])
        guard let text = String(data: data, encoding: .utf8) else {
            throw BridgeFailure(.invalidParam, "value is not UTF-8 JSON serializable")
        }
        return text
    }

    private func encodeResult(
        status: String,
        capability: String,
        value: Any,
        errorCode: ErrorCode?,
        error: String?
    ) -> String {
        var payload: [String: Any] = [
            "status": status,
            "capability": capability,
            "value": value,
        ]
        if let code = errorCode {
            payload["error_code"] = code.rawValue
        }
        if let err = error {
            payload["error"] = err
        }
        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys]),
              let text = String(data: data, encoding: .utf8) else {
            return "{\"capability\":\"\(capability)\",\"error\":\"encoding failed\",\"error_code\":\"UNAVAILABLE\",\"status\":\"ERROR\",\"value\":null}"
        }
        return text
    }

    private static func isAsciiAlnum(_ scalar: UnicodeScalar) -> Bool {
        let v = scalar.value
        return (v >= 48 && v <= 57) || (v >= 65 && v <= 90) || (v >= 97 && v <= 122)
    }

    private struct BridgeFailure: Error {
        let code: ErrorCode
        let message: String
        init(_ code: ErrorCode, _ message: String) {
            self.code = code
            self.message = message
        }
    }
}
