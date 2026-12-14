import Foundation

/// A reply as it streams, parsed again only from the last block that later text can still change.
public struct MarkdownDocument {
    private var stream = MarkdownStream()
    public private(set) var blocks: [MDBlock] = []

    mutating func append(_ chunk: String) {
        blocks = stream.append(chunk)
    }
}

/// A gate minx is holding: the question, the answers, and what it was given.
public struct Gate {
    public let id: Int
    public let prompt: String
    public let choices: [String]
    public internal(set) var answer: String?

    /// The answers in minx's own words; "yes" reads as Run where backgrounding is on offer.
    public func label(_ choice: String) -> String {
        switch choice {
        case "yes": return choices.contains("background") ? "Run" : "Approve"
        case "background": return "Run in Background"
        case "no": return "Decline"
        default: return choice
        }
    }

    public static func outcome(_ value: String) -> (icon: String, text: String) {
        switch value {
        case "yes": return ("checkmark", "Approved")
        case "background": return ("checkmark", "Sent to the background")
        case "no": return ("xmark", "Declined")
        case "interrupted": return ("xmark", "Interrupted")
        default: return ("xmark", value)
        }
    }
}

/// One approved shell command and its live output.
public struct ShellRun {
    public let command: String
    public internal(set) var output = TermText()
    var outcome: ShellOutcome?
    var interrupted = false
    /// Why the command will never report its end, when minx itself went away first.
    var lost: String?

    public var finished: Bool { outcome != nil || lost != nil }

    /// How the command ended, in the words minx's shell contract uses.
    public var ending: String? { outcome.map { $0.text(interrupted: interrupted) } ?? lost }
}

/// One thing minx showed, in the order it showed it.
public struct Row: Identifiable {
    public let id: Int
    public internal(set) var kind: Kind
    /// A reasoning row's disclosure, kept here because its view is rebuilt when it scrolls back in.
    public internal(set) var expanded = true

    public enum Kind {
        case user(text: String, attachments: [String], command: Bool)
        case line(kind: String, text: String)
        case markdown(MarkdownDocument, reasoning: Bool)
        case code(text: String)
        case terminal(TermText)
        case block(title: String, body: String, gate: Gate?)
        case gate(Gate)
        case shell(ShellRun)
        case citations(urls: [Citation], files: [String])
        case image(path: String)
        case notice(count: Int)
        case divider(text: String)
    }

    /// Consecutive lines of these kinds read as one block, as the terminal prints them.
    static let merged: Set<String> = ["status", "info", "line", "raw"]
}

/// The rows of one window, grown by what minx sends in the order it arrives.
public struct Transcript {
    /// Counts each change to the rows, so a holder can tell a call that changed them from one that only held text back for the next flush.
    public private(set) var revision = 0
    public private(set) var rows: [Row] = [] { didSet { revision += 1 } }
    private var rowId = 0
    private var gates: [Int: Int] = [:]
    private var stream: (kind: String, index: Int)?
    private var shell: Int?
    private var pendingText = ""

    public init() {}

    @discardableResult
    public mutating func append(_ kind: Row.Kind) -> Int {
        rowId += 1
        rows.append(Row(id: rowId, kind: kind))
        return rows.count - 1
    }

    /// Opens or closes a reasoning row, which keeps the choice when its view is rebuilt.
    public mutating func setExpanded(_ id: Int, _ expanded: Bool) {
        guard let index = rows.firstIndex(where: { $0.id == id }) else { return }
        rows[index].expanded = expanded
    }

    /// One line minx printed, joined to the row before it when both are of one merging kind.
    public mutating func line(kind: String, text: String) {
        // minx breaks the line before a line of its own, so one arriving mid-stream came from another thread: the stream keeps growing
        if Row.merged.contains(kind), let last = rows.indices.last,
           case let .line(previous, existing) = rows[last].kind, previous == kind {
            rows[last].kind = .line(kind: kind, text: existing + "\n" + text)
            return
        }
        append(.line(kind: kind, text: text))
    }

    /// One more chunk of stderr, counted on the notice while that is still the last row.
    public mutating func notice() {
        if let last = rows.indices.last, case let .notice(count) = rows[last].kind {
            rows[last].kind = .notice(count: count + 1)
        } else {
            append(.notice(count: 1))
        }
    }

    /// A reply starts in a row of its own.
    public mutating func reply() {
        endStream()
        openStream("reply")
    }

    /// Reply text, held until the next flush.
    public mutating func delta(_ text: String) {
        if stream?.kind != "reply" {
            endStream()
            openStream("reply")
        }
        pendingText += text
    }

