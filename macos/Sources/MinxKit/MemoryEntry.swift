import Foundation

/// One line of minx's memory listing, split into the parts the archive shows.
public struct MemoryEntry: Equatable, Sendable {
    public let id: String  // empty for a search hit, which carries no id, so lists identify entries by position
    public let meta: String
    public let text: String

    public init(id: String, meta: String, text: String) {
        self.id = id
        self.meta = meta
        self.text = text
    }

    /// (id, stamp and tier, text) from a memory listing line; nil for any other line.
    public static func listed(_ line: String) -> MemoryEntry? {
        guard let separator = line.range(of: "  "), line.hasPrefix("id:") else { return nil }
        let head = String(line[line.startIndex..<separator.lowerBound])
        let (meta, text) = split(String(line[separator.upperBound...]))
        return MemoryEntry(id: String(head.dropFirst("id:".count)), meta: meta, text: text)
    }

    /// (stamp and tier, text) from a formatted memory entry.
    public static func split(_ line: String) -> (meta: String, text: String) {
        guard line.hasPrefix("["), let closed = line.range(of: "] ") else { return ("", line) }
        return (String(line[line.index(after: line.startIndex)..<closed.lowerBound]),
                String(line[closed.upperBound...]))
    }
}
