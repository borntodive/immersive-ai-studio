import Foundation
import IASBridge
import Observation

/// Validation status of a project, as shown by the sidebar badge.
public enum ProjectValidationStatus: Sendable, Equatable {
    /// Not validated yet (no engine, or not checked since launch).
    case unknown
    case valid(warnings: Int)
    case invalid(errors: Int, warnings: Int)
    /// The file exists but cannot be read as UTF-8 text.
    case unreadable

    public init(_ validation: BriefValidation) {
        let errors = validation.issues.filter { $0.severity == .error }.count
        let warnings = validation.issues.filter { $0.severity == .warning }.count
        self = validation.valid && errors == 0 ? .valid(warnings: warnings) : .invalid(errors: errors, warnings: warnings)
    }
}

/// One brief in the project list. Metadata is read from the file; nothing comes from the engine's store.
public struct ProjectSummary: Sendable, Equatable, Identifiable {
    public let id: UUID
    public let url: URL
    public var exists: Bool
    /// The brief's `name`, when readable.
    public var displayName: String?
    /// The brief's `id` (production id), when readable.
    public var productionID: String?
    public var modified: Date?
    public var status: ProjectValidationStatus

    /// The name to show: the brief's name, else the file name without extension.
    public var title: String {
        if let displayName, !displayName.isEmpty { return displayName }
        return url.deletingPathExtension().lastPathComponent
    }
}

/// The list of brief files the user added, persisted atomically as JSON.
/// Removing a project only forgets it: the file on disk is never touched.
@MainActor
@Observable
public final class ProjectLibrary {
    public private(set) var projects: [ProjectSummary] = []
    /// Set when `projects.json` existed but could not be decoded (it is kept aside as `projects.corrupt.json`).
    public private(set) var loadProblem: String?

    @ObservationIgnored private let storeURL: URL
    @ObservationIgnored private let fileManager: FileManager

    struct Store: Codable {
        var version = 1
        var projects: [Record]
    }

    struct Record: Codable {
        var id: UUID
        var path: String
    }

    public init(directory: URL = StudioPaths.supportDirectory, fileManager: FileManager = .default) {
        self.storeURL = directory.appendingPathComponent("projects.json")
        self.fileManager = fileManager
        load()
    }

    public func project(_ id: UUID) -> ProjectSummary? { projects.first { $0.id == id } }

    /// Adds a brief file. Adding a file already in the list returns the existing project's id.
    @discardableResult
    public func add(_ url: URL) throws -> UUID {
        let standardized = url.standardizedFileURL
        if let existing = projects.first(where: { $0.url.standardizedFileURL.path == standardized.path }) {
            return existing.id
        }
        let id = UUID()
        projects.append(summary(id: id, url: standardized, status: .unknown))
        try save()
        return id
    }

    public func remove(_ id: UUID) throws {
        projects.removeAll { $0.id == id }
        try save()
    }

    /// Re-reads metadata from disk for one project (or all). Keeps the validation status unless the file is gone.
    public func refresh(_ id: UUID? = nil) {
        for i in projects.indices where id == nil || projects[i].id == id {
            let p = projects[i]
            projects[i] = summary(id: p.id, url: p.url, status: p.status)
        }
    }

    public func record(_ validation: BriefValidation, for id: UUID) {
        guard let i = projects.firstIndex(where: { $0.id == id }) else { return }
        projects[i].status = ProjectValidationStatus(validation)
        if let pid = validation.productionID { projects[i].productionID = pid }
    }

    /// Validates every readable project that has no status yet (used when the engine becomes ready).
    public func validateUnknown(using service: any EngineService) async {
        for p in projects where p.exists && p.status == .unknown {
            guard let text = try? String(contentsOf: p.url, encoding: .utf8) else { continue }
            if let result = try? await service.validateBrief(text: text, plugins: nil) {
                record(result, for: p.id)
            }
        }
    }

    private func summary(id: UUID, url: URL, status: ProjectValidationStatus) -> ProjectSummary {
        let attributes = try? fileManager.attributesOfItem(atPath: url.path)
        guard attributes != nil else {
            return ProjectSummary(id: id, url: url, exists: false, displayName: nil, productionID: nil, modified: nil,
                                  status: .unknown)
        }
        let modified = attributes?[.modificationDate] as? Date
        guard let data = fileManager.contents(atPath: url.path), let text = String(validating: data, as: UTF8.self) else {
            return ProjectSummary(id: id, url: url, exists: true, displayName: nil, productionID: nil, modified: modified,
                                  status: .unreadable)
        }
        let fields = BriefDocument(text: text).fields
        return ProjectSummary(id: id, url: url, exists: true, displayName: fields.name.value,
                              productionID: fields.productionID, modified: modified,
                              status: status == .unreadable ? .unknown : status)
    }

    private func load() {
        guard let data = fileManager.contents(atPath: storeURL.path) else { return }
        do {
            let store = try JSONDecoder().decode(Store.self, from: data)
            projects = store.projects.map { summary(id: $0.id, url: URL(fileURLWithPath: $0.path), status: .unknown) }
        } catch {
            loadProblem = String(describing: error)
            // Keep the unreadable file aside instead of overwriting it on the next save.
            let aside = storeURL.deletingLastPathComponent().appendingPathComponent("projects.corrupt.json")
            try? fileManager.removeItem(at: aside)
            try? fileManager.moveItem(at: storeURL, to: aside)
        }
    }

    private func save() throws {
        try fileManager.createDirectory(at: storeURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        let store = Store(projects: projects.map { Record(id: $0.id, path: $0.url.path) })
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        try encoder.encode(store).write(to: storeURL, options: .atomic)
    }
}
