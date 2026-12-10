import Foundation
import IASBridge
import Observation

/// Where the app keeps its own files.
public enum StudioPaths {
    /// `~/Library/Application Support/ImmersiveAIStudio`.
    public static var supportDirectory: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library/Application Support")
        return base.appendingPathComponent("ImmersiveAIStudio", isDirectory: true)
    }
}

/// App settings stored as JSON (`settings.json` in the support directory). No secrets live here.
public struct AppSettings: Codable, Sendable, Equatable {
    /// Path of the `ias` executable chosen by the user; nil means automatic search.
    public var enginePath: String?

    public init(enginePath: String? = nil) {
        self.enginePath = enginePath
    }

    public static func load(from url: URL) -> AppSettings {
        guard let data = try? Data(contentsOf: url),
              let settings = try? JSONDecoder().decode(AppSettings.self, from: data) else { return AppSettings() }
        return settings
    }

    public func save(to url: URL) throws {
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        try encoder.encode(self).write(to: url, options: .atomic)
    }
}

/// How the session finds, creates and starts the engine. `.live` uses `EngineLocator` and `BridgeClient`;
/// tests pass fakes.
public struct EngineLauncher: Sendable {
    public var locate: @Sendable (_ configured: URL?) -> EngineCommand?
    public var makeService: @Sendable (_ command: EngineCommand, _ workdir: URL) -> any EngineService
    /// Starts the service and returns its `hello`.
    public var start: @Sendable (_ service: any EngineService) async throws -> HelloResult

    public init(locate: @escaping @Sendable (URL?) -> EngineCommand?,
                makeService: @escaping @Sendable (EngineCommand, URL) -> any EngineService,
                start: @escaping @Sendable (any EngineService) async throws -> HelloResult) {
        self.locate = locate
        self.makeService = makeService
        self.start = start
    }

    public static let live = EngineLauncher(
        locate: { EngineLocator.locate(configured: $0) },
        makeService: { command, workdir in
            // The child never gets RunPod variables before T6 (no spend possible from the app).
            BridgeClient(command: command, workdir: workdir,
                         environment: EngineLocator.childEnvironment(from: ProcessInfo.processInfo.environment))
        },
        start: { service in
            if let client = service as? BridgeClient { return try await client.start() }
            return try await service.hello()
        })
}

/// The engine child process as seen by the app: located, started, ready or failed.
@MainActor
@Observable
public final class EngineSession {
    public enum State: Sendable, Equatable {
        case idle
        /// No `ias` executable was found (configured path, `IAS_ENGINE`, managed environment, `PATH`).
        case notFound
        case starting
        case ready(engine: String, protocolVersion: String)
        /// Technical message (not localized) from the bridge.
        case failed(String)
    }

    public private(set) var state: State = .idle
    public private(set) var plugins: [PluginInfo] = []
    public private(set) var settings: AppSettings
    /// The command of the running or last started engine.
    public private(set) var command: EngineCommand?
    /// The running engine, only when `state` is `.ready`.
    public var service: (any EngineService)? {
        if case .ready = state { return current }
        return nil
    }

    @ObservationIgnored private var current: (any EngineService)?
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private let launcher: EngineLauncher
    @ObservationIgnored private let supportDirectory: URL
    /// Called on the main actor every time the engine becomes ready.
    @ObservationIgnored public var onReady: ((any EngineService) -> Void)?

    public var settingsURL: URL { supportDirectory.appendingPathComponent("settings.json") }
    public var workdir: URL { supportDirectory.appendingPathComponent("studio-data", isDirectory: true) }

    public init(supportDirectory: URL = StudioPaths.supportDirectory, launcher: EngineLauncher = .live) {
        self.supportDirectory = supportDirectory
        self.launcher = launcher
        self.settings = AppSettings.load(from: supportDirectory.appendingPathComponent("settings.json"))
    }

    /// Locates and starts the engine. Any running engine is shut down first.
    public func start() async {
        generation += 1
        let gen = generation
        await stopCurrent()
        guard gen == generation else { return }
        plugins = []
        let configured = settings.enginePath.map { URL(fileURLWithPath: $0) }
        guard let command = launcher.locate(configured) else {
            self.command = nil
            state = .notFound
            return
        }
        self.command = command
        state = .starting
        do {
            try FileManager.default.createDirectory(at: workdir, withIntermediateDirectories: true)
        } catch {
            state = .failed(String(describing: error))
            return
        }
        let service = launcher.makeService(command, workdir)
        current = service
        do {
            let hello = try await launcher.start(service)
            let list = try await service.listPlugins()
            guard gen == generation else {
                await service.shutdown()
                return
            }
            plugins = list
            state = .ready(engine: hello.engine, protocolVersion: hello.protocolVersion)
            onReady?(service)
        } catch {
            guard gen == generation else { return }
            current = nil
            await service.shutdown()
            state = .failed(EngineSession.describe(error))
        }
    }

    public func retry() async {
        await start()
    }

    /// Stores the engine path chosen by the user (nil = automatic search) and restarts the engine.
    public func setEnginePath(_ url: URL?) async throws {
        var updated = settings
        updated.enginePath = url?.path
        try updated.save(to: settingsURL)
        settings = updated
        await start()
    }

    /// Shuts the engine down (app quit). Safe to call more than once.
    public func shutdown() async {
        generation += 1
        await stopCurrent()
        state = .idle
        plugins = []
    }

    private func stopCurrent() async {
        guard let service = current else { return }
        current = nil
        await service.shutdown()
    }

    /// A technical, non-localized description of a bridge error (shown as detail under a localized title).
    public nonisolated static func describe(_ error: any Error) -> String {
        guard let bridge = error as? BridgeError else { return String(describing: error) }
        switch bridge {
        case .engineNotFound(let message):
            return "engine not found: \(message)"
        case .server(let code, let message, _):
            return "\(code): \(message)"
        case .incompatibleProtocol(let version):
            return "incompatible protocol \(version) (supported major \(BridgeProtocol.supportedMajor))"
        case .processExited(let status, let stderrTail):
            let tail = stderrTail.trimmingCharacters(in: .whitespacesAndNewlines)
            return "engine exited (status \(status.map(String.init) ?? "?"))" + (tail.isEmpty ? "" : "\n" + tail)
        case .malformedMessage(let line):
            return "malformed message: \(line)"
        case .timeout(let method):
            return "no answer to \(method)"
        case .closed:
            return "bridge closed"
        }
    }
}
