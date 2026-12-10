import Foundation
import IASBridge
import Observation

// MARK: - Options

/// Ready-made speed/quality trade-offs of the render screen.
public enum RenderPreset: String, Sendable, CaseIterable {
    /// Small and fast: a preview of Saturn finishes in about a minute on an M1 Pro.
    case quick
    /// Full resolution of the quality profile, the brief's frame rate.
    case full
    /// The values set by hand.
    case custom

    /// (scale, fps, aa) of a preset for a quality; nil fps = the brief's.
    public func values(for quality: RunQuality) -> (scale: Double, fps: Int?, aa: Int)? {
        switch (self, quality) {
        case (.quick, .preview): return (0.5, 12, 1)
        case (.full, .preview): return (1.0, nil, 2)
        // Draft renders with Cycles (~6.5 s per 960×540 frame on an M1 Pro): the quick preset is tiny.
        case (.quick, .draft): return (0.25, 2, 1)
        case (.full, .draft): return (1.0, nil, 1)
        case (.custom, _): return nil
        }
    }
}

/// What the user picked on the render screen.
public struct RenderSettings: Sendable, Equatable {
    public var quality: RunQuality = .preview
    public var preset: RenderPreset = .quick
    /// Always explicit; `flat_2d` by default whatever the brief lists.
    public var deliveries: [String] = ["flat_2d"]
    public var scale: Double = 0.5
    /// nil = the brief's frame rate.
    public var fps: Int? = 12
    public var aa: Int = 1

    public init() {}

    /// Applies a preset (keeps the values when `custom`).
    public mutating func apply(_ preset: RenderPreset) {
        self.preset = preset
        guard let v = preset.values(for: quality) else { return }
        scale = v.scale
        fps = v.fps
        aa = v.aa
    }

    public mutating func setQuality(_ quality: RunQuality) {
        self.quality = quality
        apply(preset)
    }

    public func options(brief: URL, archive: Bool) -> RunOptions {
        RunOptions(brief: brief, quality: quality, deliveries: deliveries.isEmpty ? ["flat_2d"] : deliveries,
                   fps: fps, scale: scale, aa: quality == .preview ? aa : nil, archive: archive)
    }
}

/// State of the brief as the render screen needs it.
public struct BriefReadiness: Sendable, Equatable {
    public enum Validation: Sendable, Equatable {
        case unknown, valid, invalid(errors: Int)
    }

    public var url: URL
    public var productionID: String?
    public var hasUnsavedChanges: Bool
    public var validation: Validation
    /// Formats listed in the brief (selectable besides flat_2d).
    public var deliveries: [String]

    public init(url: URL, productionID: String? = nil, hasUnsavedChanges: Bool = false,
                validation: Validation = .valid, deliveries: [String] = []) {
        self.url = url
        self.productionID = productionID
        self.hasUnsavedChanges = hasUnsavedChanges
        self.validation = validation
        self.deliveries = deliveries
    }
}

/// A reason the run cannot start (blocking) or a warning.
public enum PreflightIssue: Sendable, Equatable, Hashable {
    case engineNotReady
    /// The editor has unsaved changes: the engine reads the file on disk. Offer "save first".
    case briefUnsaved
    case briefInvalid(errors: Int)
    /// Not validated yet: the engine checks it again at start (warning only).
    case briefNotValidated
    case ffmpegMissing
    /// Needed for draft only.
    case blenderMissing
    /// Another project's run is active (one run at a time per work folder).
    case otherRunActive(runID: String?)
    case noDeliveries

    public var isBlocking: Bool { self != .briefNotValidated }
}

// MARK: - Progress

public struct StageProgress: Sendable, Equatable, Identifiable {
    public enum Status: Sendable, Equatable {
        case started, computed, cached, failed
        case other(String)
    }

    public var name: String
    public var status: Status
    public var error: String?
    public var id: String { name }
}

public struct JobProgress: Sendable, Equatable, Identifiable {
    public var jobID: String
    public var backend: String
    public var status: String
    public var framesDone: Int
    public var framesTotal: Int
    public var error: String?
    public var id: String { jobID }

    public var fraction: Double { framesTotal > 0 ? Double(framesDone) / Double(framesTotal) : 0 }
}

