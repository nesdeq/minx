import Foundation
import MinxKit

/// The real boot path, run only when an interpreter is named.
func spawnChecks(_ t: Tester, python: String) {
    let failsafe = DispatchTimeInterval.seconds(60)  // how long a check waits for a child: a failsafe, not a schedule

    /// A stand-in bridge run as the real one is; returns its exit code and the deltas it sent, or nil when it never exited.
    func run(_ program: String, send: [Request] = [], onDelta: ((String, Backend) -> Void)? = nil) -> (Int32, [String])? {
        var deltas: [String] = []
        var code: Int32 = -1
        let done = DispatchSemaphore(value: 0)
        let queue = DispatchQueue(label: "local.minx.selftest.fake")
        let backend = Backend(python: python, arguments: [], environment: [:], notify: queue, program: program)
        backend.onEvent = { event in
            guard case let .delta(text) = event else { return }
            deltas.append(text)
            onDelta?(text, backend)
        }
        backend.onExit = { exit in
            code = exit
            done.signal()
        }
        do {
            try backend.start()
        } catch {
            t.fail("spawn failed: \(error.localizedDescription)")
            return nil
        }
        for request in send { backend.send(request) }
        guard done.wait(timeout: .now() + failsafe) == .success else {
            backend.kill()
            return nil
        }
        queue.sync {}
        return (code, deltas)
    }

    t.test("a request and an event line far longer than one pipe read cross whole") {
        // the request outgrows the pipe, so send() writes it in parts; the answer spans many 64 KiB reads, and the
        // stand-in waits for EOF, so the echo must arrive as a line rather than in the flush at the end
        let fake = """
            import json, os
            inbox = os.fdopen(3, 'rb')
            request = json.loads(inbox.readline())
            data = (json.dumps({"ev": "delta", "text": request["text"] * 2}) + "\\n").encode()
            while data:
                data = data[os.write(4, data):]
            inbox.read()
            """
        let big = String(repeating: "é 1234567", count: 40_000)
        guard let (code, deltas) = run(fake, send: [.line(id: 1, text: big, history: false)],
                                       onDelta: { _, backend in backend.close() }) else {
            return t.fail("the stand-in did not exit")
        }
        t.equal(code, 0)
        t.equal(deltas.count, 1)
        t.isTrue(deltas.first == big + big, "the echo came back whole: \(deltas.first?.count ?? 0) characters")
    }

    t.test("Stop's SIGINT reaches the bridge, and Force Quit's SIGKILL ends one that ignores it") {
        let stoppable = """
            import json, os, signal, sys
            def stop(*_):
                os.write(4, (json.dumps({"ev": "delta", "text": "interrupted"}) + "\\n").encode())
                sys.exit(0)
            signal.signal(signal.SIGINT, stop)
            os.write(4, (json.dumps({"ev": "delta", "text": "waiting"}) + "\\n").encode())
            while True:
                signal.pause()
            """
        let stopped = run(stoppable) { text, backend in if text == "waiting" { backend.interrupt() } }
        t.isTrue(stopped?.1 == ["waiting", "interrupted"], "the handler ran: \(String(describing: stopped))")
        t.equal(stopped?.0, 0)
        let stubborn = stoppable.replacingOccurrences(of: "signal.signal(signal.SIGINT, stop)",
                                                      with: "signal.signal(signal.SIGINT, signal.SIG_IGN)")
        let killed = run(stubborn) { text, backend in
            if text == "waiting" {
                backend.interrupt()
                backend.kill()
            }
        }
        t.equal(killed?.0, -SIGKILL)
        t.isTrue(killed?.1 == ["waiting"], "SIGINT was ignored: \(String(describing: killed))")
    }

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
        guard done.wait(timeout: .now() + failsafe) == .success else {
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
        guard done.wait(timeout: .now() + failsafe) == .success else {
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
            var failure: String?
            do { try backend.start() } catch { failure = error.localizedDescription }
            let exited = failure == nil && done.wait(timeout: .now() + failsafe) == .success
            dup2(saved, 2)  // every echo is written before onExit fires, so fd 2 is the check's own again
            close(saved)
            if let failure { t.fail("spawn failed: \(failure) (broken: \(broken))") }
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
