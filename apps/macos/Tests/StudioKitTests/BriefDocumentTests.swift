import Foundation
import Testing
@testable import StudioKit

// MARK: - Test oracle (independent of the implementation's range finder)

/// Splits text into lines that keep their terminators, so CRLF and a missing final newline are visible.
func linesKeepingTerminators(_ text: String) -> [String] {
    var lines: [String] = []
    var current = String.UnicodeScalarView()
    var it = Array(text.unicodeScalars)[...]
    while let s = it.popFirst() {
        current.append(s)
        if s == "\n" || (s == "\r" && it.first != "\n") {
            lines.append(String(current))
            current = String.UnicodeScalarView()
        }
    }
    if !current.isEmpty { lines.append(String(current)) }
    return lines
}

/// The changed region between two texts, as line ranges in the old and the new text.
func changedRegion(old: String, new: String) -> (old: Range<Int>, new: Range<Int>) {
    let a = linesKeepingTerminators(old), b = linesKeepingTerminators(new)
    var prefix = 0
    while prefix < a.count, prefix < b.count, a[prefix] == b[prefix] { prefix += 1 }
    var suffix = 0
    while suffix < a.count - prefix, suffix < b.count - prefix, a[a.count - 1 - suffix] == b[b.count - 1 - suffix] {
        suffix += 1
    }
    return (prefix..<(a.count - suffix), prefix..<(b.count - suffix))
}

/// Lines of the top-level entry `key` in `text`, found with a plain textual rule: from the line that
/// starts with `key:` up to the next line that starts at column 0 with a key (not a comment or blank).
func entryLines(_ key: String, in text: String) -> Range<Int>? {
    let lines = linesKeepingTerminators(text)
    guard let start = lines.firstIndex(where: { $0.hasPrefix(key + ":") }) else { return nil }
    var end = start + 1
    while end < lines.count {
        let l = lines[end]
        let isTopLevelKey = !(l.first == " " || l.first == "#" || l.first == "\n" || l.first == "\r" || l.first == "\t")
        if isTopLevelKey { break }
        end += 1
    }
    return start..<end
}

func repoRoot() -> URL {
    URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent()  // StudioKitTests
        .deletingLastPathComponent()  // Tests
        .deletingLastPathComponent()  // macos
        .deletingLastPathComponent()  // apps
        .deletingLastPathComponent()  // repo root
}

func production(_ name: String) throws -> String {
    try String(contentsOf: repoRoot().appendingPathComponent("productions/\(name)"), encoding: .utf8)
}

/// Asserts that only lines of `key`'s entry changed.
func expectConfined(old: String, new: String, key: String, sourceLocation: SourceLocation = #_sourceLocation) {
    let region = changedRegion(old: old, new: new)
    guard let entry = entryLines(key, in: old) else {
        Issue.record("no entry \(key) in old text", sourceLocation: sourceLocation)
        return
    }
    #expect(region.old.lowerBound >= entry.lowerBound && region.old.upperBound <= entry.upperBound,
            "changed lines \(region.old) outside entry \(key) \(entry)", sourceLocation: sourceLocation)
    #expect(!region.new.isEmpty || !region.old.isEmpty, "nothing changed", sourceLocation: sourceLocation)
}

/// Asserts that the old text is the new text with exactly one inserted line, the given key's.
func expectInsertedLine(old: String, new: String, key: String, sourceLocation: SourceLocation = #_sourceLocation) {
    let region = changedRegion(old: old, new: new)
    let newLines = linesKeepingTerminators(new)
    #expect(region.old.isEmpty, "existing lines changed: \(region.old)", sourceLocation: sourceLocation)
    #expect(region.new.count == 1, "expected one inserted line, got \(region.new)", sourceLocation: sourceLocation)
    if region.new.count == 1 {
        #expect(newLines[region.new.lowerBound].hasPrefix(key + ": "), sourceLocation: sourceLocation)
    }
}

// MARK: - Edits on the real productions

