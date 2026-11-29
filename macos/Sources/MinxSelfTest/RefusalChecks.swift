import MinxKit

func refusalChecks(_ t: Tester) {
    t.test("a refused request names why: closing, not running, starting or busy") {
        t.isNil(Refusal.reason(running: true, ready: true, busy: false, closing: false))
        t.equal(Refusal.reason(running: true, ready: true, busy: true, closing: false),
                "minx is busy; try again when it is done")
        t.equal(Refusal.reason(running: false, ready: false, busy: false, closing: false), "minx is not running")
        t.equal(Refusal.reason(running: true, ready: false, busy: false, closing: false),
                "minx is still starting; try again in a moment")
        t.equal(Refusal.reason(running: true, ready: true, busy: true, closing: true), "minx is closing")
    }
}
