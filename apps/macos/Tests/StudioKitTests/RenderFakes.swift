import Foundation
import IASBridge
import Observation
@testable import StudioKit

/// A scripted run service: answers are set by the test; events are pushed with `emit`.
actor FakeRenderEngine: RenderService {
    nonisolated let events: AsyncStream<BridgeEvent>
    private let continuation: AsyncStream<BridgeEvent>.Continuation

    var estimateResult: Result<RunEstimate, BridgeError> = .success(RunEstimate(frames: 100, fps: 12))
    var startResult: Result<RunStartResult, BridgeError> = .success(RunStartResult(runID: "saturn-1"))
    var outputsResult: Result<RunOutputs, BridgeError> = .success(RunOutputs(runID: "saturn-1", runDir: "/tmp/none"))
    var runsResult: [RunRecord] = []
    /// Events emitted right after `run.start` answers (before the client may have observed).
    var eventsBeforeStartReply: [BridgeEvent] = []
    private(set) var calls: [String] = []
    private(set) var estimateOptions: [RunOptions] = []
    private(set) var startOptions: [RunOptions] = []
    /// The approval of every `run.start`, in order (nil = free start).
    private(set) var startApprovals: [RunApproval?] = []
    private(set) var cancelled: [String] = []
    var spendResult: Result<MonthSpend, BridgeError> = .success(
        MonthSpend(month: "2026-12", totalEUR: 0, monthlyCapEUR: 100, remainingEUR: 100))
    var statusResult: Result<RunPodStatus, BridgeError> = .success(RunPodStatus(key: false))
    private(set) var spendCaps: [Double?] = []

    init() {
        (events, continuation) = AsyncStream.makeStream(of: BridgeEvent.self)
    }

    func set(estimate: Result<RunEstimate, BridgeError>) { estimateResult = estimate }
    func set(start: Result<RunStartResult, BridgeError>) { startResult = start }
    func set(outputs: Result<RunOutputs, BridgeError>) { outputsResult = outputs }
    func set(runs: [RunRecord]) { runsResult = runs }
    func set(eventsBeforeStartReply: [BridgeEvent]) { self.eventsBeforeStartReply = eventsBeforeStartReply }
    func set(spend: Result<MonthSpend, BridgeError>) { spendResult = spend }
    func set(status: Result<RunPodStatus, BridgeError>) { statusResult = status }

    nonisolated func emit(_ name: String, _ data: JSONValue) { continuation.yield(BridgeEvent(name: name, data: data)) }
    nonisolated func endEvents() { continuation.finish() }

    func hello() async throws -> HelloResult { HelloResult(protocolVersion: "1.1.0", engine: "fake") }
    func listPlugins() async throws -> [PluginInfo] { [] }
    func validateBrief(text: String, plugins: [String]?) async throws -> BriefValidation { BriefValidation(valid: true) }
    func shutdown() async {}

    func estimate(_ options: RunOptions) async throws -> RunEstimate {
        calls.append("estimate")
        estimateOptions.append(options)
        return try estimateResult.get()
    }

    func startRun(_ options: RunOptions, approval: RunApproval?) async throws -> RunStartResult {
        calls.append("run.start")
        startOptions.append(options)
        startApprovals.append(approval)
        let r = try startResult.get()
        for e in eventsBeforeStartReply { continuation.yield(e) }
        return r
    }

    func runStatus(_ runID: String) async throws -> RunStatus {
        throw BridgeError.server(code: "run_not_found", message: "fake", data: nil)
    }

    func cancelRun(_ runID: String) async throws -> RunCancelResult {
        calls.append("run.cancel")
        cancelled.append(runID)
        return RunCancelResult(runID: runID, cancelled: true, state: .cancelling)
    }

    func runOutputs(_ runID: String) async throws -> RunOutputs {
        calls.append("run.outputs")
        return try outputsResult.get()
    }

    func spendMonth(monthlyCap: Double?) async throws -> MonthSpend {
        calls.append("spend.month")
        spendCaps.append(monthlyCap)
        return try spendResult.get()
    }

    func runpodStatus() async throws -> RunPodStatus {
        calls.append("runpod.status")
        return try statusResult.get()
    }

    func listRuns(productionID: String?, limit: Int?) async throws -> [RunRecord] {
        calls.append("runs.list")
        return runsResult
    }

    func archiveRun(_ runID: String) async throws -> RunArchiveResult {
        throw BridgeError.unsupported(capability: BridgeCapability.runArchive)
    }
}

