import Foundation
import MinxKit

/// The real boot path, run only when an interpreter is named.
func spawnChecks(_ t: Tester, python: String) {
    t.test("the bootstrap runs the bridge in this install") {
        // --help exercises the whole boot and needs no API key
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
        // an inherited write end of its own request pipe would hide EOF from the child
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

    t.test("minx's stderr reaches the terminal filtered, and a terminal gone away is no crash") {
        let fake = """
            import sys
            sys.stderr.write('\\x1b]0;title\\x07ok \\x1b[31mred\\x1b[0m\\n')
            """
        let previous = signal(SIGPIPE, SIG_IGN)  // as the app has it, so a closed terminal is an error at the write
        defer { signal(SIGPIPE, previous) }
        for broken in [false, true] {
            // this check stands in for the launching terminal on fd 2; broken, nothing reads it
            var ends: [Int32] = [-1, -1]
            guard pipe(&ends) == 0 else { return t.fail("no pipe") }
            if broken { close(ends[0]) }
            let saved = dup(2)
            dup2(ends[1], 2)
            close(ends[1])
            var code: Int32 = -1
            let done = DispatchSemaphore(value: 0)
            let queue = DispatchQueue(label: "local.minx.selftest.echo")
            let backend = Backend(python: python, arguments: [], environment: [:],
                                  notify: queue, program: fake)
            backend.onExit = { exit in
                code = exit
                done.signal()
            }
            var started = true
            do { try backend.start() } catch { started = false }
            let exited = started && done.wait(timeout: .now() + 60) == .success  // a failsafe, not a schedule
            dup2(saved, 2)  // every echo is written before onExit fires, so fd 2 is the check's own again
            close(saved)
            t.isTrue(exited, "the child ran and exited (broken: \(broken))")
            t.equal(code, 0, "broken: \(broken)")
            guard !broken else { continue }
            var echoed = Data()
            var buffer = [UInt8](repeating: 0, count: 4096)
            while true {
                let count = read(ends[0], &buffer, buffer.count)
                if count < 0 && errno == EINTR { continue }
                guard count > 0 else { break }
                echoed.append(contentsOf: buffer[0..<count])
            }
            close(ends[0])
            t.equal(String(decoding: echoed, as: UTF8.self), "ok red\n", "escapes dropped, text kept")
        }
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
