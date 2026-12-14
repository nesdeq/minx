import Foundation
import MinxKit

/// The rows the window shows as minx's events grow them, the cases tests/test_widgets.py pins for the GTK chat, and the page for a start that failed.
func transcriptChecks(_ t: Tester) {
    /// Each row as its kind and the text it shows, which tells the rows and their order apart.
    func shape(_ transcript: Transcript) -> [String] {
        transcript.rows.map { row in
            switch row.kind {
            case let .user(text, _, command): return (command ? "command: " : "user: ") + text
            case let .line(kind, text): return "\(kind): \(text)"
            case let .markdown(document, reasoning):
                return "\(reasoning ? "reasoning" : "reply") of \(document.blocks.count)"
            case let .code(text): return "code: \(text)"
            case let .terminal(term): return "terminal: \(term.text)"
            case let .block(title, body, gate):
                return "block \(title): \(body)" + (gate.map { ", gate \($0.id): \($0.answer ?? "open")" } ?? "")
            case let .gate(gate): return "gate \(gate.id): \(gate.answer ?? "open")"
            case let .shell(run): return "shell \(run.command): \(run.output.text) (\(run.ending ?? "running"))"
            case let .citations(urls, files): return "citations: \(urls.count) and \(files.count)"
            case let .image(path): return "image: \(path)"
            case let .notice(count): return "notice: \(count)"
            case let .divider(text): return "divider: \(text)"
            }
        }
    }

    /// The blocks of the reply or reasoning row at index.
    func blocks(_ transcript: Transcript, _ index: Int) -> [MDBlock] {
        guard transcript.rows.indices.contains(index),
              case let .markdown(document, _) = transcript.rows[index].kind else { return [] }
        return document.blocks
    }

    func exitOutcome(_ code: Double) -> ShellOutcome {
        ShellOutcome(.object(["type": .string("exit"), "exit_code": .number(code)]))
    }

    t.test("lines of a merging kind join the row before them, and only one of their own kind") {
        var transcript = Transcript()
        transcript.line(kind: "status", text: "s1")
        transcript.line(kind: "status", text: "s2")
        transcript.line(kind: "info", text: "i")
        transcript.line(kind: "warn", text: "w")
        transcript.line(kind: "warn", text: "w2")
        t.equal(shape(transcript), ["status: s1\ns2", "info: i", "warn: w", "warn: w2"])
    }

    t.test("a reply grows one row, and a line from another thread leaves it whole") {
        // a job's end or a memory warning can land mid-reply; a reply split there would show a fence as two documents
        var transcript = Transcript()
        transcript.reply()
        transcript.delta("```py\nprint(1)")
        transcript.line(kind: "status", text: "job 1 finished (exit 0)")
        transcript.flush()
        transcript.delta("\nprint(2)\n```\n")
        transcript.endStream()
        t.equal(shape(transcript), ["reply of 1", "status: job 1 finished (exit 0)"])
        t.equal(blocks(transcript, 0), [.code(language: "python", code: "print(1)\nprint(2)")])
    }

    t.test("streamed text reaches its row at a flush, and the rows change only then") {
        // the window republishes its rows on a new revision alone: one per delta would redraw far more often than the flushes do
        var transcript = Transcript()
        transcript.delta("Hello")
        let opened = transcript.revision
        transcript.delta(" world")
        t.equal(transcript.revision, opened, "text held back")
        t.equal(blocks(transcript, 0), [])
        transcript.flush()
        t.isTrue(transcript.revision != opened, "the flush changed the row")
        t.equal(blocks(transcript, 0), [.paragraph("Hello world")])
        let flushed = transcript.revision
        transcript.flush()
        t.equal(transcript.revision, flushed, "nothing held, nothing changed")
    }

    t.test("every change to the rows moves the revision") {
        // a change that kept the old revision would never reach the views
        var transcript = Transcript()
        let steps: [(inout Transcript) -> Void] = [
            { $0.append(.user(text: "hi", attachments: ["/a.png"], command: false)) },
            { $0.reply() }, { $0.delta("a") }, { $0.flush() },
            { $0.line(kind: "status", text: "s") }, { $0.line(kind: "status", text: "t") },
            { $0.dim(kind: "reasoning", text: "r") }, { $0.endStream() },
            { $0.dim(kind: "code", text: "c") }, { $0.dim(kind: "dim", text: "d\u{1b}]0;held") }, { $0.endStream() },
            { $0.block(title: "shell", body: "ls\n") },
            { $0.confirm(id: 1, prompt: "run?", choices: ["yes", "no"]) }, { $0.resolve(gate: 1, value: "yes") },
            { $0.confirm(id: 2, prompt: "allow?", choices: ["yes", "no"]) },
            { $0.shellStart(command: "ls") }, { $0.dim(kind: "shell", text: "out") },
            { $0.shellEnd(outcome: exitOutcome(0), interrupted: false) },
            { $0.citations(urls: [Citation(url: "https://a", title: "A")], files: []) }, { $0.image(path: "/out/a.png") },
            { $0.notice() }, { $0.notice() }, { $0.setExpanded(3, false) },
            { $0.shellStart(command: "sleep 60") }, { $0.idle() }, { $0.exited() },
        ]
        for (number, step) in steps.enumerated() {
            let before = (rows: String(reflecting: transcript.rows), revision: transcript.revision)
            step(&transcript)
            if String(reflecting: transcript.rows) != before.rows {
                t.isTrue(transcript.revision != before.revision, "step \(number) changed the rows and kept the revision")
            }
        }
        t.equal(transcript.rows.count, 13)
    }

    t.test("a gate stands under the block it reviews, another stands alone, and each takes its answer once") {
        var transcript = Transcript()
        transcript.block(title: "shell", body: "ls -la\n")
        transcript.confirm(id: 1, prompt: "run 1 shell command(s)?", choices: ["yes", "background", "no"])
        t.equal(shape(transcript), ["block shell: ls -la, gate 1: open"])
        transcript.confirm(id: 2, prompt: "allow?", choices: ["yes", "no"])
        transcript.resolve(gate: 1, value: "background")
        t.equal(shape(transcript), ["block shell: ls -la, gate 1: background", "gate 2: open"])
        transcript.idle()
        t.equal(shape(transcript).last, "gate 2: interrupted", "left open by its turn")
        transcript.resolve(gate: 2, value: "no")
        t.equal(shape(transcript).last, "gate 2: interrupted", "a late answer changes nothing")
    }

    t.test("a gate's answers read in minx's own words") {
        var transcript = Transcript()
        transcript.confirm(id: 1, prompt: "run?", choices: ["yes", "background", "no"])
        transcript.confirm(id: 2, prompt: "allow?", choices: ["yes", "no"])
        guard case let .gate(shell) = transcript.rows[0].kind, case let .gate(plain) = transcript.rows[1].kind else {
            return t.fail("not two gates")
        }
        t.equal(shell.choices.map(shell.label), ["Run", "Run in Background", "Decline"])
        t.equal(plain.choices.map(plain.label), ["Approve", "Decline"])
        t.equal(["yes", "background", "no", "interrupted", "odd"].map { Gate.outcome($0).text },
                ["Approved", "Sent to the background", "Declined", "Interrupted", "odd"])
    }

    t.test("a command's output stays in its row while other rows arrive, and what comes after its end does not") {
        var transcript = Transcript()
        transcript.shellStart(command: "pip install x")
        transcript.dim(kind: "shell", text: "\u{1b}[32m10%\r")
        transcript.line(kind: "status", text: "job 1 finished")
        transcript.dim(kind: "shell", text: "100%\ndone")
        transcript.shellEnd(outcome: exitOutcome(0), interrupted: false)
        transcript.dim(kind: "shell", text: "late")
        transcript.flush()
        t.equal(shape(transcript),
                ["shell pip install x: 100%\ndone (exit 0)", "status: job 1 finished", "terminal: late"])
    }

    t.test("a command minx left behind ends as lost, and nothing ends it again") {
        var transcript = Transcript()
        transcript.shellStart(command: "sleep 60")
        transcript.dim(kind: "shell", text: "partial")
        transcript.exited()
        t.equal(shape(transcript), ["shell sleep 60: partial (minx exited)"])
        transcript.shellEnd(outcome: exitOutcome(0), interrupted: false)
        t.equal(shape(transcript), ["shell sleep 60: partial (minx exited)"])
    }

    t.test("reasoning, code and dim text each stream into rows of their kind, a held escape let go at the end") {
        var transcript = Transcript()
        transcript.dim(kind: "reasoning", text: "**Plan**")
        transcript.dim(kind: "reasoning", text: " more")
        transcript.endStream()
        transcript.dim(kind: "reasoning", text: "next")
        transcript.dim(kind: "code", text: "print(1)")
        transcript.dim(kind: "dim", text: "x\u{1b}]0;never")
        transcript.endStream()
        t.equal(shape(transcript), ["reasoning of 1", "reasoning of 1", "code: print(1)", "terminal: x]0;never"])
        t.equal(blocks(transcript, 0), [.paragraph("**Plan** more")])
    }

    t.test("sources and images end what was streaming and take rows of their own") {
        var transcript = Transcript()
        transcript.delta("a")
        transcript.citations(urls: [Citation(url: "https://a", title: "A")], files: ["f.pdf"])
        transcript.delta("b")
        transcript.image(path: "/out/a.png")
        t.equal(shape(transcript), ["reply of 1", "citations: 1 and 1", "reply of 1", "image: /out/a.png"])
    }

    t.test("stderr notices count up until something else is shown") {
        var transcript = Transcript()
        transcript.notice()
        transcript.notice()
        transcript.line(kind: "info", text: "x")
        transcript.notice()
        t.equal(shape(transcript), ["notice: 2", "info: x", "notice: 1"])
    }

    t.test("a reasoning row keeps its disclosure by its id") {
        var transcript = Transcript()
        transcript.append(.user(text: "/tokens", attachments: [], command: true))
        transcript.dim(kind: "reasoning", text: "r")
        transcript.setExpanded(transcript.rows[1].id, false)
        t.equal(shape(transcript).first, "command: /tokens")
        t.equal(transcript.rows.map(\.expanded), [true, false])
        t.equal(Set(transcript.rows.map(\.id)).count, 2, "an id of its own for each row")
    }

    t.test("the failure page joins only what there is, escapes dropped") {
        t.equal(Backend.startupFailure(lines: ["the API refused the key (401)"], stderr: "", code: 1),
                "the API refused the key (401)\nexit code 1")
        t.equal(Backend.startupFailure(lines: [], stderr: "", code: 1), "exit code 1")
        t.equal(Backend.startupFailure(lines: ["starting"], stderr: "\nTraceback\n  \u{1b}[31mboom\u{1b}[0m\n", code: 1),
                "starting\nTraceback\n  boom\nexit code 1")
    }
}
