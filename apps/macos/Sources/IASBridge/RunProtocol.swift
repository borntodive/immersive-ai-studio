import Foundation

// Typed run API of the `ias serve` contract: protocol 1.1.0 plus the compatible 1.2.0 additions
// (PRD "T5 – progetto"). Every 1.2.0 field is optional and every 1.2.0 call is gated on the
// capability announced by `hello`, so a 1.1.0 engine works unchanged (the features are just absent).
// Decoding is lenient: unknown fields are ignored and unknown enum values do not fail a payload.

/// Capability strings announced by `hello`.
public enum BridgeCapability {
    /// `runs.list` method (1.2.0).
    public static let runsList = "runs.list"
    /// `run.archive` method and `archive: true` on `run.start` (1.2.0).
    public static let runArchive = "run.archive"
    /// `run.stage` events with `status: "started"` (1.2.0).
    public static let stageStarted = "run.stage.started"
    /// `log` path in `run.start` and `run.status` (1.2.0).
    public static let runLog = "run.log"
    /// `latest_frame` path in `run.job` events (1.2.0).
    public static let latestFrame = "run.job.latest_frame"
    /// The engine sees a local Blender (1.1.0).
    public static let blenderLocal = "render.blender.local"
}

/// Error codes of the contract (`docs/SERVE.md`). Unknown codes stay available as strings.
public enum ServerErrorCode: String, Sendable {
    case parseError = "parse_error"
    case invalidRequest = "invalid_request"
    case methodNotFound = "method_not_found"
    case invalidParams = "invalid_params"
    case internalError = "internal_error"
    case briefInvalid = "brief_invalid"
    case pluginError = "plugin_error"
    case approvalRequired = "approval_required"
    case approvalExceeded = "approval_exceeded"
    case overBudget = "over_budget"
    case billingUnavailable = "billing_unavailable"
    case runActive = "run_active"
    case runNotFound = "run_not_found"
}

extension BridgeError {
    /// The typed code of a server error (nil for other errors and unknown codes).
    public var serverCode: ServerErrorCode? {
        if case .server(let code, _, _) = self { return ServerErrorCode(rawValue: code) }
        return nil
    }

    /// The `data` object of a server error.
    public var serverData: JSONValue? {
        if case .server(_, _, let data) = self { return data }
        return nil
    }
}

// MARK: - Lenient decoding helpers

extension KeyedDecodingContainer {
    /// The value, or nil when the key is missing, null or of another type.
    func lenient<T: Decodable>(_ type: T.Type, _ key: Key) -> T? {
        (try? decodeIfPresent(type, forKey: key)) ?? nil
    }
}

/// A point in time sent either as Unix seconds (number) or as an ISO 8601 string.
func decodeFlexibleDate<K: CodingKey>(_ c: KeyedDecodingContainer<K>, _ key: K) -> Date? {
    if let seconds = c.lenient(Double.self, key) { return Date(timeIntervalSince1970: seconds) }
    guard let text = c.lenient(String.self, key) else { return nil }
    let full = ISO8601DateFormatter()
    full.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let date = full.date(from: text) { return date }
    full.formatOptions = [.withInternetDateTime]
    if let date = full.date(from: text) { return date }
    // Python's isoformat() without a zone.
    let local = ISO8601DateFormatter()
    local.formatOptions = [.withFullDate, .withTime, .withColonSeparatorInTime, .withDashSeparatorInDate]
    return local.date(from: String(text.prefix(19)))
}

// MARK: - Run options

/// Quality a run may be started with from the app. `cinematic` is deliberately not representable:
/// it needs RunPod and approval (T6), so no code path can send it.
public enum RunQuality: String, Sendable, Equatable, CaseIterable {
    case preview, draft
}

/// Options of `estimate` and `run.start`. The wire form always carries `gpu: "local"` and never an
/// `approval`: there is no field for either, so the app cannot start a paid run.
public struct RunOptions: Sendable, Equatable {
    /// Absolute path of the saved brief file.
    public var brief: URL
    public var quality: RunQuality
    /// Explicit delivery formats (always sent, never taken from the brief).
    public var deliveries: [String]
    /// Frame-rate override; nil = the brief's fps.
    public var fps: Int?
    /// Preview resolution scale; nil = engine default.
    public var scale: Double?
    /// Anti-aliasing samples per axis (preview ray-caster); nil = engine default.
    public var aa: Int?
    /// Ask the engine to archive the exports when the run passes. Sent only when the engine
    /// announces `run.archive` (a 1.1.0 server would refuse the unknown parameter).
    public var archive: Bool

