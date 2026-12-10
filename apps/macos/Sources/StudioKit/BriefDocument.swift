import Foundation
import Yams

/// State of one form field read from the brief text.
public enum BriefField<Value: Sendable & Equatable>: Sendable, Equatable {
    /// The key is not in the brief (or is null): the form shows an empty value; editing inserts it.
    case absent
    case value(Value)
    /// The text cannot be parsed or the entry has a shape the form does not handle (anchors, tags,
    /// nested values, ...). The form shows the field as unavailable and never rewrites it.
    case unavailable

    public var value: Value? {
        if case .value(let v) = self { return v }
        return nil
    }

    public var isEditable: Bool { self != .unavailable }
}

/// One `voices` entry: a role (`narrator`, a character id) and the voice id it uses.
public struct VoiceAssignment: Sendable, Equatable, Hashable {
    public var role: String
    public var voice: String

    public init(role: String, voice: String) {
        self.role = role
        self.voice = voice
    }
}

/// The values the form shows, read from the YAML text with Yams.
public struct BriefFields: Sendable, Equatable {
    /// False when the text is not valid YAML or its root is not a mapping.
    public var isParseable: Bool
    /// The parser's message when the text is not valid YAML (technical, not localized).
    public var parseError: String?
    /// Top-level `id`, when it is a plain string.
    public var productionID: String?
    public var name: BriefField<String>
    public var language: BriefField<String>
    public var mode: BriefField<String>
    public var plugins: BriefField<[String]>
    public var deliveries: BriefField<[String]>
    public var voices: BriefField<[VoiceAssignment]>
    public var musicMood: BriefField<String>
    public var musicGain: BriefField<Double>
    public var budgetEUR: BriefField<Double>
    public var fps: BriefField<Int>

    static let unavailable = BriefFields(
        isParseable: false, parseError: nil, productionID: nil, name: .unavailable, language: .unavailable,
        mode: .unavailable, plugins: .unavailable, deliveries: .unavailable, voices: .unavailable,
        musicMood: .unavailable, musicGain: .unavailable, budgetEUR: .unavailable, fps: .unavailable)
}

public enum BriefEditError: Error, Sendable, Equatable {
    /// The text is not a YAML mapping: no form edit is possible.
    case unparseable
    /// The field's entry has a shape the form does not rewrite.
    case unsupportedShape(String)
    /// The new value cannot be written (for example a non-finite number).
    case invalidValue
    /// The patched text did not read back as expected; the edit was discarded.
    case verificationFailed(String)
}

/// Production modes and delivery formats accepted by the engine (`core/model.py`).
public enum BriefVocabulary {
    public static let modes = ["generative", "procedural", "asset_based", "hybrid"]
    public static let deliveries = ["flat_2d", "stereo_3d", "vr180", "vr360", "fulldome", "spatial_video", "interactive"]
}

/// A production brief. The YAML text is the single source of truth: the form fields are read from it,
/// and every form edit is a targeted patch of the text that leaves all other bytes untouched.
public struct BriefDocument: Sendable, Equatable {
    public private(set) var text: String
    public private(set) var fields: BriefFields

    public init(text: String) {
        self.text = text
        self.fields = BriefDocument.readFields(text)
    }

    public mutating func setText(_ newText: String) {
        guard newText != text else { return }
        text = newText
        fields = BriefDocument.readFields(newText)
    }

    // MARK: - Form edits

    public mutating func setName(_ value: String) throws {
        try setTopLevelString("name", value, current: fields.name, read: \.name)
    }

    public mutating func setLanguage(_ value: String) throws {
        try setTopLevelString("language", value, current: fields.language, read: \.language)
    }

    public mutating func setMode(_ value: String) throws {
        try setTopLevelString("mode", value, current: fields.mode, read: \.mode)
    }

    public mutating func setBudgetEUR(_ value: Double) throws {
        guard let emitted = YAMLEmitter.number(value) else { throw BriefEditError.invalidValue }
        if fields.budgetEUR == .value(value) { return }
        try apply(key: "budget_eur", current: fields.budgetEUR) { patcher in
            try patcher.setScalar(key: "budget_eur") { _ in emitted }
        } verify: { $0.budgetEUR == .value(value) }
    }

    public mutating func setFPS(_ value: Int) throws {
        if fields.fps == .value(value) { return }
        try apply(key: "fps", current: fields.fps) { patcher in
            try patcher.setScalar(key: "fps") { _ in YAMLEmitter.integer(value) }
        } verify: { $0.fps == .value(value) }
    }

    /// Sets the plugin ids. Existing entries (including `{id: ..., ...}` maps) are kept verbatim.
    public mutating func setPlugins(_ ids: [String]) throws {
        if fields.plugins == .value(ids) || (fields.plugins == .absent && ids.isEmpty) { return }
        try apply(key: "plugins", current: fields.plugins) { patcher in
            try patcher.setSequence(key: "plugins", items: ids)
        } verify: { $0.plugins == .value(ids) }
    }

