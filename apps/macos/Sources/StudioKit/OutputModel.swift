import Foundation
import IASBridge
import Observation

/// One exported file of a run.
public struct ExportItem: Sendable, Equatable, Identifiable {
    public var format: String
    public var url: URL
    public var exists: Bool
    public var id: String { format }
}

/// The QA report of a run: issues from `quality_report.json` when readable, else the markdown text.
public enum QAReport: Sendable, Equatable {
    case issues([QAIssue])
    case markdown(String)
    case unavailable
}

/// What `run.outputs` points at, read from disk.
public struct RunOutputSummary: Sendable, Equatable {
    public var runID: String
    public var runDir: URL
    public var exports: [ExportItem]
    public var report: QAReport
    public var manifestText: String?
    public var creditsText: String?

    /// The flat 2D video, when it exists on disk.
    public var flatVideo: URL? {
        exports.first { $0.format == "flat_2d" && $0.exists }?.url
    }

    /// Reads the files listed by `run.outputs`. Missing files are reported, never fatal.
    public static func load(_ outputs: RunOutputs, fileManager: FileManager = .default) -> RunOutputSummary {
        func exists(_ path: String) -> Bool { fileManager.fileExists(atPath: path) }
        func text(_ path: String?, limit: Int = 512 * 1024) -> String? {
            guard let path, let data = fileManager.contents(atPath: path) else { return nil }
            return String(decoding: data.prefix(limit), as: UTF8.self)
        }
        let exports = outputs.exports
            .map { ExportItem(format: $0.key, url: URL(fileURLWithPath: $0.value), exists: exists($0.value)) }
            .sorted { lhs, rhs in
                let order = BriefVocabulary.deliveries
                let l = order.firstIndex(of: lhs.format) ?? order.count
                let r = order.firstIndex(of: rhs.format) ?? order.count
                return l == r ? lhs.format < rhs.format : l < r
            }
        var report = QAReport.unavailable
        if let path = outputs.reportJSON, let data = fileManager.contents(atPath: path),
           let decoded = try? JSONDecoder().decode(QAReportFile.self, from: data) {
            report = .issues(decoded.issues)
        } else if let markdown = text(outputs.report) {
            report = .markdown(markdown)
        }
        return RunOutputSummary(runID: outputs.runID, runDir: URL(fileURLWithPath: outputs.runDir, isDirectory: true),
                                exports: exports, report: report, manifestText: text(outputs.manifest),
                                creditsText: text(outputs.credits))
    }

    private struct QAReportFile: Decodable {
        var issues: [QAIssue]
    }
}

/// The Output screen of one project: the latest run's files and the archived versions.
@MainActor
@Observable
public final class OutputModel {
    public enum State: Sendable, Equatable {
        case empty
        case loading
        case loaded(RunOutputSummary)
        case failed(String)
    }

    public private(set) var state: State = .empty
    /// Archived versions of the production (from `runs.list`, 1.2.0), newest first.
    public private(set) var versions: [ArchiveRef] = []

    public init() {}

    public var summary: RunOutputSummary? {
        if case .loaded(let s) = state { return s }
        return nil
    }

    /// Loads the outputs of `runID`.
    public func load(runID: String, service: any RenderService) async {
        state = .loading
        do {
            let outputs = try await service.runOutputs(runID)
            state = .loaded(RunOutputSummary.load(outputs))
        } catch {
            state = .failed(EngineSession.describe(error))
        }
    }

    public func setVersions(_ records: [RunRecord]) {
        versions = records.flatMap(\.archives).sorted { ($0.created ?? .distantPast) > ($1.created ?? .distantPast) }
    }

    public func reset() {
        state = .empty
        versions = []
    }
}

/// Last render and spend per production, from `runs.list` (1.2.0). Empty on older engines:
/// nothing is guessed.
public struct ProductionRunSummary: Sendable, Equatable {
    public var lastRunID: String
    public var lastState: RunState
    public var lastDate: Date?
    /// Sum of `cost_eur` over the listed runs.
    public var spendEUR: Double
}

@MainActor
@Observable
public final class RunHistory {
    public private(set) var records: [RunRecord] = []
    public private(set) var summaries: [String: ProductionRunSummary] = [:]
    public private(set) var available = false

    public init() {}

    /// Reloads the run list when the engine supports `runs.list`; clears it otherwise.
    public func refresh(service: (any RenderService)?, capabilities: Set<String>) async {
        guard let service, capabilities.contains(BridgeCapability.runsList) else {
            clear()
            return
        }
        do {
            apply(try await service.listRuns(productionID: nil, limit: nil))
            available = true
        } catch {
            // Keep the previous list: a transient failure should not blank the columns.
        }
    }

    public func clear() {
        records = []
        summaries = [:]
        available = false
    }

    public func runs(for productionID: String?) -> [RunRecord] {
        guard let productionID else { return [] }
        return records.filter { $0.productionID == productionID }
    }

    func apply(_ list: [RunRecord]) {
        records = list
        var result: [String: ProductionRunSummary] = [:]
        for record in list {  // newest first, as the server sends them
            guard let pid = record.productionID else { continue }
            if var s = result[pid] {
                s.spendEUR += record.costEUR ?? 0
                result[pid] = s
            } else {
                result[pid] = ProductionRunSummary(lastRunID: record.runID, lastState: record.state,
                                                   lastDate: record.finished ?? record.started,
                                                   spendEUR: record.costEUR ?? 0)
            }
        }
        summaries = result
    }
}

/// The end of a text file (the run log), without reading all of it.
public enum LogTail {
    public static func read(_ url: URL, maxBytes: Int = 16 * 1024) -> String? {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        guard let size = try? handle.seekToEnd() else { return nil }
        let start = size > UInt64(maxBytes) ? size - UInt64(maxBytes) : 0
        guard (try? handle.seek(toOffset: start)) != nil, let data = try? handle.readToEnd() else { return "" }
        var text = String(decoding: data, as: UTF8.self)
        if start > 0, let newline = text.firstIndex(of: "\n") {
            text = String(text[text.index(after: newline)...])  // drop the cut first line
        }
        return SecretRedactor.redact(text)
    }
}
