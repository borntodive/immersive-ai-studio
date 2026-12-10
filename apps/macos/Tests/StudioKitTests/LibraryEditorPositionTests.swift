import Foundation
import IASBridge
import Testing
@testable import StudioKit

@MainActor
@Suite struct ProjectLibraryTests {
    @Test func addPersistReloadAndRemove() throws {
        let dir = try temporaryDirectory()
        let brief = dir.appendingPathComponent("saturn brief.yaml")
        try production("saturn.yaml").write(to: brief, atomically: true, encoding: .utf8)

        let library = ProjectLibrary(directory: dir)
        #expect(library.projects.isEmpty)
        let id = try library.add(brief)
        #expect(try library.add(brief) == id, "adding the same file twice keeps one entry")
        let p = try #require(library.project(id))
        #expect(p.exists)
        #expect(p.title == "Saturn - The Lord of the Rings")
        #expect(p.productionID == "saturn-lotr")
        #expect(p.modified != nil)
        #expect(p.status == .unknown)

        let reloaded = ProjectLibrary(directory: dir)
        #expect(reloaded.projects.map(\.id) == [id])
        #expect(reloaded.projects.first?.url.path == brief.path)

        try reloaded.remove(id)
        #expect(reloaded.projects.isEmpty)
        #expect(FileManager.default.fileExists(atPath: brief.path), "removing a project never deletes the file")
        #expect(ProjectLibrary(directory: dir).projects.isEmpty)
    }

    @Test func missingAndUnreadableFiles() throws {
        let dir = try temporaryDirectory()
        let gone = dir.appendingPathComponent("gone.yaml")
        let binary = dir.appendingPathComponent("binary.yml")
        try Data([0xFF, 0xFE, 0x00, 0xC3]).write(to: binary)
        let library = ProjectLibrary(directory: dir)
        let goneID = try library.add(gone)
        let binID = try library.add(binary)
        #expect(library.project(goneID)?.exists == false)
        #expect(library.project(goneID)?.title == "gone")
        #expect(library.project(binID)?.status == .unreadable)

        try "id: back\nname: Tornato\n".write(to: gone, atomically: true, encoding: .utf8)
        library.refresh(goneID)
        #expect(library.project(goneID)?.exists == true)
        #expect(library.project(goneID)?.title == "Tornato")
    }

    @Test func validationStatus() throws {
        let dir = try temporaryDirectory()
        let brief = dir.appendingPathComponent("b.yaml")
        try "id: b\n".write(to: brief, atomically: true, encoding: .utf8)
        let library = ProjectLibrary(directory: dir)
        let id = try library.add(brief)
        library.record(BriefValidation(valid: false, productionID: "b", issues: [
            BriefIssue(severity: .error, code: "a", message: "a"),
            BriefIssue(severity: .error, code: "b", message: "b"),
            BriefIssue(severity: .warning, code: "c", message: "c"),
            BriefIssue(severity: .info, code: "d", message: "d"),
        ]), for: id)
        #expect(library.project(id)?.status == .invalid(errors: 2, warnings: 1))
        library.record(BriefValidation(valid: true, issues: [BriefIssue(severity: .warning, code: "c", message: "c")]), for: id)
        #expect(library.project(id)?.status == .valid(warnings: 1))
    }

    @Test func validateUnknownUsesEngine() async throws {
        let dir = try temporaryDirectory()
        let brief = dir.appendingPathComponent("b.yaml")
        try "id: b\n".write(to: brief, atomically: true, encoding: .utf8)
        let library = ProjectLibrary(directory: dir)
        let id = try library.add(brief)
        try library.add(dir.appendingPathComponent("missing.yaml"))
        let engine = FakeEngine(validate: { _ in BriefValidation(valid: true, productionID: "b") })
        await library.validateUnknown(using: engine)
        #expect(library.project(id)?.status == .valid(warnings: 0))
        #expect(await engine.validateCalls == ["id: b\n"])
    }

    @Test func corruptStoreIsKeptAside() throws {
        let dir = try temporaryDirectory()
        try "{not json".write(to: dir.appendingPathComponent("projects.json"), atomically: true, encoding: .utf8)
        let library = ProjectLibrary(directory: dir)
        #expect(library.projects.isEmpty)
        #expect(library.loadProblem != nil)
        #expect(FileManager.default.fileExists(atPath: dir.appendingPathComponent("projects.corrupt.json").path))
    }
}