/// One edit per editable field; `key` is the top-level entry that may change.
struct FieldEdit: CustomStringConvertible, Sendable {
    let key: String
    let apply: @Sendable (inout BriefDocument) throws -> Void
    let check: @Sendable (BriefFields) -> Bool
    var description: String { key }
}

let fieldEdits: [FieldEdit] = [
    FieldEdit(key: "name", apply: { try $0.setName("Saturno: il #1, «nuovo»") },
              check: { $0.name == .value("Saturno: il #1, «nuovo»") }),
    FieldEdit(key: "language", apply: { try $0.setLanguage("en") }, check: { $0.language == .value("en") }),
    FieldEdit(key: "mode", apply: { try $0.setMode("procedural") }, check: { $0.mode == .value("procedural") }),
    FieldEdit(key: "plugins", apply: { try $0.setPlugins(["generic", "astronomy", "extra-plugin"]) },
              check: { $0.plugins == .value(["generic", "astronomy", "extra-plugin"]) }),
    FieldEdit(key: "deliveries", apply: { try $0.setDeliveries(["vr180", "flat_2d"]) },
              check: { $0.deliveries == .value(["vr180", "flat_2d"]) }),
    FieldEdit(key: "voices", apply: { try $0.setVoice(role: "narrator", voice: "voce-nuova") },
              check: { $0.voices.value?.first == VoiceAssignment(role: "narrator", voice: "voce-nuova") }),
    FieldEdit(key: "voices", apply: { try $0.setVoice(role: "guida", voice: "guida-01") },
              check: { $0.voices.value?.last == VoiceAssignment(role: "guida", voice: "guida-01") }),
    FieldEdit(key: "voices", apply: { try $0.removeVoice(role: "narrator") },
              check: { $0.voices.value?.contains(where: { $0.role == "narrator" }) == false }),
    FieldEdit(key: "music", apply: { try $0.setMusicMood("calmo e sereno") },
              check: { $0.musicMood == .value("calmo e sereno") }),
    FieldEdit(key: "music", apply: { try $0.setMusicGain(0.35) }, check: { $0.musicGain == .value(0.35) }),
    FieldEdit(key: "budget_eur", apply: { try $0.setBudgetEUR(7.5) }, check: { $0.budgetEUR == .value(7.5) }),
    FieldEdit(key: "fps", apply: { try $0.setFPS(30) }, check: { $0.fps == .value(30) }),
]

@Suite struct ProductionBriefEdits {
    static let files = ["saturn.yaml", "enchanted_forest.yaml"]

    @Test(arguments: files, fieldEdits)
    func editIsConfinedToItsEntry(file: String, edit: FieldEdit) throws {
        let original = try production(file)
        var doc = BriefDocument(text: original)
        try edit.apply(&doc)
        #expect(doc.text != original)
        expectConfined(old: original, new: doc.text, key: edit.key)
        #expect(edit.check(doc.fields))
        // Re-reading the new text from scratch gives the same fields.
        #expect(BriefDocument(text: doc.text).fields == doc.fields)
        #expect(doc.text.hasSuffix("\n"))
    }

    @Test(arguments: files, fieldEdits)
    func editKeepsCRLF(file: String, edit: FieldEdit) throws {
        let original = try production(file).replacingOccurrences(of: "\n", with: "\r\n")
        var doc = BriefDocument(text: original)
        try edit.apply(&doc)
        expectConfined(old: original, new: doc.text, key: edit.key)
        #expect(edit.check(doc.fields))
        let lone = doc.text.unicodeScalars.indices.filter { i in
            doc.text.unicodeScalars[i] == "\n"
                && (i == doc.text.unicodeScalars.startIndex
                    || doc.text.unicodeScalars[doc.text.unicodeScalars.index(before: i)] != "\r")
        }
        #expect(lone.isEmpty, "a bare LF was introduced")
    }