    public mutating func setDeliveries(_ ids: [String]) throws {
        if fields.deliveries == .value(ids) || (fields.deliveries == .absent && ids.isEmpty) { return }
        try apply(key: "deliveries", current: fields.deliveries) { patcher in
            try patcher.setSequence(key: "deliveries", items: ids)
        } verify: { $0.deliveries == .value(ids) }
    }

    /// Sets the voice of `role`, adding the role if needed. Other roles keep their order and text.
    public mutating func setVoice(role: String, voice: String) throws {
        let current = fields.voices.value ?? []
        if current.contains(VoiceAssignment(role: role, voice: voice)) { return }
        var expected = current
        if let i = expected.firstIndex(where: { $0.role == role }) {
            expected[i].voice = voice
        } else {
            expected.append(VoiceAssignment(role: role, voice: voice))
        }
        try apply(key: "voices", current: fields.voices) { patcher in
            try patcher.setMapChild(key: "voices", child: role) { style in YAMLEmitter.emit(voice, preferring: style) }
        } verify: { $0.voices == .value(expected) }
    }

    public mutating func removeVoice(role: String) throws {
        guard let current = fields.voices.value, current.contains(where: { $0.role == role }) else {
            if fields.voices == .unavailable { throw BriefEditError.unsupportedShape("voices") }
            return
        }
        let expected = current.filter { $0.role != role }
        try apply(key: "voices", current: fields.voices) { patcher in
            try patcher.removeMapChild(key: "voices", child: role)
        } verify: { $0.voices == .value(expected) }
    }

    public mutating func setMusicMood(_ value: String) throws {
        if fields.musicMood == .value(value) { return }
        let gain = fields.musicGain
        try apply(key: "music", current: fields.musicMood) { patcher in
            try patcher.setMapChild(key: "music", child: "mood") { style in YAMLEmitter.emit(value, preferring: style) }
        } verify: { $0.musicMood == .value(value) && $0.musicGain == gain }
    }

    public mutating func setMusicGain(_ value: Double) throws {
        guard let emitted = YAMLEmitter.number(value) else { throw BriefEditError.invalidValue }
        if fields.musicGain == .value(value) { return }
        let mood = fields.musicMood
        try apply(key: "music", current: fields.musicGain) { patcher in
            try patcher.setMapChild(key: "music", child: "gain") { _ in emitted }
        } verify: { $0.musicGain == .value(value) && $0.musicMood == mood }
    }

    // MARK: - Edit plumbing

    private mutating func setTopLevelString(_ key: String, _ value: String, current: BriefField<String>,
                                            read: KeyPath<BriefFields, BriefField<String>>) throws {
        if current == .value(value) { return }
        try apply(key: key, current: current) { patcher in
            try patcher.setScalar(key: key) { style in YAMLEmitter.emit(value, preferring: style) }
        } verify: { $0[keyPath: read] == .value(value) }
    }

    /// Runs a patch and checks the invariant: the target reads back as expected and every other
    /// top-level entry is unchanged. On any failure the text is left as it was.
    private mutating func apply<V>(key: String, current: BriefField<V>, patch: (inout TextPatcher) throws -> Void,
                                   verify: (BriefFields) -> Bool) throws {
        guard fields.isParseable else { throw BriefEditError.unparseable }
        guard current != .unavailable else { throw BriefEditError.unsupportedShape(key) }
        var patcher = try TextPatcher(text: text)
        try patch(&patcher)
        let newText = patcher.text.string
        let newFields = BriefDocument.readFields(newText)
        guard newFields.isParseable, verify(newFields) else {
            throw BriefEditError.verificationFailed(key)
        }
        guard BriefDocument.otherEntriesUnchanged(old: text, new: newText, except: key) else {
            throw BriefEditError.verificationFailed(key)
        }
        text = newText
        fields = newFields
    }

    static func otherEntriesUnchanged(old: String, new: String, except key: String) -> Bool {
        guard case .mapping(let a)? = try? Yams.compose(yaml: old),
              case .mapping(let b)? = try? Yams.compose(yaml: new) else {
            // An empty document has no other entries to compare.
            return (try? Yams.compose(yaml: old)) == .some(nil)
        }
        func others(_ m: Node.Mapping) -> [(String?, Node)] {
            m.compactMap { pair in pair.key.scalar?.string == key ? nil : (pair.key.scalar?.string, pair.value) }
        }
        let x = others(a), y = others(b)
        guard x.count == y.count else { return false }
        return zip(x, y).allSatisfy { $0.0 == $1.0 && $0.1 == $1.1 }
    }

    // MARK: - Reading

