import Foundation

/// Splits the bytes of the data channel into complete lines.
///
/// Lines are split on the byte `0x0A` only (never on `\r` or Unicode line separators), so a
/// multi-byte UTF-8 character split across two reads is reassembled before anyone decodes it:
/// `0x0A` never occurs inside a multi-byte UTF-8 sequence. Empty lines are dropped. A line longer
/// than `maxLineLength` is discarded up to its newline, so a broken server cannot exhaust memory.
struct LineFramer: Sendable {
    static let defaultMaxLineLength = 64 * 1024 * 1024

    let maxLineLength: Int
    private var buffer: [UInt8] = []
    private var discarding = false
    /// Number of oversized lines thrown away so far.
    private(set) var discardedLines = 0

    init(maxLineLength: Int = LineFramer.defaultMaxLineLength) {
        self.maxLineLength = maxLineLength
    }

    /// Bytes received after the last newline.
    var pendingByteCount: Int { buffer.count }

    /// Adds a chunk and returns the lines it completes, without their newline.
    mutating func append(_ chunk: Data) -> [Data] {
        var lines: [Data] = []
        var start = chunk.startIndex
        while let newline = chunk[start...].firstIndex(of: 0x0A) {
            if discarding {
                discarding = false
            } else {
                buffer.append(contentsOf: chunk[start..<newline])
                if buffer.count > maxLineLength {
                    discardedLines += 1
                } else if !buffer.isEmpty {
                    lines.append(Data(buffer))
                }
            }
            buffer.removeAll(keepingCapacity: true)
            start = chunk.index(after: newline)
        }
        if !discarding {
            buffer.append(contentsOf: chunk[start...])
            if buffer.count > maxLineLength {
                buffer.removeAll()
                discarding = true
                discardedLines += 1
            }
        }
        return lines
    }
}
