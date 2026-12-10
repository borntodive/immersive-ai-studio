import Foundation

/// How to start the engine: `executable arguments... serve --workdir <dir>`.
public struct EngineCommand: Sendable, Equatable {
    public var executable: URL
    /// Arguments placed before `serve` (for example `["-m", "immersive_studio.cli"]` with a Python executable).
    public var arguments: [String]

    public init(executable: URL, arguments: [String] = []) {
        self.executable = executable
        self.arguments = arguments
    }
}

/// Finds the `ias` executable. Order: the configured path, the `IAS_ENGINE` environment
/// variable, the app-managed environment in Application Support, then `PATH`.
public enum EngineLocator {
    public static func locate(configured: URL?, environment: [String: String] = ProcessInfo.processInfo.environment,
                              fileManager: FileManager = .default) -> EngineCommand? {
        fatalError("not implemented")
    }

    /// The environment given to the child: the parent's, minus every variable that could let a
    /// run reach a paid service (`RUNPOD_API_KEY`, `IAS_RUNPOD_*`). T6 adds them back from the Keychain.
    public static func childEnvironment(from environment: [String: String]) -> [String: String] {
        fatalError("not implemented")
    }
}

/// Client of one `ias serve` child process.
public actor BridgeClient: EngineService {
    public init(command: EngineCommand, workdir: URL, environment: [String: String]? = nil) {
        fatalError("not implemented")
    }

    /// Starts the child and checks the protocol version with `hello`.
    public func start() async throws -> HelloResult {
        fatalError("not implemented")
    }

    /// Unsolicited events, in arrival order. Finishes when the child exits.
    public nonisolated var events: AsyncStream<BridgeEvent> {
        fatalError("not implemented")
    }

    public func hello() async throws -> HelloResult { fatalError("not implemented") }
    public func listPlugins() async throws -> [PluginInfo] { fatalError("not implemented") }
    public func validateBrief(text: String, plugins: [String]?) async throws -> BriefValidation {
        fatalError("not implemented")
    }
    public func shutdown() async { fatalError("not implemented") }
}
