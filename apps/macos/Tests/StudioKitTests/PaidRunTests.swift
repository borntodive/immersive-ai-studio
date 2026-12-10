import Foundation
import IASBridge
import Testing
@testable import StudioKit

/// Mutable engine facts read by the center through closures (capabilities, launch, file digest).
@MainActor
final class PaidKnobs {
    var capabilities: Set<String> = PaidKnobs.full
    var generation = 1
    var ready = true
    var digest: String? = "digest-1"
    var tools = ToolReport(ffmpeg: URL(fileURLWithPath: "/bin/ffmpeg"), ffprobe: URL(fileURLWithPath: "/bin/ffprobe"))

    static let full: Set<String> = [BridgeCapability.runAudio, BridgeCapability.ledgerOwner, BridgeCapability.renderRunPod,
                                    BridgeCapability.audioRunPod, BridgeCapability.spendRunPodBilling,
                                    BridgeCapability.runpodStatus, BridgeCapability.runLog]
}

@MainActor
struct PaidHarness {
    let engine = FakeRenderEngine()
    let knobs = PaidKnobs()
    let awake = AwakeRecorder()
    let project = UUID()

    static let paidEstimate = RunEstimate(
        paid: true, totalEUR: 0.4779, backend: "runpod", quality: "draft", frames: 48, fps: 12,
        monthSpentEUR: 1.5, monthlyCapEUR: 100, withinCaps: true,
        voice: EstimateComponent(paid: true, eur: 0.0123, gpuSeconds: 24.6, calibrated: false),
        music: EstimateComponent(paid: true, eur: 0.0456, gpuSeconds: 91.2, calibrated: false),
        render: EstimateComponent(paid: true, eur: 0.42, backend: "runpod", gpuSeconds: 840),
        audioUncalibrated: true, runSpentEUR: 0)
    static let okSpend = MonthSpend(month: "2026-12", totalEUR: 3.75, monthlyCapEUR: 100, remainingEUR: 96.25,
                                    ledgerEUR: 1.5, runpodUSD: 2.25, runpodStatus: "ok")

    func brief(digest: String? = "digest-1", approved: Bool = false, unsaved: Bool = false,
               validation: BriefReadiness.Validation = .valid) -> BriefReadiness {
        BriefReadiness(url: URL(fileURLWithPath: "/briefs/saturn.yaml"), productionID: "saturn-lotr",
                       hasUnsavedChanges: unsaved, validation: validation, deliveries: ["flat_2d"],
                       contentDigest: digest, approvedInBrief: approved)
    }

    func makeCenter() async -> RenderCenter {
        await engine.set(estimate: .success(Self.paidEstimate))
        await engine.set(spend: .success(Self.okSpend))
        await engine.set(start: .success(RunStartResult(runID: "saturn-paid-1", paid: true)))
        let engine = self.engine
        let knobs = self.knobs
        let center = RenderCenter(
            access: EngineAccess(service: { knobs.ready ? engine : nil }, capabilities: { knobs.capabilities },
                                 tools: { knobs.tools }, monthlyCap: { 100 }, engineGeneration: { knobs.generation }),
            keepAwake: awake.keepAwake, now: { Date() },
            delay: { _ in try await Task.sleep(for: .seconds(3600)) })
        center.productionIDOf = { _ in "saturn-lotr" }
        center.briefDigest = { _ in knobs.digest }
        center.hub.attach(engine.events)
        return center
    }

