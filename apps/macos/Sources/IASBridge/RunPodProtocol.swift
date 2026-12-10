import Foundation

// RunPod-related types of the `ias serve` contract 1.3.0 (PRD "T6 – progetto"): `runpod.status`
// and the remote-cancel outcome carried by `run.finished.remote`. Decoding is lenient like the rest
// of the run API: unknown fields are ignored, missing ones become nil.

/// Result of `runpod.status` (1.3.0): `{key, render, audio}`. Free reads only, never raises.
public struct RunPodStatus: Sendable, Equatable, Decodable {
    /// True when the engine sees a RunPod key in its environment.
    public var key: Bool
    public var render: RunPodEndpointStatus?
    public var audio: RunPodEndpointStatus?

    enum CodingKeys: String, CodingKey { case key, render, audio }

    public init(key: Bool, render: RunPodEndpointStatus? = nil, audio: RunPodEndpointStatus? = nil) {
        self.key = key
        self.render = render
        self.audio = audio
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = c.lenient(Bool.self, .key) ?? false
        render = c.lenient(RunPodEndpointStatus.self, .render)
        audio = c.lenient(RunPodEndpointStatus.self, .audio)
    }
}

/// One endpoint of `runpod.status`.
public struct RunPodEndpointStatus: Sendable, Equatable, Decodable {
    public var configured: Bool
    public var endpoint: String?
    public var health: RunPodHealth?
    /// Image the endpoint runs.
    public var image: String?
    /// True: the image matches the engine's code; false: stale; nil: cannot be computed (never
    /// shown as good).
    public var fresh: Bool?
    public var freshDetail: String?

    enum CodingKeys: String, CodingKey {
        case configured, endpoint, health, image, fresh
        case freshDetail = "fresh_detail"
    }

    public init(configured: Bool, endpoint: String? = nil, health: RunPodHealth? = nil, image: String? = nil,
                fresh: Bool? = nil, freshDetail: String? = nil) {
        self.configured = configured
        self.endpoint = endpoint
        self.health = health
        self.image = image
        self.fresh = fresh
        self.freshDetail = freshDetail
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        configured = c.lenient(Bool.self, .configured) ?? false
        endpoint = c.lenient(String.self, .endpoint)
        health = c.lenient(RunPodHealth.self, .health)
        image = c.lenient(String.self, .image)
        fresh = c.lenient(Bool.self, .fresh)
        freshDetail = c.lenient(String.self, .freshDetail)
    }
}

/// `health` of an endpoint: `status` is `ok`, `error` or `not_configured`.
public struct RunPodHealth: Sendable, Equatable, Decodable {
    public struct Workers: Sendable, Equatable, Decodable {
        public var idle: Int
        public var running: Int
        public var throttled: Int

        enum CodingKeys: String, CodingKey { case idle, running, throttled }

        public init(idle: Int = 0, running: Int = 0, throttled: Int = 0) {
            self.idle = idle
            self.running = running
            self.throttled = throttled
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            idle = c.lenient(Int.self, .idle) ?? 0
            running = c.lenient(Int.self, .running) ?? 0
            throttled = c.lenient(Int.self, .throttled) ?? 0
        }
    }

    public struct Jobs: Sendable, Equatable, Decodable {
        public var inQueue: Int
        public var inProgress: Int

        enum CodingKeys: String, CodingKey {
            case inQueue = "in_queue"
            case inProgress = "in_progress"
        }

        public init(inQueue: Int = 0, inProgress: Int = 0) {
            self.inQueue = inQueue
            self.inProgress = inProgress
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            inQueue = c.lenient(Int.self, .inQueue) ?? 0
            inProgress = c.lenient(Int.self, .inProgress) ?? 0
        }
    }

    public var status: String
    public var workers: Workers?
    public var jobs: Jobs?
    public var error: String?

    enum CodingKeys: String, CodingKey { case status, workers, jobs, error }

    public init(status: String, workers: Workers? = nil, jobs: Jobs? = nil, error: String? = nil) {
        self.status = status
        self.workers = workers
        self.jobs = jobs
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = c.lenient(String.self, .status) ?? "error"
        workers = c.lenient(Workers.self, .workers)
        jobs = c.lenient(Jobs.self, .jobs)
        error = c.lenient(String.self, .error)
    }
}

/// `run.finished.remote`: what the remote cancel of a paid run did.
public struct RemoteCancelOutcome: Sendable, Equatable, Decodable {
    public struct Cancelled: Sendable, Equatable, Decodable {
        public var kind: String
        public var remoteID: String
        public var status: String?
        public var billedMS: Int?
        public var costEUR: Double?

        enum CodingKeys: String, CodingKey {
            case kind, status
            case remoteID = "remote_id"
            case billedMS = "billed_ms"
            case costEUR = "cost_eur"
        }

        public init(kind: String, remoteID: String, status: String? = nil, billedMS: Int? = nil,
                    costEUR: Double? = nil) {
            self.kind = kind
            self.remoteID = remoteID
            self.status = status
            self.billedMS = billedMS
            self.costEUR = costEUR
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            kind = c.lenient(String.self, .kind) ?? ""
            remoteID = c.lenient(String.self, .remoteID) ?? ""
            status = c.lenient(String.self, .status)
            billedMS = c.lenient(Int.self, .billedMS) ?? c.lenient(Double.self, .billedMS).map { Int($0) }
            costEUR = c.lenient(Double.self, .costEUR)
        }
    }

    public struct NotCancelled: Sendable, Equatable, Decodable {
        public var kind: String
        public var remoteID: String
        public var error: String?

        enum CodingKeys: String, CodingKey {
            case kind, error
            case remoteID = "remote_id"
        }

        public init(kind: String, remoteID: String, error: String? = nil) {
            self.kind = kind
            self.remoteID = remoteID
            self.error = error
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            kind = c.lenient(String.self, .kind) ?? ""
            remoteID = c.lenient(String.self, .remoteID) ?? ""
            error = c.lenient(String.self, .error)
        }
    }

    public var cancelled: [Cancelled]
    public var notCancelled: [NotCancelled]
    public var settledEUR: Double?

    enum CodingKeys: String, CodingKey {
        case cancelled
        case notCancelled = "not_cancelled"
        case settledEUR = "settled_eur"
    }

    public init(cancelled: [Cancelled] = [], notCancelled: [NotCancelled] = [], settledEUR: Double? = nil) {
        self.cancelled = cancelled
        self.notCancelled = notCancelled
        self.settledEUR = settledEUR
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cancelled = c.lenient([Cancelled].self, .cancelled) ?? []
        notCancelled = c.lenient([NotCancelled].self, .notCancelled) ?? []
        settledEUR = c.lenient(Double.self, .settledEUR)
    }
}