    public init(brief: URL, quality: RunQuality = .preview, deliveries: [String] = ["flat_2d"], fps: Int? = nil,
                scale: Double? = nil, aa: Int? = nil, archive: Bool = false) {
        self.brief = brief
        self.quality = quality
        self.deliveries = deliveries
        self.fps = fps
        self.scale = scale
        self.aa = aa
        self.archive = archive
    }

    /// Parameters of `estimate`.
    public func estimateParams() -> JSONValue {
        .object(common())
    }

    /// Parameters of `run.start` for a server with these capabilities.
    public func startParams(capabilities: Set<String>) -> JSONValue {
        var p = common()
        if archive, capabilities.contains(BridgeCapability.runArchive) { p["archive"] = .bool(true) }
        return .object(p)
    }

    private func common() -> [String: JSONValue] {
        var p: [String: JSONValue] = [
            "brief": .string(brief.path),
            "quality": .string(quality.rawValue),
            "gpu": .string("local"),
            "deliveries": .array(deliveries.map(JSONValue.string)),
        ]
        if let fps { p["fps"] = .int(fps) }
        if let scale { p["scale"] = .double(scale) }
        if let aa { p["aa"] = .int(aa) }
        return p
    }
}

// MARK: - Results

/// Lifecycle state of a run (`run.status`, `run.cancel`, `runs.list`).
public enum RunState: Sendable, Equatable, Decodable {
    case running, cancelling, passed, failed, blocked, cancelled, error, unknown
    case other(String)

    public init(wire: String) {
        switch wire {
        case "running": self = .running
        case "cancelling": self = .cancelling
        case "passed": self = .passed
        case "failed": self = .failed
        case "blocked": self = .blocked
        case "cancelled": self = .cancelled
        case "error": self = .error
        case "unknown": self = .unknown
        default: self = .other(wire)
        }
    }

    public init(from decoder: Decoder) throws {
        self.init(wire: try decoder.singleValueContainer().decode(String.self))
    }

    public var isTerminal: Bool {
        switch self {
        case .passed, .failed, .blocked, .cancelled, .error: return true
        default: return false
        }
    }
}

public struct EstimateComponent: Sendable, Equatable, Decodable {
    public var paid: Bool
    public var eur: Double
    public var backend: String?
    public var provider: String?

    enum CodingKeys: String, CodingKey { case paid, eur, backend, provider }

    public init(paid: Bool = false, eur: Double = 0, backend: String? = nil, provider: String? = nil) {
        self.paid = paid
        self.eur = eur
        self.backend = backend
        self.provider = provider
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        paid = c.lenient(Bool.self, .paid) ?? false
        eur = c.lenient(Double.self, .eur) ?? 0
        backend = c.lenient(String.self, .backend)
        provider = c.lenient(String.self, .provider)
    }
}

/// Result of `estimate`.
public struct RunEstimate: Sendable, Equatable, Decodable {
    /// True if any component would spend money. Must be false in the app until T6.
    public var paid: Bool
    public var totalEUR: Double
    public var backend: String
    public var quality: String
    public var frames: Int?
    public var fps: Int?
    public var voice: EstimateComponent?
    public var music: EstimateComponent?
    public var render: EstimateComponent?
    public var monthSpentEUR: Double?
    public var monthlyCapEUR: Double?
    public var productionBudgetEUR: Double?
    public var withinCaps: Bool?

    enum CodingKeys: String, CodingKey {
        case paid, backend, quality, frames, fps, breakdown
        case totalEUR = "total_eur"
        case monthSpentEUR = "month_spent_eur"
        case monthlyCapEUR = "monthly_cap_eur"
        case productionBudgetEUR = "production_budget_eur"
        case withinCaps = "within_caps"
    }

    enum BreakdownKeys: String, CodingKey { case voice, music, render }

