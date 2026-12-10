import Foundation
import Yams

/// Applies one targeted edit to a brief's text. Only the lines of the edited top-level entry change
/// (or one inserted line when the key is absent); everything else is kept byte for byte.
///
/// Supported shapes: a scalar value; a flow sequence or flow map written on the key's line; a block
/// sequence; a one-level block map. Anything else throws `BriefEditError.unsupportedShape`.
struct TextPatcher {
    private(set) var text: YAMLText
    private let entries: [Entry]

    struct Entry {
        var key: String
        var keyNode: Node
        var value: Node
        /// First line (0-based) of the entry: the key's line.
        var startLine: Int
        /// One past the last line of the entry, trailing blank and comment-only lines excluded.
        var endLine: Int
    }

    /// Canonical order used to place a key that is not in the brief yet.
    static let canonicalOrder = [
        "id", "name", "project", "type", "mode", "plugins", "language", "voices", "budget_eur", "fps", "deliveries",
        "style", "music", "approval", "continuity", "sources", "claims", "environments", "characters", "props", "scenes",
    ]

    init(text string: String) throws {
        text = YAMLText(string)
        let root: Node?
        do { root = try Yams.compose(yaml: string) } catch { throw BriefEditError.unparseable }
        guard let root else {
            entries = []
            return
        }
        guard case .mapping(let map) = root, !TextPatcher.isFlow(root, in: text) else { throw BriefEditError.unparseable }
        var found: [Entry] = []
        for pair in map {
            guard case .scalar(let k) = pair.key, let mark = pair.key.mark, mark.column == 1 else { continue }
            found.append(Entry(key: k.string, keyNode: pair.key, value: pair.value, startLine: mark.line - 1, endLine: 0))
        }
        found.sort { $0.startLine < $1.startLine }
        for i in found.indices {
            var end = i + 1 < found.count ? found[i + 1].startLine : text.lineCount
            while end - 1 > found[i].startLine, text.isBlankOrComment(end - 1) { end -= 1 }
            found[i].endLine = end
        }
        entries = found
    }

    private var nl: String { text.newline }

    private func entry(_ key: String) -> Entry? { entries.first { $0.key == key } }

    // MARK: - Operations

    /// Sets a top-level scalar. `emit` receives the current quoting style so it can be kept.
    mutating func setScalar(key: String, emit: (YAMLEmitter.Style) -> String) throws {
        guard let e = entry(key) else {
            insertEntry(key: key, valueText: emit(.plain))
            return
        }
        guard case .scalar(let s) = e.value, !isDecorated(e.value) else { throw BriefEditError.unsupportedShape(key) }
        let newValue = emit(TextPatcher.style(of: s))
        if !NodeReader.isNull(s), let range = singleLineValueRange(of: e.value, onLine: e.startLine, entryEnd: e.endLine,
                                                                   context: .blockValue) {
            text.replace(range, with: newValue)
        } else {
            try rewriteEntry(e, valueText: newValue)
        }
    }

    /// Sets a top-level list of ids. Items whose id is kept are reused verbatim (map entries included).
    mutating func setSequence(key: String, items ids: [String]) throws {
        guard let e = entry(key) else {
            insertEntry(key: key, valueText: flowList(ids.map { YAMLEmitter.emit($0) }))
            return
        }
        if isDecorated(e.value) { throw BriefEditError.unsupportedShape(key) }
        if case .scalar(let s) = e.value, NodeReader.isNull(s) {
            try rewriteEntry(e, valueText: flowList(ids.map { YAMLEmitter.emit($0) }))
            return
        }
        guard case .sequence(let seq) = e.value else { throw BriefEditError.unsupportedShape(key) }
        let nodes = Array(seq)
        let itemIDs = try nodes.map { node -> String in
            guard let id = NodeReader.itemID(node, allowMaps: true) else { throw BriefEditError.unsupportedShape(key) }
            return id
        }

        if TextPatcher.isFlow(e.value, in: text) {
            guard let (range, itemRanges) = flowRange(of: e.value, onLine: e.startLine, entryEnd: e.endLine),
                  itemRanges.count == nodes.count else { throw BriefEditError.unsupportedShape(key) }
            var raw: [String: String] = [:]
            for (id, r) in zip(itemIDs, itemRanges) where raw[id] == nil { raw[id] = text.slice(r) }
            text.replace(range, with: flowList(ids.map { raw[$0] ?? YAMLEmitter.emit($0) }))
            return
        }

        // Block sequence: one chunk of lines per item.
        let chunks = try blockChunks(of: e, count: nodes.count, isItemLine: { content, indent in
            indent < content.count && content[indent] == "-" && (indent + 1 == content.count || YAMLScanner.isSpace(content[indent + 1]))
        }, nodeLines: nodes.map { $0.mark.map { $0.line - 1 } })
        if ids.isEmpty {
            try rewriteEntry(e, valueText: "[]")
            return
        }
        var raw: [String: String] = [:]
        for (id, c) in zip(itemIDs, chunks.ranges) where raw[id] == nil { raw[id] = text.slice(c) }
        let indent = String(repeating: " ", count: chunks.indent)
        let body = ids.map { raw[$0] ?? indent + "- " + YAMLEmitter.emit($0) }.joined(separator: nl)
        text.replace(chunks.ranges.first!.lowerBound..<chunks.ranges.last!.upperBound, with: body)
    }

