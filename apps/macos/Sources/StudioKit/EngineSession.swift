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

/// Non-secret RunPod settings (the key lives only in the secret store).
public struct RunPodSettings: Codable, Sendable, Equatable {
    public static let defaultMonthlyCapEUR = 100.0

    /// Serverless endpoint id of the render worker (`IAS_RUNPOD_ENDPOINT`).
    public var renderEndpoint: String?
    /// Serverless endpoint id of the audio worker (`IAS_RUNPOD_AUDIO_ENDPOINT`).
    public var audioEndpoint: String?
    /// Price per GPU second of the render endpoint (`IAS_RUNPOD_EUR_PER_S`); nil = engine default.
    public var renderEURPerSecond: Double?
    /// Price per GPU second of the audio endpoint (`IAS_RUNPOD_AUDIO_EUR_PER_S`); nil = engine default.
    public var audioEURPerSecond: Double?
    /// Monthly cap in EUR over every paid service, sent as `monthly_cap` with every request.
    public var monthlyCapEUR: Double

    public init(renderEndpoint: String? = nil, audioEndpoint: String? = nil, renderEURPerSecond: Double? = nil,
                audioEURPerSecond: Double? = nil, monthlyCapEUR: Double = RunPodSettings.defaultMonthlyCapEUR) {
        self.renderEndpoint = renderEndpoint
        self.audioEndpoint = audioEndpoint
        self.renderEURPerSecond = renderEURPerSecond
        self.audioEURPerSecond = audioEURPerSecond
        self.monthlyCapEUR = monthlyCapEUR
    }

    enum CodingKeys: String, CodingKey {
        case renderEndpoint, audioEndpoint, renderEURPerSecond, audioEURPerSecond, monthlyCapEUR
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        renderEndpoint = (try? c.decodeIfPresent(String.self, forKey: .renderEndpoint)) ?? nil
        audioEndpoint = (try? c.decodeIfPresent(String.self, forKey: .audioEndpoint)) ?? nil
        renderEURPerSecond = (try? c.decodeIfPresent(Double.self, forKey: .renderEURPerSecond)) ?? nil
        audioEURPerSecond = (try? c.decodeIfPresent(Double.self, forKey: .audioEURPerSecond)) ?? nil
        let cap = (try? c.decodeIfPresent(Double.self, forKey: .monthlyCapEUR)) ?? nil
        monthlyCapEUR = cap.flatMap { $0 >= 0 && $0.isFinite ? $0 : nil } ?? Self.defaultMonthlyCapEUR
    }

    /// True for a plausible endpoint id (letters, digits, `-`, `_`; at most 64 characters).
    public static func isValidEndpointID(_ id: String) -> Bool {
        !id.isEmpty && id.count <= 64 && id.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-" || $0 == "_") }
    }

    /// The engine variables for these settings and a key. Only for an engine announcing `run.audio`.
    public func environment(apiKey: String) -> [String: String] {
        var env = [RunPodSecret.account: apiKey]
        if let renderEndpoint, !renderEndpoint.isEmpty { env["IAS_RUNPOD_ENDPOINT"] = renderEndpoint }
        if let audioEndpoint, !audioEndpoint.isEmpty { env["IAS_RUNPOD_AUDIO_ENDPOINT"] = audioEndpoint }
        if let renderEURPerSecond { env["IAS_RUNPOD_EUR_PER_S"] = String(renderEURPerSecond) }
        if let audioEURPerSecond { env["IAS_RUNPOD_AUDIO_EUR_PER_S"] = String(audioEURPerSecond) }
        return env
    }
}

/// App settings stored as JSON (`settings.json` in the support directory). No secrets live here.
public struct AppSettings: Codable, Sendable, Equatable {
    /// Path of the `ias` executable chosen by the user; nil means automatic search.
    public var enginePath: String?
    /// Blender executable chosen by the user; nil means automatic detection.
    public var blenderPath: String?
    /// RunPod endpoints, prices and monthly cap (never the key).
    public var runpod: RunPodSettings

    public init(enginePath: String? = nil, blenderPath: String? = nil, runpod: RunPodSettings = RunPodSettings()) {
        self.enginePath = enginePath
        self.blenderPath = blenderPath
        self.runpod = runpod
    }

    enum CodingKeys: String, CodingKey { case enginePath, blenderPath, runpod }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        enginePath = (try? c.decodeIfPresent(String.self, forKey: .enginePath)) ?? nil
        blenderPath = (try? c.decodeIfPresent(String.self, forKey: .blenderPath)) ?? nil
        let decoded: RunPodSettings?? = try? c.decodeIfPresent(RunPodSettings.self, forKey: .runpod)
        runpod = (decoded ?? nil) ?? RunPodSettings()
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

/// State of the RunPod status panel (`runpod.status`), refreshed only on user action.
public enum RunPodStatusState: Sendable, Equatable {
    case idle
    case loading
    case loaded(RunPodStatus)
    /// The engine does not announce `runpod.status` (older than 1.3.0).
    case unsupported
    /// Technical message (redacted).
    case failed(String)
}

/// The engine child process as seen by the app: located, started, ready or failed.
///
/// RunPod key delivery: the engine is always started first without the key and without any RunPod
/// variable. Only if its `hello` announces `run.audio` (so every request can pin `audio: "local"`
/// and free runs stay free) and the secret store holds a key, that child is stopped and a new one
/// is started with `RUNPOD_API_KEY` and the RunPod settings. An older engine never gets the key.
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
    /// The environment of a child without RunPod access (no key, no `IAS_RUNPOD_*`). The keyed
    /// environment is built only at launch and never stored.
    @ObservationIgnored public private(set) var childEnvironment: [String: String] = [:]
    /// True when the secret store holds a RunPod key.
    public private(set) var keyIsSet = false
    /// True when the running engine received the key (it announced `run.audio`).
    public private(set) var runpodKeyPassed = false
    /// Last `runpod.status` answer.
    public private(set) var runpodStatus: RunPodStatusState = .idle
    /// Counts engine launches that became ready (an approval is bound to one engine).
    public private(set) var readyGeneration = 0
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
    @ObservationIgnored public let secrets: any SecretStore
    /// Called on the main actor every time the engine becomes ready.
    @ObservationIgnored public var onReady: ((any EngineService) -> Void)?

