import Foundation
import Testing

// The stub engine (Tests/Support/stub_engine.py) must say exactly what the real 1.3.0 server says:
// every reply and event it writes, in every scenario, is validated against the engine's own schema
// by Tests/Support/validate_stub.py (with `jsonschema`, a dependency of the engine, so it runs with
// the interpreter next to IAS_ENGINE).
//
// The schema is not copied into the app. It is read from <repo>/schemas/serve-1.3.0.schema.json.
// Until the engine branch (T6a) is merged into main that file is not on this branch, so the test
// falls back to the copy on the engine branch through git (`origin/mac-app/t6a-engine`, then
// `mac-app/t6a-engine`; CI checks out the full history for this). Once main has the file the
// repository copy always wins; when neither exists the test FAILS, it never skips.

private let schemaName = "serve-1.3.0.schema.json"
private let engineBranches = ["origin/mac-app/t6a-engine", "mac-app/t6a-engine"]

private struct SchemaSource {
    var url: URL
    var origin: String
}

private func runTool(_ executable: String, _ arguments: [String], in directory: URL) throws -> (Int32, Data) {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: executable)
    process.arguments = arguments
    process.currentDirectoryURL = directory
    let out = Pipe()
    process.standardOutput = out
    process.standardError = FileHandle.nullDevice
    try process.run()
    let data = out.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    return (process.terminationStatus, data)
}

private func locateSchema(into folder: URL) throws -> SchemaSource? {
    let inRepo = repositoryRoot.appendingPathComponent("schemas/\(schemaName)")
    if FileManager.default.fileExists(atPath: inRepo.path) {
        return SchemaSource(url: inRepo, origin: "schemas/\(schemaName)")
    }
    for ref in engineBranches {
        let (status, data) = try runTool("/usr/bin/git", ["show", "\(ref):schemas/\(schemaName)"], in: repositoryRoot)
        guard status == 0, !data.isEmpty else { continue }
        let copy = folder.appendingPathComponent(schemaName)
        try data.write(to: copy)
        return SchemaSource(url: copy, origin: "git \(ref)")
    }
    return nil
}

private struct ValidationReport: Decodable {
    var lines: Int
    var results: [String]
    var errors: [String]
    var events: [String]
    var failures: [String]
}

@Suite struct StubSchemaTests {
    @Test func everyStubReplyAndEventMatchesTheEngineSchema() throws {
        let engine = try #require(ProcessInfo.processInfo.environment["IAS_ENGINE"],
                                  "Set IAS_ENGINE to the engine's `ias` executable: its interpreter has jsonschema")
        let python = URL(fileURLWithPath: engine).deletingLastPathComponent().appendingPathComponent("python3")
        try #require(FileManager.default.isExecutableFile(atPath: python.path),
                     "No python3 next to IAS_ENGINE (\(python.path)): the schema check needs the engine's interpreter")

        let folder = try makeTemporaryFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let source = try #require(try locateSchema(into: folder), """
            \(schemaName) is neither in <repo>/schemas nor on \(engineBranches.joined(separator: " / ")): \
            merge the engine (T6a) first, or fetch its branch
            """)

        let support = repositoryRoot.appendingPathComponent("apps/macos/Tests/Support")
        let (status, output) = try runTool(python.path, ["-I", support.appendingPathComponent("validate_stub.py").path,
                                                         source.url.path,
                                                         support.appendingPathComponent("stub_engine.py").path],
                                           in: folder)
        let report = try JSONDecoder().decode(ValidationReport.self, from: output)
        #expect(report.failures.isEmpty, "schema from \(source.origin): \(report.failures.joined(separator: "\n"))")
        #expect(status == 0)

        // Not vacuous: every method with a result, every event and every refusal of a paid start was seen.
        #expect(Set(report.results) == ["hello", "plugins.list", "brief.validate", "estimate", "run.start", "run.status",
                                        "run.cancel", "run.outputs", "spend.month", "shutdown", "runs.list",
                                        "runpod.status"])
        #expect(Set(report.events) == ["server.ready", "run.stage", "run.job", "run.finished"])
        for code in ["not_configured", "brief_not_approved", "approval_required", "approval_exceeded", "over_budget",
                     "billing_unavailable"] {
            #expect(report.errors.contains("run.start:\(code)"), "no \(code) refusal was checked")
        }
        #expect(report.lines > 100)
    }
}