    public init(paid: Bool = false, totalEUR: Double = 0, backend: String = "preview_raycast",
                quality: String = "preview", frames: Int? = nil, fps: Int? = nil,
                monthSpentEUR: Double? = 0, monthlyCapEUR: Double? = 100, withinCaps: Bool? = true) {
        self.paid = paid
        self.totalEUR = totalEUR
        self.backend = backend
        self.quality = quality
        self.frames = frames
        self.fps = fps
        self.monthSpentEUR = monthSpentEUR
        self.monthlyCapEUR = monthlyCapEUR
        self.withinCaps = withinCaps
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // `paid` is the safety-relevant field: a payload without it is refused, never assumed free.
        paid = try c.decode(Bool.self, forKey: .paid)
        totalEUR = c.lenient(Double.self, .totalEUR) ?? 0
        backend = c.lenient(String.self, .backend) ?? ""
        quality = c.lenient(String.self, .quality) ?? ""
        frames = c.lenient(Int.self, .frames)
        fps = c.lenient(Int.self, .fps)
        monthSpentEUR = c.lenient(Double.self, .monthSpentEUR)
        monthlyCapEUR = c.lenient(Double.self, .monthlyCapEUR)
        productionBudgetEUR = c.lenient(Double.self, .productionBudgetEUR)
        withinCaps = c.lenient(Bool.self, .withinCaps)
        if let b = try? c.nestedContainer(keyedBy: BreakdownKeys.self, forKey: .breakdown) {
            voice = b.lenient(EstimateComponent.self, .voice)
            music = b.lenient(EstimateComponent.self, .music)
            render = b.lenient(EstimateComponent.self, .render)
        }
    }

    /// True when the estimate or any of its components would spend money.
    public var spendsMoney: Bool {
        paid || totalEUR > 0 || [voice, music, render].contains { $0?.paid == true }
    }
}

/// Result of `run.start`.
public struct RunStartResult: Sendable, Equatable, Decodable {
    public var runID: String
    public var runDir: String?
    public var workdir: String?
    public var paid: Bool
    public var pid: Int?
    /// Text file with the run process output (1.2.0, capability `run.log`).
    public var log: String?

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
        case runDir = "run_dir"
        case workdir, paid, pid, log
    }

    public init(runID: String, runDir: String? = nil, paid: Bool = false, pid: Int? = nil, log: String? = nil) {
        self.runID = runID
        self.runDir = runDir
        self.paid = paid
        self.pid = pid
        self.log = log
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runID = try c.decode(String.self, forKey: .runID)
        runDir = c.lenient(String.self, .runDir)
        workdir = c.lenient(String.self, .workdir)
        paid = c.lenient(Bool.self, .paid) ?? false
        pid = c.lenient(Int.self, .pid)
        log = c.lenient(String.self, .log)
    }
}

/// `result` of a finished run (what `ias run` prints).
public struct RunResult: Sendable, Equatable, Decodable {
    public var runID: String?
    public var passed: Bool
    public var exports: [String: String]
    public var report: String?
    /// Archive folder when the run was started with `archive: true` (1.2.0).
    public var archive: String?

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
        case passed, exports, report, archive
    }

    public init(runID: String? = nil, passed: Bool, exports: [String: String] = [:], report: String? = nil,
                archive: String? = nil) {
        self.runID = runID
        self.passed = passed
        self.exports = exports
        self.report = report
        self.archive = archive
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runID = c.lenient(String.self, .runID)
        passed = c.lenient(Bool.self, .passed) ?? false
        exports = c.lenient([String: String].self, .exports) ?? [:]
        report = c.lenient(String.self, .report)
        // 1.2.0 may send the archive as a path or as {path, created}.
        archive = c.lenient(String.self, .archive) ?? c.lenient(ArchiveRef.self, .archive)?.path
    }
}

public struct StageInfo: Sendable, Equatable, Decodable {
    public var stage: String
    public var status: String
    public var started: Double?
    public var finished: Double?
    public var error: String?
}

public struct JobInfo: Sendable, Equatable, Decodable {
    public var jobID: String
    public var kind: String
    public var backend: String
    public var status: String
    public var framesDone: Int
    public var framesTotal: Int
    public var error: String?

    enum CodingKeys: String, CodingKey {
        case jobID = "job_id"
        case kind, backend, status, error
        case framesDone = "frames_done"
        case framesTotal = "frames_total"
    }
}

