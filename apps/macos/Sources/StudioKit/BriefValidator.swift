import Foundation
import IASBridge
import Observation

/// Live validation of a brief through the bridge: debounced, with stale responses dropped.
///
/// Each text change bumps a revision; a response is applied only if no newer change arrived while it
/// was in flight. The validator never owns or modifies the text, so a bridge failure cannot lose it.
@MainActor
@Observable
public final class BriefValidator {
    public enum State: Sendable, Equatable {
        case idle
        case validating
        case result(BriefValidation)
        /// No engine (message nil) or the request failed (technical message from the bridge).
        case engineUnavailable(message: String?)
    }

    public private(set) var state: State = .idle
    /// The last result applied, kept while a newer validation runs (so the issue list does not flicker).
    public private(set) var lastResult: BriefValidation?
    /// Called on the main actor with every applied result (used to update the project list).
    @ObservationIgnored public var onResult: ((BriefValidation) -> Void)?

    @ObservationIgnored private let service: @MainActor () -> (any EngineService)?
    @ObservationIgnored private let delay: @Sendable (Duration) async throws -> Void
    @ObservationIgnored private let debounce: Duration
    @ObservationIgnored private var revision = 0
    @ObservationIgnored private var lastText: String?
    @ObservationIgnored private var task: Task<Void, Never>?

    /// - Parameters:
    ///   - service: returns the engine to use, or nil when it is not running.
    ///   - debounce: wait after the last change before sending the request.
    ///   - delay: how to wait (injectable so tests do not sleep).
    public init(service: @escaping @MainActor () -> (any EngineService)?, debounce: Duration = .milliseconds(300),
                delay: (@Sendable (Duration) async throws -> Void)? = nil) {
        self.service = service
        self.debounce = debounce
        // Not a default-argument closure: see `RenderCenter.init` (Swift 6.3.3 task allocator abort).
        self.delay = delay ?? { duration in try await Task.sleep(for: duration) }
    }

    /// Schedules a validation of `text`. Returns the task so callers (tests) can await it.
    @discardableResult
    public func textDidChange(_ text: String) -> Task<Void, Never> {
        lastText = text
        return schedule(text, debounced: true)
    }

    /// Validates the last text again now (for example when the engine becomes ready).
    @discardableResult
    public func revalidate() -> Task<Void, Never>? {
        guard let lastText else { return nil }
        return schedule(lastText, debounced: false)
    }

    public func cancel() {
        revision += 1
        task?.cancel()
        task = nil
    }

    private func schedule(_ text: String, debounced: Bool) -> Task<Void, Never> {
        revision += 1
        let rev = revision
        task?.cancel()
        state = .validating
        let delay = self.delay
        let debounce = self.debounce
        let task = Task { [weak self] in
            if debounced {
                do { try await delay(debounce) } catch { return }  // cancelled by a newer change
            }
            guard let self, rev == self.revision else { return }
            guard let service = self.service() else {
                self.state = .engineUnavailable(message: nil)
                return
            }
            do {
                let result = try await service.validateBrief(text: text, plugins: nil)
                guard rev == self.revision else { return }
                self.state = .result(result)
                self.lastResult = result
                self.onResult?(result)
            } catch {
                guard rev == self.revision else { return }
                self.state = .engineUnavailable(message: EngineSession.describe(error))
            }
        }
        self.task = task
        return task
    }
}
