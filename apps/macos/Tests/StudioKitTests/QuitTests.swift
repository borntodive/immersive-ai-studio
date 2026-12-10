import Foundation
import IASBridge
import Testing
@testable import StudioKit

// App quit with an active run (`RenderCenter.stopActiveRunForQuit`, used by the app delegate before
// it stops the engine): a paid run is cancelled and its run.finished awaited, so the engine is not
// stopped while it settles the remote jobs; a free run is cancelled without waiting, as before.

/// Records what the quit sequence did, in order (the app's shutdown is the last step).
@MainActor
private final class QuitLog {
    var steps: [String] = []
}

@MainActor
private func quit(_ center: RenderCenter, timeout: Duration, log: QuitLog) async -> RenderCenter.QuitStop {
    let stop = await center.stopActiveRunForQuit(paidTimeout: timeout)
    log.steps.append("engine.shutdown")
    return stop
}

@MainActor
private func paidRunning() async throws -> (PaidHarness, RenderCenter, RenderSession) {
    let h = PaidHarness()
    let center = await h.makeCenter()
    let session = await h.quotedSession(center)
    await session.approveAndSpend(h.brief())
    try #require(session.phase == .running && session.isPaidRun && center.hasActivePaidRun)
    return (h, center, session)
}

/// Waits (briefly polling an actor) until the fake engine received the cancel.
private func cancelArrived(_ engine: FakeRenderEngine) async {
    while await engine.cancelled.isEmpty {
        try? await Task.sleep(for: .milliseconds(10))
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1))) struct QuitTests {
    @Test func paidQuitWaitsForRunFinishedBeforeTheEngineStops() async throws {
        let (h, center, session) = try await paidRunning()
        let log = QuitLog()
        let quitting = Task { await quit(center, timeout: .seconds(30), log: log) }

        await cancelArrived(h.engine)
        #expect(await h.engine.cancelled == ["saturn-paid-1"])
        // The engine is still settling: no shutdown yet, however long it takes.
        try await Task.sleep(for: .milliseconds(400))
        #expect(log.steps.isEmpty)
        #expect(center.hasActivePaidRun)

        log.steps.append("run.finished")
        h.engine.emit("run.finished", Wire.finished("saturn-paid-1", "cancelled"))
        #expect(await quitting.value == .paidFinished)
        #expect(log.steps == ["run.finished", "engine.shutdown"])
        #expect(session.phase == .finished(.cancelled))
        #expect(!center.hasActiveRun)
        #expect(await h.engine.calls.filter { $0 == "run.cancel" }.count == 1)
    }

    @Test func paidQuitGivesUpAfterTheTimeout() async throws {
        let (h, center, _) = try await paidRunning()
        let log = QuitLog()
        let clock = ContinuousClock()
        let began = clock.now
        let stop = await quit(center, timeout: .milliseconds(300), log: log)
        #expect(stop == .paidUnfinished)
        #expect(clock.now - began >= .milliseconds(300))
        #expect(log.steps == ["engine.shutdown"])  // then today's quit: engine stop, reply after 10 s at most
        #expect(await h.engine.cancelled == ["saturn-paid-1"])
        #expect(center.hasActivePaidRun)  // no run.finished: the app says the job may still run remotely
    }

    @Test func paidQuitDoesNotWaitForAnEngineThatEnded() async throws {
        let (h, center, session) = try await paidRunning()
        let quitting = Task { await center.stopActiveRunForQuit(paidTimeout: .seconds(30)) }
        await cancelArrived(h.engine)
        h.engine.endEvents()  // the engine died: no run.finished will ever come
        #expect(await quitting.value == .paidUnfinished)
        #expect(session.phase == .failed(.engineEnded))
    }

    @Test func freeQuitIsUnchanged() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        await h.engine.set(estimate: .success(RunEstimate(frames: 10, fps: 12)))
        await h.engine.set(start: .success(RunStartResult(runID: "saturn-free")))
        let session = center.session(for: h.project)
        await session.start(h.brief())
        try #require(session.phase == .running && !session.isPaidRun)

        let log = QuitLog()
        let clock = ContinuousClock()
        let began = clock.now
        // A long paid timeout must not matter: a free run is not awaited.
        let stop = await quit(center, timeout: .seconds(30), log: log)
        #expect(stop == .cancelled)
        #expect(clock.now - began < .seconds(5))
        #expect(log.steps == ["engine.shutdown"])
        #expect(await h.engine.cancelled == ["saturn-free"])
        #expect(session.phase == .cancelling)  // its outcome is not awaited
    }

    /// The log polling of a live run ticks with a delay that returns (every other fake uses an hour):
    /// guards the path where Swift 6.3.3 aborted in `swift_task_dealloc` inside `RenderSession.pause`.
    @Test func logPollingTicksAndStopsWithTheRun() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("ias-log-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let logFile = folder.appendingPathComponent("run.log")
        try Data("first line\n".utf8).write(to: logFile)

        let engine = FakeRenderEngine()
        await engine.set(start: .success(RunStartResult(runID: "saturn-log", log: logFile.path)))
        let center = RenderCenter(
            access: EngineAccess(service: { engine }, capabilities: { [BridgeCapability.runLog] },
                                 tools: { ToolReport(ffmpeg: URL(fileURLWithPath: "/bin/ffmpeg"),
                                                     ffprobe: URL(fileURLWithPath: "/bin/ffprobe"), blender: nil) }),
            keepAwake: AwakeRecorder().keepAwake)  // the app's own delay: one tick a second
        center.hub.attach(engine.events)
        let session = center.session(for: UUID())
        await session.start(BriefReadiness(url: URL(fileURLWithPath: "/briefs/saturn.yaml"), productionID: "saturn-lotr"))
        try #require(session.phase == .running && session.logAvailable)

        for line in 2...4 {
            let handle = try FileHandle(forWritingTo: logFile)
            try handle.seekToEnd()
            try handle.write(contentsOf: Data("line \(line)\n".utf8))
            try handle.close()
            try await Task.sleep(for: .milliseconds(700))
        }
        await waitUntil { session.logText?.contains("line 4") == true }
        engine.emit("run.finished", Wire.finished("saturn-log", "failed"))
        await waitUntil { !session.phase.isActive }
        try await Task.sleep(for: .milliseconds(100))  // the cancelled polling task ends cleanly
        #expect(session.phase == .finished(.failed))
    }

    @Test func quitWithoutARunDoesNothing() async {
        let h = PaidHarness()
        let center = await h.makeCenter()
        #expect(await center.stopActiveRunForQuit(paidTimeout: .seconds(30)) == .noRun)
        #expect(await h.engine.calls.isEmpty)
    }
}
