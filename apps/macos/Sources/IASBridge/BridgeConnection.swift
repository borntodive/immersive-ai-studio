import Foundation
import os

let bridgeLog = Logger(subsystem: "ImmersiveAIStudio", category: "bridge")

/// One line written by the client.
struct RequestLine: Encodable {
    var id: Int
    var method: String
    /// Omitted from the JSON when nil.
    var params: JSONValue?
}

/// The `error` object of a server response.
struct ServerErrorObject: Decodable {
    var code: String
    var message: String
    var data: JSONValue?
}

/// A line from the server, classified. Responses keep only the id: the caller decodes the result
/// from the raw line into its own type.
enum IncomingMessage: Decodable {
    case event(name: String, data: JSONValue)
    case result(id: Int)
    case error(id: Int?, ServerErrorObject)

    private enum Keys: String, CodingKey {
        case id, result, error, event, data
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: Keys.self)
        if let name = try c.decodeIfPresent(String.self, forKey: .event) {
            self = .event(name: name, data: try c.decodeIfPresent(JSONValue.self, forKey: .data) ?? .null)
            return
        }
        // Ids are integers on our side; anything else cannot match a pending request.
        let id = try? c.decodeIfPresent(Int.self, forKey: .id)
        if c.contains(.error) {
            self = .error(id: id, try c.decode(ServerErrorObject.self, forKey: .error))
        } else if c.contains(.result), let id {
            self = .result(id: id)
        } else {
            throw DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "not a protocol message"))
        }
    }
}

/// Wrapper used to decode the `result` of a response line into the caller's type.
struct ResultEnvelope<R: Decodable>: Decodable {
    var result: R
}

