import Foundation
import MinxKit

/// Command output filtering, ported from tests/test_termtext.py with its cases.
func termTextChecks(_ t: Tester) {
    let sample = "\u{1b}[1;31mred\u{1b}[0m plain\r\n"
        + "\u{1b}]0;title\u{7}\u{1b}]8;;https://x\u{1b}\\link\u{1b}]8;;\u{1b}\\ done\n"
        + "10%\r50%\r100%\n"
        + "\u{1b}]0;cut short\nshown\n"
        + "\u{1b}(Bcharset\u{1b}7saved\u{1b}8\n"
        + "tab\there\u{0}\u{7}\u{9b}\u{202e}tail"
    let expected = "red plain\nlink done\n100%\n]0;cut short\nshown\ncharsetsaved\ntab\theretail"

    func render(_ chunks: [String]) -> String {
        var term = TermText()
        for chunk in chunks { term.feed(chunk) }
        term.finish()
        return term.text
    }

    t.test("escapes and controls are dropped") {
        t.equal(render([sample]), expected)
    }

    t.test("any chunking renders alike") {
        var seed: UInt64 = 20_260_920
        func next(_ bound: Int) -> Int {  // a deterministic walk, so a failure reproduces
            seed = seed &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
            return Int(seed >> 33) % max(1, bound)
        }
        let scalars = Array(sample.unicodeScalars)  // cut between scalars, since a Character holds CR LF whole
        for _ in 0..<40 {
            var cuts = Set<Int>()
            for _ in 0..<next(scalars.count / 2) { cuts.insert(next(scalars.count)) }
            var chunks: [String] = []
            var previous = 0
            for cut in cuts.sorted() {
                chunks.append(String(String.UnicodeScalarView(scalars[previous..<cut])))
                previous = cut
            }
            chunks.append(String(String.UnicodeScalarView(scalars[previous...])))
            t.equal(render(chunks), expected, "\(chunks.count) chunks")
        }
    }

    t.test("a split escape is held until it completes") {
        var filter = TermFilter()
        t.equal(filter.feed("a\u{1b}[3"), [.text("a")])
        t.equal(filter.feed("1mb"), [.text("b")])
    }

    t.test("a terminator split off holds its whole string command") {
        var filter = TermFilter()
        t.equal(filter.feed("a\u{1b}]8;;https://x\u{1b}"), [.text("a")])
        t.equal(filter.feed("\\link\u{1b}[0m\u{1b}"), [.text("link")])
        t.equal(filter.feed("7"), [])
    }

    t.test("an unterminated string command is released as text at the end") {
        var filter = TermFilter()
        t.equal(filter.feed("x\u{1b}]0;never ends"), [.text("x")])
        t.equal(filter.finish(), [.text("]0;never ends")])
    }

    t.test("a line break ends an unterminated string command") {
        // held to the end, a stray introducer would swallow every later line of a live command
        var filter = TermFilter()
        t.equal(filter.feed("x\u{1b}]0;never"), [.text("x")])
        t.equal(filter.feed(" ends\nlater"), [.text("]0;never ends\nlater")])
        t.equal(filter.feed("\u{1b}]0;a\nb\u{7}c"), [.text("]0;a\nbc")])
    }

    t.test("the osc introducer is not mistaken for a short escape") {
        var filter = TermFilter()
        t.equal(filter.feed("\u{1b}]0;t"), [])
    }

    t.test("a carriage return rewrites the line") {
        t.equal(render(["downloading 1%\rdownloading 99%\rdone"]), "done")
        t.equal(render(["one\ntwo\rthree"]), "one\nthree")
    }

    t.test("crlf split across chunks is a newline") {
        t.equal(render(["line\r", "\nnext"]), "line\nnext")
        t.equal(render(["kept\r\n"]), "kept\n")
        t.equal(render(["kept\r", "\n"]), "kept\n")
    }

    t.test("joiners survive") {
        let coder = "\u{1F469}\u{200D}\u{1F4BB}"
        t.equal(render([coder]), coder)
        t.equal(TermText("a\u{1b}[2Kb").text, "ab")
    }
}
