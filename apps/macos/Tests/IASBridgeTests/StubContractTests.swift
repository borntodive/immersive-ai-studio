import Foundation
import Testing
@testable import IASBridge

/// The 1.3.0 wire shapes through the real `BridgeClient` and process transport, against the stub
/// engine (`Tests/Support/stub_engine.py`): scripted, offline, never spends.
@Suite(.timeLimit(.minutes(2))) struct StubContractTests {
    static let stub = repositoryRoot.appendingPathComponent("apps/macos/Tests/Support/stub_engine.py")
    static let fakeKey = "sk-FAKE-TEST-CANARY-0123456789abcdef"

    struct Fixture {
        let client: BridgeClient
        let workdir: URL
        let brief: URL
    }

    private func make(scenario: String = "paid_ok", protocolVersion: String = "1.3.0", key: Bool = true,
                      briefText: String = "id: saturn-lotr\nname: Saturno\n", settleSeconds: Double = 0,
                      graces: (shutdown: Duration, paid: Duration)? = nil) throws -> Fixture {
        let folder = try makeTemporaryFolder()
        let brief = folder.appendingPathComponent("saturn.yaml")
        try Data(briefText.utf8).write(to: brief)
        var env = EngineLocator.childEnvironment(from: ProcessInfo.processInfo.environment)
        env["IAS_STUB_SCENARIO"] = scenario
        env["IAS_STUB_PROTOCOL"] = protocolVersion
        env["IAS_STUB_STEP_S"] = "0.02"
        env["IAS_STUB_SETTLE_S"] = String(settleSeconds)
        if key {
            env["RUNPOD_API_KEY"] = Self.fakeKey
            env["IAS_RUNPOD_ENDPOINT"] = "ep-render"
            env["IAS_RUNPOD_AUDIO_ENDPOINT"] = "ep-audio"
        }
        let workdir = folder.appendingPathComponent("studio data", isDirectory: true)
        let client: BridgeClient
        if let graces {
            client = BridgeClient(command: EngineCommand(executable: Self.stub), workdir: workdir, environment: env,
                                  parentEnvironment: [:], requestTimeout: .seconds(30), shutdownGrace: graces.shutdown,
                                  paidShutdownGrace: graces.paid)
        } else {
            client = BridgeClient(command: EngineCommand(executable: Self.stub), workdir: workdir, environment: env)
        }
        return Fixture(client: client, workdir: workdir, brief: brief)
    }

    /// Requests recorded by the stub, as JSON objects.
    private func recorded(_ workdir: URL, method: String) throws -> [[String: Any]] {
        let text = try String(contentsOf: workdir.appendingPathComponent("stub-requests.jsonl"), encoding: .utf8)
        return text.split(separator: "\n").compactMap {
            try? JSONSerialization.jsonObject(with: Data($0.utf8)) as? [String: Any]
        }.filter { $0["method"] as? String == method }
    }

    private func finished(_ client: BridgeClient, _ runID: String) async -> RunFinishedEvent? {
        for await event in client.events {
            if case .finished(let e)? = RunEvent(event), e.runID == runID { return e }
        }
        return nil
    }

    @Test func paidEstimateApprovalAndRun() async throws {
        let f = try make()
        let hello = try await f.client.start()
        #expect(hello.protocolVersion == "1.3.0")
        #expect(Set(hello.capabilities).isSuperset(of: [BridgeCapability.runAudio, BridgeCapability.ledgerOwner,
                                                        BridgeCapability.runpodStatus, BridgeCapability.runBlockedEarly,
                                                        BridgeCapability.renderRunPod, BridgeCapability.audioRunPod]))
        let options = RunOptions(brief: f.brief, quality: .draft, gpu: .runpod, audio: .runpod, monthlyCap: 80)
        let estimate = try await f.client.estimate(options)
        #expect(estimate.paid && estimate.audioUncalibrated && estimate.withinCaps == true)
        #expect(estimate.voice == EstimateComponent(paid: true, eur: 0.0123, provider: "runpod.qwen3_tts",
                                                    gpuSeconds: 24.6, calibrated: false))
        #expect(estimate.render?.gpuSeconds == 840)
        #expect(estimate.totalEUR == 0.4779)
        #expect(estimate.runSpentEUR == 0)
        #expect(estimate.monthlyCapEUR == 80)

        let spend = try await f.client.spendMonth(monthlyCap: 80)
        #expect(spend.billingOK && spend.runpodUSD == 2.25 && spend.ledgerEUR == 1.5 && spend.remainingEUR == 76.25)

        let status = try await f.client.runpodStatus()
        #expect(status.key)
        #expect(status.render?.health?.status == "ok" && status.render?.fresh == nil)
        #expect(status.audio?.fresh == true)

        // Without an approval the engine refuses (nothing spent).
        let refused = await #expect(throws: BridgeError.self) { try await f.client.startRun(options) }
        #expect(refused?.serverCode == .approvalRequired)

        let started = try await f.client.startRun(options, approval: RunApproval(approvedTotalEUR: estimate.totalEUR))
        #expect(started.paid)
        let end = await finished(f.client, started.runID)
        #expect(end?.outcome == .passed)
        #expect(end?.remote == nil)

        // The exact wire JSON of the paid calls.
        let estimates = try recorded(f.workdir, method: "estimate")
        let est = try #require(estimates.first?["params"] as? [String: Any])
        #expect(est["gpu"] as? String == "runpod" && est["audio"] as? String == "runpod")
        #expect(est["monthly_cap"] as? Double == 80 && est["approval"] == nil)
        let starts = try recorded(f.workdir, method: "run.start")
        #expect(starts.count == 2)
        #expect((starts[0]["params"] as? [String: Any])?["approval"] == nil)
        let approval = (starts[1]["params"] as? [String: Any])?["approval"] as? [String: Any]
        #expect(approval?["approved_total_eur"] as? Double == 0.4779)
        #expect(try recorded(f.workdir, method: "runpod.status").first?["params"] as? [String: Any] != nil)
        await f.client.shutdown()
    }

    @Test func blockedEarlyAndBudgetErrors() async throws {
        for (scenario, code) in [("not_configured", ServerErrorCode.notConfigured), ("over_budget", .overBudget),
                                 ("billing_unavailable", .billingUnavailable),
                                 ("approval_exceeded", .approvalExceeded)] {
            let f = try make(scenario: scenario)
            let options = RunOptions(brief: f.brief, quality: .draft, gpu: .runpod, audio: .local)
            let estimate = try await f.client.estimate(options)
            let error = await #expect(throws: BridgeError.self) {
                try await f.client.startRun(options, approval: RunApproval(approvedTotalEUR: estimate.totalEUR))
            }
            #expect(error?.serverCode == code, "\(scenario)")
            await f.client.shutdown()
        }
        let f = try make()
        let cinematic = RunOptions(brief: f.brief, quality: .cinematic, gpu: .runpod, audio: .local)
        let error = await #expect(throws: BridgeError.self) {
            try await f.client.startRun(cinematic, approval: RunApproval(approvedTotalEUR: 0.42))
        }
        #expect(error?.serverCode == .briefNotApproved)
        await f.client.shutdown()
    }

    @Test func paidCancelReportsTheRemoteOutcome() async throws {
        let f = try make(scenario: "cancel")
        let options = RunOptions(brief: f.brief, quality: .draft, gpu: .runpod, audio: .runpod)
        let estimate = try await f.client.estimate(options)
        let started = try await f.client.startRun(options, approval: RunApproval(approvedTotalEUR: estimate.totalEUR))
        let cancel = try await f.client.cancelRun(started.runID)
        #expect(cancel.cancelled)
        let end = try #require(await finished(f.client, started.runID))
        #expect(end.outcome == .cancelled)
        let remote = try #require(end.remote)
        #expect(remote.cancelled == [.init(kind: "render", remoteID: "stub-job-1", status: "CANCELLED", billedMS: 12000,
                                           costEUR: 0.006)])
        #expect(remote.notCancelled.first?.remoteID == "stub-job-2")
        #expect(remote.settledEUR == 0.006)
        await f.client.shutdown()
    }

    @Test func freeRunWithKeySendsLocalAudioAndNoApproval() async throws {
        let f = try make()
        let options = RunOptions(brief: f.brief, quality: .preview, gpu: .local, audio: .local)
        let estimate = try await f.client.estimate(options)
        #expect(!estimate.spendsMoney)
        let started = try await f.client.startRun(options)
        #expect(!started.paid)
        #expect(await finished(f.client, started.runID)?.outcome == .passed)
        let start = try #require(try recorded(f.workdir, method: "run.start").first?["params"] as? [String: Any])
        #expect(start["gpu"] as? String == "local" && start["audio"] as? String == "local" && start["approval"] == nil)
        await f.client.shutdown()
    }

    /// True when the stub wrote its exit record: it ended by itself (status 0), not by SIGTERM/SIGKILL.
    private func exitedByItself(_ workdir: URL) throws -> Bool {
        let text = try String(contentsOf: workdir.appendingPathComponent("stub-requests.jsonl"), encoding: .utf8)
        return text.split(separator: "\n").contains { $0.contains("\"exit\": true") }
    }

    /// Starts a long paid run, collects its run.finished, shuts the client down and says whether the
    /// stub settled and exited by itself.
    private func shutDownDuringPaidRun(paidGrace: Duration) async throws -> (exited: Bool, finished: RunFinishedEvent?) {
        // A 1.5 s remote settle after the cancel, far longer than the 0.3 s ordinary grace.
        let f = try make(scenario: "cancel", settleSeconds: 1.5, graces: (shutdown: .milliseconds(300), paid: paidGrace))
        let options = RunOptions(brief: f.brief, quality: .draft, gpu: .runpod, audio: .runpod)
        let estimate = try await f.client.estimate(options)
        let started = try await f.client.startRun(options, approval: RunApproval(approvedTotalEUR: estimate.totalEUR))
        let client = f.client
        let runID = started.runID
        let collector = Task { () -> RunFinishedEvent? in
            for await event in client.events {
                if case .finished(let e)? = RunEvent(event), e.runID == runID { return e }
            }
            return nil
        }
        await f.client.shutdown()
        return (try exitedByItself(f.workdir), await collector.value)
    }

    @Test func shutdownNeverStopsAServerSettlingAPaidRun() async throws {
        let (exited, finished) = try await shutDownDuringPaidRun(paidGrace: .seconds(20))
        #expect(exited)  // not SIGTERMed: the server finished settling and exited with 0
        #expect(finished?.outcome == .cancelled)
        #expect(finished?.remote?.settledEUR == 0.006)
    }

    @Test func withoutThePaidGraceTheSameServerIsStopped() async throws {
        // Control: proves the check above can fail (the ordinary grace stops the settling server).
        let (exited, finished) = try await shutDownDuringPaidRun(paidGrace: .milliseconds(300))
        #expect(!exited)
        #expect(finished == nil)
    }

    @Test func engine120GetsNoAudioParameterAndHasNoStatus() async throws {
        let f = try make(protocolVersion: "1.2.0", key: false)
        let hello = try await f.client.start()
        #expect(!hello.capabilities.contains(BridgeCapability.runAudio))
        let estimate = try await f.client.estimate(RunOptions(brief: f.brief))  // `audio` would be refused
        #expect(!estimate.paid)
        await #expect(throws: BridgeError.unsupported(capability: BridgeCapability.runpodStatus)) {
            try await f.client.runpodStatus()
        }
        let spend = try await f.client.spendMonth()
        #expect(spend.runpodStatus == "no_key" && !spend.billingOK)
        let est = try #require(try recorded(f.workdir, method: "estimate").first?["params"] as? [String: Any])
        #expect(est["audio"] == nil)
        await f.client.shutdown()
    }
}
