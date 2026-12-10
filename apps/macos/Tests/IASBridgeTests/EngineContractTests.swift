import Foundation
import Testing
@testable import IASBridge

// The Swift half of the `ias serve` contract test, against the real Python engine.
// It needs `IAS_ENGINE` (path of the `ias` executable). Without it these tests FAIL: the project
// has no skipped tests. Locally: `uv venv .venv && uv pip install -e ".[dev]" --python .venv/bin/python`
// at the repository root, then `IAS_ENGINE="$PWD/.venv/bin/ias" swift test` from `apps/macos`.

private func engineCommand() throws -> EngineCommand {
    let path = try #require(ProcessInfo.processInfo.environment["IAS_ENGINE"],
                            "Set IAS_ENGINE to the engine's `ias` executable (for example <repo>/.venv/bin/ias) to run the contract tests")
    let url = URL(fileURLWithPath: path)
    try #require(EngineLocator.isExecutableFile(url), "IAS_ENGINE=\(path) is not an executable file")
    return EngineCommand(executable: url)
}

/// The broken brief of `docs/SERVE.md`: scene s1 points at an unknown environment.
private let brokenBrief = "id: x\ntype: {id: a}\nscenes:\n  - id: s1\n    environment: e1\n"

@Suite struct EngineContractTests {
    @Test func realEngineHonoursTheContract() async throws {
        let command = try engineCommand()
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let client = BridgeClient(command: command, workdir: folder.appendingPathComponent("studio data"))
        var events = client.events.makeAsyncIterator()

        let hello = try await client.start()
        #expect(hello.protocolVersion.split(separator: ".").first == "1")
        #expect(hello.methods.contains("brief.validate"))
        #expect(!hello.capabilities.contains("render.runpod"), "the child must not see RunPod settings")
        #expect(!hello.capabilities.contains("audio.runpod"), "the child must not see RunPod settings")

        let ready = await events.next()
        #expect(ready?.name == "server.ready")
        #expect(ready?.data["pid"] == .int(hello.pid))

        let plugins = try await client.listPlugins().map(\.id)
        #expect(plugins.contains("generic"))
        #expect(plugins.contains("astronomy"))

        let saturn = try String(contentsOf: repositoryRoot.appendingPathComponent("productions/saturn.yaml"), encoding: .utf8)
        let valid = try await client.validateBrief(text: saturn, plugins: nil)
        #expect(valid.valid)
        #expect(valid.productionID == "saturn-lotr")
        #expect(!valid.issues.contains { $0.severity == .error })

        let broken = try await client.validateBrief(text: brokenBrief, plugins: nil)
        #expect(!broken.valid)
        let reference = try #require(broken.issues.first { $0.code == "brief.reference" })
        #expect(reference.severity == .error)
        #expect(reference.path == "/scenes/0/environment")
        #expect(reference.line == 5)
        #expect(reference.column == 18)

        let syntax = try await client.validateBrief(text: "id: x\nname: [unclosed\n", plugins: nil)
        #expect(!syntax.valid)
        #expect(syntax.issues.contains { $0.code == "yaml.syntax" && $0.severity == .error && $0.line != nil })

        // Generic call: untyped result, and a server error that leaves the channel usable.
        let raw: JSONValue = try await client.call("plugins.list", params: nil)
        #expect(raw["plugins"] != nil)
        let unknown = await #expect(throws: BridgeError.self) {
            let _: JSONValue = try await client.call("no.such.method", params: nil)
        }
        guard case .server(code: "method_not_found", _, _)? = unknown else {
            Issue.record("expected method_not_found, got \(String(describing: unknown))")
            return
        }
        #expect(try await client.hello().pid == hello.pid)

        await client.shutdown()
        #expect(processIsGone(Int32(hello.pid)))
        await #expect(throws: BridgeError.closed) { try await client.hello() }
        while await events.next() != nil {} // the stream finishes once the child is gone
    }

    @Test func manyConcurrentRequestsAllGetTheirOwnAnswer() async throws {
        let command = try engineCommand()
        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let client = BridgeClient(command: command, workdir: folder.appendingPathComponent("studio data"))
        _ = try await client.start()

        // Different briefs in flight at once: each answer must carry its own production id.
        let ids = (0..<12).map { "prod-\($0)-perché" }
        let results = try await withThrowingTaskGroup(of: (String, String?).self) { group in
            for id in ids {
                group.addTask { (id, try await client.validateBrief(text: "id: \"\(id)\"\n", plugins: nil).productionID) }
            }
            return try await group.reduce(into: [String: String?]()) { $0[$1.0] = $1.1 }
        }
        for id in ids { #expect(results[id] == .some(id)) }
        await client.shutdown()
    }
}
