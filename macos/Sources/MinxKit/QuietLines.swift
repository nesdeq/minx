/// What quiet commands answered, for the one toast the window shows; commands that each start the next share it.
public struct QuietLines {
    private var lines: [String] = []

    public init() {}

    /// The toast's text with one more line.
    public mutating func add(_ line: String) -> String {
        lines.append(line)
        return lines.joined(separator: "\n")
    }

    /// A command ended; chained when it has already started the next.
    public mutating func idle(chained: Bool) {
        if !chained { lines = [] }
    }
}
