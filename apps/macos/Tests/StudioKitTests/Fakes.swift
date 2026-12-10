import Foundation
import IASBridge
@testable import StudioKit

/// Answers to `validateBrief`, released by the test in any order.
actor ResponseGate {
    private var waiting: [String: CheckedContinuation<Result<BriefValidation, any Error>, Never>] = [:]
    private var buffered: [String: Result<BriefValidation, any Error>] = [:]
    private var requestWaiters: [String: [CheckedContinuation<Void, Never>]] = [:]
    private(set) var requested: [String] = []

    func response(for text: String) async throws -> BriefValidation {
        requested.append(text)
        for w in requestWaiters.removeValue(forKey: text) ?? [] { w.resume() }
        if let r = buffered.removeValue(forKey: text) { return try r.get() }
        let r = await withCheckedContinuation { waiting[text] = $0 }
        return try r.get()
    }

    /// Returns once a request for `text` has reached the engine.
    func waitUntilRequested(_ text: String) async {
        if requested.contains(text) { return }
        await withCheckedContinuation { requestWaiters[text, default: []].append($0) }
    }

    func resume(_ text: String, with result: Result<BriefValidation, any Error>) {
        if let c = waiting.removeValue(forKey: text) {
            c.resume(returning: result)
        } else {
            buffered[text] = result
        }
    }
}

actor FakeEngine: EngineService {
    var helloResult = HelloResult(protocolVersion: "1.1.0", engine: "0.1.0-test")
    var pluginList = [PluginInfo(id: "generic"), PluginInfo(id: "astronomy")]
    var listPluginsError: BridgeError?
    private(set) var validateCalls: [String] = []
    private(set) var shutdownCount = 0
    private let validate: @Sendable (String) async throws -> BriefValidation

    init(validate: @escaping @Sendable (String) async throws -> BriefValidation = { _ in BriefValidation(valid: true) }) {
        self.validate = validate
    }

    func setListPluginsError(_ e: BridgeError?) { listPluginsError = e }

    func hello() async throws -> HelloResult { helloResult }

    func listPlugins() async throws -> [PluginInfo] {
        if let listPluginsError { throw listPluginsError }
        return pluginList
    }

    func validateBrief(text: String, plugins: [String]?) async throws -> BriefValidation {
        validateCalls.append(text)
        return try await validate(text)
    }

    func shutdown() async { shutdownCount += 1 }
}

func temporaryDirectory() throws -> URL {
    let url = FileManager.default.temporaryDirectory
        .appendingPathComponent("StudioKitTests with spaces", isDirectory: true)
        .appendingPathComponent(UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

/// Thread-safe recorder for values captured in `@Sendable` closures.
final class Recorder<T: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var items: [T] = []
    func append(_ item: T) { lock.withLock { items.append(item) } }
    var values: [T] { lock.withLock { items } }
}
