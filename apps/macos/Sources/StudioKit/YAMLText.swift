import Foundation

/// The brief text as an array of Unicode scalars with its line structure.
///
/// Offsets are scalar offsets, which is also how libyaml/PyYAML count columns. Working on scalars
/// (not `Character`s) keeps `\r\n` as two units, so line terminators are never merged or lost.
struct YAMLText {
    var scalars: [Unicode.Scalar]
    /// Scalar offset at which each line starts. Always has at least one element.
    private(set) var lineStarts: [Int]

    init(_ text: String) {
        scalars = Array(text.unicodeScalars)
        lineStarts = YAMLText.computeLineStarts(scalars)
    }

    var string: String {
        var view = String.UnicodeScalarView()
        view.append(contentsOf: scalars)
        return String(view)
    }

    var lineCount: Int { lineStarts.count }

    /// The terminator used for new lines: CRLF when the file already uses it, else LF.
    var newline: String {
        for i in scalars.indices where scalars[i] == "\r" {
            if i + 1 < scalars.count, scalars[i + 1] == "\n" { return "\r\n" }
        }
        return "\n"
    }

    /// Whether the scalar is a line break for YAML (libyaml and PyYAML agree on this set).
    static func isBreak(_ s: Unicode.Scalar) -> Bool {
        s == "\n" || s == "\r" || s == "\u{85}" || s == "\u{2028}" || s == "\u{2029}"
    }

    static func computeLineStarts(_ scalars: [Unicode.Scalar]) -> [Int] {
        var starts = [0]
        var i = 0
        while i < scalars.count {
            let s = scalars[i]
            if s == "\r", i + 1 < scalars.count, scalars[i + 1] == "\n" {
                i += 2
                starts.append(i)
            } else if isBreak(s) {
                i += 1
                starts.append(i)
            } else {
                i += 1
            }
        }
        return starts
    }

    /// Offset of the first scalar of `line` (0-based). `line == lineCount` gives the end of text.
    func lineStart(_ line: Int) -> Int {
        line < lineStarts.count ? lineStarts[line] : scalars.count
    }

    /// Offset just past the content of `line`, before its terminator.
    func contentEnd(_ line: Int) -> Int {
        var end = lineStart(line + 1)
        let start = lineStart(line)
        if end > start, line + 1 < lineStarts.count {
            // strip the terminator ("\r\n" or one break scalar)
            if end - start >= 2, scalars[end - 2] == "\r", scalars[end - 1] == "\n" {
                end -= 2
            } else {
                end -= 1
            }
        }
        return end
    }

    /// Terminator of `line` ("" for a last line without a newline).
    func terminator(_ line: Int) -> String {
        let end = contentEnd(line)
        let next = lineStart(line + 1)
        return String(String.UnicodeScalarView(scalars[end..<next]))
    }

    func lineContent(_ line: Int) -> [Unicode.Scalar] {
        Array(scalars[lineStart(line)..<contentEnd(line)])
    }

    /// Offset for a 1-based line and column, as reported by libyaml/PyYAML marks.
    func offset(line: Int, column: Int) -> Int? {
        let l = line - 1
        guard l >= 0, l < lineCount else { return nil }
        let off = lineStart(l) + column - 1
        guard off >= lineStart(l), off <= contentEnd(l) else { return nil }
        return off
    }

    /// Line (0-based) containing `offset`.
    func line(of offset: Int) -> Int {
        var lo = 0, hi = lineStarts.count - 1
        while lo < hi {
            let mid = (lo + hi + 1) / 2
            if lineStarts[mid] <= offset { lo = mid } else { hi = mid - 1 }
        }
        return lo
    }

    /// Whether the line holds only whitespace, a comment, or a document end marker.
    func isBlankOrComment(_ line: Int) -> Bool {
        let content = lineContent(line)
        guard let first = content.firstIndex(where: { $0 != " " && $0 != "\t" }) else { return true }
        if content[first] == "#" { return true }
        if first == 0, content.count >= 3, content[0...2].elementsEqual(["." as Unicode.Scalar, ".", "."]) {
            return content[3...].allSatisfy { $0 == " " || $0 == "\t" }
        }
        return false
    }

