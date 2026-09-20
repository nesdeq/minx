import Foundation
import MinxKit

/// The real boot path: this install's python, the bridge, the fds, the events.
/// Runs only when an interpreter is named, so the checks stay offline by default.
func spawnChecks(_ t: Tester, python: String) {
    t.test("the bootstrap runs the bridge in this install") {
        // --help makes minx print its switches and exit, so the whole boot is
        // exercised (the fd wiring, the bridge import, hello, cli.main) without a key
        var events: [MinxEvent] = []
        var diagnostics = ""
        var code: Int32 = -1
        let done = DispatchSemaphore(value: 0)
        let queue = DispatchQueue(label: "local.minx.selftest")
        let backend = Backend(python: python, arguments: ["--help"],
                              environment: ProcessInfo.processInfo.environment, notify: queue)
        backend.onEvent = { events.append($0) }
        backend.onDiagnostic = { diagnostics += $0 }
        backend.onExit = { exit in
            code = exit
            done.signal()
        }
        do {
            try backend.start()
        } catch {
            return t.fail("spawn failed: \(error.localizedDescription)")
        }
        t.isTrue(backend.running, "the process should be running")
        guard done.wait(timeout: .now() + 60) == .success else {  // a failsafe, not a schedule
            return t.fail("minx did not exit")
        }
        queue.sync {}
        t.equal(code, 0)
        t.isTrue(!backend.running, "the process should be reaped")
        guard case let .hello(hello)? = events.first else {
            return t.fail("no hello event: \(events.count) events, stderr: \(diagnostics)")
        }
        t.isTrue(!hello.minxVersion.isEmpty, "hello carries the version it is talking to")
        t.isTrue(hello.models.contains(hello.defaultModel), "the default model is listed")
        t.isTrue(diagnostics.contains("--cli"), "minx printed its switches: \(diagnostics)")
    }

    t.test("the child holds the protocol fds alone, and EOF winds it down") {
        // a child that inherited the write end of its own request pipe would never
        // see EOF, and would outlive the window that started it
        let fake = """
            import json, os, sys
            fds = sorted(int(n) for n in os.listdir('/dev/fd') if n.isdigit())
            os.write(4, (json.dumps({"ev": "delta", "text": str(fds)}) + "\\n").encode())
            for line in os.fdopen(3, 'rb'):
                pass
            sys.exit(7)
            """
        var seen: [MinxEvent] = []
        var code: Int32 = -1
        let done = DispatchSemaphore(value: 0)
        let queue = DispatchQueue(label: "local.minx.selftest.fds")
        let backend = Backend(python: python, arguments: [], environment: [:],
                              notify: queue, program: fake)
        backend.onEvent = { seen.append($0) }
        backend.onExit = { exit in
            code = exit
            done.signal()
        }
        do {
            try backend.start()
        } catch {
            return t.fail("spawn failed: \(error.localizedDescription)")
        }
        backend.close()  // the child is waiting for exactly this
        guard done.wait(timeout: .now() + 60) == .success else {  // a failsafe, not a schedule
            return t.fail("the child did not exit on EOF")
        }
        queue.sync {}
        t.equal(code, 7)
        guard case let .delta(listed)? = seen.first else { return t.fail("no event: \(seen)") }
        let fds = listed.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
            .components(separatedBy: ", ").compactMap(Int.init)
        t.isTrue(fds.contains(3) && fds.contains(4), "the protocol fds are there: \(listed)")
        // 5 is the descriptor the listing itself opens to read /dev/fd
        t.isTrue(fds.allSatisfy { $0 <= 5 }, "nothing else was inherited: \(listed)")
    }

    t.test("a missing interpreter is an error, not a crash") {
        let backend = Backend(python: "/nonexistent/python", arguments: [], environment: [:])
        do {
            try backend.start()
            t.fail("spawning a missing interpreter should throw")
        } catch {
            t.isTrue(error.localizedDescription.contains("/nonexistent/python"),
                     error.localizedDescription)
        }
    }
}
