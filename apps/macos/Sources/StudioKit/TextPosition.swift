import Foundation

/// Converts the bridge's issue positions (1-based line, 1-based column in Unicode code points, as
/// PyYAML marks count them) into positions usable by a text editor.
///
/// Line breaks are the ones PyYAML counts: `\n`, `\r\n` (once), a lone `\r`, U+0085, U+2028, U+2029.
/// Out-of-range values are clamped, because issues can refer to an older version of the text.
public enum TextPosition {
    /// The `String.Index` for a position, rounded down to a `Character` boundary.
    /// A nil column means the start of the line.
    public static func index(in text: String, line: Int, column: Int?) -> String.Index {
        let scalars = text.unicodeScalars
        var i = scalars.startIndex
        var currentLine = 1
        let targetLine = max(1, line)
        while currentLine < targetLine, i < scalars.endIndex {
            let s = scalars[i]
            let next = scalars.index(after: i)
            if s == "\r", next < scalars.endIndex, scalars[next] == "\n" {
                i = scalars.index(after: next)
                currentLine += 1
            } else {
                i = next
                if YAMLText.isBreak(s) { currentLine += 1 }
            }
        }
        var remaining = max(1, column ?? 1) - 1
        while remaining > 0, i < scalars.endIndex, !YAMLText.isBreak(scalars[i]) {
            i = scalars.index(after: i)
            remaining -= 1
        }
        return roundDown(i, in: text)
    }

    /// The UTF-16 offset for a position (what `NSTextView` and `NSRange` use).
    public static func utf16Offset(in text: String, line: Int, column: Int?) -> Int {
        text.utf16.distance(from: text.startIndex, to: index(in: text, line: line, column: column))
    }

    private static func roundDown(_ index: String.Index, in text: String) -> String.Index {
        var i = index
        while i > text.startIndex, i.samePosition(in: text) == nil {
            i = text.utf16.index(before: i)
        }
        return i
    }
}
