import Foundation
import MinxKit

/// The memory dialog's reading of the lines Mem0Memory writes, the cases tests/test_memorylines.py pins for the GTK window.
func memoryChecks(_ t: Tester) {
    t.test("listing lines split into id, stamp and text") {
        t.equal(MemoryEntry.listed("id:abc-1  [2026-09-16 10:00 · core] likes tea"),
                MemoryEntry(id: "abc-1", meta: "2026-09-16 10:00 · core", text: "likes tea"))
        t.equal(MemoryEntry.listed("id:x  [undated] plain"), MemoryEntry(id: "x", meta: "undated", text: "plain"))
        t.equal(MemoryEntry.listed("id:x  no brackets"), MemoryEntry(id: "x", meta: "", text: "no brackets"))
        t.isNil(MemoryEntry.listed("error: memory list failed: boom"))
        t.isTrue(MemoryEntry.split("[2026-09-16 10:00 · auto] a ] b") == ("2026-09-16 10:00 · auto", "a ] b"),
                 "only the first closing bracket ends the stamp")
        t.isTrue(MemoryEntry.split("no matching memories") == ("", "no matching memories"), "a plain line")
    }

    t.test("a listing counts its entries and a failed lookup claims neither empty nor results") {
        let lines = JSONValue.array([.string("id:a  [2026-09-16 10:00 · core] likes tea"), .string("odd line")])
        let listed = MemoryEntry.listing(ok: true, data: lines)
        t.equal(listed.entries, [MemoryEntry(id: "a", meta: "2026-09-16 10:00 · core", text: "likes tea"),
                                 MemoryEntry(id: "", meta: "", text: "odd line")])
        t.equal(listed.status, "1 entry")
        t.equal(MemoryEntry.listing(ok: true, data: .array([])).status, "No memories stored yet.")
        let failed = MemoryEntry.listing(ok: false, data: .string("minx is not running"))
        t.equal(failed.entries, [MemoryEntry(id: "", meta: "", text: "error: minx is not running")])
        t.equal(failed.status, "")
        let found = MemoryEntry.found(ok: true, data: .string("[2026-09-16 10:00 · saved] likes tea\n"), query: "tea")
        t.equal(found.entries, [MemoryEntry(id: "", meta: "2026-09-16 10:00 · saved", text: "likes tea")])
        t.equal(found.status, "Results for “tea”, best match first")
        let missed = MemoryEntry.found(ok: false, data: .string("minx exited"), query: "tea")
        t.equal(missed.entries, [MemoryEntry(id: "", meta: "", text: "error: minx exited")])
        t.equal(missed.status, "")
        t.equal(MemoryEntry.digest(ok: true, data: .string("- likes tea")), "- likes tea")
        t.equal(MemoryEntry.digest(ok: true, data: .null), "The digest is empty: no core facts yet.")
        t.equal(MemoryEntry.digest(ok: false, data: .string("minx exited")), "error: minx exited")
    }
}