/// Framing and dispatch of the JSON-lines protocol over any `BridgeTransport`: integer ids,
/// responses matched by id in any order, events routed to a stream, per-request deadlines.
///
/// Every way a request can end (response, error, timeout, cancellation, end of channel) goes
/// through `pending.removeValue(forKey:)`, so each continuation is resumed exactly once and a late
/// reply for a request that already ended is ignored.
actor BridgeConnection {
    private struct Pending {
        var method: String
        var continuation: CheckedContinuation<Data, any Error>
        var timer: Task<Void, Never>?
    }

    private let transport: any BridgeTransport
    private let events: AsyncStream<BridgeEvent>.Continuation
    private let exitGrace: Duration
    private let encoder: JSONEncoder = {
        let e = JSONEncoder()
        e.outputFormatting = [.withoutEscapingSlashes]
        return e
    }()
    private let decoder = JSONDecoder()

    private var framer = LineFramer()
    private var pending: [Int: Pending] = [:]
    private var nextID = 1
    private var reading = false
    private var endOfChannel = false
    /// Set once the connection is over; every later request fails with it.
    private(set) var terminalError: BridgeError?
    /// Paid runs started on this connection whose `run.finished` has not arrived yet.
    private var paidRunsInFlight: Set<String> = []
    /// Runs whose `run.finished` arrived (a fast run can finish before its start is noted).
    private var finishedRuns: Set<String> = []

    init(transport: any BridgeTransport, events: AsyncStream<BridgeEvent>.Continuation,
         exitGrace: Duration = .seconds(2)) {
        self.transport = transport
        self.events = events
        self.exitGrace = exitGrace
    }

    /// Starts the single loop that consumes the data channel. One consumer keeps chunks in order.
    func startReading() {
        guard !reading else { return }
        reading = true
        let incoming = transport.incoming
        Task {
            for await chunk in incoming {
                self.receive(chunk)
            }
            await self.reachedEndOfChannel()
        }
    }

    var pendingCount: Int { pending.count }

    /// Notes a paid run started on this connection, until its `run.finished`.
    func notePaidRun(_ runID: String) {
        guard !finishedRuns.contains(runID) else { return }
        paidRunsInFlight.insert(runID)
    }

    /// True while a paid run started here has not sent `run.finished` (the server may still be
    /// cancelling and settling its remote jobs).
    var hasPaidRunInFlight: Bool { !paidRunsInFlight.isEmpty }

    /// Sends `method` and waits for its response line (the whole line, for the caller to decode).
    func request(method: String, params: JSONValue?, timeout: Duration) async throws -> Data {
        if let terminalError { throw terminalError }
        let id = nextID
        nextID += 1
        var line: Data
        do {
            line = try encoder.encode(RequestLine(id: id, method: method, params: params))
        } catch {
            throw BridgeError.malformedMessage("Cannot encode the parameters of \(method)")
        }
        line.append(0x0A)

        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Data, any Error>) in
                if Task.isCancelled {
                    continuation.resume(throwing: CancellationError())
                    return
                }
                let timer = Task { [weak self] in
                    do { try await Task.sleep(for: timeout) } catch { return }
                    await self?.expire(id)
                }
                pending[id] = Pending(method: method, continuation: continuation, timer: timer)
                if endOfChannel { return } // the end-of-channel path fails it with the exit details
                do {
                    try transport.send(line)
                } catch {
                    // The pipe is gone (the child exited or stdin was closed): the end of the data
                    // channel, or shutdown, fails this request with the real reason.
                    bridgeLog.debug("write of request \(id) failed")
                }
            }
        } onCancel: {
            Task { await self.cancel(id) }
        }
    }

    /// Ends the connection: fails every pending request with `error` and finishes the event stream.
    /// Only the first call has an effect.
    func close(with error: BridgeError) {
        guard terminalError == nil else { return }
        terminalError = error
        let ending = pending
        pending = [:]
        for entry in ending.values {
            entry.timer?.cancel()
            entry.continuation.resume(throwing: error)
        }
        events.finish()
    }

    // MARK: - Incoming

    private func receive(_ chunk: Data) {
        for line in framer.append(chunk) {
            handle(line)
        }
    }

    private func handle(_ line: Data) {
        let message: IncomingMessage
        do {
            message = try decoder.decode(IncomingMessage.self, from: line)
        } catch {
            // Never fatal and never logged verbatim: the line could contain anything.
            bridgeLog.error("ignored a line that is not a protocol message (\(line.count) bytes)")
            return
        }
        switch message {
        case .event(let name, let data):
            if name == "run.finished", case .string(let runID)? = data["run_id"] {
                finishedRuns.insert(runID)
                paidRunsInFlight.remove(runID)
            }
            if terminalError == nil {
                events.yield(BridgeEvent(name: name, data: data))
            }
        case .result(let id):
            finish(id, with: .success(line))
        case .error(let id?, let object):
            finish(id, with: .failure(BridgeError.server(code: object.code, message: object.message, data: object.data)))
        case .error(nil, let object):
            bridgeLog.error("server error without request id: \(object.code, privacy: .public)")
        }
    }

    private func reachedEndOfChannel() async {
        endOfChannel = true
        if framer.pendingByteCount > 0 {
            bridgeLog.error("data channel ended inside a line (\(self.framer.pendingByteCount) bytes dropped)")
        }
        guard terminalError == nil else { return }
        let status = await transport.waitForExit(timeout: exitGrace)
        let tail = await transport.diagnosticsTail(timeout: exitGrace)
        close(with: .processExited(status: status, stderrTail: tail))
    }

    // MARK: - Ending one request

    private func finish(_ id: Int, with result: Result<Data, any Error>) {
        guard let entry = pending.removeValue(forKey: id) else {
            bridgeLog.debug("ignored a reply for request \(id), which already ended")
            return
        }
        entry.timer?.cancel()
        entry.continuation.resume(with: result)
    }

    private func expire(_ id: Int) {
        guard let method = pending[id]?.method else { return }
        finish(id, with: .failure(BridgeError.timeout(method: method)))
    }

    private func cancel(_ id: Int) {
        finish(id, with: .failure(CancellationError()))
    }
}
