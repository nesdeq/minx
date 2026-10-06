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

    t.test("a blank line between ordered items keeps one list") {
        t.equal(
            Markdown.blocks("1. a\n\n2. b\n"),
            [.list(ordered: true, start: 1, items: [[.paragraph("a")], [.paragraph("b")]])]
        )
    }

    t.test("a blank line between bullets keeps one list") {
        t.equal(
            Markdown.blocks("- a\n\n- b\n"),
            [.list(ordered: false, start: 1, items: [[.paragraph("a")], [.paragraph("b")]])]
        )
        t.equal(
            Markdown.blocks("- a\n\n\n- b\n\n- c"),
            [.list(ordered: false, start: 1, items: [[.paragraph("a")], [.paragraph("b")], [.paragraph("c")]])]
        )
    }

    t.test("a blank line before the other kind of list starts a new list") {
        t.equal(
            Markdown.blocks("- a\n\n1. b\n"),
            [.list(ordered: false, start: 1, items: [[.paragraph("a")]]),
             .list(ordered: true, start: 1, items: [[.paragraph("b")]])]
        )
    }

    t.test("a blank line before plain text ends the list") {
        t.equal(
            Markdown.blocks("- a\n\ntext\n"),
            [.list(ordered: false, start: 1, items: [[.paragraph("a")]]), .paragraph("text")]
        )
    }

    t.test("a spaced rule after a blank line is a rule, not another item") {
        t.equal(
            Markdown.blocks("- a\n\n* * *\n"),
            [.list(ordered: false, start: 1, items: [[.paragraph("a")]]), .rule]
        )
    }

    t.test("an indented line after a blank line stays in its item") {
        t.equal(
            Markdown.blocks("- a\n\n  more\n- b\n"),
            [.list(ordered: false, start: 1, items: [[.paragraph("a"), .paragraph("more")], [.paragraph("b")]])]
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
        let first = Markdown.blocks("# Title\n\npara one")
        let grown = Markdown.blocks("# Title\n\npara one two")
        t.equal(first[0], grown[0])
        t.isTrue(first[1] != grown[1], "the grown paragraph must be a new block")
        t.isTrue(Markdown.blocks("| a | b |")[0]
            != Markdown.blocks("| a | b |\n|---|--:|\n| 1 | 2 |")[0], "paragraph became a table")
    }

    t.test("four spaces in is code, but not under a paragraph") {
        t.equal(Markdown.blocks("para\n\n    code\n\n    more\n\nafter\n"),
                [.paragraph("para"), .code(language: "", code: "code\n\nmore"), .paragraph("after")])
        t.equal(Markdown.blocks("para\n    runs on\n"), [.paragraph("para\nruns on")])
        t.equal(Markdown.blocks("    # not a heading\n"), [.code(language: "", code: "# not a heading")])
    }

    t.test("an ordered list breaks a paragraph only from 1") {
        t.equal(Markdown.blocks("The year\n2019. was long\n"), [.paragraph("The year\n2019. was long")])
        t.equal(Markdown.blocks("Steps:\n1. one\n"),
                [.paragraph("Steps:"), .list(ordered: true, start: 1, items: [[.paragraph("one")]])])
        t.equal(Markdown.blocks("Items:\n- a\n"),
                [.paragraph("Items:"), .list(ordered: false, start: 1, items: [[.paragraph("a")]])])
    }

    t.test("setext underlines make headings") {
        t.equal(Markdown.blocks("Title\n=====\n\npara\n"),
                [.heading(level: 1, text: "Title"), .paragraph("para")])
        t.equal(Markdown.blocks("Two\nlines\n---\n"), [.heading(level: 2, text: "Two\nlines")])
        t.equal(Markdown.blocks("para\n\n---\n"), [.paragraph("para"), .rule])
    }

    t.test("an atx heading loses its closing hashes") {
        t.equal(Markdown.blocks("## Title ##\n"), [.heading(level: 2, text: "Title")])
        t.equal(Markdown.blocks("# Title#\n"), [.heading(level: 1, text: "Title#")])
        t.equal(Markdown.blocks("#\n"), [.heading(level: 1, text: "")])
        t.equal(Markdown.blocks("### ###\n"), [.heading(level: 3, text: "")])
        t.equal(Markdown.blocks("#hashtag\n"), [.paragraph("#hashtag")])
    }

    t.test("table cells split at unescaped pipes, a code span's included, as GFM's do") {
        t.equal(Markdown.blocks("| a \\| b | c |\n|---|---|\n| 1 | 2 |\n"),
                [.table(header: ["a | b", "c"], rows: [["1", "2"]], alignment: [.left, .left])])
        t.equal(Markdown.blocks("| `a|b` | c |\n|---|---|---|\n"),
                [.table(header: ["`a", "b`", "c"], rows: [], alignment: [.left, .left, .left])])
        t.equal(Markdown.blocks("a | b\n--|:-:\n1 | 2 | 3\n"),
                [.table(header: ["a", "b"], rows: [["1", "2"]], alignment: [.left, .center])])
        t.equal(Markdown.blocks("| a | b |\n|---|\n| 1 | 2 |\n"),
                [.paragraph("| a | b |\n|---|\n| 1 | 2 |")])
    }

    t.test("a quote's paragraph runs on into unmarked lines") {
        t.equal(Markdown.blocks("> quoted\nlazy\n"), [.quote([.paragraph("quoted\nlazy")])])
        t.equal(Markdown.blocks("> quoted\n\nnot lazy\n"),
                [.quote([.paragraph("quoted")]), .paragraph("not lazy")])
        t.equal(Markdown.blocks("> ```\n> code\nafter\n"),
                [.quote([.code(language: "", code: "code")]), .paragraph("after")])
        t.equal(Markdown.blocks("> quoted\n- item\n"),
                [.quote([.paragraph("quoted")]), .list(ordered: false, start: 1, items: [[.paragraph("item")]])])
    }

    t.test("a streamed reply parses as the whole text does, at every length") {
        let sample = "# Title\n\nSome *text*, then a list:\n\n- one\n- two\n\n  still two\n\n"
            + "```py\nprint(1)\n```\n\n| a | b |\n|---|--:|\n| 1 | 2 |\n\nSetext\n===\n\n"
            + "> quoted\nlazy line\n\n1. first\n2. second\n\n    indented code\n\n---\n\n"
            + "- loose one\n\n- loose two\n\n  still two\n\n- loose three\n\nafter the loose list\n\n"
            + "para one\nstill one\n\nThe year\n2019. was long\n\nend"
        let characters = Array(sample)
        for step in [1, 7, 64] {
            var stream = MarkdownStream()
            var text = ""
            var end = 0
            while end < characters.count {
                let stop = min(characters.count, end + step)
                let chunk = String(characters[end..<stop])
                text += chunk
                end = stop
                t.equal(stream.append(chunk), Markdown.blocks(text), "step \(step), length \(end)")
            }
        }
    }

    t.test("random documents stream as they parse whole") {
        let fragments = [
            "plain text", "*em* `code`", "- item", "  nested", "1. first", "2) second", "> quoted",
            "lazy", "```", "```py", "    indented", "| a | b |", "|---|--:|", "| 1 | 2 |", "===", "---",
            "***", "# heading", "## closed ##", "", "", "",
        ]
        var seed: UInt64 = 20_260_930
        func next(_ bound: Int) -> Int {  // a deterministic walk, so a failure reproduces
            seed = seed &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
            return Int(seed >> 33) % max(1, bound)
        }
        for round in 0..<60 {
            var document = ""
            for _ in 0..<(5 + next(56)) { document += fragments[next(fragments.count)] + "\n" }
            let characters = Array(document)
            var stream = MarkdownStream()
            var text = ""
            var end = 0
            while end < characters.count {
                let stop = min(characters.count, end + 1 + next(24))
                let chunk = String(characters[end..<stop])
                text += chunk
                end = stop
                t.equal(stream.append(chunk), Markdown.blocks(text), "round \(round), length \(end)")
            }
        }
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

    t.test("fence languages") {
        t.equal(Markdown.language("py"), "python")
        t.equal(Markdown.language("Bash"), "shell")
        t.equal(Markdown.language("rust"), "rust")
    }
}
