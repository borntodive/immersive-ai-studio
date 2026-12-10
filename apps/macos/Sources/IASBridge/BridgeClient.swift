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
    /// Folder of the app inside Application Support.
    public static let applicationSupportFolder = "ImmersiveAIStudio"

    public static func locate(configured: URL?, environment: [String: String] = ProcessInfo.processInfo.environment,
                              fileManager: FileManager = .default) -> EngineCommand? {
        locate(configured: configured, environment: environment, fileManager: fileManager,
               applicationSupport: defaultApplicationSupport(fileManager: fileManager))
    }

    /// Same as `locate(configured:environment:fileManager:)` with an explicit Application Support
    /// base (the user's `~/Library/Application Support` in the app; a temporary folder in tests).
    public static func locate(configured: URL?, environment: [String: String], fileManager: FileManager,
                              applicationSupport: URL?) -> EngineCommand? {
        var candidates: [URL] = []
        if let configured { candidates.append(configured) }
        if let path = environment["IAS_ENGINE"], !path.isEmpty {
            candidates.append(URL(fileURLWithPath: (path as NSString).expandingTildeInPath))
        }
        if let applicationSupport {
            candidates.append(managedEngine(applicationSupport: applicationSupport))
        }
        for directory in (environment["PATH"] ?? "").split(separator: ":", omittingEmptySubsequences: true) {
            candidates.append(URL(fileURLWithPath: String(directory), isDirectory: true).appendingPathComponent("ias"))
        }
        return candidates.first { isExecutableFile($0, fileManager: fileManager) }.map { EngineCommand(executable: $0) }
    }

    /// Where the app-managed environment keeps `ias`: `<base>/ImmersiveAIStudio/engine/.venv/bin/ias`.
    public static func managedEngine(applicationSupport: URL) -> URL {
        applicationSupport
            .appendingPathComponent(applicationSupportFolder, isDirectory: true)
            .appendingPathComponent("engine/.venv/bin/ias")
    }

    /// The environment given to the child: the parent's, minus every variable that could let a
    /// run reach a paid service (`RUNPOD_API_KEY`, `IAS_RUNPOD_*`). T6 adds them back from the Keychain.
    public static func childEnvironment(from environment: [String: String]) -> [String: String] {
        environment.filter { key, _ in key != "RUNPOD_API_KEY" && !key.hasPrefix("IAS_RUNPOD_") }
    }

    /// True for an existing regular file (symlinks followed) that this user may execute.
    static func isExecutableFile(_ url: URL, fileManager: FileManager = .default) -> Bool {
        var isDirectory: ObjCBool = false
        guard fileManager.fileExists(atPath: url.path, isDirectory: &isDirectory), !isDirectory.boolValue else {
            return false
        }
        return fileManager.isExecutableFile(atPath: url.path)
    }

    private static func defaultApplicationSupport(fileManager: FileManager) -> URL? {
        fileManager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
    }
}

