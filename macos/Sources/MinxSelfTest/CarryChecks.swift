import Foundation
import MinxKit

/// The stderr reader's carry: a character split across reads comes out whole.
func carryChecks(_ t: Tester) {
    t.test("whole UTF-8 prefixes") {
        t.equal(wholeUTF8Prefix([]), 0)
        t.equal(wholeUTF8Prefix(Array("aé".utf8)), 3)
        t.equal(wholeUTF8Prefix([0xC3]), 0)
        t.equal(wholeUTF8Prefix([0x61, 0xE2, 0x82]), 1)
        t.equal(wholeUTF8Prefix(Array("\u{1F600}".utf8)), 4)
        t.equal(wholeUTF8Prefix(Array(Array("\u{1F600}".utf8).prefix(3))), 0)
        t.equal(wholeUTF8Prefix([0x80, 0x80]), 2)  // stray continuations are the decoder's to mark
        t.equal(wholeUTF8Prefix([0x61, 0xFF]), 2)
    }

    t.test("a character split at any byte reads back whole") {
        let text = "naïve €uro \u{1F600} done"
        let bytes = Array(text.utf8)
        for cut in 0...bytes.count {
            var held: [UInt8] = []
            var out = ""
            for chunk in [Array(bytes[..<cut]), Array(bytes[cut...])] {
                held += chunk
                let whole = wholeUTF8Prefix(held)
                out += String(decoding: held[..<whole], as: UTF8.self)
                held.removeFirst(whole)
            }
            out += String(decoding: held, as: UTF8.self)
            t.equal(out, text, "cut at \(cut)")
        }
    }
}