    /// A session with RunPod chosen for render and audio and a fresh quote.
    func quotedSession(_ center: RenderCenter, quality: RunQuality = .draft) async -> RenderSession {
        let session = center.session(for: project)
        session.settings.setGPU(.runpod)
        session.settings.audio = .runpod
        session.settings.setQuality(quality)
        await session.prepareQuote(brief(approved: quality == .cinematic))?.value
        return session
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1))) struct PaidApprovalTests {
    @Test func oneClickSendsExactlyOneStartWithTheTotalShown() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        let session = await h.quotedSession(center)
        let quote = try #require(session.quote)
        #expect(session.approvalBlockers(h.brief()).isEmpty)
        #expect(quote.approvedTotalEUR == 0.4779)
        #expect(quote.spend == PaidHarness.okSpend)
        #expect(await h.engine.spendCaps == [100])

        await session.approveAndSpend(h.brief())
        #expect(session.phase == .running)
        #expect(session.isPaidRun)
        #expect(await h.engine.startApprovals == [RunApproval(approvedTotalEUR: 0.4779)])
        let options = try #require(await h.engine.startOptions.first)
        #expect(options.gpu == .runpod && options.audio == .runpod && options.monthlyCap == 100)
        #expect(options == quote.options)

        // The quote is consumed: a second click (or a retry) sends nothing.
        #expect(session.quote == nil)
        await session.approveAndSpend(h.brief())
        #expect(await h.engine.calls.filter { $0 == "run.start" }.count == 1)

        // The wire form carries exactly the total shown.
        guard case .object(let p) = options.startParams(capabilities: PaidKnobs.full,
                                                        approval: RunApproval(approvedTotalEUR: quote.approvedTotalEUR)),
              case .object(let approval)? = p["approval"] else {
            Issue.record("no approval object")
            return
        }
        #expect(approval == ["approved_total_eur": .double(0.4779)])
        #expect(p["gpu"] == .string("runpod") && p["audio"] == .string("runpod"))
        #expect(p["monthly_cap"] == .double(100))
    }

    @Test func doubleClickStartsOnce() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        let session = await h.quotedSession(center)
        async let a: Void = session.approveAndSpend(h.brief())
        async let b: Void = session.approveAndSpend(h.brief())
        _ = await (a, b)
        #expect(await h.engine.startApprovals.count == 1)
    }

    @Test func anyChangeInvalidatesTheApproval() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        let changes: [(String, @MainActor (RenderSession, PaidKnobs) -> Void)] = [
            ("deliveries", { s, _ in s.settings.deliveries.append("vr360") }),
            ("fps", { s, _ in s.settings.fps = 24 }),
            ("scale", { s, _ in s.settings.scale = 0.75 }),
            ("audio", { s, _ in s.settings.audio = .local }),
            ("quality", { s, _ in s.settings.setQuality(.cinematic) }),
            ("gpu", { s, _ in s.settings.setGPU(.local) }),
            ("brief content", { _, k in k.digest = "digest-2" }),
            ("engine restart", { _, k in k.generation += 1 }),
        ]
        for (name, change) in changes {
            h.knobs.digest = "digest-1"
            let session = await h.quotedSession(center)
            #expect(session.quote != nil, "\(name)")
            change(session, h.knobs)
            let brief = h.brief(digest: h.knobs.digest)
            let blockers = session.approvalBlockers(brief)
            #expect(blockers.contains(.estimateStale) || blockers.contains(.nothingPaid), "\(name): \(blockers)")
            await session.approveAndSpend(brief)
            #expect(await h.engine.startApprovals.isEmpty, "\(name)")
            session.discardQuote()
        }
    }

    @Test func briefChangedOnDiskAtClickTimeSendsNothing() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        let session = await h.quotedSession(center)
        // The view still has the old digest; the file on disk changed just before the click.
        h.knobs.digest = "digest-2"
        await session.approveAndSpend(h.brief(digest: "digest-1"))
        #expect(session.phase == .failed(.approvalStale))
        #expect(await h.engine.startApprovals.isEmpty)
        #expect(session.quote == nil)
    }

    @Test func briefChangedDuringTheEstimateGivesNoQuote() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        let session = center.session(for: h.project)
        session.settings.setGPU(.runpod)
        await h.engine.set(estimate: .success(PaidHarness.paidEstimate))
        let task = session.prepareQuote(h.brief())
        h.knobs.digest = "digest-2"  // read again when the estimate returns
        await task?.value
        #expect(session.quote == nil)
    }

    @Test func failureNeedsANewEstimateAndANewClick() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        let session = await h.quotedSession(center)
        var fresh = PaidHarness.paidEstimate
        fresh.totalEUR = 1.5
        await h.engine.set(start: .failure(.server(code: "approval_exceeded", message: "fresh estimate higher",
                                                   data: .object(["approved_total_eur": .double(0.4779),
                                                                  "estimate": .object(["total_eur": .double(1.5)])]))))
        await session.approveAndSpend(h.brief())
        #expect(session.phase == .failed(.approvalExceeded(newTotalEUR: 1.5)))
        #expect(session.quote == nil)
        #expect(center.activeRun == nil)
        await session.approveAndSpend(h.brief())
        #expect(await h.engine.startApprovals.count == 1)  // no automatic retry, no retry without a quote
        // A new estimate and a new click send the new total.
        await h.engine.set(estimate: .success(fresh))
        await h.engine.set(start: .success(RunStartResult(runID: "saturn-paid-2", paid: true)))
        await session.prepareQuote(h.brief())?.value
        await session.approveAndSpend(h.brief())
        #expect(await h.engine.startApprovals.map { $0?.approvedTotalEUR } == [0.4779, 1.5])
    }

    @Test func cancelledPaidRunShowsTheRemoteOutcomeAndNeedsANewApproval() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        let session = await h.quotedSession(center)
        await session.approveAndSpend(h.brief())
        #expect(center.hasActivePaidRun)
        await session.cancel()
        h.engine.emit("run.finished", .object([
            "run_id": .string("saturn-paid-1"), "outcome": .string("cancelled"), "result": .null,
            "message": .string("run cancelled"), "issues": .array([]), "exit_code": .null,
            "remote": .object([
                "cancelled": .array([.object(["kind": .string("render"), "remote_id": .string("job-1"),
                                              "status": .string("CANCELLED"), "billed_ms": .int(12000),
                                              "cost_eur": .double(0.006)])]),
                "not_cancelled": .array([]), "settled_eur": .double(0.006)]),
        ]))
        await waitUntil { session.phase == .finished(.cancelled) }
        let remote = try #require(session.remoteOutcome)
        #expect(remote.cancelled.first?.remoteID == "job-1")
        #expect(remote.settledEUR == 0.006)
        #expect(!center.hasActivePaidRun)
        #expect(session.approvalBlockers(h.brief()).contains(.noEstimate))
        await session.approveAndSpend(h.brief())
        #expect(await h.engine.startApprovals.count == 1)
    }

    @Test func approvalNeverTouchesTheBrief() async throws {
        let dir = try temporaryDirectory()
        let url = dir.appendingPathComponent("saturn.yaml")
        let text = "id: saturn-lotr\nname: Saturno\n"
        try Data(text.utf8).write(to: url)
        let h = PaidHarness()
        let center = await h.makeCenter()
        center.briefDigest = { BriefFacts.digest(of: $0) }
        let digest = try #require(BriefFacts.digest(of: url))
        let brief = BriefReadiness(url: url, productionID: "saturn-lotr", validation: .valid,
                                   contentDigest: digest, approvedInBrief: BriefFacts.isApproved(text: text))
        let session = center.session(for: h.project)
        session.settings.setGPU(.runpod)
        session.settings.setQuality(.cinematic)
        await session.prepareQuote(brief)?.value
        #expect(session.approvalBlockers(brief) == [.cinematicNotApproved])
        await session.approveAndSpend(brief)
        #expect(await h.engine.startApprovals.isEmpty)
        #expect(try String(contentsOf: url, encoding: .utf8) == text)
    }

    @Test func briefApprovalIsReadFromTheTopLevelKeyOnly() {
        #expect(BriefFacts.isApproved(text: "id: x\napproval: approved\n"))
        #expect(!BriefFacts.isApproved(text: "id: x\napproval: draft\n"))
        #expect(!BriefFacts.isApproved(text: "id: x\nnotes:\n  approval: approved\n"))
        #expect(!BriefFacts.isApproved(text: "id: x\n# approval: approved\n"))
        #expect(!BriefFacts.isApproved(text: "::: not yaml"))
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1))) struct ApprovalBlockerTests {
    /// Blockers of a session with a fresh quote after `prepare`, with `brief`.
    private func blockers(_ h: PaidHarness, brief: BriefReadiness? = nil,
                          prepare: @MainActor (RenderSession, PaidKnobs) async -> Void = { _, _ in }) async
        -> [ApprovalBlocker] {
        let center = await h.makeCenter()
        let session = await h.quotedSession(center)
        await prepare(session, h.knobs)
        return session.approvalBlockers(brief ?? h.brief())
    }

    @Test func eachReasonIsReported() async throws {
        #expect(try await blockers(PaidHarness()).isEmpty)
        // Engine 1.2.0: no run.audio.
        var h = PaidHarness()
        #expect(await blockers(h, prepare: { _, k in k.capabilities = [BridgeCapability.runLog] }).contains(.engineTooOld))
        h = PaidHarness()
        #expect(await blockers(h, prepare: { _, k in k.capabilities.remove(BridgeCapability.ledgerOwner) })
            .contains(.engineTooOld))
        h = PaidHarness()
        #expect(await blockers(h, prepare: { _, k in k.capabilities.remove(BridgeCapability.renderRunPod) })
            .contains(.renderNotConfigured))
        h = PaidHarness()
        #expect(await blockers(h, prepare: { _, k in k.capabilities.remove(BridgeCapability.audioRunPod) })
            .contains(.audioNotConfigured))
        h = PaidHarness()
        #expect(await blockers(h, prepare: { _, k in k.ready = false }).contains(.engineNotReady))
        h = PaidHarness()
        #expect(await blockers(h, prepare: { s, _ in s.settings.setGPU(.local); s.settings.audio = .local })
            .contains(.nothingPaid))
        h = PaidHarness()
        #expect(await blockers(h, brief: h.brief(unsaved: true)).contains(.briefUnsaved))
        h = PaidHarness()
        #expect(await blockers(h, brief: h.brief(validation: .invalid(errors: 2))).contains(.briefInvalid))
        h = PaidHarness()
        #expect(await blockers(h, brief: h.brief(validation: .unknown)).contains(.briefNotValidated))
        h = PaidHarness()
        #expect(await blockers(h, prepare: { _, k in k.tools = ToolReport() }).contains(.ffmpegMissing))
        h = PaidHarness()
        #expect(await blockers(h, prepare: { s, _ in s.settings.deliveries = [] }).contains(.noDeliveries))
    }

    @Test func cinematicNeedsTheBriefApproval() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        let session = await h.quotedSession(center, quality: .cinematic)
        #expect(session.approvalBlockers(h.brief(approved: false)).contains(.cinematicNotApproved))
        #expect(session.approvalBlockers(h.brief(approved: true)).isEmpty)
    }

    @Test func noEstimateAndRunActive() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        let session = center.session(for: h.project)
        session.settings.setGPU(.runpod)
        #expect(session.approvalBlockers(h.brief()).contains(.noEstimate))
        await session.prepareQuote(h.brief())?.value
        center.claim(UUID(), runID: "other")
        #expect(session.approvalBlockers(h.brief()).contains(.runActive))
    }

    @Test func capsBillingAndRemaining() async throws {
        var over = PaidHarness.paidEstimate
        over.withinCaps = false
        var h = PaidHarness()
        var center = await h.makeCenter()
        await h.engine.set(estimate: .success(over))
        var session = await h.quotedSession(center)
        #expect(session.approvalBlockers(h.brief()).contains(.overCaps))

        for status in ["no_key", "error"] {
            h = PaidHarness()
            center = await h.makeCenter()
            await h.engine.set(spend: .success(MonthSpend(month: "2026-12", totalEUR: 1.5, monthlyCapEUR: 100,
                                                          remainingEUR: 98.5, runpodStatus: status)))
            session = await h.quotedSession(center)
            #expect(session.approvalBlockers(h.brief()).contains(.billingUnavailable(status: status)))
        }

        h = PaidHarness()
        center = await h.makeCenter()
        await h.engine.set(spend: .failure(.timeout(method: "spend.month")))
        session = await h.quotedSession(center)
        #expect(session.approvalBlockers(h.brief()).contains(.billingUnavailable(status: nil)))

        h = PaidHarness()
        center = await h.makeCenter()
        await h.engine.set(spend: .success(MonthSpend(month: "2026-12", totalEUR: 99.8, monthlyCapEUR: 100,
                                                      remainingEUR: 0.2, runpodStatus: "ok")))
        session = await h.quotedSession(center)
        #expect(session.approvalBlockers(h.brief()) == [.overMonthlyRemaining])
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1))) struct FreeRunWithKeyTests {
    @Test func freeRunStaysLocalWithoutApprovalEvenWithRunPodConfigured() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        await h.engine.set(estimate: .success(RunEstimate(frames: 10, fps: 12)))
        await h.engine.set(start: .success(RunStartResult(runID: "saturn-free")))
        let session = center.session(for: h.project)
        #expect(session.canStart(h.brief()))
        await session.start(h.brief())
        #expect(session.phase == .running)
        #expect(!session.isPaidRun)
        #expect(await h.engine.startApprovals == [nil])
        let options = try #require(await h.engine.startOptions.first)
        guard case .object(let p) = options.startParams(capabilities: PaidKnobs.full) else {
            Issue.record("not an object")
            return
        }
        #expect(p["gpu"] == .string("local"))
        #expect(p["audio"] == .string("local"))
        #expect(p["approval"] == nil)
    }

    @Test func freeStartIsOffWhenAPaidChoiceIsMade() async throws {
        let h = PaidHarness()
        let center = await h.makeCenter()
        let session = center.session(for: h.project)
        session.settings.audio = .runpod
        #expect(!session.canStart(h.brief()))
        await session.start(h.brief())
        #expect(await h.engine.calls.isEmpty)
    }

    @Test func settingsKeepQualityAndDestinationConsistent() {
        var s = RenderSettings()
        s.setQuality(.cinematic)
        #expect(s.gpu == .runpod)
        s.setGPU(.local)
        #expect(s.quality == .draft)
        s.setQuality(.preview)
        s.setGPU(.runpod)
        #expect(s.quality == .draft)
        s.setQuality(.preview)
        #expect(s.gpu == .local)
    }

    @Test func olderEngineGetsNoAudioParameter() {
        let o = RunOptions(brief: URL(fileURLWithPath: "/b.yaml"), gpu: .local, audio: .local, monthlyCap: 80)
        guard case .object(let old) = o.estimateParams(capabilities: [BridgeCapability.runLog]),
              case .object(let new) = o.estimateParams(capabilities: [BridgeCapability.runAudio]) else {
            Issue.record("not an object")
            return
        }
        #expect(old["audio"] == nil && old["gpu"] == .string("local"))
        #expect(new["audio"] == .string("local"))
        #expect(old["monthly_cap"] == .double(80))
    }
}