    func indentation(_ line: Int) -> Int {
        lineContent(line).prefix(while: { $0 == " " }).count
    }

    mutating func replace(_ range: Range<Int>, with replacement: String) {
        scalars.replaceSubrange(range, with: Array(replacement.unicodeScalars))
        lineStarts = YAMLText.computeLineStarts(scalars)
    }

    func slice(_ range: Range<Int>) -> String {
        String(String.UnicodeScalarView(scalars[range]))
    }
}

/// Finds where YAML tokens end. Only single-line forms are handled; anything that would need
/// multi-line knowledge returns nil so the caller falls back to a safer edit or refuses it.
enum YAMLScanner {
    enum Context {
        /// A value in block context: ends before ` #` or the end of the line.
        case blockValue
        /// A key in block context: ends before `:` followed by a space or the end of the line.
        case blockKey
        /// Inside `[...]` or `{...}`: also ends before `,`, `]`, `}` and `: `.
        case flow
    }

    static func isSpace(_ s: Unicode.Scalar) -> Bool { s == " " || s == "\t" }

    /// End (exclusive) of the scalar starting at `start`, which must be on line content `line`
    /// (an array of scalars without the terminator). Returns nil when the scalar does not end on this line.
    static func scalarEnd(in line: [Unicode.Scalar], from start: Int, context: Context) -> Int? {
        guard start < line.count else { return start }
        let first = line[start]
        if first == "\"" {
            var i = start + 1
            while i < line.count {
                if line[i] == "\\" { i += 2; continue }
                if line[i] == "\"" { return i + 1 }
                i += 1
            }
            return nil
        }
        if first == "'" {
            var i = start + 1
            while i < line.count {
                if line[i] == "'" {
                    if i + 1 < line.count, line[i + 1] == "'" { i += 2; continue }
                    return i + 1
                }
                i += 1
            }
            return nil
        }
        if first == "|" || first == ">" { return nil }  // block scalar: spans the following lines
        var i = start
        var end = start
        while i < line.count {
            let c = line[i]
            if c == "#", i > start, isSpace(line[i - 1]) { break }
            if c == ":" {
                let next: Unicode.Scalar? = i + 1 < line.count ? line[i + 1] : nil
                let endsKey = next == nil || isSpace(next!) || (context == .flow && ",[]{}".unicodeScalars.contains(next!))
                if context != .blockValue, endsKey { break }
            }
            if context == .flow, ",[]{}".unicodeScalars.contains(c) { break }
            i += 1
            if !isSpace(c) { end = i }
        }
        return end
    }

    /// For a flow collection opening at `start` (`[` or `{`) on a single line, returns the offset just
    /// past the closing bracket and the ranges of its top-level items (whitespace trimmed).
    /// Returns nil if the collection does not close on this line or contains a comment.
    static func flowCollection(in line: [Unicode.Scalar], from start: Int) -> (end: Int, items: [Range<Int>])? {
        guard start < line.count, line[start] == "[" || line[start] == "{" else { return nil }
        var depth = 0
        var i = start
        var items: [Range<Int>] = []
        var itemStart = start + 1
        func closeItem(at end: Int) {
            var a = itemStart, b = end
            while a < b, isSpace(line[a]) { a += 1 }
            while b > a, isSpace(line[b - 1]) { b -= 1 }
            if a < b { items.append(a..<b) }
        }
        while i < line.count {
            let c = line[i]
            switch c {
            case "\"", "'":
                guard let e = scalarEnd(in: line, from: i, context: .flow) else { return nil }
                i = e
                continue
            case "#" where i > start && isSpace(line[i - 1]):
                return nil
            case "[", "{":
                depth += 1
            case "]", "}":
                depth -= 1
                if depth == 0 {
                    closeItem(at: i)
                    return (i + 1, items)
                }
            case "," where depth == 1:
                closeItem(at: i)
                itemStart = i + 1
            default:
                break
            }
            i += 1
        }
        return nil
    }