/// Event payloads as the engine sends them.
enum Wire {
    static func stage(_ run: String, _ stage: String, _ status: String) -> JSONValue {
        .object(["run_id": .string(run), "stage": .string(stage), "status": .string(status),
                 "started": .double(1.0), "finished": .null, "error": .null])
    }

    static func job(_ run: String, _ job: String, done: Int, total: Int, status: String = "running",
                    latestFrame: String? = nil) -> JSONValue {
        var o: [String: JSONValue] = [
            "run_id": .string(run), "job_id": .string(job), "kind": .string("render"),
            "backend": .string("preview_raycast"), "status": .string(status), "attempts": .int(1),
            "frames_done": .int(done), "frames_total": .int(total), "error": .null,
        ]
        if let latestFrame { o["latest_frame"] = .string(latestFrame) }
        return .object(o)
    }

    static func finished(_ run: String, _ outcome: String, message: String? = nil, issues: [JSONValue] = [],
                         archive: String? = nil) -> JSONValue {
        var result: JSONValue = .null
        if outcome == "passed" {
            var r: [String: JSONValue] = ["run_id": .string(run), "passed": .bool(true),
                                          "exports": .object(["flat_2d": .string("/x.mp4")]),
                                          "costs": .object([:]), "report": .string("/r.md")]
            if let archive { r["archive"] = .string(archive) }
            result = .object(r)
        }
        return .object(["run_id": .string(run), "outcome": .string(outcome), "result": result,
                        "message": message.map(JSONValue.string) ?? .null, "issues": .array(issues),
                        "exit_code": .int(0)])
    }
}

/// Records the keep-awake activity.
@MainActor
final class AwakeRecorder {
    private(set) var began: [String] = []
    private(set) var ended = 0
    var isAwake: Bool { began.count > ended }

    var keepAwake: KeepAwake {
        KeepAwake { [self] reason in
            self.began.append(reason)
            return { self.ended += 1 }
        }
    }
}

/// A controllable clock.
@MainActor
final class TestClock {
    var now = Date(timeIntervalSince1970: 1_000_000)
    func advance(_ seconds: TimeInterval) { now = now.addingTimeInterval(seconds) }
}

@MainActor
struct RenderHarness {
    let engine = FakeRenderEngine()
    let awake = AwakeRecorder()
    let clock = TestClock()
    var capabilities: Set<String> = []
    var tools = ToolReport(ffmpeg: URL(fileURLWithPath: "/bin/ffmpeg"), ffprobe: URL(fileURLWithPath: "/bin/ffprobe"),
                           blender: nil)
    var engineReady = true

    func makeCenter() -> RenderCenter {
        let engine = self.engine
        let caps = capabilities
        let tools = self.tools
        let ready = engineReady
        let clock = self.clock
        let center = RenderCenter(
            access: EngineAccess(service: { ready ? engine : nil }, capabilities: { caps }, tools: { tools }),
            keepAwake: awake.keepAwake, now: { clock.now },
            delay: { _ in try await Task.sleep(for: .seconds(3600)) })  // log polling never ticks by itself
        center.productionIDOf = { _ in "saturn-lotr" }
        center.hub.attach(engine.events)
        return center
    }
}

/// Waits until `condition` holds, re-checking on every change of the observed state it reads
/// (no sleeping, no polling). Callers bound it with the test's `.timeLimit`.
@MainActor
func waitUntil(_ condition: @escaping @MainActor () -> Bool) async {
    while !condition() {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            withObservationTracking { _ = condition() } onChange: { continuation.resume() }
        }
    }
}
