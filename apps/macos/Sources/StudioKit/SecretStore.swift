import Foundation
import Security
import Synchronization

/// Where the RunPod API key lives. The key is never written to `settings.json`, logs or error
/// strings; it reaches the engine only through the child's environment (PRD "T6 – progetto").
///
/// Implementations: `KeychainSecretStore` (the real app), `FileSecretStore` (used automatically
/// whenever `IAS_SUPPORT_DIR` is set, so tests and manual checks never touch the real Keychain),
/// `InMemorySecretStore` (tests).
public protocol SecretStore: Sendable {
    /// The stored value, nil when none.
    func read() throws -> String?
    /// Stores (or replaces) the value.
    func write(_ value: String) throws
    /// Removes the value; no error when there is none.
    func delete() throws
}

extension SecretStore {
    /// True when a non-empty value is stored (errors count as "not set").
    public var isSet: Bool { ((try? read()) ?? nil)?.isEmpty == false }
}

/// Errors of the stores. They never carry the secret value.
public enum SecretStoreError: Error, Sendable, Equatable, CustomStringConvertible {
    case keychain(status: Int32)
    case file(String)
    case empty

    public var description: String {
        switch self {
        case .keychain(let status): return "keychain error \(status)"
        case .file(let reason): return "secret file error: \(reason)"
        case .empty: return "empty secret"
        }
    }
}

/// Names of the app's RunPod key.
public enum RunPodSecret {
    /// Keychain service (the app's bundle id).
    public static let service = "studio.immersive.ai.mac"
    /// Keychain account and environment variable of the key.
    public static let account = "RUNPOD_API_KEY"
    /// File used by `FileSecretStore` inside the support directory.
    public static let fileName = "runpod-api-key.secret"

    /// The store the app uses: a file inside `IAS_SUPPORT_DIR` when that override is set, else the
    /// login Keychain.
    public static func store(environment: [String: String] = ProcessInfo.processInfo.environment) -> any SecretStore {
        if let path = environment[StudioPaths.overrideVariable], !path.isEmpty {
            return FileSecretStore(directory: StudioPaths.supportDirectory(environment: environment))
        }
        return KeychainSecretStore(service: service, account: account)
    }
}

/// A generic password in the login Keychain (file-based keychain: the unsigned app has no
/// entitlements for the data-protection keychain).
public struct KeychainSecretStore: SecretStore, CustomStringConvertible {
    public let service: String
    public let account: String

    public init(service: String, account: String) {
        self.service = service
        self.account = account
    }

    public var description: String { "KeychainSecretStore(\(service)/\(account))" }

    private var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: account]
    }

    public func read() throws -> String? {
        var q = query
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        let status = SecItemCopyMatching(q as CFDictionary, &item)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = item as? Data else { throw SecretStoreError.keychain(status: status) }
        return String(decoding: data, as: UTF8.self)
    }

    public func write(_ value: String) throws {
        guard !value.isEmpty else { throw SecretStoreError.empty }
        let data = Data(value.utf8)
        let update = SecItemUpdate(query as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if update == errSecSuccess { return }
        guard update == errSecItemNotFound else { throw SecretStoreError.keychain(status: update) }
        var add = query
        add[kSecValueData as String] = data
        add[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlocked
        let status = SecItemAdd(add as CFDictionary, nil)
        guard status == errSecSuccess else { throw SecretStoreError.keychain(status: status) }
    }

    public func delete() throws {
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw SecretStoreError.keychain(status: status)
        }
    }
}

/// A file with mode 0600 inside a (test or manual-check) support directory.
public struct FileSecretStore: SecretStore, CustomStringConvertible {
    public let url: URL

    public init(directory: URL, fileName: String = RunPodSecret.fileName) {
        url = directory.appendingPathComponent(fileName)
    }

    public var description: String { "FileSecretStore(\(url.path))" }

    public func read() throws -> String? {
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        do {
            let text = try String(contentsOf: url, encoding: .utf8)
            return text.isEmpty ? nil : text
        } catch {
            throw SecretStoreError.file("cannot read \(url.lastPathComponent)")
        }
    }

    public func write(_ value: String) throws {
        guard !value.isEmpty else { throw SecretStoreError.empty }
        let fm = FileManager.default
        do {
            try fm.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            // Created empty with 0600 first, then filled: the value never sits in a wider-mode file.
            let temp = url.deletingLastPathComponent().appendingPathComponent(".\(url.lastPathComponent).\(UUID().uuidString)")
            guard fm.createFile(atPath: temp.path, contents: nil, attributes: [.posixPermissions: 0o600]) else {
                throw SecretStoreError.file("cannot create \(url.lastPathComponent)")
            }
            let handle = try FileHandle(forWritingTo: temp)
            try handle.write(contentsOf: Data(value.utf8))
            try handle.close()
            if fm.fileExists(atPath: url.path) {
                _ = try fm.replaceItemAt(url, withItemAt: temp)
            } else {
                try fm.moveItem(at: temp, to: url)
            }
            try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
        } catch let error as SecretStoreError {
            throw error
        } catch {
            throw SecretStoreError.file("cannot write \(url.lastPathComponent)")
        }
    }

    public func delete() throws {
        guard FileManager.default.fileExists(atPath: url.path) else { return }
        do {
            try FileManager.default.removeItem(at: url)
        } catch {
            throw SecretStoreError.file("cannot remove \(url.lastPathComponent)")
        }
    }
}

/// In-memory store for tests. Its description never shows the value.
public final class InMemorySecretStore: SecretStore, CustomStringConvertible {
    private let value: Mutex<String?>

    public init(_ value: String? = nil) {
        self.value = Mutex(value)
    }

    public var description: String { "InMemorySecretStore(<redacted>)" }

    public func read() throws -> String? { value.withLock { $0 } }

    public func write(_ newValue: String) throws {
        guard !newValue.isEmpty else { throw SecretStoreError.empty }
        value.withLock { $0 = newValue }
    }

    public func delete() throws { value.withLock { $0 = nil } }
}

/// Removes known secret values from text shown to the user (error details, log tails, engine
/// messages). The engine already redacts its own output; this is a second line on the app side.
public enum SecretRedactor {
    private static let secrets = Mutex<Set<String>>([])
    public static let placeholder = "[REDACTED]"

    /// Remembers a secret value to redact (values shorter than 8 characters are ignored: they would
    /// mangle ordinary text and are not real keys).
    public static func register(_ secret: String) {
        guard secret.count >= 8 else { return }
        secrets.withLock { _ = $0.insert(secret) }
    }

    public static func redact(_ text: String) -> String {
        let values = secrets.withLock { $0 }
        guard !values.isEmpty else { return text }
        var out = text
        for value in values where out.contains(value) {
            out = out.replacingOccurrences(of: value, with: placeholder)
        }
        return out
    }
}
