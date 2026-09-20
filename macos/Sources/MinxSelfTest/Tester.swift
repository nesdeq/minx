import Foundation

/// The whole harness: name a check, compare, report. Enough for the pure half of the app.
final class Tester {
    private var names: [String] = []
    private var failures: [String] = []
    private var failed = Set<String>()
    private var current = ""

    func test(_ name: String, _ body: () -> Void) {
        current = name
        names.append(name)
        body()
    }

    func check(_ condition: Bool, _ message: @autoclosure () -> String, _ line: UInt) {
        guard !condition else { return }
        failures.append("  \(current):\(line) \(message())")
        failed.insert(current)
    }

    func equal<T: Equatable>(_ actual: T, _ expected: T, _ note: String = "", line: UInt = #line) {
        check(actual == expected, "\(note.isEmpty ? "" : note + ": ")\(actual) != \(expected)", line)
    }

    func isTrue(_ condition: Bool, _ note: String = "", line: UInt = #line) {
        check(condition, note.isEmpty ? "expected true" : note, line)
    }

    func isNil(_ value: Any?, _ note: String = "", line: UInt = #line) {
        check(value == nil, note.isEmpty ? "expected nil, got \(value!)" : note, line)
    }

    func fail(_ message: String, line: UInt = #line) {
        check(false, message, line)
    }

    func report() -> Int32 {
        let passed = names.count - failed.count
        if failures.isEmpty {
            print("\(passed) checks passed")
            return 0
        }
        print(failures.joined(separator: "\n"))
        print("\(passed) passed, \(failed.count) failed")
        return 1
    }
}