    /// Side text of one kind, held until the next flush; a running command's output goes to its own row.
    public mutating func dim(kind: String, text: String) {
        if kind == "shell", let index = shell {
            if stream?.index != index {
                flush()
                stream = ("shell", index)
            }
        } else if stream?.kind != kind {
            endStream()
            openStream(kind)
        }
        pendingText += text
    }

    private mutating func openStream(_ kind: String) {
        let index: Int
        switch kind {
        case "reply":
            index = append(.markdown(MarkdownDocument(), reasoning: false))
        case "reasoning":
            index = append(.markdown(MarkdownDocument(), reasoning: true))
        case "code":
            index = append(.code(text: ""))
        default:
            index = append(.terminal(TermText()))
        }
        stream = (kind, index)
    }

    /// Ends the row a stream was growing; the next text starts a new one.
    public mutating func endStream() {
        flush()
        // a terminal row's held escape is released as text once nothing more can complete it
        if let stream, rows.indices.contains(stream.index), case var .terminal(term) = rows[stream.index].kind {
            term.finish()
            rows[stream.index].kind = .terminal(term)
        }
        stream = nil
    }

    /// Moves the held text into the row its stream is growing.
    public mutating func flush() {
        let text = pendingText
        pendingText = ""
        guard !text.isEmpty, let stream, rows.indices.contains(stream.index) else { return }
        switch rows[stream.index].kind {
        case .markdown(var document, let reasoning):
            document.append(text)
            rows[stream.index].kind = .markdown(document, reasoning: reasoning)
        case let .code(existing):
            rows[stream.index].kind = .code(text: existing + text)
        case var .terminal(term):
            term.feed(text)
            rows[stream.index].kind = .terminal(term)
        case var .shell(run):
            run.output.feed(text)
            rows[stream.index].kind = .shell(run)
        default:
            break
        }
    }

    /// What a gate asks about, as a card.
    public mutating func block(title: String, body: String) {
        endStream()
        append(.block(title: title, body: MinxEvent.cardText(body), gate: nil))
    }

    public mutating func confirm(id: Int, prompt: String, choices: [String]) {
        endStream()
        let gate = Gate(id: id, prompt: prompt, choices: choices)
        if let last = rows.indices.last, case let .block(title, body, existing) = rows[last].kind,
           existing == nil {
            rows[last].kind = .block(title: title, body: body, gate: gate)  // under what it reviews
            gates[id] = last
        } else {
            gates[id] = append(.gate(gate))
        }
    }

    public mutating func resolve(gate id: Int, value: String) {
        guard let index = gates.removeValue(forKey: id), rows.indices.contains(index) else { return }
        switch rows[index].kind {
        case .block(let title, let body, var gate):
            gate?.answer = value
            rows[index].kind = .block(title: title, body: body, gate: gate)
        case var .gate(gate):
            gate.answer = value
            rows[index].kind = .gate(gate)
        default:
            break
        }
    }

    /// Gates still open when minx went idle were abandoned with their turn.
    private mutating func retractGates() {
        for id in gates.keys { resolve(gate: id, value: "interrupted") }
        gates.removeAll()
    }

    public mutating func citations(urls: [Citation], files: [String]) {
        endStream()
        append(.citations(urls: urls, files: files))
    }

    public mutating func image(path: String) {
        endStream()
        append(.image(path: path))
    }

    public mutating func shellStart(command: String) {
        endStream()
        shell = append(.shell(ShellRun(command: command)))
    }

    public mutating func shellEnd(outcome: ShellOutcome, interrupted: Bool) {
        endShell(outcome: outcome, interrupted: interrupted)
    }

    private mutating func endShell(outcome: ShellOutcome?, interrupted: Bool, lost: String? = nil) {
        flush()
        guard let index = shell, rows.indices.contains(index),
              case var .shell(run) = rows[index].kind else { return }
        run.output.finish()
        run.outcome = outcome
        run.interrupted = interrupted
        run.lost = lost
        rows[index].kind = .shell(run)
        shell = nil
        if stream?.index == index { stream = nil }
    }

    /// minx went idle: what was streaming ends, and the gates its turn left open read as interrupted.
    public mutating func idle() {
        endStream()
        shell = nil
        retractGates()
    }

    /// minx is gone: what was streaming ends, a running command will never report, and no gate will be answered.
    public mutating func exited() {
        endStream()
        endShell(outcome: nil, interrupted: false, lost: "minx exited")
        retractGates()
    }
}
