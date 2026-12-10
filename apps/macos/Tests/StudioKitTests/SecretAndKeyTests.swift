import Foundation
import IASBridge
import Testing
@testable import StudioKit

/// An obviously fake key: never a real credential.
let fakeKey = "sk-FAKE-TEST-CANARY-0123456789abcdef"

/// The stub engine (`Tests/Support/stub_engine.py`): speaks the bridge protocol, never spends.
let stubEngine = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent().deletingLastPathComponent()
    .appendingPathComponent("Support/stub_engine.py")

/// Lines of `<workdir>/stub-requests.jsonl` written by the stub.
func stubRecords(_ workdir: URL) -> [[String: Any]] {
    guard let text = try? String(contentsOf: workdir.appendingPathComponent("stub-requests.jsonl"), encoding: .utf8)
    else { return [] }
    return text.split(separator: "\n").compactMap {
        try? JSONSerialization.jsonObject(with: Data($0.utf8)) as? [String: Any]
    }
}

/// The real launcher pointed at the stub, with an extra parent environment.
func stubLauncher(_ extra: [String: String]) -> EngineLauncher {
    var launcher = EngineLauncher.live
    launcher.locate = { _ in EngineCommand(executable: stubEngine) }
    let parent = ProcessInfo.processInfo.environment.merging(extra) { _, new in new }
    launcher.parentEnvironment = { parent }
    return launcher
}

/// A fake engine announcing given capabilities.
actor CapsEngine: EngineService {
    let capabilities: [String]
    init(_ capabilities: [String]) { self.capabilities = capabilities }
    func hello() async throws -> HelloResult {
        HelloResult(protocolVersion: "1.3.0", engine: "caps", capabilities: capabilities)
    }
    func listPlugins() async throws -> [PluginInfo] { [] }
    func validateBrief(text: String, plugins: [String]?) async throws -> BriefValidation { BriefValidation(valid: true) }
    func shutdown() async {}
}

@Suite struct SecretStoreTests {
    @Test func supportDirOverrideSelectsTheFileStoreNeverTheKeychain() throws {
        let dir = try temporaryDirectory()
        let store = RunPodSecret.store(environment: [StudioPaths.overrideVariable: dir.path])
        let file = try #require(store as? FileSecretStore)
        #expect(file.url.deletingLastPathComponent().standardizedFileURL == dir.standardizedFileURL)
        // Without the override the app uses the Keychain item (only constructed here, never read).
        let keychain = try #require(RunPodSecret.store(environment: [:]) as? KeychainSecretStore)
        #expect(keychain.service == "studio.immersive.ai.mac" && keychain.account == "RUNPOD_API_KEY")
    }

    @Test func fileStoreKeepsMode0600AndReplacesAndDeletes() throws {
        let dir = try temporaryDirectory()
        let store = FileSecretStore(directory: dir)
        #expect(try store.read() == nil)
        #expect(!store.isSet)
        try store.write(fakeKey)
        #expect(try store.read() == fakeKey)
        let mode = try FileManager.default.attributesOfItem(atPath: store.url.path)[.posixPermissions] as? Int
        #expect(mode == 0o600)
        try store.write(fakeKey + "-2")
        #expect(try store.read() == fakeKey + "-2")
        #expect(try FileManager.default.attributesOfItem(atPath: store.url.path)[.posixPermissions] as? Int == 0o600)
        try store.delete()
        #expect(try store.read() == nil)
        try store.delete()  // idempotent
        #expect(throws: SecretStoreError.empty) { try store.write("") }
        #expect(!String(describing: store).contains(fakeKey))
    }

    @Test func inMemoryStoreNeverPrintsItsValue() throws {
        let store = InMemorySecretStore(fakeKey)
        #expect(!String(describing: store).contains(fakeKey))
        #expect(try store.read() == fakeKey)
    }

