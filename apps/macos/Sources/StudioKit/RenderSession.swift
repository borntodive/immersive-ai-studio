import CryptoKit
import Foundation
import IASBridge
import Observation
import Yams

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
        // Cinematic exists only on RunPod; the quick preset halves the resolution.
        case (.quick, .cinematic): return (0.5, nil, 1)
        case (.full, .cinematic): return (1.0, nil, 1)
        case (.custom, _): return nil
        }
    }
}

/// What the user picked on the render screen.
public struct RenderSettings: Sendable, Equatable {
    public var quality: RunQuality = .preview
    /// Where the frames are rendered ("Dove"). `cinematic` forces RunPod.
    public private(set) var gpu: RenderDestination = .local
    /// Where voice and music are made ("Audio").
    public var audio: AudioDestination = .local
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

    /// Sets the quality; `cinematic` needs RunPod, so it moves the render there.
    public mutating func setQuality(_ quality: RunQuality) {
        self.quality = quality
        if quality == .cinematic { gpu = .runpod }
        if quality == .preview { gpu = .local }
        apply(preset)
    }

    /// Sets where the frames are rendered; back on this Mac, `cinematic` becomes `draft`.
    public mutating func setGPU(_ gpu: RenderDestination) {
        self.gpu = gpu
        // The preview ray-caster runs only here; cinematic runs only on RunPod.
        if gpu == .local, quality == .cinematic { setQuality(.draft) }
        if gpu == .runpod, quality == .preview { setQuality(.draft) }
    }

    /// True when RunPod is chosen for the render or for the audio.
    public var choosesPaid: Bool { gpu == .runpod || audio == .runpod }

    public func options(brief: URL, archive: Bool, monthlyCap: Double? = nil) -> RunOptions {
        RunOptions(brief: brief, quality: quality, gpu: gpu, audio: audio, monthlyCap: monthlyCap,
                   deliveries: deliveries.isEmpty ? ["flat_2d"] : deliveries,
                   fps: fps, scale: scale, aa: quality == .preview ? aa : nil, archive: archive)
    }
}

