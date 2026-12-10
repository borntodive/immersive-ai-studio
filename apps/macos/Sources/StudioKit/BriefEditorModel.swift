import Foundation
import IASBridge
import Observation

public enum BriefFileError: Error, Sendable, Equatable {
    /// The file is not UTF-8 text.
    case notUTF8
    /// The file changed on disk since it was loaded or last saved. Reload, or save with `overwrite: true`.
    case changedOnDisk
    case io(String)
}

/// One open brief file: its document, dirty state, disk-change detection and live validation.
@MainActor
@Observable
public final class BriefEditorModel {
    public let fileURL: URL
    public private(set) var document: BriefDocument
    /// The text last loaded from or saved to disk.
    public private(set) var savedText: String
    public let validator: BriefValidator
    /// Set when the last save was refused because the file changed on disk.
    public private(set) var hasDiskConflict = false
    /// The last form edit that was refused (field shape not supported, invalid value).
    public private(set) var lastEditError: BriefEditError?

    /// Bytes on disk when loaded or last saved; compared before saving (modification dates are too coarse).
    @ObservationIgnored private var diskSnapshot: Data?

    public var text: String {
        get { document.text }
        set {
            guard newValue != document.text else { return }
            document.setText(newValue)
            textChanged()
        }
    }

    public var fields: BriefFields { document.fields }
    public var isDirty: Bool { document.text != savedText }

    public init(fileURL: URL, validator: BriefValidator) throws {
        self.fileURL = fileURL
        self.validator = validator
        let (data, text) = try BriefEditorModel.read(fileURL)
        self.document = BriefDocument(text: text)
        self.savedText = text
        self.diskSnapshot = data
        validator.textDidChange(text)
    }

    /// Applies a form edit. On failure the text is unchanged and the error is kept in `lastEditError`.
    @discardableResult
    public func edit(_ change: (inout BriefDocument) throws -> Void) -> Bool {
        var copy = document
        do {
            try change(&copy)
        } catch let error as BriefEditError {
            lastEditError = error
            return false
        } catch {
            lastEditError = .verificationFailed(String(describing: error))
            return false
        }
        lastEditError = nil
        guard copy.text != document.text else { return true }
        document = copy
        textChanged()
        return true
    }

    /// Whether the file on disk differs from what this editor last loaded or saved.
    public func fileChangedOnDisk() -> Bool {
        let current = try? Data(contentsOf: fileURL)
        return current != diskSnapshot
    }

    /// Reacts to a change made outside the app: a clean editor reloads; a dirty one keeps the user's
    /// text and raises `hasDiskConflict` (never overwritten silently). A deleted file is left alone:
    /// saving recreates it.
    public func syncWithDisk() {
        guard FileManager.default.fileExists(atPath: fileURL.path), fileChangedOnDisk() else { return }
        if isDirty {
            hasDiskConflict = true
        } else {
            try? reloadFromDisk()
        }
    }

    /// Writes the text atomically. Refuses (`changedOnDisk`) if someone else changed the file since it
    /// was loaded, unless `overwrite` is true (an explicit user choice).
    public func save(overwrite: Bool = false) throws {
        if !overwrite, fileChangedOnDisk(), FileManager.default.fileExists(atPath: fileURL.path) {
            hasDiskConflict = true
            throw BriefFileError.changedOnDisk
        }
        let data = Data(document.text.utf8)
        do {
            try data.write(to: fileURL, options: .atomic)
        } catch {
            throw BriefFileError.io(String(describing: error))
        }
        savedText = document.text
        diskSnapshot = data
        hasDiskConflict = false
    }

    /// Replaces the text with the file's current content (discarding unsaved changes).
    public func reloadFromDisk() throws {
        let (data, text) = try BriefEditorModel.read(fileURL)
        diskSnapshot = data
        savedText = text
        hasDiskConflict = false
        if text != document.text {
            document.setText(text)
            textChanged()
        }
    }

    private func textChanged() {
        validator.textDidChange(document.text)
    }

    private static func read(_ url: URL) throws -> (Data, String) {
        let data: Data
        do {
            data = try Data(contentsOf: url)
        } catch {
            throw BriefFileError.io(String(describing: error))
        }
        guard let text = String(validating: data, as: UTF8.self) else { throw BriefFileError.notUTF8 }
        return (data, text)
    }
}