/// Why a run did not start or stopped without an outcome from the engine.
public enum RenderFailure: Sendable, Equatable {
    /// The estimate says the run would spend money: refused (impossible before T6, still guarded).
    case paidRefused
    /// The engine already runs `runID` in this work folder.
    case runActive(runID: String?)
    case briefInvalid(String)
    /// The engine stopped while the run was active.
    case engineEnded
    /// Any other bridge error (technical, non-localized text).
    case bridge(String)
}

/// Keeps the Mac awake while a run is active. `.live` uses `ProcessInfo.beginActivity`.
public struct KeepAwake: Sendable {
    public var begin: @MainActor @Sendable (_ reason: String) -> (@MainActor @Sendable () -> Void)

    public init(begin: @escaping @MainActor @Sendable (String) -> (@MainActor @Sendable () -> Void)) {
        self.begin = begin
    }

    public static let live = KeepAwake { reason in
        let token = ActivityToken(ProcessInfo.processInfo.beginActivity(
            options: [.userInitiated, .idleSystemSleepDisabled], reason: reason))
        return { ProcessInfo.processInfo.endActivity(token.object) }
    }

    /// Box for the activity object (opaque, only handed back to `endActivity`).
    private final class ActivityToken: @unchecked Sendable {
        let object: any NSObjectProtocol
        init(_ object: any NSObjectProtocol) { self.object = object }
    }
}

// MARK: - Session

/// The Render screen of one project: options, preflight, estimate, start, live progress, log,
/// cancel and terminal state. Runs are always free and local (`gpu: "local"`, no approval).
@MainActor
@Observable
public final class RenderSession {
    public enum Phase: Sendable, Equatable {
        case idle
        case estimating
        case starting
        case running
        case cancelling
        /// The engine reported an outcome (passed, failed, blocked, cancelled, error).
        case finished(RunState)
        case failed(RenderFailure)

        public var isActive: Bool {
            switch self {
            case .estimating, .starting, .running, .cancelling: return true
            default: return false
            }
        }
    }

    public let projectID: UUID
    public var settings = RenderSettings()
    public private(set) var phase: Phase = .idle
    public private(set) var estimate: RunEstimate?
    public private(set) var estimateError: String?
    public private(set) var isEstimating = false
    public private(set) var runID: String?
    public private(set) var stages: [StageProgress] = []
    public private(set) var jobs: [JobProgress] = []
    public private(set) var latestFrame: URL?
    /// Path of the run log (1.2.0, `run.log`); nil = log not available.
    public private(set) var logURL: URL?
    public private(set) var logText: String?
    public private(set) var finishedMessage: String?
    public private(set) var issues: [QAIssue] = []
    /// Archive folder of a passed run started with `archive: true` (1.2.0).
    public private(set) var archivePath: String?
    public private(set) var eta: TimeInterval?
    public let output = OutputModel()

    @ObservationIgnored private let center: RenderCenter  // app-lifetime; the center owns the sessions
    @ObservationIgnored private var token: RunEventHub.Token?
    @ObservationIgnored private var endActivity: (@MainActor @Sendable () -> Void)?
    @ObservationIgnored private var logTask: Task<Void, Never>?
    @ObservationIgnored private var estimateTask: Task<Void, Never>?
    @ObservationIgnored private var estimateGeneration = 0
    @ObservationIgnored private var rateStart: (time: Date, frames: Int)?

    init(projectID: UUID, center: RenderCenter) {
        self.projectID = projectID
        self.center = center
    }

    // MARK: Derived

    public var framesDone: Int { jobs.reduce(0) { $0 + $1.framesDone } }
    public var framesTotal: Int { jobs.reduce(0) { $0 + $1.framesTotal } }

    /// Fraction of all frames rendered; nil before the render jobs exist (indeterminate).
    public var overallFraction: Double? {
        if case .finished(.passed) = phase { return 1 }
        guard framesTotal > 0 else { return nil }
        return Double(framesDone) / Double(framesTotal)
    }

    /// Whether the log tail can be shown (`run.log` capability and a path from the engine).
    public var logAvailable: Bool { logURL != nil }

    // MARK: Preflight