    /// Splits a flow-mapping item `key: value` into the key range and the value range (value may be empty).
    static func flowPair(in line: [Unicode.Scalar], item: Range<Int>) -> (key: Range<Int>, value: Range<Int>)? {
        guard let keyEnd = scalarEnd(in: line, from: item.lowerBound, context: .flow), keyEnd <= item.upperBound else {
            return nil
        }
        var i = keyEnd
        while i < item.upperBound, isSpace(line[i]) { i += 1 }
        guard i < item.upperBound, line[i] == ":" else { return nil }
        i += 1
        while i < item.upperBound, isSpace(line[i]) { i += 1 }
        return (item.lowerBound..<keyEnd, i..<item.upperBound)
    }
}

/// Writes scalars that PyYAML (YAML 1.1, the engine's parser) reads back as the same string.
enum YAMLEmitter {
    enum Style {
        case plain, singleQuoted, doubleQuoted
    }

    private static let indicators: Set<Unicode.Scalar> = Set("-?:,[]{}#&*!|>'\"%@`<=.+~".unicodeScalars)
    private static let reservedWords: Set<String> = [
        "y", "n", "yes", "no", "true", "false", "on", "off", "null", "~",
    ]

    /// Whether `s` can be written as a plain scalar (in block and flow context) and still read
    /// back as this exact string under YAML 1.1 and 1.2. Deliberately conservative.
    static func isPlainSafe(_ s: String) -> Bool {
        let u = Array(s.unicodeScalars)
        guard let first = u.first, let last = u.last else { return false }
        if YAMLScanner.isSpace(first) || YAMLScanner.isSpace(last) { return false }
        if indicators.contains(first) { return false }
        if first.properties.numericType != nil || ("0"..."9").contains(first) { return false }
        if reservedWords.contains(s.lowercased()) { return false }
        for c in u {
            if c.value < 0x20 || c.value == 0x7F || YAMLText.isBreak(c) || c == "\u{FEFF}" { return false }
            if c == ":" || c == "#" || c == "\t" { return false }
            if ",[]{}".unicodeScalars.contains(c) { return false }
        }
        return true
    }

    static func emit(_ s: String, preferring style: Style = .plain) -> String {
        switch style {
        case .plain:
            return isPlainSafe(s) ? s : doubleQuoted(s)
        case .singleQuoted:
            let printable = s.unicodeScalars.allSatisfy { !($0.value < 0x20 || $0.value == 0x7F || YAMLText.isBreak($0)) }
            return printable ? "'" + s.replacingOccurrences(of: "'", with: "''") + "'" : doubleQuoted(s)
        case .doubleQuoted:
            return doubleQuoted(s)
        }
    }

    static func doubleQuoted(_ s: String) -> String {
        var out = "\""
        for c in s.unicodeScalars {
            switch c {
            case "\\": out += "\\\\"
            case "\"": out += "\\\""
            case "\n": out += "\\n"
            case "\t": out += "\\t"
            case "\r": out += "\\r"
            case "\0": out += "\\0"
            case "\u{85}": out += "\\N"
            case "\u{2028}": out += "\\L"
            case "\u{2029}": out += "\\P"
            case "\u{FEFF}": out += "\\uFEFF"
            default:
                if c.value < 0x20 || c.value == 0x7F {
                    out += String(format: "\\x%02X", c.value)
                } else {
                    out.unicodeScalars.append(c)
                }
            }
        }
        return out + "\""
    }

    /// A number PyYAML reads as an int (integral values) or a float. Locale independent.
    static func number(_ d: Double) -> String? {
        guard d.isFinite else { return nil }
        if d == d.rounded(), abs(d) < 1e15 { return String(Int64(d)) }
        var s = "\(d)"  // shortest round-trip form, always with "." as separator
        // PyYAML's float pattern needs a "." in the mantissa and a signed exponent.
        if let e = s.firstIndex(where: { $0 == "e" || $0 == "E" }) {
            var mantissa = String(s[..<e])
            var exponent = String(s[s.index(after: e)...])
            if !mantissa.contains(".") { mantissa += ".0" }
            if !exponent.hasPrefix("-") && !exponent.hasPrefix("+") { exponent = "+" + exponent }
            s = mantissa + "e" + exponent
        }
        return s
    }

    static func integer(_ i: Int) -> String { String(i) }
}