    /// Sets the scalar value of `child` in the top-level map `key`, adding the child (or the map) if needed.
    mutating func setMapChild(key: String, child: String, emit: (YAMLEmitter.Style) -> String) throws {
        let childKey = YAMLEmitter.emit(child)
        guard let e = entry(key) else {
            insertEntry(key: key, valueText: "{" + childKey + ": " + emit(.plain) + "}")
            return
        }
        if isDecorated(e.value) { throw BriefEditError.unsupportedShape(key) }
        if case .scalar(let s) = e.value, NodeReader.isNull(s) {
            try rewriteEntry(e, valueText: "{" + childKey + ": " + emit(.plain) + "}")
            return
        }
        guard case .mapping(let map) = e.value else { throw BriefEditError.unsupportedShape(key) }
        let pairs = Array(map)
        let index = pairs.firstIndex { $0.key.scalar?.string == child }
        if let index {
            let v = pairs[index].value
            guard case .scalar(let s) = v, !isDecorated(v) else { throw BriefEditError.unsupportedShape(key) }
            let newValue = emit(TextPatcher.style(of: s))
            if TextPatcher.isFlow(e.value, in: text) {
                guard let (_, items) = flowRange(of: e.value, onLine: e.startLine, entryEnd: e.endLine),
                      items.count == pairs.count else { throw BriefEditError.unsupportedShape(key) }
                let line = text.lineContent(e.startLine)
                let base = text.lineStart(e.startLine)
                let local = (items[index].lowerBound - base)..<(items[index].upperBound - base)
                guard let pair = YAMLScanner.flowPair(in: line, item: local) else { throw BriefEditError.unsupportedShape(key) }
                if pair.value.isEmpty {
                    let keyEnd = base + pair.key.upperBound
                    text.replace(keyEnd..<(base + local.upperBound), with: ": " + newValue)
                } else {
                    text.replace((base + pair.value.lowerBound)..<(base + pair.value.upperBound), with: newValue)
                }
                return
            }
            let chunks = try blockMapChunks(of: e, pairs: pairs)
            let chunk = chunks.ranges[index]
            let childLine = text.line(of: chunk.lowerBound)
            // Comment lines that follow the child belong to the chunk but not to its value: keep them.
            var lastValueLine = text.line(of: chunk.upperBound)
            while lastValueLine > childLine, text.isBlankOrComment(lastValueLine) { lastValueLine -= 1 }
            if !NodeReader.isNull(s), lastValueLine == childLine,
               let range = singleLineValueRange(of: v, onLine: childLine, entryEnd: childLine + 1, context: .blockValue) {
                text.replace(range, with: newValue)
            } else {
                let keyRaw = try keyText(of: pairs[index].key, line: childLine)
                text.replace(chunk.lowerBound..<text.contentEnd(lastValueLine),
                             with: String(repeating: " ", count: chunks.indent) + keyRaw + ": " + newValue)
            }
            return
        }
        // Add the child.
        let newValue = emit(.plain)
        if TextPatcher.isFlow(e.value, in: text) {
            guard let (range, items) = flowRange(of: e.value, onLine: e.startLine, entryEnd: e.endLine),
                  items.count == pairs.count else { throw BriefEditError.unsupportedShape(key) }
            if let last = items.last {
                text.replace(last.upperBound..<last.upperBound, with: ", " + childKey + ": " + newValue)
            } else {
                text.replace(range, with: "{" + childKey + ": " + newValue + "}")
            }
            return
        }
        let chunks = try blockMapChunks(of: e, pairs: pairs)
        let end = chunks.ranges.last!.upperBound
        text.replace(end..<end, with: nl + String(repeating: " ", count: chunks.indent) + childKey + ": " + newValue)
    }