    public func preflight(_ brief: BriefReadiness) -> [PreflightIssue] {
        var result: [PreflightIssue] = []
        if center.access.service() == nil { result.append(.engineNotReady) }
        if let active = center.activeRun, active.projectID != projectID {
            result.append(.otherRunActive(runID: active.runID))
        }
        if brief.hasUnsavedChanges { result.append(.briefUnsaved) }
        switch brief.validation {
        case .invalid(let errors): result.append(.briefInvalid(errors: errors))
        case .unknown: result.append(.briefNotValidated)
        case .valid: break
        }
        let tools = center.access.tools()
        if !tools.hasFFmpeg { result.append(.ffmpegMissing) }
        if settings.quality == .draft, !tools.hasBlender { result.append(.blenderMissing) }
        if settings.deliveries.isEmpty { result.append(.noDeliveries) }
        return result
    }

    public func canStart(_ brief: BriefReadiness) -> Bool {
        !phase.isActive && !isEstimating && !preflight(brief).contains { $0.isBlocking }
    }

    // MARK: Estimate

    /// Asks the engine for a fresh estimate (never while a run is active: the engine's store would be
    /// busy). Returns the task so callers can await it.
    @discardableResult
    public func refreshEstimate(_ brief: BriefReadiness) -> Task<Void, Never>? {
        guard !phase.isActive, center.activeRun == nil, let service = center.access.service(),
              !brief.hasUnsavedChanges else { return nil }
        // The previous request is not cancelled: the engine would keep computing it anyway, and two
        // estimates at once can make its store busy. Requests are chained; only the newest is shown.
        let previous = estimateTask
        estimateGeneration += 1
        let generation = estimateGeneration
        let options = settings.options(brief: brief.url, archive: false)
        isEstimating = true
        estimateError = nil
        let task = Task { [weak self] in
            await previous?.value
            guard let current = self?.estimateGeneration, current == generation else { return }
            let result: Result<RunEstimate, any Error>
            do {
                result = .success(try await service.estimate(options))
            } catch {
                result = .failure(error)
            }
            guard let self, generation == self.estimateGeneration else { return }
            self.isEstimating = false
            switch result {
            case .success(let e):
                self.estimate = e
            case .failure(let error):
                self.estimate = nil
                self.estimateError = EngineSession.describe(error)
            }
        }
        estimateTask = task
        return task
    }

    // MARK: Start

    /// Estimates again, refuses anything paid, then starts the run. Awaits the start only (the
    /// progress then comes from events).
    public func start(_ brief: BriefReadiness) async {
        guard canStart(brief), let service = center.access.service() else { return }
        // `canStart` is false while an estimate is in flight, so the engine is idle here.
        estimateTask = nil
        resetRun()
        // Claim the single run slot before the first await.
        center.claim(projectID)
        phase = .estimating
        let capabilities = center.access.capabilities()
        let options = settings.options(brief: brief.url, archive: capabilities.contains(BridgeCapability.runArchive))
        do {
            // Sequential on purpose: estimate and run.start at once can make the engine's store busy.
            let fresh = try await service.estimate(options)
            estimate = fresh
            if fresh.spendsMoney {
                center.release(projectID)
                phase = .failed(.paidRefused)
                return
            }
            phase = .starting
            center.hub.beginRun()
            let started = try await service.startRun(options)
            runID = started.runID
            center.claim(projectID, runID: started.runID)
            if started.paid {
                // Cannot happen with gpu=local and no RunPod variables; stop at once if it ever does.
                _ = try? await service.cancelRun(started.runID)
                phase = .failed(.paidRefused)
                observe(started.runID)
                return
            }
            if capabilities.contains(BridgeCapability.runLog), let log = started.log {
                logURL = URL(fileURLWithPath: log)
            }
            endActivity = center.keepAwake.begin("Render \(started.runID)")
            phase = .running
            observe(started.runID)
            startLogPolling()
        } catch let error as BridgeError {
            center.release(projectID)
            switch error.serverCode {
            case .runActive?: phase = .failed(.runActive(runID: error.serverData?["run_id"]?.stringValue))
            case .briefInvalid?: phase = .failed(.briefInvalid(EngineSession.describe(error)))
            case .approvalRequired?, .approvalExceeded?, .overBudget?: phase = .failed(.paidRefused)
            default: phase = .failed(.bridge(EngineSession.describe(error)))
            }
        } catch {
            center.release(projectID)
            phase = .failed(.bridge(EngineSession.describe(error)))
        }
    }

    // MARK: Cancel