    @Test(arguments: files)
    func settingCurrentValuesKeepsTextIdentical(file: String) throws {
        let original = try production(file)
        var doc = BriefDocument(text: original)
        let f = doc.fields
        try doc.setName(try #require(f.name.value))
        try doc.setLanguage(try #require(f.language.value))
        try doc.setMode(try #require(f.mode.value))
        try doc.setPlugins(try #require(f.plugins.value))
        try doc.setDeliveries(try #require(f.deliveries.value))
        for v in try #require(f.voices.value) { try doc.setVoice(role: v.role, voice: v.voice) }
        try doc.setMusicMood(try #require(f.musicMood.value))
        try doc.setMusicGain(try #require(f.musicGain.value))
        try doc.setBudgetEUR(try #require(f.budgetEUR.value))
        try doc.setFPS(try #require(f.fps.value))
        #expect(doc.text == original)
    }

    @Test func readsSaturnFields() throws {
        let f = BriefDocument(text: try production("saturn.yaml")).fields
        #expect(f.isParseable)
        #expect(f.productionID == "saturn-lotr")
        #expect(f.name == .value("Saturn - The Lord of the Rings"))
        #expect(f.language == .value("it"))
        #expect(f.mode == .value("hybrid"))
        #expect(f.plugins == .value(["astronomy"]))
        #expect(f.deliveries == .value(["flat_2d", "stereo_3d", "vr360", "fulldome", "interactive"]))
        #expect(f.voices == .value([VoiceAssignment(role: "narrator", voice: "narrator-it-01")]))
        #expect(f.musicMood == .value("epic"))
        #expect(f.musicGain == .value(0.5))
        #expect(f.budgetEUR == .value(5))
        #expect(f.fps == .value(24))
    }

    @Test func flowStyleIsKept() throws {
        var doc = BriefDocument(text: try production("saturn.yaml"))
        try doc.setMusicGain(0.7)
        #expect(doc.text.contains("music: {mood: epic, gain: 0.7}\n"))
        try doc.setVoice(role: "lumo", voice: "lumo-voice")
        #expect(doc.text.contains("voices: {narrator: narrator-it-01, lumo: lumo-voice}\n"))
        try doc.setDeliveries(["flat_2d", "vr180"])
        #expect(doc.text.contains("deliveries: [flat_2d, vr180]\n"))
        try doc.setName("Saturno")
        #expect(doc.text.contains("name: \"Saturno\"\n"), "double quotes of the original kept")
    }
}

// MARK: - Tricky values

@Suite struct TrickyValues {
    static let strings = [
        "yes", "no", "No", "on", "off", "true", "null", "~", "", "123", "1.5", "1:30", "0x1F", "0o17", "1_000",
        "2024-01-01", ".inf", ".nan", "a: b", "a #b", "a#b", " lead", "trail ", "città è bella", "emoji 🎬 qui",
        "quote \" and '", "back\\slash", "-dash", "- item", "[x]", "{y}", "a, b", "@at", "%pct", "*star", "&amp",
        "!bang", "|pipe", ">gt", "?q", "line\nbreak", "tab\tin", "C'è", "'single'", "\"double\"", "<<", "=",
        "ünïcödé: ok", "\u{2028}sep", "#hash", "key:", "end:",
    ]

    @Test(arguments: strings)
    func nameRoundTrips(value: String) throws {
        let original = try production("saturn.yaml")
        var doc = BriefDocument(text: original)
        try doc.setName(value)
        #expect(doc.fields.name == .value(value))
        #expect(BriefDocument(text: doc.text).fields.name == .value(value))
        expectConfined(old: original, new: doc.text, key: "name")
    }

    @Test(arguments: strings)
    func voiceRoundTripsInFlowMap(value: String) throws {
        let original = try production("enchanted_forest.yaml")
        var doc = BriefDocument(text: original)
        try doc.setVoice(role: "lumo", voice: value)
        #expect(BriefDocument(text: doc.text).fields.voices.value?.last == VoiceAssignment(role: "lumo", voice: value))
        expectConfined(old: original, new: doc.text, key: "voices")
    }

    @Test(arguments: strings.filter { !$0.isEmpty })
    func pluginRoundTripsInFlowSequence(value: String) throws {
        let original = try production("saturn.yaml")
        var doc = BriefDocument(text: original)
        try doc.setPlugins(["astronomy", value])
        #expect(BriefDocument(text: doc.text).fields.plugins == .value(["astronomy", value]))
        expectConfined(old: original, new: doc.text, key: "plugins")
    }

    @Test func emitterQuotesYAML11Specials() {
        for s in ["yes", "no", "on", "off", "y", "n", "~", "null", "1:30", "0x1F", "2024-01-01", ".inf", "1e3", "+1"] {
            #expect(YAMLEmitter.emit(s).hasPrefix("\""), "\(s) must be quoted")
        }
        #expect(YAMLEmitter.emit("narrator-it-01") == "narrator-it-01")
        #expect(YAMLEmitter.emit("città") == "città")
        #expect(YAMLEmitter.emit("it") == "it")
    }

    @Test func numbersAreLocaleIndependent() {
        #expect(YAMLEmitter.number(5) == "5")
        #expect(YAMLEmitter.number(0.5) == "0.5")
        #expect(YAMLEmitter.number(-2.25) == "-2.25")
        #expect(YAMLEmitter.number(1e-7) == "1.0e-07")
        #expect(YAMLEmitter.number(1e20) == "1.0e+20")
        #expect(YAMLEmitter.number(.infinity) == nil)
    }
}

// MARK: - Comments, block styles, insertion, errors

let commentedBrief = """
# Header comment
id: test   # trailing id comment

# about the name
name: Old name  # keep me
music:
  mood: calm   # mood comment
  # between children
  gain: 0.3
plugins:
  - generic   # first plugin
  # between items
  - id: astronomy
    version: ">=1"
voices:
  narrator: n1  # narrator comment
  lumo: l1

# about the scenes
scenes: []

"""

@Suite struct CommentedBrief {
    @Test func scalarEditKeepsTrailingComment() throws {
        var doc = BriefDocument(text: commentedBrief)
        try doc.setName("New name")
        #expect(doc.text == commentedBrief.replacingOccurrences(of: "name: Old name  # keep me",
                                                                with: "name: New name  # keep me"))
    }

    @Test func blockMapChildEditKeepsSiblingsAndComments() throws {
        var doc = BriefDocument(text: commentedBrief)
        try doc.setMusicGain(0.8)
        #expect(doc.text == commentedBrief.replacingOccurrences(of: "  gain: 0.3", with: "  gain: 0.8"))
        try doc.setMusicMood("teso")
        #expect(doc.text.contains("  mood: teso   # mood comment\n  # between children\n  gain: 0.8\n"))
    }

    @Test func blockMapAddAndRemoveChild() throws {
        var doc = BriefDocument(text: commentedBrief)
        try doc.setVoice(role: "guida", voice: "g1")
        #expect(doc.text.contains("voices:\n  narrator: n1  # narrator comment\n  lumo: l1\n  guida: g1\n\n# about the scenes"))
        try doc.removeVoice(role: "lumo")
        #expect(doc.text.contains("voices:\n  narrator: n1  # narrator comment\n  guida: g1\n\n# about the scenes"))
        try doc.removeVoice(role: "guida")
        try doc.removeVoice(role: "narrator")
        #expect(doc.text.contains("voices: {}\n\n# about the scenes"))
        #expect(doc.fields.voices == .value([]))
    }

    @Test func blockSequenceKeepsMapItemsVerbatim() throws {
        var doc = BriefDocument(text: commentedBrief)
        try doc.setPlugins(["astronomy", "new-one"])
        #expect(doc.text.contains("plugins:\n  - id: astronomy\n    version: \">=1\"\n  - new-one\nvoices:"))
        try doc.setPlugins(["generic", "astronomy"])
        #expect(doc.fields.plugins == .value(["generic", "astronomy"]))
        expectConfined(old: commentedBrief, new: doc.text, key: "plugins")
        try doc.setPlugins([])
        #expect(doc.text.contains("plugins: []\nvoices:"))
    }

    @Test func absentKeyIsInsertedInCanonicalPlace() throws {
        var doc = BriefDocument(text: commentedBrief)
        try doc.setFPS(25)
        expectInsertedLine(old: commentedBrief, new: doc.text, key: "fps")
        try doc.setLanguage("it")
        try doc.setMode("hybrid")
        try doc.setBudgetEUR(3)
        try doc.setDeliveries(["flat_2d"])
        #expect(doc.fields.fps == .value(25))
        #expect(doc.fields.language == .value("it"))
        #expect(doc.fields.deliveries == .value(["flat_2d"]))
        // mode goes right after name, before music
        #expect(doc.text.contains("name: Old name  # keep me\nmode: hybrid\nmusic:"))
    }

    @Test func insertionIntoTextWithoutFinalNewline() throws {
        let text = "id: x\nname: y"
        var doc = BriefDocument(text: text)
        try doc.setMode("hybrid")
        #expect(doc.text == "id: x\nname: y\nmode: hybrid")
        try doc.setMusicGain(0.5)
        #expect(doc.text == "id: x\nname: y\nmode: hybrid\nmusic: {gain: 0.5}")
        #expect(doc.fields.musicMood == .absent)
    }

    @Test func emptyAndNullValues() throws {
        var doc = BriefDocument(text: "id: x\nname:\nmusic:\nplugins: ~\n")
        #expect(doc.fields.name == .absent)
        try doc.setName("Nome")
        try doc.setMusicMood("calm")
        try doc.setPlugins(["generic"])
        #expect(doc.text == "id: x\nname: Nome\nmusic: {mood: calm}\nplugins: [generic]\n")
        var empty = BriefDocument(text: "# only a comment\n")
        try empty.setName("A")
        #expect(empty.text == "# only a comment\nname: A\n")
    }

    @Test func unparseableTextIsNeverRewritten() throws {
        let text = "id: x\nname: [unclosed\nfps: 24\n"
        var doc = BriefDocument(text: text)
        #expect(!doc.fields.isParseable)
        #expect(doc.fields.name == .unavailable)
        #expect(doc.fields.parseError != nil)
        #expect(throws: BriefEditError.unparseable) { try doc.setName("x") }
        #expect(throws: BriefEditError.unparseable) { try doc.setFPS(30) }
        #expect(doc.text == text)
    }

    @Test func unexpectedShapesAreUnavailable() throws {
        let text = "id: x\nname: {a: 1}\nmusic: loud\nvoices: [a, b]\nfps: &f 24\nplugins: [{x: 1}]\nbudget_eur: lots\n"
        var doc = BriefDocument(text: text)
        let f = doc.fields
        #expect(f.name == .unavailable)
        #expect(f.musicMood == .unavailable)
        #expect(f.musicGain == .unavailable)
        #expect(f.voices == .unavailable)
        #expect(f.fps == .unavailable)
        #expect(f.plugins == .unavailable)
        #expect(f.budgetEUR == .unavailable)
        #expect(throws: BriefEditError.unsupportedShape("name")) { try doc.setName("x") }
        #expect(throws: BriefEditError.unsupportedShape("music")) { try doc.setMusicGain(1) }
        #expect(throws: BriefEditError.unsupportedShape("fps")) { try doc.setFPS(1) }
        #expect(throws: BriefEditError.unsupportedShape("plugins")) { try doc.setPlugins(["a"]) }
        #expect(doc.text == text)
    }

    @Test func rootThatIsNotAMappingIsUnavailable() {
        let doc = BriefDocument(text: "- a\n- b\n")
        #expect(!doc.fields.isParseable)
        #expect(doc.fields.name == .unavailable)
    }

    @Test func multiLineScalarIsRewrittenWithinItsEntry() throws {
        let text = "id: x\nname: >\n  folded\n  text\n# keep\nfps: 24\n"
        var doc = BriefDocument(text: text)
        #expect(doc.fields.name == .value("folded text\n"))
        try doc.setName("short")
        #expect(doc.text == "id: x\nname: short\n# keep\nfps: 24\n")
    }

    @Test func setTextRereadsFields() {
        var doc = BriefDocument(text: "id: a\n")
        doc.setText("id: b\nfps: 12\n")
        #expect(doc.fields.productionID == "b")
        #expect(doc.fields.fps == .value(12))
    }
}
