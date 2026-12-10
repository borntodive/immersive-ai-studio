import Foundation
import IASBridge
import Testing
@testable import StudioKit

@MainActor
@Suite struct BriefValidatorTests {
    @Test func debouncesAndSendsOnlyTheLastText() async {
        let engine = FakeEngine()
        let delays = Recorder<Duration>()
        let validator = BriefValidator(service: { engine }, delay: { delays.append($0) })
        validator.textDidChange("a")
        validator.textDidChange("b")
        let last = validator.textDidChange("c")
        #expect(validator.state == .validating)
        await last.value
        #expect(await engine.validateCalls == ["c"])
        #expect(validator.state == .result(BriefValidation(valid: true)))
        #expect(delays.values.allSatisfy { $0 == .milliseconds(300) })
    }

    @Test func dropsStaleResponses() async {
        let gate = ResponseGate()
        let engine = FakeEngine(validate: { try await gate.response(for: $0) })
        let validator = BriefValidator(service: { engine }, delay: { _ in })
        var applied: [BriefValidation] = []
        validator.onResult = { applied.append($0) }

        let first = validator.textDidChange("old")
        await gate.waitUntilRequested("old")
        let second = validator.textDidChange("new")
        await gate.waitUntilRequested("new")

        let newResult = BriefValidation(valid: false, productionID: "new",
                                        issues: [BriefIssue(severity: .error, code: "x", message: "m", line: 2, column: 3)])
        await gate.resume("new", with: .success(newResult))
        await second.value
        #expect(validator.state == .result(newResult))

        // The older request answers last: it must not replace the newer result.
        await gate.resume("old", with: .success(BriefValidation(valid: true, productionID: "old")))
        await first.value
        #expect(validator.state == .result(newResult))
        #expect(applied == [newResult])
    }

    @Test func staleFailureIsIgnoredToo() async {
        let gate = ResponseGate()
        let engine = FakeEngine(validate: { try await gate.response(for: $0) })
        let validator = BriefValidator(service: { engine }, delay: { _ in })
        let first = validator.textDidChange("old")
        await gate.waitUntilRequested("old")
        let second = validator.textDidChange("new")
        await gate.resume("new", with: .success(BriefValidation(valid: true)))
        await second.value
        await gate.resume("old", with: .failure(BridgeError.closed))
        await first.value
        #expect(validator.state == .result(BriefValidation(valid: true)))
    }

    @Test func noEngineMeansUnavailable() async {
        let validator = BriefValidator(service: { nil }, delay: { _ in })
        await validator.textDidChange("id: x").value
        #expect(validator.state == .engineUnavailable(message: nil))
    }

    @Test func bridgeFailureReportsMessage() async {
        let engine = FakeEngine(validate: { _ in throw BridgeError.processExited(status: 1, stderrTail: "boom") })
        let validator = BriefValidator(service: { engine }, delay: { _ in })
        await validator.textDidChange("id: x").value
        guard case .engineUnavailable(let message?) = validator.state else {
            Issue.record("unexpected state \(validator.state)")
            return
        }
        #expect(message.contains("boom"))
    }

    @Test func revalidateUsesLastTextWithoutDebounce() async {
        let engine = FakeEngine()
        let delays = Recorder<Duration>()
        let available = Recorder<Bool>()
        let validator = BriefValidator(service: { available.values.isEmpty ? nil : engine }, delay: { delays.append($0) })
        await validator.textDidChange("id: x").value
        #expect(validator.state == .engineUnavailable(message: nil))
        available.append(true)
        await validator.revalidate()?.value
        #expect(await engine.validateCalls == ["id: x"])
        #expect(delays.values.count == 1)
    }

    @Test func cancelledDelayDoesNotValidate() async {
        let engine = FakeEngine()
        let validator = BriefValidator(service: { engine }, delay: { _ in throw CancellationError() })
        await validator.textDidChange("a").value
        #expect(await engine.validateCalls.isEmpty)
    }
}