@MainActor
@Suite struct BriefEditorModelTests {
    func makeEditor(_ text: String) throws -> (BriefEditorModel, URL, FakeEngine) {
        let dir = try temporaryDirectory()
        let url = dir.appendingPathComponent("brief.yaml")
        try Data(text.utf8).write(to: url)
        let engine = FakeEngine()
        let editor = try BriefEditorModel(fileURL: url, validator: BriefValidator(service: { engine }, delay: { _ in }))
        return (editor, url, engine)
    }

    @Test func editSaveAndDirtyState() throws {
        let original = try production("enchanted_forest.yaml")
        let (editor, url, _) = try makeEditor(original)
        #expect(!editor.isDirty)
        #expect(editor.edit { try $0.setFPS(30) })
        #expect(editor.isDirty)
        try editor.save()
        #expect(!editor.isDirty)
        let onDisk = try String(contentsOf: url, encoding: .utf8)
        #expect(onDisk == editor.text)
        expectConfined(old: original, new: onDisk, key: "fps")
    }

    @Test func refusedEditKeepsText() throws {
        let (editor, _, _) = try makeEditor("id: x\nname: [a, b]\n")
        #expect(!editor.edit { try $0.setName("y") })
        #expect(editor.lastEditError == .unsupportedShape("name"))
        #expect(editor.text == "id: x\nname: [a, b]\n")
        #expect(!editor.isDirty)
    }

    @Test func externalChangeIsNeverOverwrittenSilently() throws {
        let (editor, url, _) = try makeEditor("id: x\n")
        editor.text = "id: mine\n"
        try "id: theirs\n".write(to: url, atomically: true, encoding: .utf8)
        #expect(editor.fileChangedOnDisk())
        #expect(throws: BriefFileError.changedOnDisk) { try editor.save() }
        #expect(editor.hasDiskConflict)
        #expect(try String(contentsOf: url, encoding: .utf8) == "id: theirs\n")
        #expect(editor.text == "id: mine\n", "the user's text is kept")

        try editor.save(overwrite: true)
        #expect(try String(contentsOf: url, encoding: .utf8) == "id: mine\n")
        #expect(!editor.hasDiskConflict)
    }

    @Test func reloadFromDisk() throws {
        let (editor, url, _) = try makeEditor("id: x\n")
        editor.text = "id: unsaved\n"
        try "id: other\n".write(to: url, atomically: true, encoding: .utf8)
        try editor.reloadFromDisk()
        #expect(editor.text == "id: other\n")
        #expect(!editor.isDirty)
        #expect(!editor.fileChangedOnDisk())
    }

    @Test func bytesAreKeptExactly() throws {
        let text = "\u{FEFF}# bom\r\nid: x\r\nname: a\r\n"
        let (editor, url, _) = try makeEditor(text)
        #expect(editor.text == text)
        #expect(editor.edit { try $0.setName("b") })
        try editor.save()
        #expect(try Data(contentsOf: url) == Data("\u{FEFF}# bom\r\nid: x\r\nname: b\r\n".utf8))
    }

    @Test func syncWithDiskReloadsCleanAndFlagsDirty() throws {
        let (editor, url, _) = try makeEditor("id: x\n")
        try "id: outside\n".write(to: url, atomically: true, encoding: .utf8)
        editor.syncWithDisk()
        #expect(editor.text == "id: outside\n")
        #expect(!editor.hasDiskConflict)

        editor.text = "id: mine\n"
        try "id: outside again\n".write(to: url, atomically: true, encoding: .utf8)
        editor.syncWithDisk()
        #expect(editor.text == "id: mine\n")
        #expect(editor.hasDiskConflict)

        try FileManager.default.removeItem(at: url)
        try editor.save()
        #expect(try String(contentsOf: url, encoding: .utf8) == "id: mine\n")
    }

