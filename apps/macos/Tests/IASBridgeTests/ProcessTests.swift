import Foundation
import Testing
@testable import IASBridge

// Real child processes, but fake engines: tiny shell scripts in a temporary folder whose path
// contains spaces. The client always sends `hello` first, with id 1.

private let minimalPath = ["PATH": "/usr/bin:/bin"]

private func helloReply(protocolVersion: String, engine: String = "fake") -> String {
    #"{"id":1,"result":{"protocol":"\#(protocolVersion)","engine":"\#(engine)","capabilities":[],"methods":[],"events":[],"pid":'$$'}}"#
}

@Suite struct FakeEngineProcessTests {
    @Test func refusesAServerWithAnotherProtocolMajorAndStopsIt() async throws {
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        // Answers hello, then exits at the next line.
        let script = try writeScript("""
            read line
            echo '\(helloReply(protocolVersion: "2.0.0"))'
            read line # the shutdown request: exit without answering
            """, in: folder)
        let client = BridgeClient(command: EngineCommand(executable: script), workdir: folder.appendingPathComponent("work dir"),
                                  environment: minimalPath)
        await #expect(throws: BridgeError.incompatibleProtocol("2.0.0")) { try await client.start() }
        await client.shutdown()
    }

    @Test func childThatExitsAtOnceGivesProcessExited() async throws {
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let script = try writeScript("""
            echo "engine failed: missing module" >&2
            exit 3
            """, in: folder)
        let client = BridgeClient(command: EngineCommand(executable: script), workdir: folder.appendingPathComponent("work dir"),
                                  environment: minimalPath)
        do {
            _ = try await client.start()
            Issue.record("start() should fail")
        } catch let BridgeError.processExited(status, stderrTail) {
            #expect(status == 3)
            #expect(stderrTail.contains("engine failed: missing module"))
        }
        // Later calls report the same death, and shutdown stays safe.
        await #expect(throws: BridgeError.self) { try await client.hello() }
        await client.shutdown()
        await #expect(throws: BridgeError.closed) { try await client.hello() }
    }

    @Test func missingOrNonExecutableEngineIsEngineNotFound() async throws {
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let notExecutable = folder.appendingPathComponent("plain file")
        try Data("#!/bin/sh\n".utf8).write(to: notExecutable)
        for executable in [folder.appendingPathComponent("missing ias"), notExecutable, folder] {
            let client = BridgeClient(command: EngineCommand(executable: executable), workdir: folder.appendingPathComponent("w"))
            let error = await #expect(throws: BridgeError.self) { try await client.start() }
            guard case .engineNotFound? = error else {
                Issue.record("expected engineNotFound, got \(String(describing: error))")
                continue
            }
            await client.shutdown()
        }
    }

    @Test func childNeverSeesRunPodVariablesByDefault() async throws {
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        // Reports only whether the variables are set, never their values.
        let script = try writeScript("""
            read line
            if [ -n "${RUNPOD_API_KEY+x}" ]; then key=set; else key=unset; fi
            if env | grep -q '^IAS_RUNPOD_'; then runpod=set; else runpod=unset; fi
            echo '{"id":1,"result":{"protocol":"1.1.0","engine":"key='$key' runpod='$runpod' marker='"${IAS_TEST_MARKER:-missing}"' args='"$1|$2|$3"'","capabilities":[],"methods":[],"events":[],"pid":'$$'}}'
            read line # the shutdown request: exit without answering
            """, in: folder)
        // A fake parent environment: the test process itself never holds these variables.
        let parent = minimalPath.merging([
            "RUNPOD_API_KEY": "placeholder-not-a-key",
            "IAS_RUNPOD_AUDIO_ENDPOINT": "placeholder",
            "IAS_RUNPOD_ENDPOINT": "placeholder",
            "IAS_TEST_MARKER": "visible",
        ]) { a, _ in a }
        let workdir = folder.appendingPathComponent("studio data")
        let client = BridgeClient(command: EngineCommand(executable: script), workdir: workdir, environment: nil,
                                  parentEnvironment: parent, requestTimeout: .seconds(30), shutdownGrace: .seconds(5))
        let hello = try await client.start()
        #expect(hello.engine == "key=unset runpod=unset marker=visible args=serve|--workdir|\(workdir.path)")
        #expect(FileManager.default.fileExists(atPath: workdir.path))
        await client.shutdown()
        #expect(processIsGone(Int32(hello.pid)))
    }

    @Test func explicitEnvironmentIsUsedAsGiven() async throws {
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let script = try writeScript("""
            read line
            echo '{"id":1,"result":{"protocol":"1.0.0","engine":"'"${IAS_TEST_MARKER:-missing}|${HOME:-nohome}"'","capabilities":[],"methods":[],"events":[],"pid":'$$'}}'
            read line # the shutdown request: exit without answering
            """, in: folder)
        let client = BridgeClient(command: EngineCommand(executable: script), workdir: folder.appendingPathComponent("w"),
                                  environment: minimalPath.merging(["IAS_TEST_MARKER": "explicit"]) { a, _ in a })
        let hello = try await client.start()
        #expect(hello.engine == "explicit|nohome")
        await client.shutdown()
        #expect(processIsGone(Int32(hello.pid)))
    }