/// Result of `run.status`.
public struct RunStatus: Sendable, Equatable, Decodable {
    public var runID: String
    public var state: RunState
    public var active: Bool
    public var stages: [StageInfo]
    public var jobs: [JobInfo]
    public var result: RunResult?
    /// 1.2.0, capability `run.log`.
    public var log: String?

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
        case state, active, stages, jobs, result, log
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runID = try c.decode(String.self, forKey: .runID)
        state = c.lenient(RunState.self, .state) ?? .unknown
        active = c.lenient(Bool.self, .active) ?? false
        stages = c.lenient([StageInfo].self, .stages) ?? []
        jobs = c.lenient([JobInfo].self, .jobs) ?? []
        result = c.lenient(RunResult.self, .result)
        log = c.lenient(String.self, .log)
    }
}

/// Result of `run.cancel`.
public struct RunCancelResult: Sendable, Equatable, Decodable {
    public var runID: String
    public var cancelled: Bool
    public var state: RunState

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
        case cancelled, state
    }

    public init(runID: String, cancelled: Bool, state: RunState) {
        self.runID = runID
        self.cancelled = cancelled
        self.state = state
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runID = try c.decode(String.self, forKey: .runID)
        cancelled = c.lenient(Bool.self, .cancelled) ?? false
        state = c.lenient(RunState.self, .state) ?? .unknown
    }
}

/// Result of `run.outputs`: paths of the files a run produced (nil when missing).
public struct RunOutputs: Sendable, Equatable, Decodable {
    public var runID: String
    public var runDir: String
    public var exists: Bool
    public var exports: [String: String]
    public var report: String?
    public var reportJSON: String?
    public var manifest: String?
    public var credits: String?

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
        case runDir = "run_dir"
        case reportJSON = "report_json"
        case exists, exports, report, manifest, credits
    }

    public init(runID: String, runDir: String, exists: Bool = true, exports: [String: String] = [:],
                report: String? = nil, reportJSON: String? = nil, manifest: String? = nil, credits: String? = nil) {
        self.runID = runID
        self.runDir = runDir
        self.exists = exists
        self.exports = exports
        self.report = report
        self.reportJSON = reportJSON
        self.manifest = manifest
        self.credits = credits
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runID = try c.decode(String.self, forKey: .runID)
        runDir = c.lenient(String.self, .runDir) ?? ""
        exists = c.lenient(Bool.self, .exists) ?? false
        exports = c.lenient([String: String].self, .exports) ?? [:]
        report = c.lenient(String.self, .report)
        reportJSON = c.lenient(String.self, .reportJSON)
        manifest = c.lenient(String.self, .manifest)
        credits = c.lenient(String.self, .credits)
    }
}

/// Result of `spend.month`.
public struct MonthSpend: Sendable, Equatable, Decodable {
    public var month: String
    public var totalEUR: Double
    public var monthlyCapEUR: Double
    public var remainingEUR: Double

    enum CodingKeys: String, CodingKey {
        case month
        case totalEUR = "total_eur"
        case monthlyCapEUR = "monthly_cap_eur"
        case remainingEUR = "remaining_eur"
    }

    public init(month: String, totalEUR: Double, monthlyCapEUR: Double, remainingEUR: Double) {
        self.month = month
        self.totalEUR = totalEUR
        self.monthlyCapEUR = monthlyCapEUR
        self.remainingEUR = remainingEUR
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        month = c.lenient(String.self, .month) ?? ""
        totalEUR = c.lenient(Double.self, .totalEUR) ?? 0
        monthlyCapEUR = c.lenient(Double.self, .monthlyCapEUR) ?? 0
        remainingEUR = c.lenient(Double.self, .remainingEUR) ?? 0
    }
}

/// One archived copy of a run's exports (1.2.0).
public struct ArchiveRef: Sendable, Equatable, Decodable {
    public var path: String
    public var created: Date?

    enum CodingKeys: String, CodingKey { case path, created }

    public init(path: String, created: Date? = nil) {
        self.path = path
        self.created = created
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        path = try c.decode(String.self, forKey: .path)
        created = decodeFlexibleDate(c, .created)
    }
}