    /// Cancels the active run (the view confirms first). The outcome arrives with `run.finished`.
    public func cancel() async {
        guard let runID, phase == .running || phase == .starting, let service = center.access.service() else { return }
        phase = .cancelling
        do {
            let result = try await service.cancelRun(runID)
            if !result.cancelled, result.state.isTerminal, phase == .cancelling {
                // Already over: the finished event carries the real outcome.
                return
            }
        } catch {
            if phase == .cancelling { phase = .running }
            finishedMessage = EngineSession.describe(error)
        }
    }

    // MARK: Events

    private func observe(_ runID: String) {
        if let token { center.hub.cancel(token) }
        token = center.hub.observe(runID) { [weak self] delivery in
            self?.handle(delivery)
        }
    }

    func handle(_ delivery: RunEventHub.Delivery) {
        switch delivery {
        case .event(.stage(let e)):
            upsertStage(e)
        case .event(.job(let e)):
            upsertJob(e)
        case .event(.finished(let e)):
            finish(e)
        case .engineEnded:
            guard phase.isActive else { return }
            phase = .failed(.engineEnded)
            endRun()
        }
    }

    private func upsertStage(_ e: RunStageEvent) {
        let status: StageProgress.Status
        switch e.status {
        case .started: status = .started
        case .computed: status = .computed
        case .cached: status = .cached
        case .failed: status = .failed
        case .other(let s): status = .other(s)
        }
        let row = StageProgress(name: e.stage, status: status, error: e.error)
        // Stage names repeat (a stage computed twice, or started then computed): update in place.
        if let i = stages.firstIndex(where: { $0.name == e.stage }) {
            stages[i] = row
        } else {
            stages.append(row)
        }
    }

    private func upsertJob(_ e: RunJobEvent) {
        let row = JobProgress(jobID: e.jobID, backend: e.backend, status: e.status, framesDone: e.framesDone,
                              framesTotal: e.framesTotal, error: e.error)
        if let i = jobs.firstIndex(where: { $0.jobID == e.jobID }) {
            jobs[i] = row
        } else {
            jobs.append(row)
        }
        if center.access.capabilities().contains(BridgeCapability.latestFrame), let frame = e.latestFrame {
            latestFrame = URL(fileURLWithPath: frame)
        }
        updateETA()
    }

    private func updateETA() {
        let now = center.now()
        let done = framesDone
        guard done > 0 else { return }
        guard let start = rateStart else {
            rateStart = (now, done)
            return
        }
        let elapsed = now.timeIntervalSince(start.time)
        let rendered = done - start.frames
        guard elapsed >= 1, rendered > 0 else { return }
        let rate = Double(rendered) / elapsed
        eta = Double(max(0, framesTotal - done)) / rate
    }

    private func finish(_ e: RunFinishedEvent) {
        guard phase.isActive || phase == .failed(.paidRefused) else { return }
        finishedMessage = e.message
        issues = e.issues
        archivePath = e.result?.archive
        eta = nil
        phase = .finished(e.outcome)
        endRun()
        if e.outcome == .passed, let service = center.access.service() {
            let runID = e.runID
            Task { [weak self] in
                guard let self else { return }
                await self.output.load(runID: runID, service: service)
                await self.center.refreshHistory()
                self.output.setVersions(self.center.history.runs(for: self.center.productionID(self.projectID)))
            }
        } else {
            Task { await center.refreshHistory() }
        }
    }

    private func endRun() {
        endActivity?()
        endActivity = nil
        logTask?.cancel()
        logTask = nil
        readLog()
        center.release(projectID)
    }

    private func resetRun() {
        if let token { center.hub.cancel(token) }
        token = nil
        runID = nil
        stages = []
        jobs = []
        latestFrame = nil
        logURL = nil
        logText = nil
        finishedMessage = nil
        issues = []
        archivePath = nil
        eta = nil
        rateStart = nil
    }

    // MARK: Log

    private func startLogPolling() {
        guard logURL != nil else { return }
        readLog()
        let delay = center.delay
        logTask = Task { [weak self] in
            while await Self.pause(delay) {
                guard let self else { return }
                self.readLog()
            }
        }
    }

    /// Waits one polling interval; false once the task is cancelled.
    private nonisolated static func pause(_ delay: @Sendable (Duration) async throws -> Void) async -> Bool {
        guard (try? await delay(.seconds(1))) != nil else { return false }
        return !Task.isCancelled
    }