/// Client of one `ias serve` child process.
///
/// - `start()` launches the child and checks the protocol with `hello`. Any other call made before
///   `start()` starts the child first, so `start()` is optional but lets the caller see the
///   `hello` result and handle startup errors in one place.
/// - One client drives one child. After `shutdown()` (or the child's death) every call throws
///   `.closed` (or `.processExited`); create a new client to restart the engine.
/// - Environment: when `environment` is nil the child gets the app's environment without
///   `RUNPOD_API_KEY` and `IAS_RUNPOD_*` (see `EngineLocator.childEnvironment`). An explicit
///   `environment` is used exactly as given, with no stripping: that is how the app passes the key
///   read from its secret store (only to an engine announcing `run.audio`). Environment values are
///   never logged.
/// - Cancelling a caller's task fails only that call with `CancellationError`; the channel stays
///   usable and the late reply, if any, is dropped.
public actor BridgeClient: RenderService {
    /// Deadline of a request unless the caller's initializer sets another.
    public static let defaultRequestTimeout: Duration = .seconds(60)
    /// How long `shutdown()` lets the server finish before it sends SIGTERM when no paid run is in
    /// flight (the server cancels its free runs and waits for their `run.finished`).
    public static let defaultShutdownGrace: Duration = .seconds(20)
    /// The same while a paid run started by this client has not sent `run.finished`: a 1.3.0 server
    /// cancels the remote jobs and settles their cost before exiting (up to about 109 s, docs/SERVE.md
    /// "Chiusura"). It is never stopped inside that window.
    public static let defaultPaidShutdownGrace: Duration = .seconds(120)

    typealias TransportFactory = @Sendable () throws -> any BridgeTransport

    private let makeTransport: TransportFactory
    private let requestTimeout: Duration
    private let shutdownGrace: Duration
    private let paidShutdownGrace: Duration
    private let exitGrace: Duration

    private nonisolated let eventStream: AsyncStream<BridgeEvent>
    private let eventContinuation: AsyncStream<BridgeEvent>.Continuation

    private var transport: (any BridgeTransport)?
    private var connection: BridgeConnection?
    private var startTask: Task<HelloResult, any Error>?
    private var shutdownTask: Task<Void, Never>?
    private var isShutDown = false
    /// Capabilities announced by `hello` at startup (gates the 1.2.0 calls and parameters).
    private var capabilities: Set<String> = []

    public init(command: EngineCommand, workdir: URL, environment: [String: String]? = nil) {
        self.init(command: command, workdir: workdir, environment: environment,
                  parentEnvironment: ProcessInfo.processInfo.environment,
                  requestTimeout: Self.defaultRequestTimeout, shutdownGrace: Self.defaultShutdownGrace)
    }

    /// Same as `init(command:workdir:environment:)` with a different request deadline.
    public init(command: EngineCommand, workdir: URL, environment: [String: String]?, requestTimeout: Duration) {
        self.init(command: command, workdir: workdir, environment: environment,
                  parentEnvironment: ProcessInfo.processInfo.environment,
                  requestTimeout: requestTimeout, shutdownGrace: Self.defaultShutdownGrace)
    }

    /// `parentEnvironment` is the environment stripped when `environment` is nil (injectable for tests).
    init(command: EngineCommand, workdir: URL, environment: [String: String]?, parentEnvironment: [String: String],
         requestTimeout: Duration, shutdownGrace: Duration, paidShutdownGrace: Duration = defaultPaidShutdownGrace) {
        let childEnvironment = environment ?? EngineLocator.childEnvironment(from: parentEnvironment)
        let arguments = command.arguments + ["serve", "--workdir", workdir.path]
        self.init(requestTimeout: requestTimeout, shutdownGrace: shutdownGrace, paidShutdownGrace: paidShutdownGrace,
                  exitGrace: .seconds(2)) {
            do {
                try FileManager.default.createDirectory(at: workdir, withIntermediateDirectories: true)
            } catch {
                throw BridgeError.engineNotFound(
                    "Cannot create the engine work folder \(workdir.path): \(error.localizedDescription)")
            }
            return try ProcessTransport(executable: command.executable, arguments: arguments,
                                        environment: childEnvironment)
        }
    }

    init(requestTimeout: Duration, shutdownGrace: Duration, paidShutdownGrace: Duration = defaultPaidShutdownGrace,
         exitGrace: Duration, makeTransport: @escaping TransportFactory) {
        self.makeTransport = makeTransport
        self.requestTimeout = requestTimeout
        self.shutdownGrace = shutdownGrace
        self.paidShutdownGrace = paidShutdownGrace
        self.exitGrace = exitGrace
        (eventStream, eventContinuation) = AsyncStream.makeStream(of: BridgeEvent.self, bufferingPolicy: .unbounded)
    }

    /// Unsolicited events, in arrival order. Finishes when the child exits.
    /// Meant for a single consumer: with several, each event goes to only one of them.
    public nonisolated var events: AsyncStream<BridgeEvent> {
        eventStream
    }

    /// Starts the child and checks the protocol version with `hello`.
    /// Throws `.engineNotFound` if the executable cannot be launched, `.incompatibleProtocol` if the
    /// server speaks another major version (the child is then stopped), `.processExited` if it dies
    /// first. Calling it again returns the first outcome.
    public func start() async throws -> HelloResult {
        if let startTask { return try await startTask.value }
        if isShutDown { throw BridgeError.closed }
        let task = Task { try await self.launch() }
        startTask = task
        return try await task.value
    }

    public func hello() async throws -> HelloResult {
        try await call("hello", params: nil)
    }

    public func listPlugins() async throws -> [PluginInfo] {
        let list: PluginList = try await call("plugins.list", params: nil)
        return list.plugins
    }

    public func validateBrief(text: String, plugins: [String]?) async throws -> BriefValidation {
        var params: [String: JSONValue] = ["brief_text": .string(text)]
        if let plugins { params["plugins"] = .array(plugins.map(JSONValue.string)) }
        return try await call("brief.validate", params: .object(params))
    }

    /// Calls any method of the contract and decodes its `result` as `R` (use `JSONValue` for an
    /// untyped result). A server error becomes `.server(code:message:data:)`; a result that does
    /// not decode as `R` becomes `.malformedMessage`.
    public func call<R: Decodable & Sendable>(_ method: String, params: JSONValue?) async throws -> R {
        try await call(method, params: params, timeout: requestTimeout)
    }

    /// Same as `call(_:params:)` with a deadline for this call only.
    public func call<R: Decodable & Sendable>(_ method: String, params: JSONValue?, timeout: Duration) async throws -> R {
        let connection = try await connectionForCall()
        let line = try await connection.request(method: method, params: params, timeout: timeout)
        return try Self.decodeResult(line, method: method)
    }

    // MARK: - Runs

    /// Deadlines of the run calls. `estimate` times the production (TTS of every line) and can take
    /// tens of seconds; `run.start` of a free run answers at once but builds the pipeline first.
    public enum RunTimeouts {
        public static let estimate: Duration = .seconds(300)
        public static let start: Duration = .seconds(300)
        public static let query: Duration = .seconds(30)
        public static let archive: Duration = .seconds(600)
    }

    public func estimate(_ options: RunOptions) async throws -> RunEstimate {
        _ = try await start()
        return try await call("estimate", params: options.estimateParams(capabilities: capabilities),
                              timeout: RunTimeouts.estimate)
    }

    /// `approval` is sent exactly as given and only when given: the free path passes nil.
    public func startRun(_ options: RunOptions, approval: RunApproval?) async throws -> RunStartResult {
        _ = try await start()
        let result: RunStartResult = try await call(
            "run.start", params: options.startParams(capabilities: capabilities, approval: approval),
            timeout: RunTimeouts.start)
        if approval != nil || result.paid {
            await connection?.notePaidRun(result.runID)  // shutdown gives it the paid grace
        }
        return result
    }

    public func runStatus(_ runID: String) async throws -> RunStatus {
        try await call("run.status", params: .object(["run_id": .string(runID)]), timeout: RunTimeouts.query)
    }

    public func cancelRun(_ runID: String) async throws -> RunCancelResult {
        try await call("run.cancel", params: .object(["run_id": .string(runID)]), timeout: RunTimeouts.query)
    }

    public func runOutputs(_ runID: String) async throws -> RunOutputs {
        try await call("run.outputs", params: .object(["run_id": .string(runID)]), timeout: RunTimeouts.query)
    }

    public func spendMonth(monthlyCap: Double?) async throws -> MonthSpend {
        let params: JSONValue? = monthlyCap.map { .object(["monthly_cap": .double($0)]) }
        return try await call("spend.month", params: params, timeout: RunTimeouts.query)
    }

    /// `runpod.status` (1.3.0). Free reads with short timeouts on the engine side.
    public func runpodStatus() async throws -> RunPodStatus {
        try await require(BridgeCapability.runpodStatus)
        return try await call("runpod.status", params: .object([:]), timeout: RunTimeouts.query)
    }

    public func listRuns(productionID: String?, limit: Int?) async throws -> [RunRecord] {
        try await require(BridgeCapability.runsList)
        var params: [String: JSONValue] = [:]
        if let productionID { params["production_id"] = .string(productionID) }
        if let limit { params["limit"] = .int(limit) }
        let list: RunList = try await call("runs.list", params: .object(params), timeout: RunTimeouts.query)
        return list.runs
    }

    public func archiveRun(_ runID: String) async throws -> RunArchiveResult {
        try await require(BridgeCapability.runArchive)
        return try await call("run.archive", params: .object(["run_id": .string(runID)]), timeout: RunTimeouts.archive)
    }

    private func require(_ capability: String) async throws {
        _ = try await start()
        guard capabilities.contains(capability) else { throw BridgeError.unsupported(capability: capability) }
    }

    /// Asks the server to exit, closes its stdin, waits (up to the shutdown grace, or the paid grace
    /// while a paid run has not finished), and stops it with SIGTERM, then SIGKILL, if it is still alive. Requests still pending fail with
    /// `.processExited` (the server ended) or `.closed`; every later call throws `.closed`.
    /// Idempotent; safe if the client never started.
    public func shutdown() async {
        if let shutdownTask { return await shutdownTask.value }
        isShutDown = true
        let task = Task { await self.performShutdown() }
        shutdownTask = task
        await task.value
    }

    // MARK: - Internals

    private struct PluginList: Decodable, Sendable {
        var plugins: [PluginInfo]
    }

    private func connectionForCall() async throws -> BridgeConnection {
        if isShutDown { throw BridgeError.closed }
        _ = try await start()
        guard let connection, !isShutDown else { throw BridgeError.closed }
        return connection
    }

    private func launch() async throws -> HelloResult {
        if isShutDown { throw BridgeError.closed }
        let transport: any BridgeTransport
        do {
            transport = try makeTransport()
        } catch {
            eventContinuation.finish() // no child, so no event will ever come
            throw error
        }
        let connection = BridgeConnection(transport: transport, events: eventContinuation, exitGrace: exitGrace)
        self.transport = transport
        self.connection = connection
        await connection.startReading()

        let hello: HelloResult
        do {
            let line = try await connection.request(method: "hello", params: nil, timeout: requestTimeout)
            hello = try Self.decodeResult(line, method: "hello")
        } catch {
            await stop(transport, connection: connection, closing: error as? BridgeError ?? .closed)
            throw error
        }
        let major = hello.protocolVersion.split(separator: ".").first.flatMap { Int($0) }
        guard major == BridgeProtocol.supportedMajor else {
            let error = BridgeError.incompatibleProtocol(hello.protocolVersion)
            await stop(transport, connection: connection, closing: error)
            throw error
        }
        capabilities = Set(hello.capabilities)
        return hello
    }

    private func performShutdown() async {
        if startTask != nil, connection == nil {
            // `launch()` has not created the child yet; it sees `isShutDown` and gives up.
            _ = try? await startTask?.value
        }
        guard let transport, let connection else {
            eventContinuation.finish()
            return
        }
        if await connection.terminalError == nil {
            _ = try? await connection.request(method: "shutdown", params: nil, timeout: min(.seconds(5), shutdownGrace))
        }
        transport.closeInput()
        let paidInFlight = await connection.hasPaidRunInFlight
        let grace = paidInFlight ? max(shutdownGrace, paidShutdownGrace) : shutdownGrace
        if await transport.waitForExit(timeout: grace) == nil {
            transport.terminate()
            if await transport.waitForExit(timeout: .seconds(3)) == nil {
                transport.kill()
                _ = await transport.waitForExit(timeout: .seconds(3))
            }
        }
        await connection.close(with: .closed)
        eventContinuation.finish()
    }

    /// Stops a child that failed the handshake and waits (briefly) for it to end.
    private func stop(_ transport: any BridgeTransport, connection: BridgeConnection, closing error: BridgeError) async {
        await connection.close(with: error)
        transport.closeInput()
        transport.terminate()
        if await transport.waitForExit(timeout: .seconds(3)) == nil {
            transport.kill()
            _ = await transport.waitForExit(timeout: .seconds(3))
        }
    }

    static func decodeResult<R: Decodable>(_ line: Data, method: String) throws -> R {
        do {
            return try JSONDecoder().decode(ResultEnvelope<R>.self, from: line).result
        } catch {
            throw BridgeError.malformedMessage("The result of \(method) does not have the expected shape")
        }
    }
}