    mutating func removeMapChild(key: String, child: String) throws {
        guard let e = entry(key) else { return }
        guard case .mapping(let map) = e.value, !isDecorated(e.value) else { throw BriefEditError.unsupportedShape(key) }
        let pairs = Array(map)
        guard let index = pairs.firstIndex(where: { $0.key.scalar?.string == child }) else { return }
        if TextPatcher.isFlow(e.value, in: text) {
            guard let (range, items) = flowRange(of: e.value, onLine: e.startLine, entryEnd: e.endLine),
                  items.count == pairs.count else { throw BriefEditError.unsupportedShape(key) }
            var kept = items.map { text.slice($0) }
            kept.remove(at: index)
            text.replace(range, with: "{" + kept.joined(separator: ", ") + "}")
            return
        }
        let chunks = try blockMapChunks(of: e, pairs: pairs)
        if pairs.count == 1 {
            try rewriteEntry(e, valueText: "{}")
            return
        }
        let chunk = chunks.ranges[index]
        if index + 1 < chunks.ranges.count {
            // Remove the chunk and its terminator: the next chunk starts at the following line.
            text.replace(chunk.lowerBound..<text.lineStart(text.line(of: chunks.ranges[index + 1].lowerBound)), with: "")
        } else {
            // Last chunk: remove the terminator before it so the entry's own final terminator stays.
            let prevEnd = chunks.ranges[index - 1].upperBound
            text.replace(prevEnd..<chunk.upperBound, with: "")
        }
    }

    // MARK: - Helpers

    /// Whether a collection is written in flow style. Read from the text: Yams 6.3.0 takes the
    /// collection style from the end event, so `Node.Sequence.style`/`Node.Mapping.style` are unreliable.
    static func isFlow(_ node: Node, in text: YAMLText) -> Bool {
        guard let mark = node.mark, let off = text.offset(line: mark.line, column: mark.column),
              off < text.scalars.count else { return false }
        return text.scalars[off] == "[" || text.scalars[off] == "{"
    }

    static func style(of s: Node.Scalar) -> YAMLEmitter.Style {
        switch s.style {
        case .singleQuoted: return .singleQuoted
        case .doubleQuoted: return .doubleQuoted
        default: return .plain
        }
    }

    private func isDecorated(_ node: Node) -> Bool { NodeReader(text: text).isDecorated(node) }

    private func flowList(_ items: [String]) -> String { "[" + items.joined(separator: ", ") + "]" }

    /// Range of a single-line scalar value that starts on `line`, when the entry has no other lines.
    private func singleLineValueRange(of node: Node, onLine line: Int, entryEnd: Int,
                                      context: YAMLScanner.Context) -> Range<Int>? {
        guard entryEnd == line + 1, let mark = node.mark, mark.line - 1 == line,
              let start = text.offset(line: mark.line, column: mark.column) else { return nil }
        let content = text.lineContent(line)
        let base = text.lineStart(line)
        guard let end = YAMLScanner.scalarEnd(in: content, from: start - base, context: context), end > start - base else {
            return nil
        }
        return start..<(base + end)
    }

    /// The whole `[...]`/`{...}` range and its item ranges, for a flow collection on the entry's single line.
    private func flowRange(of node: Node, onLine line: Int, entryEnd: Int) -> (Range<Int>, [Range<Int>])? {
        guard entryEnd == line + 1, let mark = node.mark, mark.line - 1 == line,
              let start = text.offset(line: mark.line, column: mark.column) else { return nil }
        let base = text.lineStart(line)
        guard let (end, items) = YAMLScanner.flowCollection(in: text.lineContent(line), from: start - base) else {
            return nil
        }
        return (start..<(base + end), items.map { (base + $0.lowerBound)..<(base + $0.upperBound) })
    }

