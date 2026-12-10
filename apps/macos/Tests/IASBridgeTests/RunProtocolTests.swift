import Foundation
import Testing
@testable import IASBridge

private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try JSONDecoder().decode(type, from: Data(json.utf8))
}

@Suite struct RunProtocolDecodingTests {
    @Test func eventsOfProtocol110Decode() throws {
        let stage = try #require(RunEvent(BridgeEvent(name: "run.stage", data: try decode(JSONValue.self, """
            {"run_id":"r","stage":"tts:a","status":"computed","started":1.5,"finished":2.5,"error":null}
            """))))
        #expect(stage == .stage(RunStageEvent(runID: "r", stage: "tts:a", status: .computed, started: 1.5, finished: 2.5)))
        let job = try #require(RunEvent(BridgeEvent(name: "run.job", data: try decode(JSONValue.self, """
            {"run_id":"r","job_id":"j","kind":"render","backend":"preview_raycast","status":"running","attempts":1,
             "frames_done":6,"frames_total":14,"error":null}
            """))))
        guard case .job(let j) = job else { Issue.record("not a job"); return }
        #expect(j.framesDone == 6 && j.framesTotal == 14 && j.latestFrame == nil)
        #expect(RunEvent(BridgeEvent(name: "server.ready", data: .object([:]))) == nil)
        #expect(RunEvent(BridgeEvent(name: "run.job", data: .string("garbage"))) == nil)
    }

    @Test func version120FieldsAreOptionalAndUnknownValuesDoNotFail() throws {
        let stage = try decode(RunStageEvent.self, #"{"run_id":"r","stage":"render","status":"started","started":1,"finished":null,"error":null,"new_field":[1]}"#)
        #expect(stage.status == .started)
        let odd = try decode(RunStageEvent.self, #"{"run_id":"r","stage":"x","status":"paused"}"#)
        #expect(odd.status == .other("paused"))
        let job = try decode(RunJobEvent.self, #"{"run_id":"r","job_id":"j","status":"running","frames_done":1,"frames_total":2,"latest_frame":"/f/0001.png"}"#)
        #expect(job.latestFrame == "/f/0001.png")
        let finished = try decode(RunFinishedEvent.self, """
            {"run_id":"r","outcome":"passed","result":{"run_id":"r","passed":true,"exports":{"flat_2d":"/v.mp4"},
             "costs":{},"report":"/q.md","archive":"/exports/r-1"},"message":null,
             "issues":[{"severity":"warning","code":"c","message":"m","extra":true}],"exit_code":0}
            """)
        #expect(finished.outcome == .passed)
        #expect(finished.result?.archive == "/exports/r-1")
        #expect(finished.issues.first?.severity == "warning")
        let weird = try decode(RunFinishedEvent.self, #"{"run_id":"r","outcome":"exploded"}"#)
        #expect(weird.outcome == .other("exploded"))
        let status = try decode(RunStatus.self, #"{"run_id":"r","state":"running","active":true,"store_status":null,"stages":[],"jobs":[],"result":null,"log":"/l.txt"}"#)
        #expect(status.log == "/l.txt" && status.state == .running)
        let start = try decode(RunStartResult.self, #"{"run_id":"r","workdir":"/w","run_dir":"/w/runs/r","state":"running","paid":false,"estimate":null,"pid":5}"#)
        #expect(start.log == nil && start.paid == false && start.pid == 5)
    }

    @Test func runsListAndArchiveDecode() throws {
        let list = try decode(RunList.self, """
            {"runs":[{"run_id":"a","production_id":"p","state":"passed","started":1765300000.5,
              "finished":"2026-12-10T10:00:00+00:00","quality":"preview","backend":"preview_raycast",
              "deliveries":["flat_2d"],"exports":{"flat_2d":"/v.mp4"},"cost_eur":0.0,
              "archives":[{"path":"/exports/a-1","created":"2026-12-10T10:00:01"}]},
             {"run_id":"b","deliveries":{"flat_2d":{}}}]}
            """)
        #expect(list.runs.count == 2)
        let a = list.runs[0]
        #expect(a.state == .passed)
        #expect(a.started == Date(timeIntervalSince1970: 1765300000.5))
        #expect(a.finished != nil)
        #expect(a.archives.first?.path == "/exports/a-1")
        #expect(a.archives.first?.created != nil)
        #expect(list.runs[1].state == .unknown)
        #expect(list.runs[1].deliveries == ["flat_2d"])
        let archive = try decode(RunArchiveResult.self, #"{"run_id":"a","path":"/exports/a-2"}"#)
        #expect(archive.path == "/exports/a-2")
    }

    @Test func estimateWithoutPaidIsRejectedAndSpendIsDetected() throws {
        #expect(throws: (any Error).self) { try decode(RunEstimate.self, #"{"total_eur":0}"#) }
        let free = try decode(RunEstimate.self, """
            {"backend":"preview_raycast","paid":false,"quality":"preview","frames":235,"fps":6,"deliveries":{},
             "breakdown":{"voice":{"paid":false,"eur":0},"music":{"paid":false,"eur":0},"render":{"paid":false,"eur":0}},
             "audio_uncalibrated":false,"total_eur":0.0,"run_spent_eur":0,"month_spent_eur":1.25,
             "monthly_cap_eur":100.0,"within_caps":true}
            """)
        #expect(!free.spendsMoney)
        #expect(free.monthSpentEUR == 1.25 && free.frames == 235)
        let sneaky = try decode(RunEstimate.self, #"{"paid":false,"total_eur":0,"breakdown":{"voice":{"paid":true,"eur":0}}}"#)
        #expect(sneaky.spendsMoney)
    }

    @Test func serverErrorCodesAreTyped() {
        let e = BridgeError.server(code: "run_active", message: "busy", data: .object(["run_id": .string("x")]))
        #expect(e.serverCode == .runActive)
        #expect(e.serverData?["run_id"]?.stringValue == "x")
        #expect(BridgeError.server(code: "new_code", message: "", data: nil).serverCode == nil)
        #expect(BridgeError.closed.serverCode == nil)
    }
}

@Suite struct RunCallsOnTheWireTests {
    /// A client over a memory transport whose server announces `capabilities`.
    private func client(_ capabilities: [String]) async throws -> (BridgeClient, MemoryTransport,
                                                                    AsyncStream<Data>.AsyncIterator) {
        let transport = MemoryTransport()
        let client = BridgeClient(requestTimeout: .seconds(30), shutdownGrace: .seconds(1), exitGrace: .seconds(1)) {
            transport
        }
        var sent = transport.requests.makeAsyncIterator()
        async let hello = client.start()
        let request = try decodeRequest(await sent.next())
        let caps = capabilities.map { "\"\($0)\"" }.joined(separator: ",")
        transport.feed(#"{"id":\#(request.id),"result":{"protocol":"1.2.0","engine":"t","capabilities":[\#(caps)],"methods":[],"events":[],"pid":1}}"# + "\n")
        _ = try await hello
        return (client, transport, sent)
    }

    private func startParams(capabilities: [String]) async throws -> JSONValue? {
        let (client, transport, iterator) = try await client(capabilities)
        var sent = iterator
        let options = RunOptions(brief: URL(fileURLWithPath: "/a b/saturn.yaml"), quality: .preview,
                                 deliveries: ["flat_2d"], fps: 12, scale: 0.5, aa: 1, archive: true)
        async let started = client.startRun(options)
        let request = try decodeRequest(await sent.next())
        #expect(request.method == "run.start")
        transport.feed(#"{"id":\#(request.id),"result":{"run_id":"saturn-1","workdir":"/w","run_dir":"/w/r","state":"running","paid":false,"estimate":null,"pid":9,"log":"/w/r/run.log"}}"# + "\n")
        let result = try await started
        #expect(result.runID == "saturn-1")
        await client.shutdown()
        return request.params
    }

    @Test func archiveIsSentOnlyWhenAnnounced() async throws {
        let old = try #require(try await startParams(capabilities: ["run.progress"]))
        #expect(old == .object(["brief": .string("/a b/saturn.yaml"), "quality": .string("preview"),
                                "gpu": .string("local"), "deliveries": .array([.string("flat_2d")]),
                                "fps": .int(12), "scale": .double(0.5), "aa": .int(1)]))
        let new = try #require(try await startParams(capabilities: ["run.archive"]))
        #expect(new["archive"] == .bool(true))
        #expect(new["approval"] == nil)
        #expect(new["gpu"] == .string("local"))
    }

    @Test func version120CallsNeedTheirCapability() async throws {
        let (old, _, _) = try await client(["run.progress"])
        await #expect(throws: BridgeError.unsupported(capability: "runs.list")) {
            try await old.listRuns(productionID: nil, limit: nil)
        }
        await #expect(throws: BridgeError.unsupported(capability: "run.archive")) {
            try await old.archiveRun("x")
        }
        await old.shutdown()

        let (client, transport, iterator) = try await self.client(["runs.list", "run.archive"])
        var sent = iterator
        async let runs = client.listRuns(productionID: "saturn-lotr", limit: 5)
        let request = try decodeRequest(await sent.next())
        #expect(request.method == "runs.list")
        #expect(request.params == .object(["production_id": .string("saturn-lotr"), "limit": .int(5)]))
        transport.feed(#"{"id":\#(request.id),"result":{"runs":[{"run_id":"a","production_id":"saturn-lotr","state":"passed","archives":[]}]}}"# + "\n")
        #expect(try await runs.map(\.runID) == ["a"])
        async let archived = client.archiveRun("a")
        let archiveRequest = try decodeRequest(await sent.next())
        #expect(archiveRequest.method == "run.archive")
        #expect(archiveRequest.params == .object(["run_id": .string("a")]))
        transport.feed(#"{"id":\#(archiveRequest.id),"result":{"run_id":"a","path":"/exports/a-1"}}"# + "\n")
        #expect(try await archived.path == "/exports/a-1")
        await client.shutdown()
    }
}

@Suite struct EngineEnvironmentTests {
    @Test func pathGetsHomebrewOnceAndRunPodStaysOut() {
        let parent = ["PATH": "/usr/bin:/bin:/usr/local/bin:/usr/bin", "HOME": "/Users/x", "RUNPOD_API_KEY": "k",
                      "IAS_RUNPOD_ENDPOINT": "e", "IAS_BLENDER": "/old/blender"]
        let env = EngineEnvironment.build(from: parent, blender: URL(fileURLWithPath: "/Apps/Blender.app/Contents/MacOS/Blender"))
        #expect(env["PATH"] == "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin")
        #expect(env["RUNPOD_API_KEY"] == nil && env["IAS_RUNPOD_ENDPOINT"] == nil)
        #expect(env["IAS_BLENDER"] == "/Apps/Blender.app/Contents/MacOS/Blender")
        #expect(env["HOME"] == "/Users/x")
        let finder = EngineEnvironment.build(from: [:], blender: nil)
        #expect(finder["PATH"] == "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin")
        #expect(finder["IAS_BLENDER"] == nil)
    }

    @Test func blenderSearchOrder() throws {
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let configured = try writeScript("", named: "my blender", in: folder)
        let fromEnv = try writeScript("", named: "env blender", in: folder)
        let apps = folder.appendingPathComponent("Applications", isDirectory: true)
        let home = folder.appendingPathComponent("home", isDirectory: true)
        let inApps = apps.appendingPathComponent(BlenderLocator.bundleExecutable)
        let inHome = home.appendingPathComponent("Applications").appendingPathComponent(BlenderLocator.bundleExecutable)
        for url in [inApps, inHome] {
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            _ = try writeScript("", named: "Blender", in: url.deletingLastPathComponent())
        }
        func locate(_ c: URL?, _ env: [String: String]) -> URL? {
            BlenderLocator.locate(configured: c, environment: env, home: home, applications: apps)
        }
        #expect(locate(configured, ["IAS_BLENDER": fromEnv.path]) == configured)
        #expect(locate(folder.appendingPathComponent("gone"), ["IAS_BLENDER": fromEnv.path]) == fromEnv)
        #expect(locate(nil, [:]) == inApps)
        try FileManager.default.removeItem(at: inApps)
        #expect(locate(nil, [:]) == inHome)
        try FileManager.default.removeItem(at: inHome)
        #expect(locate(nil, [:]) == nil)
        let bundle = URL(fileURLWithPath: "/Applications/Blender.app")
        #expect(BlenderLocator.executable(forChoice: bundle).path == "/Applications/Blender.app/Contents/MacOS/Blender")
    }

    @Test func toolReportFollowsTheChildEnvironment() throws {
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let bin = folder.appendingPathComponent("bin dir", isDirectory: true)
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        let ffmpeg = try writeScript("", named: "ffmpeg", in: bin)
        #expect(ToolReport.check(environment: ["PATH": bin.path]) == ToolReport(ffmpeg: ffmpeg))
        #expect(!ToolReport.check(environment: ["PATH": bin.path]).hasFFmpeg)
        let ffprobe = try writeScript("", named: "ffprobe", in: bin)
        let blender = try writeScript("", named: "blender", in: bin)
        let all = ToolReport.check(environment: ["PATH": bin.path])
        #expect(all == ToolReport(ffmpeg: ffmpeg, ffprobe: ffprobe, blender: blender))
        #expect(all.hasFFmpeg && all.hasBlender)
        let custom = try writeScript("", named: "Blender 5", in: folder)
        #expect(ToolReport.check(environment: ["PATH": bin.path, "IAS_BLENDER": custom.path]).blender == custom)
        #expect(ToolReport.check(environment: [:]) == ToolReport())
    }
}
