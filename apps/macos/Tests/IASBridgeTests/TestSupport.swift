import Foundation
import Synchronization
@testable import IASBridge

/// A transport with no process: the test feeds the data channel and reads the request lines.
final class MemoryTransport: BridgeTransport {
    let incoming: AsyncStream<Data>
    private let incomingContinuation: AsyncStream<Data>.Continuation
    /// Request lines written by the client, newline included.
    let requests: AsyncStream<Data>
    private let requestsContinuation: AsyncStream<Data>.Continuation
    let exitStatus: Int32?
    let stderr: String
    private let terminated = Mutex(false)

    init(exitStatus: Int32? = 0, stderr: String = "") {
        (incoming, incomingContinuation) = AsyncStream.makeStream(of: Data.self)
        (requests, requestsContinuation) = AsyncStream.makeStream(of: Data.self)
        self.exitStatus = exitStatus
        self.stderr = stderr
    }

    var wasTerminated: Bool { terminated.withLock { $0 } }

    func feed(_ text: String) { incomingContinuation.yield(Data(text.utf8)) }
    func feed(bytes: [UInt8]) { incomingContinuation.yield(Data(bytes)) }
    func endOutput() { incomingContinuation.finish() }

    func send(_ line: Data) throws { requestsContinuation.yield(line) }
    func closeInput() { requestsContinuation.finish() }
    func terminate() {
        terminated.withLock { $0 = true }
        endOutput()
    }
    func kill() { terminate() }
    func waitForExit(timeout: Duration) async -> Int32? { exitStatus }
    func diagnosticsTail(timeout: Duration) async -> String { stderr }
}

/// A decoded request line.
struct SentRequest: Decodable {
    var id: Int
    var method: String
    var params: JSONValue?
}

/// Decodes a request line, checking that it ends with its only newline.
func decodeRequest(_ line: Data?) throws -> SentRequest {
    guard let line else { throw BridgeError.closed }
    guard line.last == 0x0A, line.filter({ $0 == 0x0A }).count == 1 else {
        throw BridgeError.malformedMessage("request is not exactly one line")
    }
    return try JSONDecoder().decode(SentRequest.self, from: line)
}

/// A temporary folder whose path contains spaces, like the real repository path.
func makeTemporaryFolder() throws -> URL {
    let url = FileManager.default.temporaryDirectory
        .appendingPathComponent("ias bridge tests \(UUID().uuidString)", isDirectory: true)
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

/// Writes an executable shell script and returns its URL.
func writeScript(_ body: String, named name: String = "fake ias", in folder: URL) throws -> URL {
    let url = folder.appendingPathComponent(name)
    try Data(("#!/bin/sh\n" + body).utf8).write(to: url)
    try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
    return url
}

/// The repository root, found from this file's location.
let repositoryRoot: URL = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent() // IASBridgeTests
    .deletingLastPathComponent() // Tests
    .deletingLastPathComponent() // macos
    .deletingLastPathComponent() // apps
    .deletingLastPathComponent()

/// True when no process with this pid exists any more (ended and reaped).
func processIsGone(_ pid: Int32) -> Bool {
    Darwin.kill(pid, 0) == -1 && errno == ESRCH
}
