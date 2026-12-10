import Foundation

/// Types of the `ias serve` contract (protocol 1.x, see `schemas/serve-1.1.0.schema.json`
/// and `docs/SERVE.md`). Field names follow the wire format through `CodingKeys`.
public enum BridgeProtocol {
    /// Major version this client speaks. A server with another major is refused.
    public static let supportedMajor = 1
}

public struct HelloResult: Sendable, Equatable, Codable {
    public var protocolVersion: String
    public var engine: String
    public var capabilities: [String]
    public var methods: [String]
    public var events: [String]
    public var pid: Int

    enum CodingKeys: String, CodingKey {
        case protocolVersion = "protocol"
        case engine, capabilities, methods, events, pid
    }

    public init(protocolVersion: String, engine: String, capabilities: [String] = [], methods: [String] = [],
                events: [String] = [], pid: Int = 0) {
        self.protocolVersion = protocolVersion
        self.engine = engine
        self.capabilities = capabilities
        self.methods = methods
        self.events = events
        self.pid = pid
    }
}

public struct PluginInfo: Sendable, Equatable, Codable, Identifiable {
    public var id: String
    public var version: String
    public var description: String
    public var templates: [String]
    public var generators: [String]
    public var validators: Int

    public init(id: String, version: String = "", description: String = "", templates: [String] = [],
                generators: [String] = [], validators: Int = 0) {
        self.id = id
        self.version = version
        self.description = description
        self.templates = templates
        self.generators = generators
        self.validators = validators
    }
}

public struct BriefIssue: Sendable, Equatable, Codable {
    public enum Severity: String, Sendable, Codable {
        case info, warning, error
    }

    public var severity: Severity
    public var code: String
    public var message: String
    /// JSON pointer into the brief ("" = whole document).
    public var path: String
    /// 1-based line, when the YAML node could be located.
    public var line: Int?
    /// 1-based column counted in Unicode code points (PyYAML marks), not UTF-16 units.
    public var column: Int?
    public var origin: String

    public init(severity: Severity, code: String, message: String, path: String = "", line: Int? = nil,
                column: Int? = nil, origin: String = "brief") {
        self.severity = severity
        self.code = code
        self.message = message
        self.path = path
        self.line = line
        self.column = column
        self.origin = origin
    }
}

public struct BriefValidation: Sendable, Equatable, Codable {
    public var valid: Bool
    public var productionID: String?
    public var issues: [BriefIssue]

    enum CodingKeys: String, CodingKey {
        case valid
        case productionID = "production_id"
        case issues
    }

    public init(valid: Bool, productionID: String? = nil, issues: [BriefIssue] = []) {
        self.valid = valid
        self.productionID = productionID
        self.issues = issues
    }
}

/// An unsolicited message from the server (`server.ready`, `run.stage`, `run.job`, `run.finished`).
public struct BridgeEvent: Sendable, Equatable {
    public var name: String
    public var data: JSONValue

    public init(name: String, data: JSONValue) {
        self.name = name
        self.data = data
    }
}

public enum BridgeError: Error, Sendable, Equatable {
    /// The engine executable could not be found or started.
    case engineNotFound(String)
    /// The server answered a request with an error object.
    case server(code: String, message: String, data: JSONValue?)
    /// The server speaks a protocol major this client does not support.
    case incompatibleProtocol(String)
    /// The child process ended (or the channel closed) before answering.
    case processExited(status: Int32?, stderrTail: String)
    /// A line on the data channel was not a valid protocol message.
    case malformedMessage(String)
    /// The request got no answer within its deadline.
    case timeout(method: String)
    /// The client was shut down.
    case closed
    /// The server does not announce the capability this call needs (an older protocol).
    case unsupported(capability: String)
}

/// What the app needs from the engine in T4. `BridgeClient` is the real implementation;
/// view models depend on this protocol so they can be tested with a fake.
public protocol EngineService: Sendable {
    func hello() async throws -> HelloResult
    func listPlugins() async throws -> [PluginInfo]
    /// Validates inline YAML. Never throws for an invalid brief: problems come back as issues.
    func validateBrief(text: String, plugins: [String]?) async throws -> BriefValidation
    /// Asks the server to exit and waits for the child to end. Safe to call more than once.
    func shutdown() async
}
