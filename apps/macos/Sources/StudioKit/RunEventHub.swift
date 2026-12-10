import Foundation
import IASBridge

/// The single reader of `BridgeClient.events` (a single-consumer stream), fanning run events out
/// to observers by run id.
///
/// The run id is known only from the `run.start` reply, and the server may emit the first events
/// of the run before that reply: events of runs nobody observes yet are buffered and replayed to
/// the first observer. Run ids are deterministic (a re-run has the same id), so `beginRun()` drops
/// the buffer before each start: stale events of an earlier attempt are never replayed.
@MainActor
public final class RunEventHub {
    public enum Delivery: Sendable, Equatable {
        case event(RunEvent)
        /// The engine's event stream ended (the child exited): no more events will come.
        case engineEnded
    }

    public typealias Observer = @MainActor (Delivery) -> Void

    public struct Token: Hashable, Sendable {
        let runID: String
        let id: UUID
    }

    /// At most this many events are kept per unobserved run.
    public static let bufferLimit = 2000

    private var observers: [String: [UUID: Observer]] = [:]
    private var buffer: [String: [RunEvent]] = [:]
    private var reader: Task<Void, Never>?
    private var generation = 0
    public private(set) var ended = false

    public init() {}

    /// Starts reading `stream` (the events of a newly started engine). A previous stream is dropped.
    public func attach(_ stream: AsyncStream<BridgeEvent>) {
        reader?.cancel()
        generation += 1
        let gen = generation
        ended = false
        buffer = [:]
        reader = Task { [weak self] in
            for await event in stream {
                guard let self, gen == self.generation else { return }
                self.deliver(event)
            }
            guard let self, gen == self.generation else { return }
            self.streamEnded()
        }
    }

    /// Stops reading (the engine is being replaced or shut down). Observers are not notified.
    public func detach() {
        reader?.cancel()
        reader = nil
        generation += 1
        buffer = [:]
    }

    /// Forgets buffered events: call right before `run.start`.
    public func beginRun() {
        buffer = [:]
    }

    /// Observes the events of `runID`; buffered events are replayed first, synchronously.
    @discardableResult
    public func observe(_ runID: String, _ observer: @escaping Observer) -> Token {
        let token = Token(runID: runID, id: UUID())
        observers[runID, default: [:]][token.id] = observer
        for event in buffer.removeValue(forKey: runID) ?? [] { observer(.event(event)) }
        if ended { observer(.engineEnded) }
        return token
    }

    public func cancel(_ token: Token) {
        observers[token.runID]?[token.id] = nil
        if observers[token.runID]?.isEmpty == true { observers[token.runID] = nil }
    }

    /// Routes one raw event (also used by tests).
    func deliver(_ event: BridgeEvent) {
        guard let runEvent = RunEvent(event) else { return }
        let runID = runEvent.runID
        if let targets = observers[runID], !targets.isEmpty {
            for observer in targets.values { observer(.event(runEvent)) }
        } else {
            var list = buffer[runID, default: []]
            list.append(runEvent)
            if list.count > Self.bufferLimit { list.removeFirst(list.count - Self.bufferLimit) }
            buffer[runID] = list
        }
    }

    private func streamEnded() {
        ended = true
        for targets in observers.values {
            for observer in targets.values { observer(.engineEnded) }
        }
    }
}