/// Facts about the brief file on disk that a paid approval is bound to.
public enum BriefFacts {
    /// SHA-256 of the file's bytes (nil when unreadable).
    public static func digest(of url: URL) -> String? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        return digest(of: data)
    }

    public static func digest(of data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    /// True when the brief's top-level `approval` is `approved` (cinematic's second gate, set by the
    /// user in the editor; the app never writes it).
    public static func isApproved(text: String) -> Bool {
        guard case .mapping(let root)? = try? Yams.compose(yaml: text) else { return false }
        for (key, value) in root {
            if key.string == "approval" { return value.string == "approved" }
        }
        return false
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
    /// SHA-256 of the saved file (nil when unreadable): a paid approval is bound to it.
    public var contentDigest: String?
    /// `approval: approved` in the saved brief (needed for `cinematic`).
    public var approvedInBrief: Bool

    public init(url: URL, productionID: String? = nil, hasUnsavedChanges: Bool = false,
                validation: Validation = .valid, deliveries: [String] = [], contentDigest: String? = nil,
                approvedInBrief: Bool = false) {
        self.url = url
        self.productionID = productionID
        self.hasUnsavedChanges = hasUnsavedChanges
        self.validation = validation
        self.deliveries = deliveries
        self.contentDigest = contentDigest
        self.approvedInBrief = approvedInBrief
    }
}

/// Why "Approva e spendi" is disabled. Every reason is shown to the user.
public enum ApprovalBlocker: Sendable, Equatable, Hashable {
    case engineNotReady
    /// The engine is older than 1.3.0 (`run.audio` or `ledger.owner` missing): paid runs are off.
    case engineTooOld
    /// RunPod render chosen but the engine has no render endpoint or key (`render.runpod`).
    case renderNotConfigured
    /// RunPod audio chosen but the engine has no audio endpoint or key (`audio.runpod`).
    case audioNotConfigured
    /// Neither the render nor the audio is on RunPod: use the free start.
    case nothingPaid
    case briefUnsaved
    case briefInvalid
    /// A paid run needs a brief the engine has validated.
    case briefNotValidated
    /// `cinematic` needs `approval: approved` in the brief (set in the editor).
    case cinematicNotApproved
    /// A run is active (this project or another).
    case runActive
    case ffmpegMissing
    case noDeliveries
    /// No estimate for the current choices yet (or one in progress).
    case noEstimate
    /// The brief, the options or the engine changed since the estimate: estimate again.
    case estimateStale
    /// The estimate says the month cap or the production budget would be exceeded.
    case overCaps
    /// `spend.month` could not read the real RunPod spend (`runpod_status` is not `ok`).
    case billingUnavailable(status: String?)
    /// The total is above what remains of the month cap (ledger + RunPod billing).
    case overMonthlyRemaining
}

/// A paid estimate shown in the approval sheet, bound to what it was computed for.
public struct PaidQuote: Sendable, Equatable {
    public var options: RunOptions
    public var estimate: RunEstimate
    /// `spend.month` read right after the estimate (nil if it failed: `spendError`).
    public var spend: MonthSpend?
    public var spendError: String?
    /// SHA-256 of the saved brief the estimate was computed from.
    public var briefDigest: String
    /// The engine launch the estimate came from.
    public var engineGeneration: Int

    /// The amount sent as `approval.approved_total_eur`: exactly the total shown.
    public var approvedTotalEUR: Double { estimate.totalEUR }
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
    /// A free start found a run that would spend money: refused.
    case paidRefused
    /// The engine already runs `runID` in this work folder.
    case runActive(runID: String?)
    case briefInvalid(String)
    /// The engine stopped while the run was active.
    case engineEnded
    /// Any other bridge error (technical, non-localized text).
    case bridge(String)
    /// `not_configured`: key or endpoint missing for a paid component. `missing` = the engine
    /// variables named in `data.missing` (key first, then render and audio endpoint).
    case notConfigured(missing: [String], detail: String)
    /// `brief_not_approved`: cinematic without `approval: approved` in the brief.
    case briefNotApproved
    /// `approval_required`: the engine asked for an approval the app did not send.
    case approvalRequired
    /// `approval_exceeded`: the engine's fresh estimate is above the approved total.
    case approvalExceeded(newTotalEUR: Double?)
    /// `over_budget`: monthly cap or production budget (RunPod billing included).
    case overBudget
    /// `billing_unavailable`: the real RunPod spend could not be read, so nothing is spent.
    case billingUnavailable(String)
    /// The brief changed after the estimate (caught at click time): nothing was sent.
    case approvalStale

    /// Maps a bridge error of `estimate`/`run.start`. `paid` = the start carried an approval.
    public static func from(_ error: any Error, paid: Bool) -> RenderFailure {
        guard let bridge = error as? BridgeError else { return .bridge(EngineSession.describe(error)) }
        let detail = EngineSession.describe(bridge)
        switch bridge.serverCode {
        case .runActive?: return .runActive(runID: bridge.serverData?["run_id"]?.stringValue)
        case .briefInvalid?: return .briefInvalid(detail)
        case .notConfigured?: return .notConfigured(missing: RunPodVariables.missing(in: bridge.serverData), detail: detail)
        case .briefNotApproved?: return .briefNotApproved
        case .approvalRequired?: return paid ? .approvalRequired : .paidRefused
        case .approvalExceeded?:
            guard paid else { return .paidRefused }
            let total: Double?
            if case .object(let e)? = bridge.serverData?["estimate"], case .double(let t)? = e["total_eur"] {
                total = t
            } else if case .object(let e)? = bridge.serverData?["estimate"], case .int(let t)? = e["total_eur"] {
                total = Double(t)
            } else {
                total = nil
            }
            return .approvalExceeded(newTotalEUR: total)
        case .overBudget?: return paid ? .overBudget : .paidRefused
        case .billingUnavailable?: return .billingUnavailable(detail)
        default: return .bridge(detail)
        }
    }

    /// Key of the Italian message (`Localizable.strings`).
    public var messageKey: String {
        switch self {
        case .paidRefused: return "render.failure.paid"
        case .runActive: return "render.failure.runActive"
        case .briefInvalid: return "render.failure.briefInvalid"
        case .engineEnded: return "render.failure.engineEnded"
        case .bridge: return "render.failure.bridge"
        case .notConfigured: return "render.failure.notConfigured"
        case .briefNotApproved: return "render.failure.briefNotApproved"
        case .approvalRequired: return "render.failure.approvalRequired"
        case .approvalExceeded: return "render.failure.approvalExceeded"
        case .overBudget: return "render.failure.overBudget"
        case .billingUnavailable: return "render.failure.billingUnavailable"
        case .approvalStale: return "render.failure.approvalStale"
        }
    }

    /// Technical detail shown under the message, if any (already redacted).
    public var detail: String? {
        switch self {
        case .briefInvalid(let d), .bridge(let d), .notConfigured(_, let d), .billingUnavailable(let d): return d
        default: return nil
        }
    }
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
/// cancel and terminal state.
///
/// Two ways to start: `start` (free: render and audio on this Mac, never an approval) and
/// `approveAndSpend` (paid: one click = one `run.start` with `approval.approved_total_eur` equal to
/// the total of the quote shown). A quote is bound to the saved brief bytes, the options and the
/// engine launch; any change makes it stale, and it is consumed by the click whatever the outcome.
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
    /// The paid estimate shown in the approval sheet (nil = none or consumed).
    public private(set) var quote: PaidQuote?
    public private(set) var isQuoting = false
    public private(set) var quoteError: String?
    /// True while (and after) the current run was started with an approval.
    public private(set) var isPaidRun = false
    /// `run.finished.remote` of the last run.
    public private(set) var remoteOutcome: RemoteCancelOutcome?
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

    /// The free start: only when neither render nor audio is on RunPod.
    public func canStart(_ brief: BriefReadiness) -> Bool {
        !settings.choosesPaid && settings.quality != .cinematic
            && !phase.isActive && !isEstimating && !preflight(brief).contains { $0.isBlocking }
    }

    // MARK: Paid

    private var currentMonthlyCap: Double? { center.access.monthlyCap() }

    /// The options of the current choices (what a quote must match).
    public func currentOptions(_ brief: BriefReadiness) -> RunOptions {
        settings.options(brief: brief.url,
                         archive: center.access.capabilities().contains(BridgeCapability.runArchive),
                         monthlyCap: currentMonthlyCap)
    }

    /// Whether RunPod can be offered at all for the render / the audio (engine 1.3.0 with the key
    /// and the endpoint).
    public var runpodRenderAvailable: Bool {
        let caps = center.access.capabilities()
        return caps.contains(BridgeCapability.runAudio) && caps.contains(BridgeCapability.ledgerOwner)
            && caps.contains(BridgeCapability.renderRunPod)
    }

    public var runpodAudioAvailable: Bool {
        let caps = center.access.capabilities()
        return caps.contains(BridgeCapability.runAudio) && caps.contains(BridgeCapability.ledgerOwner)
            && caps.contains(BridgeCapability.audioRunPod)
    }

    /// Every reason "Approva e spendi" is disabled (empty = enabled).
    public func approvalBlockers(_ brief: BriefReadiness) -> [ApprovalBlocker] {
        var out: [ApprovalBlocker] = []
        let caps = center.access.capabilities()
        if center.access.service() == nil { out.append(.engineNotReady) }
        if !settings.choosesPaid { out.append(.nothingPaid) }
        // `ledger.owner`: a remote cancel must never touch another run's paid jobs (PRD T5 note).
        if !caps.contains(BridgeCapability.runAudio) || !caps.contains(BridgeCapability.ledgerOwner) {
            out.append(.engineTooOld)
        } else {
            if settings.gpu == .runpod, !caps.contains(BridgeCapability.renderRunPod) { out.append(.renderNotConfigured) }
            if settings.audio == .runpod, !caps.contains(BridgeCapability.audioRunPod) { out.append(.audioNotConfigured) }
        }
        if phase.isActive || center.activeRun != nil { out.append(.runActive) }
        if brief.hasUnsavedChanges { out.append(.briefUnsaved) }
        switch brief.validation {
        case .invalid: out.append(.briefInvalid)
        case .unknown: out.append(.briefNotValidated)
        case .valid: break
        }
        if settings.quality == .cinematic, !brief.approvedInBrief { out.append(.cinematicNotApproved) }
        if !center.access.tools().hasFFmpeg { out.append(.ffmpegMissing) }
        if settings.deliveries.isEmpty { out.append(.noDeliveries) }
        guard let quote else {
            out.append(.noEstimate)
            return out
        }
        if quote.options != currentOptions(brief) || brief.contentDigest == nil
            || quote.briefDigest != brief.contentDigest
            || quote.engineGeneration != center.access.engineGeneration() {
            out.append(.estimateStale)
        }
        if quote.estimate.withinCaps != true { out.append(.overCaps) }
        if let spend = quote.spend {
            if !spend.billingOK { out.append(.billingUnavailable(status: spend.runpodStatus)) }
            if quote.estimate.totalEUR > spend.remainingEUR + 1e-9 { out.append(.overMonthlyRemaining) }
        } else {
            out.append(.billingUnavailable(status: nil))
        }
        return out
    }

    /// Computes a fresh paid quote (estimate, then `spend.month`) for the current choices. Free:
    /// `estimate` and `spend.month` never call a paid service.
    @discardableResult
    public func prepareQuote(_ brief: BriefReadiness) -> Task<Void, Never>? {
        guard !phase.isActive, center.activeRun == nil, !isQuoting, let service = center.access.service(),
              !brief.hasUnsavedChanges else { return nil }
        quote = nil
        quoteError = nil
        guard let digest = center.briefDigest(brief.url) else {
            quoteError = "brief file not readable"
            return nil
        }
        let options = currentOptions(brief)
        let generation = center.access.engineGeneration()
        let previous = estimateTask
        isQuoting = true
        let task = Task { [weak self] in
            await previous?.value
            let result: Result<RunEstimate, any Error>
            do {
                result = .success(try await service.estimate(options))
            } catch {
                result = .failure(error)
            }
            var spend: MonthSpend?
            var spendError: String?
            if case .success = result {
                do {
                    spend = try await service.spendMonth(monthlyCap: options.monthlyCap)
                } catch {
                    spendError = EngineSession.describe(error)
                }
            }
            guard let self else { return }
            self.isQuoting = false
            switch result {
            case .failure(let error):
                self.quoteError = EngineSession.describe(error)
            case .success(let estimate):
                // The engine read the file during the estimate: if it changed meanwhile, the
                // estimate may be of other content.
                guard self.center.briefDigest(brief.url) == digest else {
                    self.quoteError = nil
                    self.quote = nil
                    return
                }
                self.estimate = estimate
                self.quote = PaidQuote(options: options, estimate: estimate, spend: spend, spendError: spendError,
                                       briefDigest: digest, engineGeneration: generation)
            }
        }
        estimateTask = task
        return task
    }

    /// Drops the quote (sheet closed, choices changed).
    public func discardQuote() {
        quote = nil
        quoteError = nil
    }

    /// "Approva e spendi": exactly one `run.start` with `approval.approved_total_eur` = the quote's
    /// total. The quote is consumed whatever happens: after a failure, a new estimate and a new
    /// click are needed. Never retried.
    public func approveAndSpend(_ brief: BriefReadiness) async {
        guard approvalBlockers(brief).isEmpty, let quote, let service = center.access.service() else { return }
        // Consume first and claim the run slot before any await: a second click finds no quote.
        self.quote = nil
        // Re-hash the file now: it may have changed after the view last read it.
        guard center.briefDigest(brief.url) == quote.briefDigest else {
            phase = .failed(.approvalStale)
            return
        }
        estimateTask = nil
        resetRun()
        center.claim(projectID)
        isPaidRun = true
        phase = .starting
        center.hub.beginRun()
        let approval = RunApproval(approvedTotalEUR: quote.approvedTotalEUR)
        do {
            let started = try await service.startRun(quote.options, approval: approval)
            runID = started.runID
            center.claim(projectID, runID: started.runID)
            if center.access.capabilities().contains(BridgeCapability.runLog), let log = started.log {
                logURL = URL(fileURLWithPath: log)
            }
            endActivity = center.keepAwake.begin("Render \(started.runID)")
            phase = .running
            observe(started.runID)
            startLogPolling()
        } catch {
            center.release(projectID)
            estimate = nil
            phase = .failed(RenderFailure.from(error, paid: true))
        }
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
        let options = settings.options(brief: brief.url, archive: false, monthlyCap: currentMonthlyCap)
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
        quote = nil
        resetRun()
        // Claim the single run slot before the first await.
        center.claim(projectID)
        isPaidRun = false
        phase = .estimating
        let capabilities = center.access.capabilities()
        let options = currentOptions(brief)
        // The free path never sends RunPod destinations nor an approval.
        guard options.gpu == .local, options.audio == .local else {
            center.release(projectID)
            phase = .failed(.paidRefused)
            return
        }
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
        } catch {
            center.release(projectID)
            phase = .failed(RenderFailure.from(error, paid: false))
        }
    }

    // MARK: Cancel

    /// Cancels the active run (the view confirms first). The outcome arrives with `run.finished`.
    /// True when the engine took the cancel (or one was already asked for): a `run.finished` follows.
    @discardableResult
    public func cancel() async -> Bool {
        if phase == .cancelling { return true }
        guard let runID, phase == .running || phase == .starting, let service = center.access.service() else { return false }
        phase = .cancelling
        do {
            _ = try await service.cancelRun(runID)
            // Not cancelled because already over: the finished event carries the real outcome.
            return true
        } catch {
            if phase == .cancelling { phase = .running }
            finishedMessage = EngineSession.describe(error)
            return false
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
        finishedMessage = e.message.map(SecretRedactor.redact)
        remoteOutcome = e.remote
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
        remoteOutcome = nil
    }

    // MARK: Log

    private func startLogPolling() {
        guard logURL != nil else { return }
        readLog()
        let delay = center.delay
        // The loop runs in a nonisolated function; only the tick hops to the main actor.
        logTask = Task {
            await Self.poll(every: delay) { [weak self] in
                guard let self else { return false }
                self.readLog()
                return true
            }
        }
    }

    /// Calls `tick` after each polling interval until it returns false or the task is cancelled.
    private nonisolated static func poll(every delay: @escaping @Sendable (Duration) async throws -> Void,
                                         tick: @escaping @MainActor @Sendable () -> Bool) async {
        while true {
            do {
                try await delay(.seconds(1))
            } catch {
                return
            }
            if Task.isCancelled { return }
            guard await tick() else { return }
        }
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
    /// The monthly cap of the settings (sent as `monthly_cap`).
    public var monthlyCap: @MainActor () -> Double?
    /// Changes at every engine launch (a quote is bound to one launch).
    public var engineGeneration: @MainActor () -> Int

    public init(service: @escaping @MainActor () -> (any RenderService)?,
                capabilities: @escaping @MainActor () -> Set<String>,
                tools: @escaping @MainActor () -> ToolReport,
                monthlyCap: @escaping @MainActor () -> Double? = { nil },
                engineGeneration: @escaping @MainActor () -> Int = { 0 }) {
        self.service = service
        self.capabilities = capabilities
        self.tools = tools
        self.monthlyCap = monthlyCap
        self.engineGeneration = engineGeneration
    }

    @MainActor
    public static func session(_ engine: EngineSession) -> EngineAccess {
        EngineAccess(service: { engine.renderService }, capabilities: { engine.capabilities },
                     tools: { engine.tools }, monthlyCap: { engine.settings.runpod.monthlyCapEUR },
                     engineGeneration: { engine.readyGeneration })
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
    /// SHA-256 of a brief file as it is on disk now (re-read at approval time).
    @ObservationIgnored public var briefDigest: @MainActor (URL) -> String? = { BriefFacts.digest(of: $0) }

    public init(access: EngineAccess, keepAwake: KeepAwake = .live, now: @escaping @MainActor () -> Date = { Date() },
                delay: (@Sendable (Duration) async throws -> Void)? = nil) {
        self.access = access
        self.keepAwake = keepAwake
        self.now = now
        // Not a default-argument closure: with Swift 6.3.3 the closure default of this main-actor
        // initializer corrupted the task allocator of the log polling ("freed pointer was not the
        // last allocation", or SIGBUS), depending on unrelated code in this file. Guarded by
        // QuitTests.logPollingTicksAndStopsWithTheRun, which uses this real one-second delay.
        self.delay = delay ?? { duration in try await Task.sleep(for: duration) }
    }

    public var hasActiveRun: Bool { activeRun != nil }

    /// True while the active run was started with an approval (its cancel stops a billed job).
    public var hasActivePaidRun: Bool {
        guard let active = activeRun else { return false }
        return sessions[active.projectID]?.isPaidRun == true
    }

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

    /// Cancels the active run, if any. Returns once the cancel request is answered.
    public func cancelActiveRun() async {
        guard let active = activeRun, let session = sessions[active.projectID] else { return }
        await session.cancel()
    }

    // MARK: Quit

    /// How long a quit waits for a cancelled paid run's `run.finished`: the 1.3.0 server cancels the
    /// remote jobs and settles their cost in up to about 109 s (docs/SERVE.md, "Chiusura").
    public static let paidQuitTimeout: Duration = .seconds(120)

    /// What `stopActiveRunForQuit` did.
    public enum QuitStop: Sendable, Equatable {
        /// No run was active (or a paid start was refused while the quit waited for it).
        case noRun
        /// A free run: the cancel was asked for, its outcome is not awaited.
        case cancelled
        /// A paid run: its `run.finished` arrived (remote cancel and settle done by the engine).
        case paidFinished
        /// A paid run without a `run.finished` in time, a cancel the engine did not take, or an engine
        /// that ended: the remote job may still be running; the next run re-attaches it.
        case paidUnfinished
    }

    /// App quit, before the engine is stopped. A free run is cancelled as before (no wait). A paid
    /// run is cancelled and its `run.finished` awaited for up to `paidTimeout`, so the engine is not
    /// stopped while it is still cancelling and settling the remote jobs.
    public func stopActiveRunForQuit(paidTimeout: Duration = paidQuitTimeout) async -> QuitStop {
        guard let active = activeRun, let session = sessions[active.projectID] else { return .noRun }
        guard session.isPaidRun else {
            await session.cancel()
            return .cancelled
        }
        let deadline = ContinuousClock.now + paidTimeout
        let isOver: @MainActor @Sendable () -> Bool = { [weak self] in self?.activeRun?.projectID != active.projectID }
        // A paid start still waiting for its reply has no run id yet: wait for it, then cancel it.
        _ = await Self.wait(until: deadline) { session.phase != .starting || isOver() }
        if isOver() { return Self.quitStop(after: session.phase) }
        guard await session.cancel() else { return .paidUnfinished }
        guard await Self.wait(until: deadline, isOver) else { return .paidUnfinished }
        return Self.quitStop(after: session.phase)
    }

    private static func quitStop(after phase: RenderSession.Phase) -> QuitStop {
        switch phase {
        case .finished: return .paidFinished
        case .failed(.engineEnded): return .paidUnfinished
        default: return .noRun  // the paid start was refused: nothing was sent to RunPod
        }
    }

    /// Polls `done` until it holds (true) or `deadline` passes (false).
    private static func wait(until deadline: ContinuousClock.Instant, _ done: @MainActor () -> Bool) async -> Bool {
        while !done() {
            if ContinuousClock.now >= deadline { return false }
            guard await nap() else { return done() }
        }
        return true
    }

    /// One polling interval; false once the task is cancelled.
    private nonisolated static func nap() async -> Bool {
        do {
            try await Task.sleep(for: .milliseconds(50))
        } catch {
            return false
        }
        return true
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
