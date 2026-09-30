import Foundation
import MinxKit

/// A reply as it streams, parsed again only from the last block that later text can still change.
struct MarkdownDocument {
    private var stream = MarkdownStream()
    private(set) var blocks: [MDBlock] = []

    mutating func append(_ chunk: String) {
        blocks = stream.append(chunk)
    }
}

/// A gate minx is holding: the question, the answers, and what it was given.
struct Gate {
    let id: Int
    let prompt: String
    let choices: [String]
    var answer: String?

    /// The answers in minx's own words; "yes" reads as Run where backgrounding is on offer.
    func label(_ choice: String) -> String {
        switch choice {
        case "yes": return choices.contains("background") ? "Run" : "Approve"
        case "background": return "Run in Background"
        case "no": return "Decline"
        default: return choice
        }
    }

    static func outcome(_ value: String) -> (icon: String, text: String) {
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
struct ShellRun {
    let command: String
    var output = TermText()
    var outcome: ShellOutcome?
    var interrupted = false
    /// Why the command will never report its end, when minx itself went away first.
    var lost: String?

    var finished: Bool { outcome != nil || lost != nil }

    /// How the command ended, in the words minx's shell contract uses.
    var ending: String? { outcome.map { $0.text(interrupted: interrupted) } ?? lost }
}

/// One thing minx showed, in the order it showed it.
struct Row: Identifiable {
    let id: Int
    var kind: Kind
    /// A reasoning row's disclosure, kept here because its view is rebuilt when it scrolls back in.
    var expanded = true

    enum Kind {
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