    @Test func settingsCarryRunPodValuesButNeverTheKey() throws {
        let dir = try temporaryDirectory()
        let url = dir.appendingPathComponent("settings.json")
        // An older settings.json (T5) still loads, with the default cap.
        try Data(#"{"enginePath":"/x/ias"}"#.utf8).write(to: url)
        var settings = AppSettings.load(from: url)
        #expect(settings.enginePath == "/x/ias")
        #expect(settings.runpod == RunPodSettings())
        #expect(settings.runpod.monthlyCapEUR == 100)
        settings.runpod = RunPodSettings(renderEndpoint: "ep-render", audioEndpoint: "ep-audio",
                                         renderEURPerSecond: 0.0005, audioEURPerSecond: 0.0004, monthlyCapEUR: 80)
        try settings.save(to: url)
        #expect(AppSettings.load(from: url) == settings)
        let env = settings.runpod.environment(apiKey: fakeKey)
        #expect(env == ["RUNPOD_API_KEY": fakeKey, "IAS_RUNPOD_ENDPOINT": "ep-render",
                        "IAS_RUNPOD_AUDIO_ENDPOINT": "ep-audio", "IAS_RUNPOD_EUR_PER_S": "0.0005",
                        "IAS_RUNPOD_AUDIO_EUR_PER_S": "0.0004"])
        #expect(RunPodSettings.isValidEndpointID("abc-123_x"))
        #expect(!RunPodSettings.isValidEndpointID("abc 123"))
        #expect(!RunPodSettings.isValidEndpointID(""))
    }

    @Test func redactorHidesRegisteredSecrets() throws {
        SecretRedactor.register(fakeKey)
        let error = BridgeError.processExited(status: 1, stderrTail: "Traceback: key=\(fakeKey)")
        let text = EngineSession.describe(error)
        #expect(!text.contains(fakeKey))
        #expect(text.contains(SecretRedactor.placeholder))
        let dir = try temporaryDirectory()
        let log = dir.appendingPathComponent("run.log")
        try Data("line with \(fakeKey)\n".utf8).write(to: log)
        #expect(LogTail.read(log)?.contains(fakeKey) == false)
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1))) struct KeyDeliveryTests {
    private func launcher(caps: [String], envs: Recorder<[String: String]>,
                          parent: [String: String] = ["PATH": "/usr/bin"]) -> EngineLauncher {
        EngineLauncher(
            locate: { _ in EngineCommand(executable: URL(fileURLWithPath: "/x/ias")) },
            makeService: { _, _, env in
                envs.append(env)
                return CapsEngine(caps)
            },
            start: { try await $0.hello() },
            parentEnvironment: { parent })
    }

    @Test func keyGoesOnlyToARestartedEngineThatAnnouncesRunAudio() async throws {
        let dir = try temporaryDirectory()
        let envs = Recorder<[String: String]>()
        let parent = ["PATH": "/usr/bin", "RUNPOD_API_KEY": "inherited-key-must-go", "IAS_RUNPOD_ENDPOINT": "inherited"]
        let session = EngineSession(supportDirectory: dir,
                                    launcher: launcher(caps: [BridgeCapability.runAudio], envs: envs, parent: parent),
                                    secrets: InMemorySecretStore(fakeKey))
        var readyCount = 0
        session.onReady = { _ in readyCount += 1 }
        try await session.setRunPodSettings(RunPodSettings(renderEndpoint: "ep-render", audioEndpoint: "ep-audio"))
        #expect(envs.values.count == 2)
        let first = try #require(envs.values.first)
        #expect(first["RUNPOD_API_KEY"] == nil)
        #expect(!first.keys.contains { $0.hasPrefix("IAS_RUNPOD_") })
        let second = try #require(envs.values.last)
        #expect(second["RUNPOD_API_KEY"] == fakeKey)
        #expect(second["IAS_RUNPOD_ENDPOINT"] == "ep-render")
        #expect(second["IAS_RUNPOD_AUDIO_ENDPOINT"] == "ep-audio")
        #expect(session.runpodKeyPassed)
        #expect(readyCount == 1)  // only the final engine is announced
        #expect(session.childEnvironment["RUNPOD_API_KEY"] == nil)  // the keyed environment is not kept
    }

    @Test func olderEngineNeverGetsTheKey() async throws {
        let dir = try temporaryDirectory()
        let envs = Recorder<[String: String]>()
        let session = EngineSession(supportDirectory: dir, launcher: launcher(caps: [BridgeCapability.runLog], envs: envs),
                                    secrets: InMemorySecretStore(fakeKey))
        await session.start()
        #expect(envs.values.count == 1)
        #expect(envs.values.first?["RUNPOD_API_KEY"] == nil)
        #expect(!session.runpodKeyPassed)
        #expect(session.keyIsSet)
    }

    @Test func noKeyNoRestart() async throws {
        let dir = try temporaryDirectory()
        let envs = Recorder<[String: String]>()
        let session = EngineSession(supportDirectory: dir,
                                    launcher: launcher(caps: [BridgeCapability.runAudio], envs: envs),
                                    secrets: InMemorySecretStore())
        await session.start()
        #expect(envs.values.count == 1)
        #expect(!session.runpodKeyPassed && !session.keyIsSet)
    }

    @Test func defaultStoreIsAFileInTheGivenSupportDirectory() throws {
        let dir = try temporaryDirectory()
        let session = EngineSession(supportDirectory: dir, launcher: launcher(caps: [], envs: Recorder()))
        let file = try #require(session.secrets as? FileSecretStore)
        #expect(file.url.deletingLastPathComponent().standardizedFileURL == dir.standardizedFileURL)
    }
}

