import MinxKit

func quietLinesChecks(_ t: Tester) {
    t.test("commands that each start the next share one toast, and any other starts its own") {
        var lines = QuietLines()
        t.equal(lines.add("no such file: a.png"), "no such file: a.png")
        lines.idle(chained: true)
        t.equal(lines.add("attached b.png"), "no such file: a.png\nattached b.png", "the first answer still stands")
        lines.idle(chained: false)
        t.equal(lines.add("model: gpt-6-luna"), "model: gpt-6-luna")
    }
}
