import Foundation
import IASBridge
import Observation

/// Where the app keeps its own files.
public enum StudioPaths {
    /// Environment variable that replaces the support directory (tests, manual checks): the real
    /// `~/Library/Application Support/ImmersiveAIStudio` is then never read or written.
    public static let overrideVariable = "IAS_SUPPORT_DIR"

    /// `IAS_SUPPORT_DIR` when set, else `~/Library/Application Support/ImmersiveAIStudio`.
    public static var supportDirectory: URL {
        supportDirectory(environment: ProcessInfo.processInfo.environment)
    }

    public static func supportDirectory(environment: [String: String]) -> URL {
        if let path = environment[overrideVariable], !path.isEmpty {
            return URL(fileURLWithPath: (path as NSString).expandingTildeInPath, isDirectory: true)
        }
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library/Application Support")
        return base.appendingPathComponent("ImmersiveAIStudio", isDirectory: true)
    }
}

/// App settings stored as JSON (`settings.json` in the support directory). No secrets live here.
public struct AppSettings: Codable, Sendable, Equatable {
    /// Path of the `ias` executable chosen by the user; nil means automatic search.
    public var enginePath: String?
    /// Blender executable chosen by the user; nil means automatic detection.
    public var blenderPath: String?

    public init(enginePath: String? = nil, blenderPath: String? = nil) {
        self.enginePath = enginePath
        self.blenderPath = blenderPath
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
    /// Creates the service for a command, work folder and child environment.
    public var makeService: @Sendable (_ command: EngineCommand, _ workdir: URL, _ environment: [String: String])
        -> any EngineService
    /// Starts the service and returns its `hello`.
    public var start: @Sendable (_ service: any EngineService) async throws -> HelloResult
    /// Finds Blender from the configured path (nil = automatic).
    public var locateBlender: @Sendable (_ configured: URL?) -> URL?
    /// The app's own environment, the base of the child's.
    public var parentEnvironment: @Sendable () -> [String: String]

    public init(locate: @escaping @Sendable (URL?) -> EngineCommand?,
                makeService: @escaping @Sendable (EngineCommand, URL, [String: String]) -> any EngineService,
                start: @escaping @Sendable (any EngineService) async throws -> HelloResult,
                locateBlender: @escaping @Sendable (URL?) -> URL? = { _ in nil },
                parentEnvironment: @escaping @Sendable () -> [String: String] = { ProcessInfo.processInfo.environment }) {
        self.locate = locate
        self.makeService = makeService
        self.start = start
        self.locateBlender = locateBlender
        self.parentEnvironment = parentEnvironment
    }

    public static let live = EngineLauncher(
        locate: { EngineLocator.locate(configured: $0) },
        makeService: { command, workdir, environment in
            // `environment` comes from `EngineEnvironment.build`: no RunPod variables before T6
            // (no spend possible from the app), PATH with Homebrew, IAS_BLENDER.
            BridgeClient(command: command, workdir: workdir, environment: environment)
        },
        start: { service in
            if let client = service as? BridgeClient { return try await client.start() }
            return try await service.hello()
        },
        locateBlender: { BlenderLocator.locate(configured: $0) })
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
    /// Capabilities announced by the running engine's `hello` (empty when not ready).
    public private(set) var capabilities: Set<String> = []
    /// Blender passed to the engine (`IAS_BLENDER`), nil when none was found.
    public private(set) var blender: URL?
    /// ffmpeg, ffprobe and Blender as the engine child sees them.
    public private(set) var tools = ToolReport()
    /// The environment given to the last started child (never logged: it may contain secrets from T6).
    @ObservationIgnored public private(set) var childEnvironment: [String: String] = [:]
    /// The running engine as a run service, only when `state` is `.ready`.
    public var renderService: (any RenderService)? {
        service as? any RenderService
    }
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
        refreshTools()
    }

    /// Locates and starts the engine. Any running engine is shut down first.
    public func start() async {
        generation += 1
        let gen = generation
        await stopCurrent()
        guard gen == generation else { return }
        plugins = []
        capabilities = []
        refreshTools()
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
        let service = launcher.makeService(command, workdir, childEnvironment)
        current = service
        do {
            let hello = try await launcher.start(service)
            let list = try await service.listPlugins()
            guard gen == generation else {
                await service.shutdown()
                return
            }
            plugins = list
            capabilities = Set(hello.capabilities)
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

    /// Stores the Blender path chosen by the user (nil = automatic detection). The child gets it
    /// through `IAS_BLENDER`, so a running engine is restarted when `restart` is true.
    public func setBlenderPath(_ url: URL?, restart: Bool = true) async throws {
        var updated = settings
        updated.blenderPath = url?.path
        try updated.save(to: settingsURL)
        settings = updated
        if restart {
            await start()
        } else {
            refreshTools()
        }
    }

    /// Recomputes the child environment and the tool report (Blender, ffmpeg) from the settings.
    public func refreshTools() {
        blender = launcher.locateBlender(settings.blenderPath.map { URL(fileURLWithPath: $0) })
        childEnvironment = EngineEnvironment.build(from: launcher.parentEnvironment(), blender: blender)
        tools = ToolReport.check(environment: childEnvironment)
    }

    /// Shuts the engine down (app quit). Safe to call more than once.
    public func shutdown() async {
        generation += 1
        await stopCurrent()
        state = .idle
        plugins = []
        capabilities = []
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
        case .unsupported(let capability):
            return "the engine does not support \(capability)"
        }
    }
}
