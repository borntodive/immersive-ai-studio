import Foundation
import Synchronization

/// The byte pipe under the protocol: the server's data channel in, request lines out.
/// `ProcessTransport` is the real one; tests use an in-memory transport, so the framing and
/// dispatch logic in `BridgeConnection` never needs a process.
protocol BridgeTransport: Sendable {
    /// Chunks of the data channel (stdout) in arrival order. Finishes at end of file.
    var incoming: AsyncStream<Data> { get }
    /// Writes one complete request line (newline included).
    func send(_ line: Data) throws
    /// Closes the request channel (stdin). The server treats end of file like `shutdown`.
    func closeInput()
    /// Asks the child to stop (SIGTERM).
    func terminate()
    /// Stops the child for good (SIGKILL).
    func kill()
    /// Waits for the child to end. Returns its status, or nil if it is still running at the deadline.
    func waitForExit(timeout: Duration) async -> Int32?
    /// Waits (at most `timeout`) for the diagnostics channel to close, then returns its last bytes.
    func diagnosticsTail(timeout: Duration) async -> String
}

/// A value set once and awaited by any number of tasks, optionally with a deadline.
final class OneShot<Value: Sendable>: Sendable {
    private struct State {
        var value: Value?
        var waiters: [Int: CheckedContinuation<Value?, Never>] = [:]
        var nextWaiter = 0
    }

    private let state = Mutex(State())

    init() {}

    var value: Value? { state.withLock { $0.value } }

    /// Sets the value and wakes every waiter. Only the first call has an effect.
    func fulfill(_ value: Value) {
        let waiters = state.withLock { s -> [CheckedContinuation<Value?, Never>] in
            guard s.value == nil else { return [] }
            s.value = value
            let waiting = Array(s.waiters.values)
            s.waiters = [:]
            return waiting
        }
        for waiter in waiters { waiter.resume(returning: value) }
    }

    /// The value, or nil if `timeout` passes first. Without a timeout it waits until fulfilled.
    func wait(timeout: Duration?) async -> Value? {
        await withCheckedContinuation { (continuation: CheckedContinuation<Value?, Never>) in
            let registration = state.withLock { s -> (ready: Value?, id: Int?) in
                if let value = s.value { return (value, nil) }
                let id = s.nextWaiter
                s.nextWaiter += 1
                s.waiters[id] = continuation
                return (nil, id)
            }
            if let ready = registration.ready {
                continuation.resume(returning: ready)
            } else if let timeout, let id = registration.id {
                Task {
                    try? await Task.sleep(for: timeout)
                    self.expire(id)
                }
            }
        }
    }

    private func expire(_ id: Int) {
        let waiter = state.withLock { $0.waiters.removeValue(forKey: id) }
        waiter?.resume(returning: nil)
    }
}

/// Keeps the last `limit` bytes written to it.
final class TailBuffer: Sendable {
    private let bytes = Mutex(Data())
    let limit: Int

    init(limit: Int) { self.limit = limit }

    func append(_ chunk: Data) {
        bytes.withLock { buffer in
            buffer.append(chunk)
            if buffer.count > limit {
                buffer = Data(buffer.suffix(limit))
            }
        }
    }

    /// The tail as text. Invalid UTF-8 (for example a character cut at the start) becomes U+FFFD.
    var text: String { String(decoding: bytes.withLock { $0 }, as: UTF8.self) }
}

/// Runs `ias serve` as a child process. stdout is the data channel; stderr carries logs and is
/// drained continuously (a full pipe would block the child), keeping only a bounded tail.
final class ProcessTransport: BridgeTransport, @unchecked Sendable {
    // @unchecked Sendable: `Process` is not declared Sendable. It is fully configured in `init`
    // before `run()`; afterwards only `terminate()` and `processIdentifier` are used, which are
    // safe from any thread. Every other piece of mutable state is behind `Mutex` or `OneShot`,
    // and stdin is written only on `writeQueue`.

    static let stderrLimit = 8 * 1024

    let incoming: AsyncStream<Data>
    private let process: Process
    private let input: FileHandle
    private let inputClosed = Mutex(false)
    private let writeQueue = DispatchQueue(label: "ImmersiveAIStudio.bridge.stdin")
    private let exitStatus = OneShot<Int32>()
    private let stderrClosed = OneShot<Bool>()
    private let stderrTail = TailBuffer(limit: ProcessTransport.stderrLimit)

    /// Starts `executable arguments...` with exactly `environment`. Throws `.engineNotFound`
    /// when the executable is missing or cannot be launched.
    init(executable: URL, arguments: [String], environment: [String: String]) throws {
        guard EngineLocator.isExecutableFile(executable) else {
            throw BridgeError.engineNotFound("No executable file at \(executable.path)")
        }
        let process = Process()
        process.executableURL = executable
        process.arguments = arguments
        process.environment = environment

        let stdinPipe = Pipe()
        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        process.standardInput = stdinPipe
        process.standardOutput = stdoutPipe
        process.standardError = stderrPipe

        // A write to a child that already exited must fail with EPIPE, not kill the app with SIGPIPE.
        _ = fcntl(stdinPipe.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)

        let (stream, continuation) = AsyncStream.makeStream(of: Data.self, bufferingPolicy: .unbounded)
        stdoutPipe.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            if chunk.isEmpty {
                handle.readabilityHandler = nil
                continuation.finish()
            } else {
                continuation.yield(chunk)
            }
        }
        let tail = stderrTail
        let closed = stderrClosed
        stderrPipe.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            if chunk.isEmpty {
                handle.readabilityHandler = nil
                closed.fulfill(true)
            } else {
                tail.append(chunk)
            }
        }
        let status = exitStatus
        process.terminationHandler = { finished in
            status.fulfill(finished.terminationStatus)
        }

        do {
            try process.run()
        } catch {
            stdoutPipe.fileHandleForReading.readabilityHandler = nil
            stderrPipe.fileHandleForReading.readabilityHandler = nil
            continuation.finish()
            throw BridgeError.engineNotFound("Cannot launch \(executable.path): \(error.localizedDescription)")
        }

        self.process = process
        self.input = stdinPipe.fileHandleForWriting
        self.incoming = stream
    }

    var processIdentifier: Int32 { process.processIdentifier }

    /// Queues the line and returns at once. Writes happen in order on a private serial queue, so
    /// lines never interleave and a child that stops reading (full pipe) blocks only that queue,
    /// never the caller: timeouts, cancellation and `terminate()` keep working, and killing the
    /// child ends a stuck write with EPIPE.
    func send(_ line: Data) throws {
        guard inputClosed.withLock({ !$0 }) else { throw BridgeError.closed }
        let input = self.input
        writeQueue.async {
            do {
                try input.write(contentsOf: line)
            } catch {
                bridgeLog.debug("request write failed: the engine's stdin is closed")
            }
        }
    }

    /// Closes stdin after the lines already queued.
    func closeInput() {
        let first = inputClosed.withLock { closed -> Bool in
            defer { closed = true }
            return !closed
        }
        guard first else { return }
        let input = self.input
        writeQueue.async { try? input.close() }
    }

    func terminate() {
        if exitStatus.value == nil { process.terminate() }
    }

    func kill() {
        if exitStatus.value == nil { _ = Darwin.kill(process.processIdentifier, SIGKILL) }
    }

    func waitForExit(timeout: Duration) async -> Int32? {
        await exitStatus.wait(timeout: timeout)
    }

    func diagnosticsTail(timeout: Duration) async -> String {
        _ = await stderrClosed.wait(timeout: timeout)
        return stderrTail.text
    }
}
