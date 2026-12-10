import Foundation
import IASBridge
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
}
