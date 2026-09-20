import Foundation
import MinxKit

func markdownChecks(_ t: Tester) {
    t.test("headings, paragraphs and rules") {
        t.equal(
            Markdown.blocks("# Title\n\nsome text\nwrapped\n\n---\n"),
            [.heading(level: 1, text: "Title"), .paragraph("some text\nwrapped"), .rule]
        )
    }

    t.test("a fence keeps its body verbatim and names its language") {
        t.equal(
            Markdown.blocks("```py\nx = [1, 2]\n\nprint(x)\n```\ndone\n"),
            [.code(language: "python", code: "x = [1, 2]\n\nprint(x)"), .paragraph("done")]
        )
    }

    t.test("an unclosed fence is a streaming block, not a failure") {
        t.equal(Markdown.blocks("```sh\nls -la"), [.code(language: "shell", code: "ls -la")])
    }

    t.test("a longer fence holds a shorter one") {
        t.equal(
            Markdown.blocks("````md\n```py\nx\n```\n````\n"),
            [.code(language: "markdown", code: "```py\nx\n```")]
        )
    }

    t.test("lists keep their numbering and nest") {
        t.equal(
            Markdown.blocks("- one\n- two\n"),
            [.list(ordered: false, start: 1, items: [[.paragraph("one")], [.paragraph("two")]])]
        )
        t.equal(
            Markdown.blocks("3. c\n1. d\n"),
            [.list(ordered: true, start: 3, items: [[.paragraph("c")], [.paragraph("d")]])]
        )
        t.equal(
            Markdown.blocks("- outer\n  - inner\n"),
            [.list(ordered: false, start: 1, items: [[
                .paragraph("outer"),
                .list(ordered: false, start: 1, items: [[.paragraph("inner")]]),
            ]])]
        )
    }

    t.test("a fenced block inside a list item stays code") {
        t.equal(
            Markdown.blocks("1. step\n   ```sh\n   ls -la\n   ```\n"),
            [.list(ordered: true, start: 1, items: [[
                .paragraph("step"), .code(language: "shell", code: "ls -la"),
            ]])]
        )
    }

    t.test("quotes recurse") {
        t.equal(
            Markdown.blocks("> a quote\n> # inside\n"),
            [.quote([.paragraph("a quote"), .heading(level: 1, text: "inside")])]
        )
    }

    t.test("tables carry alignment and pad ragged rows") {
        t.equal(
            Markdown.blocks("| a | b | c |\n|:--|:-:|--:|\n| 1 | 2 | 3 |\n| x |\n"),
            [.table(header: ["a", "b", "c"], rows: [["1", "2", "3"], ["x", "", ""]],
                    alignment: [.left, .center, .right])]
        )
    }

    t.test("pipe lines without a separator are just text") {
        t.equal(Markdown.blocks("| not a table\nnext\n"), [.paragraph("| not a table\nnext")])
    }

    t.test("a block that grows keeps the blocks before it") {
        // what makes streaming cheap: only the tail changes, so earlier views stand
        let first = Markdown.blocks("# Title\n\npara one")
        let grown = Markdown.blocks("# Title\n\npara one two")
        t.equal(first[0], grown[0])
        t.isTrue(first[1] != grown[1], "the grown paragraph must be a new block")
        t.isTrue(Markdown.blocks("| a | b |")[0]
            != Markdown.blocks("| a | b |\n|---|--:|\n| 1 | 2 |")[0], "paragraph became a table")
    }

    t.test("inline styles") {
        let text = Markdown.inline("**b** *i* `c` ~~s~~")
        t.equal(String(text.characters), "b i c s")
        let intents = text.runs.map(\.inlinePresentationIntent)
        t.isTrue(intents.contains { $0?.contains(.stronglyEmphasized) == true }, "bold")
        t.isTrue(intents.contains { $0?.contains(.emphasized) == true }, "italic")
        t.isTrue(intents.contains { $0?.contains(.code) == true }, "code")
        t.isTrue(intents.contains { $0?.contains(.strikethrough) == true }, "strikethrough")
    }

    t.test("single newlines stay line breaks") {
        t.equal(String(Markdown.inline("one\ntwo").characters), "one\ntwo")
    }

    t.test("safe links are links and the rest are labels") {
        let safe = Markdown.inline("[a](https://x.y/?q=1&r=2)")
        t.equal(safe.runs.compactMap(\.link).map(\.absoluteString), ["https://x.y/?q=1&r=2"])
        for target in ["javascript:alert(1)", "file:///etc/passwd", "vbscript:x", "data:text/html,x"] {
            let text = Markdown.inline("[label](\(target))")
            t.isTrue(text.runs.allSatisfy { $0.link == nil }, target)
            t.equal(String(text.characters), "label", target)
        }
        let mail = Markdown.inline("write [me](mailto:a@b.c) now")
        t.equal(String(mail.characters), "write me now")
        t.equal(mail.runs.compactMap(\.link).map(\.absoluteString), ["mailto:a@b.c"])
    }

    t.test("fence languages and block titles") {
        t.equal(Markdown.language("py"), "python")
        t.equal(Markdown.language("Bash"), "shell")
        t.equal(Markdown.language("rust"), "rust")
        t.equal(Markdown.blockLanguage("python"), "python")
        t.equal(Markdown.blockLanguage("shell"), "shell")
        t.equal(Markdown.blockLanguage("apply_patch update_file a.py"), "diff")
        t.equal(Markdown.blockLanguage("create_tool: create weather"), "python")
        t.equal(Markdown.blockLanguage("MCP docs -> search"), "json")
        t.equal(Markdown.blockLanguage("job 3 (exit 0, 2s)"), "")
    }
}
