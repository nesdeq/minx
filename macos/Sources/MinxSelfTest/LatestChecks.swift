import MinxKit

func latestChecks(_ t: Tester) {
    t.test("only the newest lookup's answer is current, whichever order they arrive in") {
        var newest = Latest()
        let older = newest.next()
        let newer = newest.next()
        t.isTrue(newest.isCurrent(newer))
        t.isTrue(!newest.isCurrent(older), "an older answer that arrives last")
        let third = newest.next()
        t.isTrue(!newest.isCurrent(newer) && newest.isCurrent(third), "a newer lookup made meanwhile")
    }
}