    public var settingsURL: URL { supportDirectory.appendingPathComponent("settings.json") }
    public var workdir: URL { supportDirectory.appendingPathComponent("studio-data", isDirectory: true) }

    /// `secrets` nil = a file store inside `supportDirectory` (never the real Keychain): the app's
    /// composition root passes `RunPodSecret.store()` explicitly.
    public init(supportDirectory: URL = StudioPaths.supportDirectory, launcher: EngineLauncher = .live,
                secrets: (any SecretStore)? = nil) {
        self.supportDirectory = supportDirectory
        self.launcher = launcher
        self.secrets = secrets ?? FileSecretStore(directory: supportDirectory)
        self.settings = AppSettings.load(from: supportDirectory.appendingPathComponent("settings.json"))
        refreshTools()
        keyIsSet = readKey() != nil
    }

    /// The stored key (registered for redaction), nil when none or unreadable.
    private func readKey() -> String? {
        guard let key = (try? secrets.read()) ?? nil, !key.isEmpty else { return nil }
        SecretRedactor.register(key)
        return key
    }

    /// Locates and starts the engine. Any running engine is shut down first.
    public func start() async {
        generation += 1
        let gen = generation
        await stopCurrent()
        guard gen == generation else { return }
        plugins = []
        capabilities = []
        runpodKeyPassed = false
        runpodStatus = .idle
        refreshTools()
        keyIsSet = readKey() != nil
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
        let base = childEnvironment
        var service = launcher.makeService(command, workdir, base)
        current = service
        do {
            var hello = try await launcher.start(service)
            guard gen == generation else {
                await service.shutdown()
                return
            }
            var keyPassed = false
            if hello.capabilities.contains(BridgeCapability.runAudio), let key = readKey() {
                // Restart with the key: only an engine that honours `audio: "local"` may see it.
                current = nil
                await service.shutdown()
                guard gen == generation else { return }
                let keyed = base.merging(settings.runpod.environment(apiKey: key)) { _, new in new }
                service = launcher.makeService(command, workdir, keyed)
                current = service
                hello = try await launcher.start(service)
                guard hello.capabilities.contains(BridgeCapability.runAudio) else {
                    throw BridgeError.unsupported(capability: BridgeCapability.runAudio)
                }
                keyPassed = true
            }
            let list = try await service.listPlugins()
            guard gen == generation else {
                await service.shutdown()
                return
            }
            plugins = list
            capabilities = Set(hello.capabilities)
            runpodKeyPassed = keyPassed
            readyGeneration += 1
            state = .ready(engine: hello.engine, protocolVersion: hello.protocolVersion)
            onReady?(service)
        } catch {
            guard gen == generation else { return }
            current = nil
            await service.shutdown()
            state = .failed(EngineSession.describe(error))
        }
    }

    // MARK: RunPod

    /// Stores the non-secret RunPod settings and restarts the engine (the caller makes sure no run
    /// is active).
    public func setRunPodSettings(_ runpod: RunPodSettings) async throws {
        var updated = settings
        updated.runpod = runpod
        try updated.save(to: settingsURL)
        settings = updated
        await start()
    }

    /// Stores (or replaces) the RunPod key in the secret store and restarts the engine.
    public func setRunPodKey(_ key: String) async throws {
        let trimmed = key.trimmingCharacters(in: .whitespacesAndNewlines)
        try secrets.write(trimmed)
        SecretRedactor.register(trimmed)
        keyIsSet = true
        await start()
    }

    /// Removes the RunPod key and restarts the engine without it.
    public func removeRunPodKey() async throws {
        try secrets.delete()
        keyIsSet = readKey() != nil
        await start()
    }

    /// Reads `runpod.status` (user action or opening the panel only: never polled).
    public func refreshRunPodStatus() async {
        guard runpodStatus != .loading else { return }
        guard let service = renderService else {
            runpodStatus = .idle
            return
        }
        guard capabilities.contains(BridgeCapability.runpodStatus) else {
            runpodStatus = .unsupported
            return
        }
        runpodStatus = .loading
        do {
            runpodStatus = .loaded(try await service.runpodStatus())
        } catch {
            runpodStatus = .failed(EngineSession.describe(error))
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
        SecretRedactor.redact(rawDescription(error))
    }

    private nonisolated static func rawDescription(_ error: any Error) -> String {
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
