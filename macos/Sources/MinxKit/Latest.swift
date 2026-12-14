/// Numbers lookups so only the newest one's answer is shown: the bridge answers each on its own thread, and an older answer can arrive after a newer one.
public struct Latest {
    private var asked = 0

    public init() {}

    /// The number of a lookup made now, after which no earlier one is current.
    public mutating func next() -> Int {
        asked += 1
        return asked
    }

    public func isCurrent(_ number: Int) -> Bool { number == asked }
}