/// One entry of `runs.list` (1.2.0). Only `run_id` is required; the rest is optional.
public struct RunRecord: Sendable, Equatable, Decodable {
    public var runID: String
    public var productionID: String?
    public var state: RunState
    public var started: Date?
    public var finished: Date?
    public var quality: String?
    public var backend: String?
    public var deliveries: [String]?
    public var exports: [String: String]?
    public var costEUR: Double?
    public var archives: [ArchiveRef]

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
        case productionID = "production_id"
        case costEUR = "cost_eur"
        case state, started, finished, quality, backend, deliveries, exports, archives
    }

    public init(runID: String, productionID: String?, state: RunState, started: Date? = nil, finished: Date? = nil,
                quality: String? = nil, costEUR: Double? = nil, archives: [ArchiveRef] = []) {
        self.runID = runID
        self.productionID = productionID
        self.state = state
        self.started = started
        self.finished = finished
        self.quality = quality
        self.costEUR = costEUR
        self.archives = archives
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runID = try c.decode(String.self, forKey: .runID)
        productionID = c.lenient(String.self, .productionID)
        state = c.lenient(RunState.self, .state) ?? .unknown
        started = decodeFlexibleDate(c, .started)
        finished = decodeFlexibleDate(c, .finished)
        quality = c.lenient(String.self, .quality)
        backend = c.lenient(String.self, .backend)
        // A list of ids, or an object keyed by format.
        deliveries = c.lenient([String].self, .deliveries)
            ?? c.lenient([String: JSONValue].self, .deliveries).map { $0.keys.sorted() }
        exports = c.lenient([String: String].self, .exports)
        costEUR = c.lenient(Double.self, .costEUR)
        archives = c.lenient([ArchiveRef].self, .archives) ?? []
    }
}

struct RunList: Decodable {
    var runs: [RunRecord]

    enum CodingKeys: String, CodingKey { case runs }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runs = try c.decode([RunRecord].self, forKey: .runs)
    }
}

/// Result of `run.archive` (1.2.0).
public struct RunArchiveResult: Sendable, Equatable, Decodable {
    public var runID: String
    public var path: String

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
        case path
    }
}

// MARK: - Events

/// Status of a stage in a `run.stage` event. `started` exists from 1.2.0.
public enum StageStatus: Sendable, Equatable, Decodable {
    case started, computed, cached, failed
    case other(String)

    public init(wire: String) {
        switch wire {
        case "started": self = .started
        case "computed": self = .computed
        case "cached": self = .cached
        case "failed": self = .failed
        default: self = .other(wire)
        }
    }

    public init(from decoder: Decoder) throws {
        self.init(wire: try decoder.singleValueContainer().decode(String.self))
    }
}

public struct RunStageEvent: Sendable, Equatable, Decodable {
    public var runID: String
    public var stage: String
    public var status: StageStatus
    public var started: Double?
    public var finished: Double?
    public var error: String?

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
        case stage, status, started, finished, error
    }

    public init(runID: String, stage: String, status: StageStatus, started: Double? = nil, finished: Double? = nil,
                error: String? = nil) {
        self.runID = runID
        self.stage = stage
        self.status = status
        self.started = started
        self.finished = finished
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runID = try c.decode(String.self, forKey: .runID)
        stage = try c.decode(String.self, forKey: .stage)
        status = c.lenient(StageStatus.self, .status) ?? .other("")
        started = c.lenient(Double.self, .started)
        finished = c.lenient(Double.self, .finished)
        error = c.lenient(String.self, .error)
    }
}

public struct RunJobEvent: Sendable, Equatable, Decodable {
    public var runID: String
    public var jobID: String
    public var kind: String
    public var backend: String
    public var status: String
    public var attempts: Int
    public var framesDone: Int
    public var framesTotal: Int
    public var error: String?
    /// Path of the last PNG written (1.2.0, capability `run.job.latest_frame`).
    public var latestFrame: String?

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
        case jobID = "job_id"
        case framesDone = "frames_done"
        case framesTotal = "frames_total"
        case latestFrame = "latest_frame"
        case kind, backend, status, attempts, error
    }

    public init(runID: String, jobID: String, kind: String = "render", backend: String = "preview_raycast",
                status: String, attempts: Int = 1, framesDone: Int, framesTotal: Int, error: String? = nil,
                latestFrame: String? = nil) {
        self.runID = runID
        self.jobID = jobID
        self.kind = kind
        self.backend = backend
        self.status = status
        self.attempts = attempts
        self.framesDone = framesDone
        self.framesTotal = framesTotal
        self.error = error
        self.latestFrame = latestFrame
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runID = try c.decode(String.self, forKey: .runID)
        jobID = try c.decode(String.self, forKey: .jobID)
        kind = c.lenient(String.self, .kind) ?? ""
        backend = c.lenient(String.self, .backend) ?? ""
        status = c.lenient(String.self, .status) ?? ""
        attempts = c.lenient(Int.self, .attempts) ?? 0
        framesDone = c.lenient(Int.self, .framesDone) ?? 0
        framesTotal = c.lenient(Int.self, .framesTotal) ?? 0
        error = c.lenient(String.self, .error)
        latestFrame = c.lenient(String.self, .latestFrame)
    }
}

