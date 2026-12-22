import Foundation
import MinxKit

/// Up and Down in the composer, with the cases tests/test_widgets.py pins for the GTK one.
func inputWalkChecks(_ t: Tester) {
    func input(_ history: [String]) -> InputWalk {
        var input = InputWalk()
        input.history = history
        return input
    }

    /// Up or Down with the caret after the text, where an entry leaves it.
    func press(_ step: Int, _ input: inout InputWalk) -> Bool {
        input.walk(step, selection: NSRange(location: input.text.utf16.count, length: 0))
    }

    t.test("up and down walk past input, and walking off its end empties the field") {
        var input = input(["one", "two"])
        t.isTrue(!press(1, &input), "nothing below an empty field")
        for (step, shown) in [(-1, "two"), (-1, "one"), (-1, "one"), (1, "two"), (1, "")] {
            t.isTrue(press(step, &input))
            t.equal(input.text, shown)
        }
        input.text = "draft"
        t.isTrue(!press(-1, &input), "a draft starts no walk")
        var fresh = InputWalk()
        t.isTrue(!press(-1, &fresh), "no past input")
    }

    t.test("an edited entry is a draft the arrows leave alone") {
        var input = input(["one", "two"])
        t.isTrue(press(-1, &input))
        input.text += " and more"
        t.isTrue(!press(1, &input))
        t.isTrue(!press(-1, &input))
        t.equal(input.text, "two and more")
        input.text = ""  // emptied by hand, so the next walk starts from the newest entry again
        t.isTrue(press(-1, &input))
        t.equal(input.text, "two")
    }

    t.test("in an entry of several lines the caret moves first, and the walk goes on from its first or last line") {
        var input = input(["one", "two\nlines", "three"])
        t.isTrue(press(-1, &input))
        t.isTrue(press(-1, &input))
        t.equal(input.text, "two\nlines")
        t.isTrue(!press(-1, &input), "a line above the caret")
        t.isTrue(!input.walk(1, selection: NSRange(location: 0, length: 3)), "a line below the selection")
        t.isTrue(input.walk(-1, selection: NSRange(location: 3, length: 4)), "a selection that starts on the first line")
        t.equal(input.text, "one")
        t.isTrue(press(1, &input))
        t.isTrue(input.walk(1, selection: NSRange(location: 40, length: 2)), "an editor whose text is not yet this one")
        t.equal(input.text, "three")
    }

    t.test("a sent message empties the field and joins the history once, trimmed") {
        var input = input(["one"])
        for text in [" two \n", "two"] {
            input.text = text
            input.sent()
            t.equal(input.text, "")
        }
        t.equal(input.history, ["one", "two"])
        t.isTrue(press(-1, &input))
        t.equal(input.text, "two")
    }
}
