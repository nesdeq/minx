import Foundation
import MinxKit

/// Feeds a document to a stream in the chunks step sizes and checks every prefix against a whole parse.
private func streamsLikeWhole(_ t: Tester, _ document: String, _ label: String, step: (Int) -> Int) {
    let characters = Array(document)
    var stream = MarkdownStream()
    var text = ""
    var end = 0
    while end < characters.count {
        let stop = min(characters.count, end + step(end))
        let chunk = String(characters[end..<stop])
        text += chunk
        end = stop
        t.equal(stream.append(chunk), Markdown.blocks(text), "\(label), length \(end)")
    }
}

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

    t.test("items and quotes end where markdown-it ends them, and take no unmarked line but one their open paragraph runs on into") {
        func bullets(_ items: [MDBlock]...) -> MDBlock { .list(ordered: false, start: 1, items: items) }
        let cases: [(document: String, blocks: [MDBlock])] = [
            ("1. Write it:\n   ```py\n   def a():\n       pass\n\n\n   def b():\n       pass\n   ```\n2. Run it.\n\nDone.\n",
             [.list(ordered: true, start: 1, items: [
                 [.paragraph("Write it:"), .code(language: "python", code: "def a():\n    pass\n\n\ndef b():\n    pass")],
                 [.paragraph("Run it.")],
             ]), .paragraph("Done.")]),
            ("- a\n\n\n  b\n", [bullets([.paragraph("a"), .paragraph("b")])]),
            ("-\n\n  a\n", [bullets([]), .paragraph("a")]),
            ("1. Run it:\n   ```sh\n   ls\n   ```\nThen read it.\n",
             [.list(ordered: true, start: 1, items: [[.paragraph("Run it:"), .code(language: "shell", code: "ls")]]),
              .paragraph("Then read it.")]),
            ("- | a | b |\n  |---|---|\n  | 1 | 2 |\nafter\n",
             [bullets([.table(header: ["a", "b"], rows: [["1", "2"]], alignment: [.left, .left])]), .paragraph("after")]),
            ("- a\n  - b\n    ```\n    c\n    ```\n  d\n",
             [bullets([.paragraph("a"), bullets([.paragraph("b"), .code(language: "", code: "c")]), .paragraph("d")])]),
            ("- a\n| x\n", [bullets([.paragraph("a\n| x")])]),
            ("* Foo\n* * *\n* Bar\n", [bullets([.paragraph("Foo")]), .rule, bullets([.paragraph("Bar")])]),
            ("> - a\nb\n", [.quote([bullets([.paragraph("a\nb")])])]),
            ("> > a\nb\n", [.quote([.quote([.paragraph("a\nb")])])]),
            ("> foo\n===\n", [.quote([.paragraph("foo\n===")])]),
            ("> quoted\n2. second\n",
             [.quote([.paragraph("quoted")]), .list(ordered: true, start: 2, items: [[.paragraph("second")]])]),
        ]
        for (document, blocks) in cases {
            t.equal(Markdown.blocks(document), blocks, document)
            streamsLikeWhole(t, document, document) { _ in 1 }
        }
    }

    t.test("a streamed reply parses as the whole text does, at every length") {
        let sample = "# Title\n\nSome *text*, then a list:\n\n- one\n- two\n\n  still two\n\n"
            + "```py\nprint(1)\n```\n\n| a | b |\n|---|--:|\n| 1 | 2 |\n\nSetext\n===\n\n"
            + "> quoted\nlazy line\n\n1. first\n2. second\n\n    indented code\n\n---\n\n"
            + "- loose one\n\n- loose two\n\n  still two\n\n- loose three\n\nafter the loose list\n\n"
            + "para one\nstill one\n\nThe year\n2019. was long\n\nend"
        for step in [1, 7, 64] {
            streamsLikeWhole(t, sample, "step \(step)") { _ in step }
        }
    }

    t.test("random documents stream as they parse whole") {
        let fragments = [
            "plain text", "*em* `code`", "- item", "  nested", "1. first", "2) second", "> quoted",
            "lazy", "```", "```py", "    indented", "| a | b |", "|---|--:|", "| 1 | 2 |", "===", "---",
            "***", "# heading", "## closed ##", "", "", "",
            "\t- tabbed", "\tcode", "-\titem", "* star", "+ plus", "-", "1)", "```\t",
            ">\tquoted", "-   spaced", "  b", "  - nested", "   ```sh", "  ```", "> - a", "> > b", "> ```", "* * *",
        ]
        var walk = Walk(seed: 20_260_930)
        for round in 0..<60 {
            var document = ""
            for _ in 0..<(5 + walk.next(56)) { document += fragments[walk.next(fragments.count)] + "\n" }
            streamsLikeWhole(t, document, "round \(round)") { _ in 1 + walk.next(24) }
        }
    }

    t.test("a tab indents as CommonMark counts it, to the next multiple of four") {
        t.equal(Markdown.blocks("- a\n\t- b\n"),
                [.list(ordered: false, start: 1, items: [[
                    .paragraph("a"), .list(ordered: false, start: 1, items: [[.paragraph("b")]]),
                ]])])
        t.equal(Markdown.blocks("\tcode here\n"), [.code(language: "", code: "code here")])
        t.equal(Markdown.blocks("- a\n\n\tmore\n"),
                [.list(ordered: false, start: 1, items: [[.paragraph("a"), .paragraph("more")]])])
        t.equal(Markdown.blocks("```\ncode\n```\t\nafter\n"),
                [.code(language: "", code: "code"), .paragraph("after")])
        t.equal(Markdown.blocks("```\n\tkept\n```\n"), [.code(language: "", code: "\tkept")])
    }

    t.test("the whitespace after a quote or list marker counts in columns, as markdown-it reads it") {
        t.equal(Markdown.blocks(">\tfoo\n"), [.quote([.paragraph("foo")])])
        t.equal(Markdown.blocks(">\t\tfoo\n"), [.quote([.code(language: "", code: "  foo")])])  // CommonMark spec example 6
        for marker in ["-\t", "-   "] {
            t.equal(Markdown.blocks("\(marker)a\n\n  b\n"),
                    [.list(ordered: false, start: 1, items: [[.paragraph("a")]]), .paragraph("b")], marker)
            t.equal(Markdown.blocks("\(marker)a\n    b\n"),
                    [.list(ordered: false, start: 1, items: [[.paragraph("a\nb")]])], marker)
        }
        t.equal(Markdown.blocks("-\ta\n  - b\n"),
                [.list(ordered: false, start: 1, items: [[.paragraph("a")], [.paragraph("b")]])])
        t.equal(Markdown.blocks("-     code\n"),
                [.list(ordered: false, start: 1, items: [[.code(language: "", code: "code")]])])
        t.equal(Markdown.blocks("1.\titem\n\n   more\n"),
                [.list(ordered: true, start: 1, items: [[.paragraph("item")]]), .paragraph("more")])
    }

    t.test("a changed bullet or delimiter starts another list, and a bare marker is an empty item") {
        t.equal(Markdown.blocks("- a\n* b\n"),
                [.list(ordered: false, start: 1, items: [[.paragraph("a")]]),
                 .list(ordered: false, start: 1, items: [[.paragraph("b")]])])
        t.equal(Markdown.blocks("* a\n+ b\n- c\n"),
                [.list(ordered: false, start: 1, items: [[.paragraph("a")]]),
                 .list(ordered: false, start: 1, items: [[.paragraph("b")]]),
                 .list(ordered: false, start: 1, items: [[.paragraph("c")]])])
        t.equal(Markdown.blocks("1. a\n2) b\n"),
                [.list(ordered: true, start: 1, items: [[.paragraph("a")]]),
                 .list(ordered: true, start: 2, delimiter: ")", items: [[.paragraph("b")]])])
        t.equal(Markdown.blocks("-\n- b\n"),
                [.list(ordered: false, start: 1, items: [[], [.paragraph("b")]])])
        t.equal(Markdown.blocks("-\titem\n"), [.list(ordered: false, start: 1, items: [[.paragraph("item")]])])
        t.equal(Markdown.blocks("- a\n-\n"), [.list(ordered: false, start: 1, items: [[.paragraph("a")], []])])
        t.equal(Markdown.blocks("Title\n-\n"), [.heading(level: 2, text: "Title")])
    }

    t.test("only ASCII digits number a list and only spaces and tabs blank a line, as markdown-it reads them") {
        t.equal(Markdown.blocks("\u{0661}. a\n"), [.paragraph("\u{0661}. a")])
        t.equal(Markdown.blocks("\u{00B2}. a\n"), [.paragraph("\u{00B2}. a")])
        t.equal(Markdown.blocks("a\n\u{00A0}\nb\n"), [.paragraph("a\n\nb")])
        t.equal(Markdown.blocks("a\n \t\nb\n"), [.paragraph("a"), .paragraph("b")])
        // the stream cuts at blank lines alone, so it must read one as the parse does
        streamsLikeWhole(t, "a\n\u{3000}\nb\n\n\u{00A0}\nc\n\nd\n", "spaces that are text") { _ in 1 }
    }

    t.test("nesting stops at markdown-it's depth and the rest reads as text") {
        let limit = Markdown.maxNesting
        var quote = Markdown.blocks(String(repeating: ">", count: limit + 5) + " deep\n")
        for level in 0..<limit {
            guard case let .quote(inner) = quote.first, quote.count == 1 else {
                return t.fail("level \(level) is not a single quote: \(quote)")
            }
            quote = inner
        }
        t.equal(quote, [.paragraph(">>>>> deep")])
        var list = ""
        for level in 0..<(limit + 5) { list += String(repeating: "  ", count: level) + "- item\n" }
        var items = Markdown.blocks(list)
        var depth = 0
        while case let .list(_, _, _, entries)? = items.first, let item = entries.first {
            items = item.count > 1 ? Array(item.dropFirst()) : []
            depth += 1
        }
        t.equal(depth, limit)
        // tens of thousands of markers once overflowed the stack
        t.equal(Markdown.blocks(String(repeating: ">", count: 50_000) + " x").count, 1)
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

    t.test("an image is a link to its source, labelled by its alt text or the source itself") {
        let labelled = Markdown.inline("see ![a chart](https://x/y.png) here")
        t.equal(String(labelled.characters), "see a chart here")
        t.equal(labelled.runs.compactMap(\.link).map(\.absoluteString), ["https://x/y.png"])
        let bare = Markdown.inline("![](https://x/y.png)")
        t.equal(String(bare.characters), "https://x/y.png")
        t.equal(bare.runs.compactMap(\.link).map(\.absoluteString), ["https://x/y.png"])
        let unsafe = Markdown.inline("a ![alt](file:///etc/passwd) b ![](javascript:x) c")
        t.equal(String(unsafe.characters), "a alt b  c")
        t.isTrue(unsafe.runs.allSatisfy { $0.link == nil }, "no unsafe target becomes a link")
    }

    t.test("fence languages") {
        t.equal(Markdown.language("py"), "python")
        t.equal(Markdown.language("Bash"), "shell")
        t.equal(Markdown.language("rust"), "rust")
    }
}