/// Through the real `BridgeClient` and the stub engine (no network, no spend).
@MainActor
@Suite(.timeLimit(.minutes(2))) struct StubEngineSessionTests {
    @Test func engine120NeverReceivesTheKey() async throws {
        let support = try temporaryDirectory()
        let store = FileSecretStore(directory: support)
        try store.write(fakeKey)
        let session = EngineSession(supportDirectory: support,
                                    launcher: stubLauncher(["IAS_STUB_PROTOCOL": "1.2.0",
                                                            "RUNPOD_API_KEY": "inherited-key-must-go"]),
                                    secrets: store)
        await session.start()
        #expect(session.state == .ready(engine: "stub", protocolVersion: "1.2.0"))
        #expect(!session.runpodKeyPassed)
        #expect(!session.capabilities.contains(BridgeCapability.runAudio))
        #expect(!session.capabilities.contains(BridgeCapability.spendRunPodBilling))  // the stub saw no key
        let launches = stubRecords(session.workdir).filter { $0["launch"] as? Bool == true }
        #expect(launches.count == 1)
        #expect(launches.first?["key_present"] as? Bool == false)
        await session.refreshRunPodStatus()
        #expect(session.runpodStatus == .unsupported)
        await session.shutdown()
    }

    @Test func secretNeverReachesSettingsProjectsLogsOrErrors() async throws {
        let support = try temporaryDirectory()
        let store = RunPodSecret.store(environment: [StudioPaths.overrideVariable: support.path])
        let session = EngineSession(supportDirectory: support,
                                    launcher: stubLauncher(["IAS_STUB_STEP_S": "0.02",
                                                            "RUNPOD_API_KEY": "inherited-key-must-go"]),
                                    secrets: store)
        let briefURL = support.appendingPathComponent("saturn.yaml")
        try Data("id: saturn-lotr\nname: Saturno\n".utf8).write(to: briefURL)
        let library = ProjectLibrary(directory: support)
        try library.add(briefURL)

        try await session.setRunPodSettings(RunPodSettings(renderEndpoint: "ep-render", audioEndpoint: "ep-audio",
                                                           renderEURPerSecond: 0.0005, monthlyCapEUR: 80))
        #expect(!session.runpodKeyPassed)  // no key yet: one launch, no restart
        try await session.setRunPodKey(fakeKey)
        #expect(session.keyIsSet && session.runpodKeyPassed)
        #expect(session.capabilities.isSuperset(of: [BridgeCapability.runAudio, BridgeCapability.renderRunPod,
                                                     BridgeCapability.audioRunPod]))
        let launches = stubRecords(session.workdir).filter { $0["launch"] as? Bool == true }
        #expect(launches.map { $0["key_present"] as? Bool } == [false, false, true])

        await session.refreshRunPodStatus()
        guard case .loaded(let status) = session.runpodStatus else {
            Issue.record("status not loaded: \(session.runpodStatus)")
            return
        }
        #expect(status.key)
        #expect(status.render?.fresh == nil)  // "non verificabile", never green
        #expect(status.audio?.fresh == true)

        var errors: [String] = []
        let service = try #require(session.renderService)
        let options = RunOptions(brief: briefURL, quality: .draft, gpu: .runpod, audio: .runpod, monthlyCap: 80)
        do {
            _ = try await service.startRun(options)  // no approval: refused, nothing spent
            Issue.record("a paid start without approval was accepted")
        } catch {
            errors.append(EngineSession.describe(error))
        }
        errors.append(EngineSession.describe(BridgeError.processExited(status: 1, stderrTail: "env: \(fakeKey)")))
        errors.append(String(describing: store))
        errors.append(String(describing: session.settings))
        errors.append(String(describing: session.state))
        for text in errors { #expect(!text.contains(fakeKey), "\(text)") }
        await session.shutdown()

        // grep every file the app or the engine wrote, except the secret file itself.
        let secretFile = (store as? FileSecretStore)?.url.standardizedFileURL.path
        let enumerator = FileManager.default.enumerator(at: support, includingPropertiesForKeys: [.isRegularFileKey])
        var checked = 0
        while let url = enumerator?.nextObject() as? URL {
            guard (try? url.resourceValues(forKeys: [.isRegularFileKey]))?.isRegularFile == true,
                  url.standardizedFileURL.path != secretFile else { continue }
            let data = try Data(contentsOf: url)
            #expect(data.range(of: Data(fakeKey.utf8)) == nil, "secret found in \(url.lastPathComponent)")
            checked += 1
        }
        #expect(checked >= 3)  // settings.json, projects.json, stub-requests.jsonl at least
        let settingsText = try String(contentsOf: session.settingsURL, encoding: .utf8)
        #expect(settingsText.contains("ep-render"))
        #expect(FileManager.default.fileExists(atPath: support.appendingPathComponent("projects.json").path))
    }
}