/// A QA issue of a finished run.
public struct QAIssue: Sendable, Equatable, Decodable {
    public var severity: String
    public var code: String
    public var message: String
    public var origin: String?
    public var subject: String?

    enum CodingKeys: String, CodingKey { case severity, code, message, origin, subject }

    public init(severity: String, code: String, message: String, origin: String? = nil, subject: String? = nil) {
        self.severity = severity
        self.code = code
        self.message = message
        self.origin = origin
        self.subject = subject
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        severity = c.lenient(String.self, .severity) ?? "info"
        code = c.lenient(String.self, .code) ?? ""
        message = c.lenient(String.self, .message) ?? ""
        origin = c.lenient(String.self, .origin)
        subject = c.lenient(String.self, .subject)
    }
}

public struct RunFinishedEvent: Sendable, Equatable, Decodable {
    public var runID: String
    /// passed / failed / blocked / cancelled / error.
    public var outcome: RunState
    public var result: RunResult?
    public var message: String?
    public var issues: [QAIssue]
    public var exitCode: Int?

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
        case exitCode = "exit_code"
        case outcome, result, message, issues
    }

    public init(runID: String, outcome: RunState, result: RunResult? = nil, message: String? = nil,
                issues: [QAIssue] = [], exitCode: Int? = nil) {
        self.runID = runID
        self.outcome = outcome
        self.result = result
        self.message = message
        self.issues = issues
        self.exitCode = exitCode
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runID = try c.decode(String.self, forKey: .runID)
        outcome = c.lenient(RunState.self, .outcome) ?? .error
        result = c.lenient(RunResult.self, .result)
        message = c.lenient(String.self, .message)
        issues = c.lenient([QAIssue].self, .issues) ?? []
        exitCode = c.lenient(Int.self, .exitCode)
    }
}

/// A run event decoded from a `BridgeEvent`.
public enum RunEvent: Sendable, Equatable {
    case stage(RunStageEvent)
    case job(RunJobEvent)
    case finished(RunFinishedEvent)

    /// Decodes `run.stage`, `run.job` and `run.finished`; nil for other events or malformed data.
    public init?(_ event: BridgeEvent) {
        guard let data = try? JSONEncoder().encode(event.data) else { return nil }
        let decoder = JSONDecoder()
        switch event.name {
        case "run.stage":
            guard let e = try? decoder.decode(RunStageEvent.self, from: data) else { return nil }
            self = .stage(e)
        case "run.job":
            guard let e = try? decoder.decode(RunJobEvent.self, from: data) else { return nil }
            self = .job(e)
        case "run.finished":
            guard let e = try? decoder.decode(RunFinishedEvent.self, from: data) else { return nil }
            self = .finished(e)
        default:
            return nil
        }
    }

    public var runID: String {
        switch self {
        case .stage(let e): return e.runID
        case .job(let e): return e.runID
        case .finished(let e): return e.runID
        }
    }
}

// MARK: - Service

/// The run API the app needs from the engine (T5). `BridgeClient` is the real implementation.
public protocol RenderService: EngineService {
    /// Unsolicited events (single consumer: the app's event hub).
    var events: AsyncStream<BridgeEvent> { get }
    func estimate(_ options: RunOptions) async throws -> RunEstimate
    /// Starts a free local run. `archive` is sent only if the server announced `run.archive`.
    func startRun(_ options: RunOptions) async throws -> RunStartResult
    func runStatus(_ runID: String) async throws -> RunStatus
    func cancelRun(_ runID: String) async throws -> RunCancelResult
    func runOutputs(_ runID: String) async throws -> RunOutputs
    func spendMonth() async throws -> MonthSpend
    /// 1.2.0 (`runs.list`); throws `.unsupported` on an older server.
    func listRuns(productionID: String?, limit: Int?) async throws -> [RunRecord]
    /// 1.2.0 (`run.archive`); throws `.unsupported` on an older server.
    func archiveRun(_ runID: String) async throws -> RunArchiveResult
}
