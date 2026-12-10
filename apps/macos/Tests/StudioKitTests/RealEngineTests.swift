import Foundation
import IASBridge
import Observation
import Testing
@testable import StudioKit

// StudioKit against the real engine, through the live launcher (EngineLocator + BridgeClient).
// Like the IASBridge contract tests it needs IAS_ENGINE (the `ias` executable); without it it fails.
@MainActor
@Suite(.serialized) struct RealEngineTests {
    @Test func sessionValidatesProductionsTemplateAndFormEdits() async throws {
        try #require(ProcessInfo.processInfo.environment["IAS_ENGINE"] != nil,
                     "Set IAS_ENGINE to the engine's `ias` executable to run this test")
        let session = EngineSession(supportDirectory: try temporaryDirectory(), launcher: .live)
        await session.start()
        guard case .ready(_, let proto) = session.state, let service = session.service else {
            Issue.record("engine not ready: \(session.state)")
            return
        }
        #expect(proto.hasPrefix("1."))
        #expect(session.plugins.map(\.id).contains("generic"))

        for file in ["saturn.yaml", "enchanted_forest.yaml"] {
            var doc = BriefDocument(text: try production(file))
            let before = try await service.validateBrief(text: doc.text, plugins: nil)
            #expect(before.valid, "\(file): \(before.issues)")
            // Form edits keep the brief valid for the engine (PyYAML reads what we wrote).
            try doc.setName("Prova: «città» #1")
            try doc.setLanguage("no")
            try doc.setMusicGain(0.25)
            try doc.setBudgetEUR(3.5)
            try doc.setDeliveries(["flat_2d", "vr180"])
            let after = try await service.validateBrief(text: doc.text, plugins: nil)
            #expect(after.valid, "\(file) after edits: \(after.issues)")
        }

        let template = BriefTemplate.text(id: "nuova", name: "Nuova produzione")
        let result = try await service.validateBrief(text: template, plugins: nil)
        #expect(result.valid, "template: \(result.issues)")
        #expect(result.productionID == "nuova")

        // A broken brief: the issue position maps onto the right text.
        let broken = "id: x\ntype: {id: a}\nscenes:\n  - id: s1\n    environment: e1\n"
        let issue = try #require(try await service.validateBrief(text: broken, plugins: nil).issues.first)
        let line = try #require(issue.line)
        #expect(broken[TextPosition.index(in: broken, line: line, column: issue.column)...].hasPrefix("e1"))

        await session.shutdown()
        #expect(session.state == .idle)
    }

    /// The whole render path of the app (live launcher, child environment, event hub, render session,
    /// outputs) on a tiny free preview of a copy of the enchanted forest brief.
    @Test(.timeLimit(.minutes(5))) func renderSessionRunsAPreviewToPassed() async throws {
        try #require(ProcessInfo.processInfo.environment["IAS_ENGINE"] != nil,
                     "Set IAS_ENGINE to the engine's `ias` executable to run this test")
        let support = try temporaryDirectory()
        let engine = EngineSession(supportDirectory: support, launcher: .live)
        #expect(engine.childEnvironment["RUNPOD_API_KEY"] == nil)
        #expect(engine.childEnvironment["PATH"]?.contains("/opt/homebrew/bin") == true)
        try #require(engine.tools.hasFFmpeg, "ffmpeg and ffprobe are needed for a run")
        let awake = AwakeRecorder()
        let center = RenderCenter(access: .session(engine), keepAwake: awake.keepAwake)
        engine.onReady = { service in
            if let runs = service as? any RenderService { center.engineReady(runs) }
        }
        await engine.start()
        guard case .ready = engine.state else {
            Issue.record("engine not ready: \(engine.state)")
            return
        }
        let brief = support.appendingPathComponent("forest copy.yaml")
        try Data(try production("enchanted_forest.yaml").utf8).write(to: brief)

        let session = center.session(for: UUID())
        session.settings.scale = 0.1
        session.settings.fps = 2
        session.settings.preset = .custom
        let readiness = BriefReadiness(url: brief, productionID: "enchanted-forest")
        #expect(session.preflight(readiness).isEmpty)
        await session.refreshEstimate(readiness)?.value
        #expect(session.estimate?.spendsMoney == false)

        await session.start(readiness)
        #expect(session.phase == .running)
        #expect(awake.isAwake)
        // Events arrive on the main actor; wait for the outcome (and the outputs) without sleeping.
        await waitUntil {
            if case .finished(let state) = session.phase { return state != .passed || session.output.summary != nil }
            if case .failed = session.phase { return true }
            return false
        }
        #expect(session.phase == .finished(.passed), "\(session.finishedMessage ?? "") \(session.issues)")
        #expect(!awake.isAwake)
        #expect(center.activeRun == nil)
        #expect(!session.stages.isEmpty)
        #expect(session.framesTotal > 0 && session.framesDone == session.framesTotal)
        let video = try #require(session.output.summary?.flatVideo)
        #expect(FileManager.default.fileExists(atPath: video.path))
        #expect(!session.logAvailable || engine.capabilities.contains("run.log"))
        await engine.shutdown()
    }
}

/// Waits until `condition` holds, re-checking on every change of the observed state (no sleeping).
@MainActor
func waitUntil(_ condition: @escaping @MainActor () -> Bool) async {
    while !condition() {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            withObservationTracking { _ = condition() } onChange: { continuation.resume() }
        }
    }
}
