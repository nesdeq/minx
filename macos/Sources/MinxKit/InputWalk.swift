import Foundation

/// The composer's text and its walk through past input.
public struct InputWalk {
    public var text = "" {
        didSet { if text != oldValue { cursor = nil } }  // an entry once edited is a draft, which no walk may overwrite
    }
    public var history: [String] = [] {
        didSet { cursor = nil }
    }
    private var cursor: Int?

    public init() {}

    /// Up is -1 and Down 1; false leaves the key to the caret. Only an empty field starts a walk, so its end empties the field again.
    public mutating func walk(_ step: Int, selection: NSRange) -> Bool {
        guard !history.isEmpty, cursor != nil || (step < 0 && text.isEmpty) else { return false }
        let beyond = step < 0 ? text.utf16.prefix(selection.location) : text.utf16.dropFirst(NSMaxRange(selection))
        guard !beyond.contains(0x0A) else { return false }  // the caret has lines of its own to move to
        let target = (cursor ?? history.count) + step
        if target < 0 { return true }
        text = target < history.count ? history[target] : ""
        cursor = target < history.count ? target : nil  // after the text, whose change ends a walk
        return true
    }

    /// Empties the field once its message went out; the message joins the history unless it repeats the newest entry.
    public mutating func sent() {
        let line = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if history.last != line { history.append(line) }
        text = ""
    }
}