@Suite struct ErrorMappingTests {
    static let strings: [String: String] = {
        let url = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Sources/ImmersiveAIStudio/Resources/it.lproj/Localizable.strings")
        return (NSDictionary(contentsOf: url) as? [String: String]) ?? [:]
    }()

    private func error(_ code: String, data: JSONValue? = nil) -> BridgeError {
        .server(code: code, message: "\(code) message", data: data)
    }

    @Test func notConfiguredNamesTheMissingSettings() {
        // The real engine's data (serve/server.py): variables per component, names only.
        let data: JSONValue = .object([
            "components": .array([.string("music"), .string("render"), .string("voice")]),
            "missing": .object([
                "render": .array([.string("RUNPOD_API_KEY"), .string("IAS_RUNPOD_ENDPOINT")]),
                "voice": .array([.string("RUNPOD_API_KEY"), .string("IAS_RUNPOD_AUDIO_ENDPOINT")]),
                "music": .array([.string("RUNPOD_API_KEY"), .string("IAS_RUNPOD_AUDIO_ENDPOINT")]),
            ]),
        ])
        let failure = RenderFailure.from(error("not_configured", data: data), paid: true)
        guard case .notConfigured(let missing, _) = failure else {
            Issue.record("not mapped to notConfigured: \(failure)")
            return
        }
        #expect(missing == ["RUNPOD_API_KEY", "IAS_RUNPOD_ENDPOINT", "IAS_RUNPOD_AUDIO_ENDPOINT"])
        #expect(missing.compactMap(RunPodVariables.settingKey).compactMap { Self.strings[$0] }
                == ["Chiave API", "Endpoint render", "Endpoint audio"])
        #expect(Self.strings["render.failure.notConfigured.missing %@"]?.contains("%@") == true)