@MainActor
@Suite struct EngineSessionTests {
    func launcher(engine: FakeEngine, locate: @escaping @Sendable (URL?) -> EngineCommand?,
                  workdirs: Recorder<URL>? = nil, failStart: Bool = false) -> EngineLauncher {
        EngineLauncher(
            locate: locate,
            makeService: { _, workdir, _ in
                workdirs?.append(workdir)
                return engine
            },
            start: { service in
                if failStart { throw BridgeError.incompatibleProtocol("2.0.0") }
                return try await service.hello()
            })
    }

    @Test func notFoundWhenNoEngine() async throws {
        let dir = try temporaryDirectory()
        let session = EngineSession(supportDirectory: dir, launcher: launcher(engine: FakeEngine(), locate: { _ in nil }))
        await session.start()
        #expect(session.state == .notFound)
        #expect(session.service == nil)
    }

    @Test func readyLoadsHelloAndPlugins() async throws {
        let dir = try temporaryDirectory()
        let engine = FakeEngine()
        let workdirs = Recorder<URL>()
        let session = EngineSession(supportDirectory: dir, launcher: launcher(
            engine: engine, locate: { _ in EngineCommand(executable: URL(fileURLWithPath: "/x/ias")) }, workdirs: workdirs))
        var readyCount = 0
        session.onReady = { _ in readyCount += 1 }
        await session.start()
        #expect(session.state == .ready(engine: "0.1.0-test", protocolVersion: "1.1.0"))
        #expect(session.plugins.map(\.id) == ["generic", "astronomy"])
        #expect(session.service != nil)
        #expect(readyCount == 1)
        #expect(workdirs.values == [dir.appendingPathComponent("studio-data", isDirectory: true)])
        var isDir: ObjCBool = false
        #expect(FileManager.default.fileExists(atPath: session.workdir.path, isDirectory: &isDir) && isDir.boolValue)

        await session.shutdown()
        #expect(session.state == .idle)
        #expect(await engine.shutdownCount == 1)
        await session.shutdown()
        #expect(await engine.shutdownCount == 1)
    }

    @Test func failedStartShutsDownAndCanRetry() async throws {
        let dir = try temporaryDirectory()
        let engine = FakeEngine()
        await engine.setListPluginsError(.timeout(method: "plugins.list"))
        let session = EngineSession(supportDirectory: dir, launcher: launcher(
            engine: engine, locate: { _ in EngineCommand(executable: URL(fileURLWithPath: "/x/ias")) }))
        await session.start()
        guard case .failed(let message) = session.state else {
            Issue.record("expected failed, got \(session.state)")
            return
        }
        #expect(message.contains("plugins.list"))
        #expect(await engine.shutdownCount == 1)
        #expect(session.service == nil)

        await engine.setListPluginsError(nil)
        await session.retry()
        #expect(session.state == .ready(engine: "0.1.0-test", protocolVersion: "1.1.0"))
    }

    @Test func incompatibleProtocolFails() async throws {
        let dir = try temporaryDirectory()
        let session = EngineSession(supportDirectory: dir, launcher: launcher(
            engine: FakeEngine(), locate: { _ in EngineCommand(executable: URL(fileURLWithPath: "/x/ias")) },
            failStart: true))
        await session.start()
        guard case .failed(let message) = session.state else {
            Issue.record("expected failed")
            return
        }
        #expect(message.contains("2.0.0"))
    }

    @Test func configuredPathIsStoredAndUsed() async throws {
        let dir = try temporaryDirectory()
        let seen = Recorder<URL?>()
        let session = EngineSession(supportDirectory: dir, launcher: launcher(engine: FakeEngine(), locate: { url in
            seen.append(url)
            return url.map { EngineCommand(executable: $0) }
        }))
        await session.start()
        #expect(session.state == .notFound)
        let chosen = dir.appendingPathComponent("my engine/bin/ias")
        try await session.setEnginePath(chosen)
        #expect(session.state == .ready(engine: "0.1.0-test", protocolVersion: "1.1.0"))
        #expect(seen.values == [nil, chosen])
        #expect(session.command?.executable == chosen)

        // A new session reads the stored path.
        let again = EngineSession(supportDirectory: dir, launcher: launcher(engine: FakeEngine(), locate: { _ in nil }))
        #expect(again.settings.enginePath == chosen.path)

        try await session.setEnginePath(nil)
        #expect(AppSettings.load(from: session.settingsURL).enginePath == nil)
    }
}