    @Test func nonUTF8IsRefused() throws {
        let dir = try temporaryDirectory()
        let url = dir.appendingPathComponent("latin1.yaml")
        try Data([0x69, 0x64, 0x3A, 0x20, 0xE8, 0x0A]).write(to: url)
        #expect(throws: BriefFileError.notUTF8) {
            _ = try BriefEditorModel(fileURL: url, validator: BriefValidator(service: { nil }, delay: { _ in }))
        }
    }

    @Test func validationFailureKeepsText() async throws {
        let dir = try temporaryDirectory()
        let url = dir.appendingPathComponent("b.yaml")
        try "id: x\n".write(to: url, atomically: true, encoding: .utf8)
        let engine = FakeEngine(validate: { _ in throw BridgeError.closed })
        let validator = BriefValidator(service: { engine }, delay: { _ in })
        let editor = try BriefEditorModel(fileURL: url, validator: validator)
        editor.text = "id: y\n"
        await validator.revalidate()?.value
        #expect(validator.state == .engineUnavailable(message: "bridge closed"))
        #expect(editor.text == "id: y\n")
    }
}

@Suite struct TextPositionTests {
    // Line 2 has accented letters and an emoji (1 code point, 2 UTF-16 units) before the marked column.
    let text = "id: città\nname: \"È 🎬 là\" # x\r\nfps: 24\n"

    @Test func codePointColumnsMapToUTF16() {
        // Column 12 (1-based, code points) on line 2 is the "l" of "là": n,a,m,e,:,space,",È,space,🎬,space,l
        let idx = TextPosition.index(in: text, line: 2, column: 12)
        #expect(text[idx...].hasPrefix("là"))
        let utf16 = TextPosition.utf16Offset(in: text, line: 2, column: 12)
        // line 1 is 10 UTF-16 units ("id: città\n"), then 11 code points of which the emoji counts twice
        #expect(utf16 == 10 + 12)
        let ns = text as NSString
        #expect(ns.substring(with: NSRange(location: utf16, length: 2)) == "là")
    }

    @Test func crlfCountsAsOneBreak() {
        let idx = TextPosition.index(in: text, line: 3, column: 1)
        #expect(text[idx...].hasPrefix("fps"))
        let other = "a\rb\u{2028}c\u{85}d\ne"
        #expect(other[TextPosition.index(in: other, line: 2, column: 1)...].hasPrefix("b"))
        #expect(other[TextPosition.index(in: other, line: 3, column: 1)...].hasPrefix("c"))
        #expect(other[TextPosition.index(in: other, line: 4, column: 1)...].hasPrefix("d"))
        #expect(other[TextPosition.index(in: other, line: 5, column: 1)...].hasPrefix("e"))
    }

    @Test func clampsOutOfRangePositions() {
        #expect(TextPosition.index(in: text, line: 99, column: 4) == text.endIndex)
        let endOfLine1 = TextPosition.index(in: text, line: 1, column: 500)
        #expect(text[endOfLine1...].hasPrefix("\nname"))
        #expect(TextPosition.index(in: text, line: 0, column: nil) == text.startIndex)
        #expect(TextPosition.index(in: text, line: 2, column: nil) == text.firstIndex(of: "n"))
    }

    @Test func roundsToCharacterBoundary() {
        // "e" + combining acute accent is one Character made of two code points.
        let combining = "x: e\u{301}z"
        let idx = TextPosition.index(in: combining, line: 1, column: 5)  // between e and the accent
        #expect(combining[idx...].hasPrefix("e\u{301}"))
    }

    @Test func matchesPyYAMLStyleMarksFromTheEngine() {
        // The example from docs/SERVE.md: line 5, column 18 points at "e1".
        let brief = "id: x\ntype: {id: a}\nscenes:\n  - id: s1\n    environment: e1\n"
        let idx = TextPosition.index(in: brief, line: 5, column: 18)
        #expect(brief[idx...].hasPrefix("e1"))
    }
}

@Suite struct TemplateTests {
    @Test func templateReadsBack() {
        let doc = BriefDocument(text: BriefTemplate.text(id: "nuova", name: "Città: \"nuova\""))
        #expect(doc.fields.isParseable)
        #expect(doc.fields.productionID == "nuova")
        #expect(doc.fields.name == .value("Città: \"nuova\""))
        #expect(doc.fields.plugins == .value(["generic"]))
        #expect(doc.fields.deliveries == .value(["flat_2d"]))
    }

    @Test func productionIDFromFileName() {
        #expect(BriefTemplate.productionID(fromFileName: "Città Nuova 2.yaml") == "citta-nuova-2")
        #expect(BriefTemplate.productionID(fromFileName: "---.yml") == "new-production")
        #expect(BriefTemplate.productionID(fromFileName: "saturn.yaml") == "saturn")
    }
}