        // A variable the app does not know is kept (shown as is), after the known ones.
        let future: JSONValue = .object(["missing": .object(["render": .array([.string("IAS_RUNPOD_REGION"),
                                                                                .string("RUNPOD_API_KEY")])])])
        #expect(RunPodVariables.missing(in: future) == ["RUNPOD_API_KEY", "IAS_RUNPOD_REGION"])
        #expect(RunPodVariables.settingKey("IAS_RUNPOD_REGION") == nil)
        // Without data (an older engine): the generic message.
        #expect(RunPodVariables.missing(in: nil).isEmpty)

        // runpod.status health.error of an endpoint that is not configured.
        #expect(RunPodVariables.missing(inHealthError: "missing RUNPOD_API_KEY, IAS_RUNPOD_AUDIO_ENDPOINT")
                == ["RUNPOD_API_KEY", "IAS_RUNPOD_AUDIO_ENDPOINT"])
        #expect(RunPodVariables.missing(inHealthError: "HTTPError: 503").isEmpty)
        #expect(Self.strings["settings.runpod.health.missing %@"] != nil)
    }

    @Test func everyCodeHasItsOwnItalianMessage() {
        let cases: [(String, Bool, RenderFailure)] = [
            ("not_configured", true, .notConfigured(missing: [], detail: "not_configured: not_configured message")),
            ("brief_not_approved", true, .briefNotApproved),
            ("approval_required", true, .approvalRequired),
            ("approval_exceeded", true, .approvalExceeded(newTotalEUR: nil)),
            ("over_budget", true, .overBudget),
            ("billing_unavailable", true, .billingUnavailable("billing_unavailable: billing_unavailable message")),
            ("brief_invalid", true, .briefInvalid("brief_invalid: brief_invalid message")),
            ("run_active", false, .runActive(runID: nil)),
            ("approval_required", false, .paidRefused),
            ("over_budget", false, .paidRefused),
            ("internal_error", true, .bridge("internal_error: internal_error message")),
        ]
        var keys = Set<String>()
        for (code, paid, expected) in cases {
            let failure = RenderFailure.from(error(code), paid: paid)
            #expect(failure == expected, "\(code)")
            let key = failure.messageKey
            let text = Self.strings[key] ?? Self.strings[key + " %@"]
            #expect(text?.isEmpty == false, "missing Italian text for \(key)")
            if paid, code != "internal_error" { keys.insert(key) }
        }
        #expect(keys.count == 7)  // one distinct message per paid-run code
        #expect(RenderFailure.from(error("approval_exceeded", data: .object(["estimate": .object(["total_eur": .double(2.5)])])),
                                   paid: true) == .approvalExceeded(newTotalEUR: 2.5))
        #expect(Self.strings[RenderFailure.approvalStale.messageKey] != nil)
        #expect(Self.strings[RenderFailure.engineEnded.messageKey] != nil)
    }
}
