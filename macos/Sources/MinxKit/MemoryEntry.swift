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

    /// The archive's rows and caption for a memory_list answer.
    public static func listing(ok: Bool, data: JSONValue) -> (entries: [MemoryEntry], status: String) {
        guard ok, let lines = data.array?.compactMap(\.string) else { return failed(data) }
        let entries = lines.map { listed($0) ?? MemoryEntry(id: "", meta: "", text: $0) }
        let counted = entries.filter { !$0.id.isEmpty }.count
        return (entries, counted == 0 ? "No memories stored yet." : "\(counted) entr\(counted == 1 ? "y" : "ies")")
    }

    /// The archive's rows and caption for a memory_search answer.
    public static func found(ok: Bool, data: JSONValue, query: String) -> (entries: [MemoryEntry], status: String) {
        guard ok else { return failed(data) }
        let entries = (data.string ?? "").components(separatedBy: "\n").filter { !$0.isEmpty }.map { line in
            let parts = split(line)
            return MemoryEntry(id: "", meta: parts.meta, text: parts.text)
        }
        return (entries, "Results for “\(query)”, best match first")
    }

    /// The digest page's text for a memory_digest answer.
    public static func digest(ok: Bool, data: JSONValue) -> String {
        ok ? data.string ?? "The digest is empty: no core facts yet." : MinxEvent.failure(data)
    }

    /// A lookup that failed: its error alone, with no caption that would call it empty or a result.
    private static func failed(_ data: JSONValue) -> (entries: [MemoryEntry], status: String) {
        ([MemoryEntry(id: "", meta: "", text: MinxEvent.failure(data))], "")
    }
}