    private func readLog() {
        guard let logURL else { return }
        logText = LogTail.read(logURL)
    }

    // MARK: Output without a run in this session

    /// Loads the outputs of the latest run of the production when the engine lists runs (1.2.0).
    public func loadLatestOutputs() async {
        guard let service = center.access.service() else { return }
        if let runID, case .finished(.passed) = phase {
            if output.summary == nil { await output.load(runID: runID, service: service) }
            output.setVersions(center.history.runs(for: center.productionID(projectID)))
            return
        }
        guard center.access.capabilities().contains(BridgeCapability.runsList) else { return }
        await center.refreshHistory()
        let runs = center.history.runs(for: center.productionID(projectID))
        output.setVersions(runs)
        if let latest = runs.first(where: { $0.state == .passed }) ?? runs.first {
            await output.load(runID: latest.runID, service: service)
        }
    }
}

// MARK: - Center

/// Engine access needed by the render screens (closures so tests can pass fakes).
public struct EngineAccess {
    public var service: @MainActor () -> (any RenderService)?
    public var capabilities: @MainActor () -> Set<String>
    public var tools: @MainActor () -> ToolReport

    public init(service: @escaping @MainActor () -> (any RenderService)?,
                capabilities: @escaping @MainActor () -> Set<String>,
                tools: @escaping @MainActor () -> ToolReport) {
        self.service = service
        self.capabilities = capabilities
        self.tools = tools
    }

    @MainActor
    public static func session(_ engine: EngineSession) -> EngineAccess {
        EngineAccess(service: { engine.renderService }, capabilities: { engine.capabilities },
                     tools: { engine.tools })
    }
}

/// Owns the render sessions of every project, the event hub and the single run slot: the app uses
/// one work folder and the engine runs one run at a time per work folder.
@MainActor
@Observable
public final class RenderCenter {
    public struct ActiveRun: Sendable, Equatable {
        public var projectID: UUID
        public var runID: String?
    }

    public private(set) var activeRun: ActiveRun?
    public let history = RunHistory()
    @ObservationIgnored public let hub = RunEventHub()
    @ObservationIgnored let access: EngineAccess
    @ObservationIgnored let keepAwake: KeepAwake
    @ObservationIgnored let now: @MainActor () -> Date
    @ObservationIgnored let delay: @Sendable (Duration) async throws -> Void
    @ObservationIgnored private var sessions: [UUID: RenderSession] = [:]
    /// Production id of a project (from the brief), used to match `runs.list` entries.
    @ObservationIgnored public var productionIDOf: @MainActor (UUID) -> String? = { _ in nil }

    public init(access: EngineAccess, keepAwake: KeepAwake = .live, now: @escaping @MainActor () -> Date = { Date() },
                delay: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) }) {
        self.access = access
        self.keepAwake = keepAwake
        self.now = now
        self.delay = delay
    }

    public var hasActiveRun: Bool { activeRun != nil }

    public func session(for projectID: UUID) -> RenderSession {
        if let s = sessions[projectID] { return s }
        let s = RenderSession(projectID: projectID, center: self)
        sessions[projectID] = s
        return s
    }

    public func existingSession(for projectID: UUID) -> RenderSession? { sessions[projectID] }

    public func removeSession(for projectID: UUID) {
        guard activeRun?.projectID != projectID else { return }
        sessions[projectID] = nil
    }

    /// Call when a new engine is ready: reads its events and reloads the run list.
    public func engineReady(_ service: any RenderService) {
        hub.attach(service.events)
        Task { await refreshHistory() }
    }

    /// Cancels the active run, if any (app quit). Returns once the cancel request is answered.
    public func cancelActiveRun() async {
        guard let active = activeRun, let session = sessions[active.projectID] else { return }
        await session.cancel()
    }

    public func refreshHistory() async {
        await history.refresh(service: access.service(), capabilities: access.capabilities())
    }

    func productionID(_ projectID: UUID) -> String? { productionIDOf(projectID) }

    func claim(_ projectID: UUID, runID: String? = nil) {
        activeRun = ActiveRun(projectID: projectID, runID: runID)
    }

    func release(_ projectID: UUID) {
        if activeRun?.projectID == projectID { activeRun = nil }
    }
}
