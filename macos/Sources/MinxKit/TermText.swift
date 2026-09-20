import Foundation

/// One step of filtered command output.
public enum TermOp: Equatable, Sendable {
    case text(String)
    case carriageReturn
}

/// Streaming filter turning output chunks into text and carriage-return operations.
public struct TermFilter: Sendable {
    // CSI, the string commands (OSC DCS SOS PM APC) through their terminator, and the short escapes
    static let escape = try! NSRegularExpression(
        pattern: #"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[\]PX^_].*?(?:\x07|\x1b\\)|\x1b[ -/]*[0-OQ-WYZ\\`a-~]"#,
        options: [.dotMatchesLineSeparators]
    )
    // what an escape cut off by the end of a chunk can still grow into
    static let partial = try! NSRegularExpression(
        pattern: #"\x1b(?:\[[0-?]*[ -/]*|[\]PX^_].*|[ -/]*)"#,
        options: [.dotMatchesLineSeparators]
    )
    // minx's ui.strip_controls set, in escapes so this source cannot be reordered either
    static let controls = try! NSRegularExpression(
        pattern: #"[\x00-\x08\x0b-\x1f\x7f-\x{9f}\x{61c}\x{200e}\x{200f}\x{202a}-\x{202e}\x{2066}-\x{2069}\x{2028}\x{2029}]"#
    )

    private var hold = ""

    public init() {}

    public mutating func feed(_ chunk: String) -> [TermOp] {
        let (ready, held) = Self.splitUnfinished(hold + chunk)
        hold = held
        return Self.operations(ready)
    }

    public mutating func finish() -> [TermOp] {
        let held = hold
        hold = ""
        return Self.operations(held)
    }

    /// (ready text, held tail) where the tail starts at the first escape still growing.
    static func splitUnfinished(_ data: String) -> (String, String) {
        let text = data as NSString
        var position = 0
        while position < text.length {
            let ahead = NSRange(location: position, length: text.length - position)
            let found = text.range(of: "\u{1b}", options: [], range: ahead)
            if found.location == NSNotFound { break }
            let rest = NSRange(location: found.location, length: text.length - found.location)
            if let complete = escape.firstMatch(in: data, options: [.anchored], range: rest) {
                position = complete.range.location + complete.range.length
            } else if let growing = partial.firstMatch(in: data, options: [.anchored], range: rest),
                      growing.range.length == rest.length {
                return (text.substring(to: found.location), text.substring(from: found.location))
            } else {
                position = found.location + 1
            }
        }
        return (data, "")
    }

    static func operations(_ data: String) -> [TermOp] {
        guard !data.isEmpty else { return [] }
        let stripped = escape.stringByReplacingMatches(
            in: data, range: NSRange(location: 0, length: (data as NSString).length), withTemplate: ""
        )
        var ops: [TermOp] = []
        var pending = ""

        func flush() {
            guard !pending.isEmpty else { return }
            let text = controls.stringByReplacingMatches(
                in: pending, range: NSRange(location: 0, length: (pending as NSString).length),
                withTemplate: ""
            )
            if !text.isEmpty { ops.append(.text(text)) }
            pending = ""
        }

        var index = stripped.startIndex
        while index < stripped.endIndex {
            let character = stripped[index]
            index = stripped.index(after: index)
            guard character == "\r" else {
                pending.append(character)
                continue
            }
            if index < stripped.endIndex, stripped[index] == "\n" {  // CRLF is a newline, not a rewrite
                pending.append("\n")
                index = stripped.index(after: index)
                continue
            }
            flush()
            ops.append(.carriageReturn)
        }
        flush()
        return ops
    }
}

/// Command output as a terminal leaves it: escapes dropped, carriage returns rewriting the line.
public struct TermText: Sendable {
    public private(set) var text = ""
    private var filter = TermFilter()
    private var rewrite = false

    public init(_ text: String = "") {
        guard !text.isEmpty else { return }
        feed(text)
        finish()
    }

    public mutating func feed(_ chunk: String) { apply(filter.feed(chunk)) }

    public mutating func finish() { apply(filter.finish()) }

    private mutating func apply(_ ops: [TermOp]) {
        for op in ops {
            switch op {
            case .carriageReturn:
                rewrite = true
            case let .text(value):
                for (index, piece) in value.components(separatedBy: "\n").enumerated() {
                    if index > 0 {
                        text.append("\n")
                        rewrite = false
                    }
                    if piece.isEmpty { continue }
                    if rewrite {  // a bare carriage return: what follows replaces the line
                        clearLine()
                        rewrite = false
                    }
                    text.append(piece)
                }
            }
        }
    }

    private mutating func clearLine() {
        if let newline = text.lastIndex(of: "\n") {
            text = String(text[...newline])
        } else {
            text = ""
        }
    }
}