    /// Raw text of a key from its mark up to the end of the key token.
    private func keyText(of key: Node, line: Int) throws -> String {
        guard let mark = key.mark, let start = text.offset(line: mark.line, column: mark.column) else {
            throw BriefEditError.unsupportedShape("key")
        }
        let base = text.lineStart(line)
        guard let end = YAMLScanner.scalarEnd(in: text.lineContent(line), from: start - base, context: .blockKey) else {
            throw BriefEditError.unsupportedShape("key")
        }
        return text.slice(start..<(base + end))
    }

    /// Replaces the whole entry with `key: value` on one line (keeps the key exactly as written).
    private mutating func rewriteEntry(_ e: Entry, valueText: String) throws {
        let keyRaw = try keyText(of: e.keyNode, line: e.startLine)
        text.replace(text.lineStart(e.startLine)..<text.contentEnd(e.endLine - 1), with: keyRaw + ": " + valueText)
    }

    private mutating func insertEntry(key: String, valueText: String) {
        let line = key + ": " + valueText
        let rank = { (k: String) in TextPatcher.canonicalOrder.firstIndex(of: k) ?? Int.max }
        let myRank = rank(key)
        let preceding = entries.filter { rank($0.key) < myRank }.max { rank($0.key) < rank($1.key) }
        if let preceding {
            if preceding.endLine < text.lineCount {
                let at = text.lineStart(preceding.endLine)
                text.replace(at..<at, with: line + nl)
            } else {
                let at = text.scalars.count
                text.replace(at..<at, with: nl + line)
            }
        } else if let first = entries.min(by: { $0.startLine < $1.startLine }) {
            let at = text.lineStart(first.startLine)
            text.replace(at..<at, with: line + nl)
        } else {
            let at = text.scalars.count
            let needsBreak = at > 0 && !YAMLText.isBreak(text.scalars[at - 1])
            text.replace(at..<at, with: (needsBreak ? nl : "") + line + nl)
        }
    }

    struct Chunks {
        var indent: Int
        /// Item ranges, from the item's line start to the end of its last line's content (no terminator).
        var ranges: [Range<Int>]
    }

    /// Splits the lines after the key line into one chunk per item of a block collection.
    /// `nodeLines` are the lines Yams reports for each item; they must match the detected item lines.
    private func blockChunks(of e: Entry, count: Int, isItemLine: ([Unicode.Scalar], Int) -> Bool,
                             nodeLines: [Int?]) throws -> Chunks {
        guard let firstLine = (e.startLine + 1..<e.endLine).first(where: { !text.isBlankOrComment($0) }) else {
            throw BriefEditError.unsupportedShape(e.key)
        }
        let indent = text.indentation(firstLine)
        var itemLines: [Int] = []
        for l in firstLine..<e.endLine where !text.isBlankOrComment(l) && text.indentation(l) == indent {
            guard isItemLine(text.lineContent(l), indent) else { throw BriefEditError.unsupportedShape(e.key) }
            itemLines.append(l)
        }
        guard itemLines.count == count, nodeLines.count == count,
              zip(itemLines, nodeLines).allSatisfy({ $0 == $1 }) else { throw BriefEditError.unsupportedShape(e.key) }
        var ranges: [Range<Int>] = []
        for (i, l) in itemLines.enumerated() {
            var last = (i + 1 < itemLines.count ? itemLines[i + 1] : e.endLine) - 1
            while last > l, text.isBlankOrComment(last), i + 1 == itemLines.count { last -= 1 }
            ranges.append(text.lineStart(l)..<text.contentEnd(last))
        }
        return Chunks(indent: indent, ranges: ranges)
    }

    private func blockMapChunks(of e: Entry, pairs: [(key: Node, value: Node)]) throws -> Chunks {
        try blockChunks(of: e, count: pairs.count, isItemLine: { content, indent in
            indent < content.count && content[indent] != "-" && content[indent] != "?"
        }, nodeLines: pairs.map { pair in
            // The key must start the line, at the chunk's indentation.
            pair.key.mark.map { $0.line - 1 }
        })
    }
}
