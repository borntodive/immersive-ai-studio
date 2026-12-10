import Foundation
import IASBridge
import Testing
@testable import StudioKit

private let brief = BriefReadiness(url: URL(fileURLWithPath: "/briefs/saturn.yaml"), productionID: "saturn-lotr",
                                   deliveries: ["flat_2d", "vr360"])

@MainActor
@Suite struct RunEventHubTests {
    @Test func buffersEventsUntilObservedAndRoutesByRunID() async {
        let hub = RunEventHub()
        hub.deliver(BridgeEvent(name: "run.stage", data: Wire.stage("a", "tts:1", "computed")))
        hub.deliver(BridgeEvent(name: "run.stage", data: Wire.stage("b", "tts:9", "computed")))
        hub.deliver(BridgeEvent(name: "server.ready", data: .object(["pid": .int(1)])))  // not a run event
        var seenA: [RunEventHub.Delivery] = []
        var seenB: [RunEventHub.Delivery] = []
        hub.observe("a") { seenA.append($0) }
        #expect(seenA.count == 1)  // replayed synchronously
        hub.deliver(BridgeEvent(name: "run.job", data: Wire.job("a", "j1", done: 1, total: 4)))
        #expect(seenA.count == 2)
        let tokenB = hub.observe("b") { seenB.append($0) }
        #expect(seenB.count == 1)
        hub.cancel(tokenB)
        hub.deliver(BridgeEvent(name: "run.stage", data: Wire.stage("b", "mix", "computed")))
        #expect(seenB.count == 1)
    }

    @Test func beginRunDropsStaleEventsOfAReusedRunID() {
        let hub = RunEventHub()
        hub.deliver(BridgeEvent(name: "run.finished", data: Wire.finished("a", "passed")))
        hub.beginRun()
        var seen: [RunEventHub.Delivery] = []
        hub.observe("a") { seen.append($0) }
        #expect(seen.isEmpty)
    }

