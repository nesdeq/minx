/// A deterministic walk through small numbers, so a randomized check that fails reproduces.
struct Walk {
    private var seed: UInt64

    init(seed: UInt64) {
        self.seed = seed
    }

    mutating func next(_ bound: Int) -> Int {
        seed = seed &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
        return Int(seed >> 33) % max(1, bound)
    }
}
