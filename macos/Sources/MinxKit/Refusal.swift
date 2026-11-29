/// Why the window cannot hand minx a request right now.
public enum Refusal {
    /// The reason a request is refused, told apart so a closed or crashed minx never reads as a busy one; nil when it can go.
    public static func reason(running: Bool, ready: Bool, busy: Bool, closing: Bool) -> String? {
        if closing { return "minx is closing" }
        if !running { return "minx is not running" }
        if !ready { return "minx is still starting; try again in a moment" }
        if busy { return "minx is busy; try again when it is done" }
        return nil
    }
}