    @Test(.timeLimit(.minutes(1))) func endOfStreamNotifiesObservers() async {
        let hub = RunEventHub()
        let (stream, continuation) = AsyncStream.makeStream(of: BridgeEvent.self)
        hub.attach(stream)
        let (deliveries, sink) = AsyncStream.makeStream(of: RunEventHub.Delivery.self)
        hub.observe("a") { sink.yield($0) }
        continuation.yield(BridgeEvent(name: "run.job", data: Wire.job("a", "j", done: 2, total: 3)))
        continuation.finish()
        var seen: [RunEventHub.Delivery] = []
        for await delivery in deliveries {
            seen.append(delivery)
            if delivery == .engineEnded { break }
        }
        #expect(seen.count == 2)
        #expect(hub.ended)
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1))) struct RenderSessionTests {
    @Test func presetsAndOptionsAlwaysLocalWithExplicitDeliveries() {
        var s = RenderSettings()
        #expect(s.deliveries == ["flat_2d"])
        s.apply(.full)
        #expect(s.scale == 1.0 && s.fps == nil && s.aa == 2)
        s.setQuality(.draft)
        #expect(s.scale == 1.0 && s.fps == nil)
        let o = s.options(brief: brief.url, archive: false)
        #expect(o.aa == nil)  // anti-aliasing is a preview setting
        guard case .object(let p) = o.startParams(capabilities: [BridgeCapability.runArchive]) else {
            Issue.record("not an object")
            return
        }
        #expect(p["gpu"] == .string("local"))
        #expect(p["quality"] == .string("draft"))
        #expect(p["deliveries"] == .array([.string("flat_2d")]))
        #expect(p["approval"] == nil)
        #expect(p["archive"] == nil)  // archive not requested
    }

    @Test func preflightReportsEveryBlocker() {
        var h = RenderHarness()
        h.tools = ToolReport()
        h.engineReady = false
        let center = h.makeCenter()
        let session = center.session(for: UUID())
        let dirty = BriefReadiness(url: brief.url, hasUnsavedChanges: true, validation: .invalid(errors: 2))
        var issues = session.preflight(dirty)
        #expect(issues == [.engineNotReady, .briefUnsaved, .briefInvalid(errors: 2), .ffmpegMissing])
        session.settings.setQuality(.draft)
        issues = session.preflight(BriefReadiness(url: brief.url, validation: .unknown))
        #expect(issues.contains(.blenderMissing))
        #expect(issues.contains(.briefNotValidated))
        #expect(!PreflightIssue.briefNotValidated.isBlocking)
        #expect(!session.canStart(dirty))
    }

    @Test func previewRunFromStartToPassedWithOutputs() async throws {
        let h = RenderHarness()
        let folder = try temporaryDirectory()
        let video = folder.appendingPathComponent("saturn flat_2d.mp4")
        try Data("mp4".utf8).write(to: video)
        let reportJSON = folder.appendingPathComponent("quality_report.json")
        try Data(#"{"run_id":"saturn-1","issues":[{"severity":"warning","code":"qa.x","message":"Check","extra":1}]}"#.utf8)
            .write(to: reportJSON)
        await h.engine.set(outputs: .success(RunOutputs(
            runID: "saturn-1", runDir: folder.path,
            exports: ["vr360": folder.appendingPathComponent("missing.mp4").path, "flat_2d": video.path],
            report: nil, reportJSON: reportJSON.path, manifest: nil, credits: nil)))
        // The first stage arrives before the run.start reply: the hub must keep it.
        await h.engine.set(eventsBeforeStartReply: [BridgeEvent(name: "run.stage",
                                                                data: Wire.stage("saturn-1", "tts:1", "computed"))])
        let center = h.makeCenter()
        let project = UUID()
        let session = center.session(for: project)

        await session.start(brief)
        #expect(session.phase == .running)
        #expect(session.runID == "saturn-1")
        #expect(center.activeRun == RenderCenter.ActiveRun(projectID: project, runID: "saturn-1"))
        #expect(h.awake.isAwake)
        #expect(await h.engine.calls == ["estimate", "run.start"])
        let sent = try #require(await h.engine.startOptions.first)
        #expect(sent.archive == false)  // no run.archive capability
        #expect(sent.deliveries == ["flat_2d"])
        #expect(!session.logAvailable)  // 1.1.0: no log path
        await waitUntil { session.stages.count == 1 }
        #expect(session.overallFraction == nil)  // no render job yet

        // A repeated stage name updates in place.
        h.engine.emit("run.stage", Wire.stage("saturn-1", "tts:1", "computed"))
        h.engine.emit("run.stage", Wire.stage("saturn-1", "mix", "cached"))
        h.engine.emit("run.job", Wire.job("saturn-1", "j1", done: 10, total: 50, latestFrame: "/f/0010.png"))
        await waitUntil { session.jobs.count == 1 }
        #expect(session.stages.map(\.name) == ["tts:1", "mix"])
        #expect(session.stages[1].status == .cached)
        #expect(session.latestFrame == nil)  // capability not announced: ignored
        h.clock.advance(10)
        h.engine.emit("run.job", Wire.job("saturn-1", "j1", done: 30, total: 50))
        h.engine.emit("run.job", Wire.job("saturn-1", "j2", done: 0, total: 50, status: "queued"))
        await waitUntil { session.jobs.count == 2 }
        #expect(session.overallFraction == 0.3)
        // 20 frames in 10 s → 2 frames/s; 70 frames left → 35 s.
        #expect(session.eta == 35)

        h.engine.emit("run.finished", Wire.finished("saturn-1", "passed"))
        await waitUntil { session.output.summary != nil }
        #expect(session.phase == .finished(.passed))
        #expect(center.activeRun == nil)
        #expect(!h.awake.isAwake)
        #expect(session.archivePath == nil)
        let summary = try #require(session.output.summary)
        #expect(summary.exports.map(\.format) == ["flat_2d", "vr360"])
        #expect(summary.exports.map(\.exists) == [true, false])
        #expect(summary.flatVideo == video)
        #expect(summary.report == .issues([QAIssue(severity: "warning", code: "qa.x", message: "Check")]))
        #expect(summary.creditsText == nil)
        #expect(session.overallFraction == 1)
    }

    @Test func version120FeaturesAreUsedWhenAnnounced() async throws {
        var h = RenderHarness()
        h.capabilities = [BridgeCapability.runArchive, BridgeCapability.runLog, BridgeCapability.latestFrame,
                          BridgeCapability.stageStarted, BridgeCapability.runsList]
        let folder = try temporaryDirectory()
        let log = folder.appendingPathComponent("run.log")
        try Data("INFO line one\nINFO line two\n".utf8).write(to: log)
        await h.engine.set(start: .success(RunStartResult(runID: "saturn-1", log: log.path)))
        await h.engine.set(runs: [
            RunRecord(runID: "saturn-1", productionID: "saturn-lotr", state: .passed,
                      finished: Date(timeIntervalSince1970: 200), costEUR: 0,
                      archives: [ArchiveRef(path: "/a/2", created: Date(timeIntervalSince1970: 200))]),
            RunRecord(runID: "saturn-0", productionID: "saturn-lotr", state: .failed, costEUR: 0.5,
                      archives: [ArchiveRef(path: "/a/1", created: Date(timeIntervalSince1970: 100))]),
            RunRecord(runID: "forest-1", productionID: "enchanted-forest", state: .cancelled),
        ])
        let center = h.makeCenter()
        let session = center.session(for: UUID())
        await session.start(brief)
        #expect(try #require(await h.engine.startOptions.first).archive)
        #expect(session.logAvailable)
        #expect(session.logText == "INFO line one\nINFO line two\n")
        h.engine.emit("run.stage", Wire.stage("saturn-1", "render", "started"))
        h.engine.emit("run.job", Wire.job("saturn-1", "j1", done: 1, total: 2, latestFrame: "/f/0001.png"))
        await waitUntil { session.latestFrame != nil }
        #expect(session.stages.first?.status == .started)
        #expect(session.latestFrame?.path == "/f/0001.png")
        h.engine.emit("run.stage", Wire.stage("saturn-1", "render", "computed"))
        h.engine.emit("run.finished", Wire.finished("saturn-1", "passed", archive: "/exports/saturn-2026"))
        await waitUntil { !session.output.versions.isEmpty }
        #expect(session.stages.count == 1 && session.stages[0].status == .computed)
        #expect(session.archivePath == "/exports/saturn-2026")
        #expect(session.output.versions.map(\.path) == ["/a/2", "/a/1"])
        let summary = try #require(center.history.summaries["saturn-lotr"])
        #expect(summary.lastRunID == "saturn-1")
        #expect(summary.lastState == .passed)
        #expect(summary.spendEUR == 0.5)
        #expect(center.history.summaries["enchanted-forest"]?.lastState == .cancelled)
    }

    @Test func historyIsEmptyWithoutRunsList() async {
        let h = RenderHarness()
        await h.engine.set(runs: [RunRecord(runID: "x", productionID: "p", state: .passed)])
        let center = h.makeCenter()
        await center.refreshHistory()
        #expect(center.history.summaries.isEmpty)
        #expect(!center.history.available)
        #expect(!(await h.engine.calls.contains("runs.list")))
    }

    @Test func paidEstimateIsRefusedWithoutStarting() async {
        let h = RenderHarness()
        await h.engine.set(estimate: .success(RunEstimate(paid: true, totalEUR: 0.5)))
        let center = h.makeCenter()
        let session = center.session(for: UUID())
        await session.start(brief)
        #expect(session.phase == .failed(.paidRefused))
        #expect(await h.engine.calls == ["estimate"])
        #expect(center.activeRun == nil)
        #expect(!h.awake.isAwake)
    }

    @Test func runActiveIsReportedWithTheBusyRun() async {
        let h = RenderHarness()
        await h.engine.set(start: .failure(.server(code: "run_active", message: "busy",
                                                    data: .object(["run_id": .string("other-1")]))))
        let center = h.makeCenter()
        let session = center.session(for: UUID())
        await session.start(brief)
        #expect(session.phase == .failed(.runActive(runID: "other-1")))
        #expect(center.activeRun == nil)
    }

    @Test func oneRunAtATimeAcrossProjects() async {
        let h = RenderHarness()
        let center = h.makeCenter()
        let first = center.session(for: UUID())
        let second = center.session(for: UUID())
        await first.start(brief)
        #expect(second.preflight(brief).contains(.otherRunActive(runID: "saturn-1")))
        #expect(!second.canStart(brief))
        #expect(second.refreshEstimate(brief) == nil)  // no estimate while the store is busy
    }

    @Test func cancelEndsAsCancelled() async {
        let h = RenderHarness()
        let center = h.makeCenter()
        let session = center.session(for: UUID())
        await session.start(brief)
        await center.cancelActiveRun()
        #expect(session.phase == .cancelling)
        #expect(await h.engine.cancelled == ["saturn-1"])
        h.engine.emit("run.finished", Wire.finished("saturn-1", "cancelled", message: "cancelled by the client"))
        await waitUntil { session.phase == .finished(.cancelled) }
        #expect(session.finishedMessage == "cancelled by the client")
        #expect(!h.awake.isAwake)
        #expect(center.activeRun == nil)
    }

    @Test func failedAndBlockedKeepIssuesAndMessage() async {
        let h = RenderHarness()
        let center = h.makeCenter()
        let session = center.session(for: UUID())
        await session.start(brief)
        let issue: JSONValue = .object(["severity": .string("error"), "code": .string("qa.black"),
                                        "message": .string("black frames"), "subject": .string("sc01")])
        h.engine.emit("run.finished", Wire.finished("saturn-1", "failed", issues: [issue]))
        await waitUntil { session.phase == .finished(.failed) }
        #expect(session.issues == [QAIssue(severity: "error", code: "qa.black", message: "black frames",
                                           subject: "sc01")])
        #expect(await h.engine.calls == ["estimate", "run.start"])  // no outputs for a failed run

        await session.start(brief)
        h.engine.emit("run.finished", Wire.finished("saturn-1", "blocked", message: "budget"))
        await waitUntil { session.phase == .finished(.blocked) }
        #expect(session.finishedMessage == "budget")
        #expect(session.issues.isEmpty)  // reset at each start
    }

    @Test func engineDeathDuringARunIsAnError() async {
        let h = RenderHarness()
        let center = h.makeCenter()
        let session = center.session(for: UUID())
        await session.start(brief)
        h.engine.endEvents()
        await waitUntil { session.phase == .failed(.engineEnded) }
        #expect(!h.awake.isAwake)
        #expect(center.activeRun == nil)
    }

    @Test func estimateShowsFreeRunAndErrors() async {
        let h = RenderHarness()
        let center = h.makeCenter()
        let session = center.session(for: UUID())
        await session.refreshEstimate(brief)?.value
        #expect(session.estimate?.totalEUR == 0)
        #expect(session.estimate?.monthlyCapEUR == 100)
        #expect(session.phase == .idle)
        await h.engine.set(estimate: .failure(.server(code: "brief_invalid", message: "bad", data: nil)))
        await session.refreshEstimate(brief)?.value
        #expect(session.estimate == nil)
        #expect(session.estimateError == "brief_invalid: bad")
        // Unsaved brief: the engine would read the old file, so no estimate.
        #expect(session.refreshEstimate(BriefReadiness(url: brief.url, hasUnsavedChanges: true)) == nil)
    }
}