    static func readFields(_ text: String) -> BriefFields {
        let root: Node?
        do {
            root = try Yams.compose(yaml: text)
        } catch {
            var f = BriefFields.unavailable
            f.parseError = String(describing: error)
            return f
        }
        guard let root else {
            // Empty document (only comments or blank lines): every field is absent.
            return BriefFields(isParseable: true, parseError: nil, productionID: nil, name: .absent, language: .absent,
                               mode: .absent, plugins: .absent, deliveries: .absent, voices: .absent, musicMood: .absent,
                               musicGain: .absent, budgetEUR: .absent, fps: .absent)
        }
        guard case .mapping(let map) = root else { return .unavailable }
        let reader = NodeReader(text: YAMLText(text))
        func value(_ key: String) -> Node? { map.first(where: { $0.key.scalar?.string == key })?.value }

        var f = BriefFields.unavailable
        f.isParseable = true
        f.productionID = reader.string(value("id")).value
        f.name = reader.string(value("name"))
        f.language = reader.string(value("language"))
        f.mode = reader.string(value("mode"))
        f.plugins = reader.idList(value("plugins"), allowMaps: true)
        f.deliveries = reader.idList(value("deliveries"), allowMaps: false)
        f.voices = reader.voices(value("voices"))
        f.budgetEUR = reader.double(value("budget_eur"))
        f.fps = reader.int(value("fps"))
        let music = value("music")
        switch music {
        case nil:
            f.musicMood = .absent
            f.musicGain = .absent
        case .some(.scalar(let s)) where NodeReader.isNull(s) && !reader.isDecorated(music!):
            f.musicMood = .absent
            f.musicGain = .absent
        case .some(.mapping(let m)) where !reader.isDecorated(music!):
            let child = { (k: String) in m.first(where: { $0.key.scalar?.string == k })?.value }
            f.musicMood = reader.string(child("mood"))
            f.musicGain = reader.double(child("gain"))
        default:
            f.musicMood = .unavailable
            f.musicGain = .unavailable
        }
        return f
    }
}

/// Converts Yams nodes into form values.
struct NodeReader {
    let text: YAMLText

    static func isNull(_ s: Node.Scalar) -> Bool {
        (s.style == .plain || s.style == .any) && ["", "~", "null", "Null", "NULL"].contains(s.string)
    }

    /// Anchors, tags and aliases make a node unsafe to patch; the form leaves such entries alone.
    func isDecorated(_ node: Node) -> Bool {
        if case .alias = node { return true }
        guard let mark = node.mark, let off = text.offset(line: mark.line, column: mark.column),
              off < text.scalars.count else { return false }
        return ["&", "!", "*"].contains(text.scalars[off])
    }

    func string(_ node: Node?) -> BriefField<String> {
        guard let node else { return .absent }
        guard !isDecorated(node), case .scalar(let s) = node else { return .unavailable }
        return NodeReader.isNull(s) ? .absent : .value(s.string)
    }

    func double(_ node: Node?) -> BriefField<Double> {
        guard let node else { return .absent }
        guard !isDecorated(node), case .scalar(let s) = node else { return .unavailable }
        if NodeReader.isNull(s) { return .absent }
        guard let d = Double(s.string), d.isFinite else { return .unavailable }
        return .value(d)
    }

    func int(_ node: Node?) -> BriefField<Int> {
        guard let node else { return .absent }
        guard !isDecorated(node), case .scalar(let s) = node else { return .unavailable }
        if NodeReader.isNull(s) { return .absent }
        guard let i = Int(s.string) else { return .unavailable }
        return .value(i)
    }

    func idList(_ node: Node?, allowMaps: Bool) -> BriefField<[String]> {
        guard let node else { return .absent }
        if isDecorated(node) { return .unavailable }
        if case .scalar(let s) = node, NodeReader.isNull(s) { return .absent }
        guard case .sequence(let seq) = node else { return .unavailable }
        var ids: [String] = []
        for item in seq {
            guard let id = NodeReader.itemID(item, allowMaps: allowMaps), !isDecorated(item) else { return .unavailable }
            ids.append(id)
        }
        return .value(ids)
    }

    /// Identity of a list item: a plain scalar, or the `id` of a map entry (`{id: generic, ...}`).
    static func itemID(_ item: Node, allowMaps: Bool) -> String? {
        switch item {
        case .scalar(let s) where !isNull(s):
            return s.string
        case .mapping(let m) where allowMaps:
            guard let id = m.first(where: { $0.key.scalar?.string == "id" })?.value.scalar, !isNull(id) else { return nil }
            return id.string
        default:
            return nil
        }
    }

    func voices(_ node: Node?) -> BriefField<[VoiceAssignment]> {
        guard let node else { return .absent }
        if isDecorated(node) { return .unavailable }
        if case .scalar(let s) = node, NodeReader.isNull(s) { return .absent }
        guard case .mapping(let m) = node else { return .unavailable }
        var result: [VoiceAssignment] = []
        for pair in m {
            guard case .scalar(let k) = pair.key, case .scalar(let v) = pair.value,
                  !isDecorated(pair.key), !isDecorated(pair.value) else { return .unavailable }
            result.append(VoiceAssignment(role: k.string, voice: NodeReader.isNull(v) ? "" : v.string))
        }
        return .value(result)
    }
}
