import Foundation
import Testing
@testable import IASBridge

// Runs through the Swift client against the real engine (free: preview ray-caster, local TTS).
// Needs IAS_ENGINE, ffmpeg/ffprobe on PATH (Homebrew folders are added by EngineEnvironment) and a
// system TTS (`say` on macOS). Each test has its own client and work folder.

private func runEngine() throws -> (BridgeClient, URL) {
    let path = try #require(ProcessInfo.processInfo.environment["IAS_ENGINE"],
                            "Set IAS_ENGINE to the engine's `ias` executable to run the contract tests")
    let url = URL(fileURLWithPath: path)
    try #require(EngineLocator.isExecutableFile(url), "IAS_ENGINE=\(path) is not an executable file")
    let folder = try makeTemporaryFolder()
    let environment = EngineEnvironment.build(from: ProcessInfo.processInfo.environment, blender: nil)
    try #require(ToolReport.check(environment: environment).hasFFmpeg, "ffmpeg and ffprobe are needed for a run")
    let client = BridgeClient(command: EngineCommand(executable: url), workdir: folder.appendingPathComponent("studio data"),
                              environment: environment)
    return (client, folder)
}

private let forest = repositoryRoot.appendingPathComponent("productions/enchanted_forest.yaml")
private let tinyPreview = RunOptions(brief: forest, quality: .preview, deliveries: ["flat_2d"], fps: 2, scale: 0.1)

/// Collects the run events of `runID` until `run.finished` (or the end of the stream).
private func collect(_ iterator: inout AsyncStream<BridgeEvent>.AsyncIterator, runID: String) async -> [RunEvent] {
    var events: [RunEvent] = []
    while let raw = await iterator.next() {
        guard let event = RunEvent(raw), event.runID == runID else { continue }
        events.append(event)
        if case .finished = event { break }
    }
    return events
}

@Suite struct RunContractTests {
    @Test(.timeLimit(.minutes(5))) func previewRunEndToEnd() async throws {
        let (client, folder) = try runEngine()
        defer { try? FileManager.default.removeItem(at: folder) }
        var events = client.events.makeAsyncIterator()
        let hello = try await client.start()
        #expect(!hello.capabilities.contains("render.runpod"))

        let estimate = try await client.estimate(tinyPreview)
        #expect(!estimate.paid && !estimate.spendsMoney)
        #expect(estimate.totalEUR == 0)
        #expect(estimate.quality == "preview")
        #expect((estimate.frames ?? 0) > 0)
        #expect(estimate.monthlyCapEUR != nil)
        let spend = try await client.spendMonth()
        #expect(spend.totalEUR == 0)

        let started = try await client.startRun(tinyPreview)
        #expect(!started.paid)
        let runEvents = await collect(&events, runID: started.runID)

        let stages = runEvents.compactMap { if case .stage(let s) = $0 { return s } else { return nil } }
        #expect(!stages.isEmpty)
        #expect(stages.allSatisfy { [.computed, .cached, .started].contains($0.status) })
        let jobs = runEvents.compactMap { if case .job(let j) = $0 { return j } else { return nil } }
        #expect(!jobs.isEmpty)
        for jobID in Set(jobs.map(\.jobID)) {
            let progress = jobs.filter { $0.jobID == jobID }
            #expect(zip(progress, progress.dropFirst()).allSatisfy { $0.framesDone <= $1.framesDone },
                    "frames_done must not go back")
            let last = try #require(progress.last)
            #expect(last.framesTotal > 0)
            #expect(last.framesDone == last.framesTotal)
            #expect(last.status == "done")
        }
        guard case .finished(let finished)? = runEvents.last else {
            Issue.record("no run.finished: \(runEvents)")
            return
        }
        #expect(finished.outcome == .passed, "\(finished.message ?? "") \(finished.issues)")
        #expect(finished.result?.passed == true)

        let status = try await client.runStatus(started.runID)
        #expect(status.state == .passed)
        #expect(!status.active)
        #expect(!status.stages.isEmpty)

        let outputs = try await client.runOutputs(started.runID)
        #expect(outputs.exists)
        let video = try #require(outputs.exports["flat_2d"])
        #expect(video.hasSuffix(".mp4"))
        #expect(FileManager.default.fileExists(atPath: video))
        #expect(outputs.reportJSON.map { FileManager.default.fileExists(atPath: $0) } == true)

        await #expect(throws: BridgeError.self) { try await client.runStatus("no-such-run") }
        await client.shutdown()
    }

    @Test(.timeLimit(.minutes(5))) func cancelEndsTheRunAndOnlyOneRunAtATime() async throws {
        let (client, folder) = try runEngine()
        defer { try? FileManager.default.removeItem(at: folder) }
        var events = client.events.makeAsyncIterator()
        _ = try await client.start()

        let started = try await client.startRun(tinyPreview)
        // A second start while the first is active is refused.
        let busy = await #expect(throws: BridgeError.self) { try await client.startRun(tinyPreview) }
        #expect(busy?.serverCode == .runActive)
        #expect(busy?.serverData?["run_id"]?.stringValue == started.runID)

        let cancel = try await client.cancelRun(started.runID)
        #expect(cancel.cancelled)
        let runEvents = await collect(&events, runID: started.runID)
        guard case .finished(let finished)? = runEvents.last else {
            Issue.record("no run.finished: \(runEvents)")
            return
        }
        #expect(finished.outcome == .cancelled)
        #expect(try await client.runStatus(started.runID).state == .cancelled)
        await #expect(throws: BridgeError.self) { try await client.cancelRun("no-such-run") }
        await client.shutdown()
    }

    /// What quitting the app does with an active run: the client shuts the server down, the server
    /// cancels the run, and neither the server nor the run process survives.
    @Test(.timeLimit(.minutes(5))) func shutdownDuringARunLeavesNoProcess() async throws {
        let (client, folder) = try runEngine()
        defer { try? FileManager.default.removeItem(at: folder) }
        let hello = try await client.start()
        let started = try await client.startRun(tinyPreview)
        let runPID = try #require(started.pid)
        await client.shutdown()
        #expect(processIsGone(Int32(hello.pid)))
        #expect(processIsGoneOrZombie(Int32(runPID)), "the run process must not outlive the server")
    }
}

/// True when the process no longer runs: gone, or a zombie waiting to be reaped by launchd (the run
/// process is the server's child, so after the server exits launchd reaps it asynchronously).
func processIsGoneOrZombie(_ pid: Int32) -> Bool {
    if processIsGone(pid) { return true }
    var info = kinfo_proc()
    var size = MemoryLayout<kinfo_proc>.stride
    var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, pid]
    guard sysctl(&mib, 4, &info, &size, nil, 0) == 0, size > 0 else { return true }
    return info.kp_proc.p_stat == SZOMB
}