@Suite struct OutputSummaryTests {
    @Test func fallsBackToMarkdownAndReadsCredits() throws {
        let folder = try temporaryDirectory()
        let md = folder.appendingPathComponent("quality_report.md")
        try Data("# Quality report\n".utf8).write(to: md)
        let credits = folder.appendingPathComponent("CREDITS.txt")
        try Data("Music: procedural\n".utf8).write(to: credits)
        let broken = folder.appendingPathComponent("quality_report.json")
        try Data("{not json".utf8).write(to: broken)
        let s = RunOutputSummary.load(RunOutputs(runID: "r", runDir: folder.path, report: md.path,
                                                 reportJSON: broken.path, credits: credits.path))
        #expect(s.report == .markdown("# Quality report\n"))
        #expect(s.creditsText == "Music: procedural\n")
        #expect(s.flatVideo == nil)
        let none = RunOutputSummary.load(RunOutputs(runID: "r", runDir: folder.path))
        #expect(none.report == .unavailable)
    }

    @Test func logTailKeepsWholeLines() throws {
        let folder = try temporaryDirectory()
        let log = folder.appendingPathComponent("run.log")
        let text = (1...200).map { "line \($0)" }.joined(separator: "\n") + "\n"
        try Data(text.utf8).write(to: log)
        let tail = try #require(LogTail.read(log, maxBytes: 64))
        #expect(tail.hasSuffix("line 200\n"))
        #expect(tail.split(separator: "\n").allSatisfy { $0.hasPrefix("line ") })
        #expect(LogTail.read(folder.appendingPathComponent("none")) == nil)
    }
}

@Suite struct SupportDirectoryTests {
    @Test func overrideVariableReplacesApplicationSupport() {
        #expect(StudioPaths.supportDirectory(environment: ["IAS_SUPPORT_DIR": "/tmp/ias test"]).path == "/tmp/ias test")
        let real = StudioPaths.supportDirectory(environment: [:])
        #expect(real.path.hasSuffix("Application Support/ImmersiveAIStudio"))
        #expect(StudioPaths.supportDirectory(environment: ["IAS_SUPPORT_DIR": ""]) == real)
    }

    @Test func settingsWithoutBlenderPathStillLoad() throws {
        let folder = try temporaryDirectory()
        let url = folder.appendingPathComponent("settings.json")
        try Data(#"{"enginePath":"/x/ias"}"#.utf8).write(to: url)
        let s = AppSettings.load(from: url)
        #expect(s.enginePath == "/x/ias")
        #expect(s.blenderPath == nil)
    }
}
