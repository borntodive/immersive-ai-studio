import Foundation
import Security
import Testing
@testable import StudioKit

// `KeychainSecretStore` against the real Keychain of the user running the tests, under a throwaway
// service `studio.immersive.ai.mac.tests.<uuid>`: never the app's own item
// (`studio.immersive.ai.mac` / `RUNPOD_API_KEY`). The item is deleted at the end whatever happens.
//
// No skip: a Keychain that cannot be used FAILS the test with the exact OSStatus and its system
// message. A Keychain call that blocks (for example on an unlock prompt nobody can answer) fails it
// too, after a deadline, instead of hanging the run.

private let fakeValue = "sk-FAKE-KEYCHAIN-TEST-0000000001"
private let fakeReplacement = "sk-FAKE-KEYCHAIN-TEST-0000000002"

private enum KeychainProbe: Error, CustomStringConvertible {
    case blocked(step: String)
    case failed(step: String, status: OSStatus)
    case wrongValue(step: String)

    var description: String {
        switch self {
        case .blocked(let step):
            return "Keychain call '\(step)' did not return in time (locked keychain waiting for a prompt?)"
        case .failed(let step, let status):
            let message = SecCopyErrorMessageString(status, nil) as String? ?? "?"
            return "Keychain unavailable at '\(step)': OSStatus \(status) (\(message))"
        case .wrongValue(let step):
            return "Keychain returned an unexpected value at '\(step)'"  // never the value itself
        }
    }
}

/// Resumes a continuation once: first the Keychain call or the deadline, whichever comes first.
private final class Once<T: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<T, any Error>?

    init(_ continuation: CheckedContinuation<T, any Error>) { self.continuation = continuation }

    func resume(_ result: Result<T, any Error>) {
        lock.lock()
        let c = continuation
        continuation = nil
        lock.unlock()
        c?.resume(with: result)
    }
}

/// Runs one Keychain step on its own thread, with a deadline: a call that blocks does not hang the run.
private func step<T: Sendable>(_ name: String, _ body: @escaping @Sendable () throws -> T) async throws -> T {
    try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<T, any Error>) in
        let once = Once(continuation)
        Thread.detachNewThread {
            do {
                once.resume(.success(try body()))
            } catch SecretStoreError.keychain(let status) {
                once.resume(.failure(KeychainProbe.failed(step: name, status: status)))
            } catch {
                once.resume(.failure(error))
            }
        }
        DispatchQueue.global().asyncAfter(deadline: .now() + 20) {
            once.resume(.failure(KeychainProbe.blocked(step: name)))
        }
    }
}

@Suite(.timeLimit(.minutes(2))) struct KeychainRoundTripTests {
    @Test func addReadReplaceReadDeleteReadNil() async throws {
        let store = KeychainSecretStore(service: "\(RunPodSecret.service).tests.\(UUID().uuidString)",
                                        account: RunPodSecret.account)
        try #require(store.service != RunPodSecret.service && store.service.hasPrefix(RunPodSecret.service + ".tests."))
        defer {
            // Cleanup whatever happened (class + service + account; not found counts as done).
            let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                        kSecAttrService as String: store.service,
                                        kSecAttrAccount as String: store.account]
            let status = SecItemDelete(query as CFDictionary)
            #expect(status == errSecSuccess || status == errSecItemNotFound, "cleanup: OSStatus \(status)")
        }

        do {
            #expect(try await step("read before add") { try store.read() } == nil)
            try await step("add") { try store.write(fakeValue) }
            guard try await step("read after add", { try store.read() }) == fakeValue else {
                throw KeychainProbe.wrongValue(step: "read after add")
            }
            try await step("replace") { try store.write(fakeReplacement) }  // SecItemUpdate of the existing item
            guard try await step("read after replace", { try store.read() }) == fakeReplacement else {
                throw KeychainProbe.wrongValue(step: "read after replace")
            }
            #expect(try await step("isSet") { store.isSet })
            try await step("delete") { try store.delete() }
            #expect(try await step("read after delete") { try store.read() } == nil)
            try await step("delete again") { try store.delete() }  // not found is fine
        } catch let probe as KeychainProbe {
            Issue.record("\(probe)")
        }
    }
}