    @Test func shutdownStopsAChildThatIgnoresIt() async throws {
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        // Answers hello, then ignores stdin entirely and would run for an hour.
        let script = try writeScript("""
            read line
            echo '\(helloReply(protocolVersion: "1.1.0"))'
            exec sleep 3600
            """, in: folder)
        let client = BridgeClient(command: EngineCommand(executable: script), workdir: folder.appendingPathComponent("w"),
                                  environment: minimalPath, parentEnvironment: [:], requestTimeout: .seconds(30),
                                  shutdownGrace: .milliseconds(200))
        let hello = try await client.start()
        await client.shutdown()
        #expect(processIsGone(Int32(hello.pid)))
    }
}

extension FakeEngineProcessTests {
    @Test func childThatStopsReadingCannotBlockTimeoutsOrShutdown() async throws {
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        // Answers hello, then never reads stdin again: big requests fill the pipe.
        let script = try writeScript("""
            read line
            echo '\(helloReply(protocolVersion: "1.1.0"))'
            exec sleep 3600
            """, in: folder)
        let client = BridgeClient(command: EngineCommand(executable: script), workdir: folder.appendingPathComponent("w"),
                                  environment: minimalPath, parentEnvironment: [:], requestTimeout: .seconds(2),
                                  shutdownGrace: .milliseconds(200))
        let hello = try await client.start()
        let big = String(repeating: "è", count: 512 * 1024) // 1 MiB of UTF-8, far beyond the pipe buffer
        for _ in 0..<2 {
            await #expect(throws: BridgeError.timeout(method: "brief.validate")) {
                try await client.validateBrief(text: big, plugins: nil)
            }
        }
        await client.shutdown()
        #expect(processIsGone(Int32(hello.pid)))
    }
}

@Suite struct EngineLocatorTests {
    @Test func childEnvironmentDropsOnlyRunPodVariables() {
        let parent = ["PATH": "/bin", "HOME": "/Users/x", "RUNPOD_API_KEY": "k", "IAS_RUNPOD_ENDPOINT": "e",
                      "IAS_RUNPOD_AUDIO_ENDPOINT": "a", "IAS_ENGINE": "/x/ias", "MY_RUNPOD_API_KEY": "kept"]
        #expect(EngineLocator.childEnvironment(from: parent) == ["PATH": "/bin", "HOME": "/Users/x",
                                                                 "IAS_ENGINE": "/x/ias", "MY_RUNPOD_API_KEY": "kept"])
    }

    @Test func searchOrderIsConfiguredThenEnvironmentThenManagedThenPath() throws {
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let configured = try writeScript("", named: "configured ias", in: folder)
        let fromEnvironment = try writeScript("", named: "env ias", in: folder)
        let support = folder.appendingPathComponent("Application Support", isDirectory: true)
        let managed = EngineLocator.managedEngine(applicationSupport: support)
        #expect(managed.path.hasSuffix("Application Support/ImmersiveAIStudio/engine/.venv/bin/ias"))
        try FileManager.default.createDirectory(at: managed.deletingLastPathComponent(), withIntermediateDirectories: true)
        _ = try writeScript("", named: "ias", in: managed.deletingLastPathComponent())
        let pathFolder = folder.appendingPathComponent("bin dir", isDirectory: true)
        try FileManager.default.createDirectory(at: pathFolder, withIntermediateDirectories: true)
        let onPath = try writeScript("", named: "ias", in: pathFolder)
        let emptyFolder = folder.appendingPathComponent("empty", isDirectory: true)
        try FileManager.default.createDirectory(at: emptyFolder, withIntermediateDirectories: true)

        let env = ["IAS_ENGINE": fromEnvironment.path, "PATH": "\(emptyFolder.path)::\(pathFolder.path)"]
        func locate(_ configured: URL?, _ env: [String: String], _ support: URL?) -> URL? {
            EngineLocator.locate(configured: configured, environment: env, fileManager: .default,
                                 applicationSupport: support)?.executable
        }
        #expect(locate(configured, env, support) == configured)
        #expect(locate(nil, env, support) == fromEnvironment)
        // An unusable configured path or variable falls through to the next candidate.
        #expect(locate(folder.appendingPathComponent("nothing"), ["IAS_ENGINE": folder.path, "PATH": env["PATH"]!], support) == managed)
        #expect(locate(nil, ["PATH": env["PATH"]!], folder) == onPath)
        #expect(locate(nil, ["PATH": emptyFolder.path], folder) == nil)
        #expect(locate(nil, [:], nil) == nil)
        #expect(EngineLocator.locate(configured: configured)?.arguments == [])
    }
}
