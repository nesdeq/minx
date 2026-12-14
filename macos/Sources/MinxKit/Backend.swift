import Darwin
import Foundation

/// One minx process: events and stderr in, requests out, SIGINT for Stop, SIGKILL for Force Quit.
public final class Backend {
    // run under -I, so no PYTHON* variable, user site-packages or working directory reaches the bridge
    public static let boot = "from minx.bridge import main; main()"
    public static let requestFD: Int32 = 3
    public static let eventFD: Int32 = 4

    public var onEvent: ((MinxEvent) -> Void)?
    public var onDiagnostic: ((String) -> Void)?
    public var onExit: ((Int32) -> Void)?

    private let python: String
    private let arguments: [String]
    private let environment: [String: String]
    private let notify: DispatchQueue
    private let program: String
    private var pid: pid_t = -1
    private var requests: Int32 = -1
    private var code: Int32 = 0
    private var pending: Set<String> = []
    private let lock = NSLock()
    private let writer = DispatchQueue(label: "local.minx.requests")
    private let echoLock = NSLock()  // guards terminal for both reader threads, apart from lock, so a stalled terminal never stalls running
    private var terminal = TermFilter()

    public init(python: String, arguments: [String], environment: [String: String],
                notify: DispatchQueue = .main, program: String = Backend.boot) {
        self.python = python
        self.arguments = arguments
        self.environment = environment
        self.notify = notify
        self.program = program
    }

    public var running: Bool {
        lock.lock()
        defer { lock.unlock() }
        return pending.contains("process")
    }

    public enum Failure: LocalizedError {
        case pipes(Int32)
        case spawn(String, Int32)

        public var errorDescription: String? {
            switch self {
            case let .pipes(code):
                return "cannot open the pipes minx talks over: \(String(cString: strerror(code)))"
            case let .spawn(path, code):
                return "cannot run \(path): \(String(cString: strerror(code)))"
            }
        }
    }

    /// What the failure page shows for a minx that exited before it was ready: its startup lines, its stderr and its exit code, each only when there is one, escapes dropped since stderr can carry them.
    public static func startupFailure(lines: [String], stderr: String, code: Int32) -> String {
        let tail = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
        let report = [lines.joined(separator: "\n"), tail, "exit code \(code)"]
            .filter { !$0.isEmpty }.joined(separator: "\n")
        return TermText(report).text
    }

    /// Spawns the bridge; throws when the interpreter cannot run.
    public func start() throws {
        var request = [Int32](repeating: -1, count: 2)
        var events = [Int32](repeating: -1, count: 2)
        var errors = [Int32](repeating: -1, count: 2)
        guard pipe(&request) == 0 else { throw Failure.pipes(errno) }
        guard pipe(&events) == 0 else {
            request.forEach { Darwin.close($0) }
            throw Failure.pipes(errno)
        }
        guard pipe(&errors) == 0 else {
            (request + events).forEach { Darwin.close($0) }
            throw Failure.pipes(errno)
        }

        // above the numbers the child is handed, so no dup2 below is a same-number no-op, which macOS leaves close-on-exec
        request = request.map(lift)
        events = events.map(lift)
        errors = errors.map(lift)

        var actions: posix_spawn_file_actions_t?
        posix_spawn_file_actions_init(&actions)
        posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY, 0)
        posix_spawn_file_actions_adddup2(&actions, errors[1], 1)
        posix_spawn_file_actions_adddup2(&actions, errors[1], 2)
        posix_spawn_file_actions_adddup2(&actions, request[0], Self.requestFD)
        posix_spawn_file_actions_adddup2(&actions, events[1], Self.eventFD)
        // the child keeps 0 to 4 alone: another handle on its request pipe would hide EOF
        for descriptor in request + events + errors {
            posix_spawn_file_actions_addclose(&actions, descriptor)
        }
        var attributes: posix_spawnattr_t?
        posix_spawnattr_init(&attributes)
        // its own session, so Stop's SIGINT goes to minx's group; a foreground shell command has a session of its own and ends because minx catches the interrupt and kills it; any descriptor not handed over above, the instance lock among them, closes at exec
        posix_spawnattr_setflags(&attributes, Int16(POSIX_SPAWN_SETSID | POSIX_SPAWN_CLOEXEC_DEFAULT))
        defer {
            posix_spawn_file_actions_destroy(&actions)
            posix_spawnattr_destroy(&attributes)
        }

        let argv = [python, "-I", "-c", program, "\(Self.requestFD)", "\(Self.eventFD)"]
            + arguments
        let envp = environment.map { "\($0.key)=\($0.value)" }
        var child: pid_t = -1
        let status = withCStrings(argv) { cArgv in
            withCStrings(envp) { cEnv in
                posix_spawn(&child, python, &actions, &attributes, cArgv, cEnv)
            }
        }
        [request[0], events[1], errors[1]].forEach { Darwin.close($0) }
        guard status == 0 else {
            [request[1], events[0], errors[0]].forEach { Darwin.close($0) }
            throw Failure.spawn(python, status)
        }

        pid = child
        requests = request[1]
        lock.lock()
        pending = ["events", "diagnostics", "process"]
        lock.unlock()
        readLines(events[0])
        readChunks(errors[0])
        reap()
    }

    public func send(_ request: Request) {
        writer.async { [weak self] in
            guard let self, self.requests >= 0 else { return }
            var data = request.encoded()
            while !data.isEmpty {
                let written = data.withUnsafeBytes { buffer -> Int in
                    guard let base = buffer.baseAddress else { return -1 }
                    return write(self.requests, base, buffer.count)
                }
                guard written > 0 else {
                    if written < 0 && errno == EINTR { continue }  // a signal cut the write short; the same bytes go again
                    self.close()  // the bridge is gone; its exit reports why
                    return
                }
                data.removeFirst(written)
            }
        }
    }

    /// Ctrl+C for the minx process group.
    public func interrupt() {
        deliver(SIGINT)
    }

    /// SIGKILL for the minx process group, for a minx that no longer answers Ctrl+C.
    public func kill() {
        deliver(SIGKILL)
    }

    private func deliver(_ signal: Int32) {
        guard pid > 0, running else { return }
        killpg(pid, signal)
    }

    /// EOF to the bridge: minx leaves its REPL, flushes memory, and exits.
    public func close() {
        writer.async { [weak self] in
            guard let self, self.requests >= 0 else { return }
            Darwin.close(self.requests)
            self.requests = -1
        }
    }

    // -- reading ------------------------------------------------------------

    private func readLines(_ descriptor: Int32) {
        read(descriptor, part: "events") { [weak self] data in
            guard let self else { return }
            if let event = MinxEvent(line: data) {
                notify.async { self.onEvent?(event) }
            } else if (try? JSONValue.parse(data)) == nil {
                // only a line that is not JSON is a fault; an event this window does not know is skipped, as in the GTK window
                let text = String(decoding: data, as: UTF8.self)
                    .trimmingCharacters(in: .newlines)
                report("[minx] unreadable event: \(text)\n")
            }
        }
    }

    private func readChunks(_ descriptor: Int32) {
        read(descriptor, part: "diagnostics") { [weak self] data in
            self?.report(String(decoding: data, as: UTF8.self))
        }
    }

    /// One reader thread per pipe; only the bridge's own output ends it.
    private func read(_ descriptor: Int32, part: String, onData: @escaping (Data) -> Void) {
        let thread = Thread { [weak self] in
            var held = Data()
            var scanned = 0  // bytes at the front of held already searched and found to hold no newline
            var buffer = [UInt8](repeating: 0, count: 64 * 1024)
            while true {
                let count = Darwin.read(descriptor, &buffer, buffer.count)
                if count < 0 && errno == EINTR { continue }
                guard count > 0 else { break }
                held.append(contentsOf: buffer[0..<count])
                if part == "events" {
                    // whole lines only: a delta may arrive split across reads, and a line many reads long is searched once
                    var start = held.startIndex
                    while let newline = held[(start + scanned)...].firstIndex(of: 0x0A) {
                        onData(Data(held[start..<newline]))
                        start = newline + 1
                        scanned = 0
                    }
                    held.removeSubrange(held.startIndex..<start)  // once a read: per line, it would move the rest each time
                    scanned = held.count
                } else {
                    // whole characters only: one split across reads would decode as replacement marks
                    let whole = wholeUTF8Prefix(Array(held))
                    if whole > 0 {
                        onData(Data(held.prefix(whole)))
                        held.removeFirst(whole)
                    }
                }
            }
            if !held.isEmpty { onData(held) }
            Darwin.close(descriptor)
            self?.finish(part)
        }
        thread.start()
    }

    private func reap() {
        let child = pid
        Thread { [weak self] in
            var status: Int32 = 0
            while waitpid(child, &status, 0) < 0 && errno == EINTR {}
            // WIFEXITED and friends are macros the importer drops, so read the bits
            let exit = (status & 0x7F) == 0 ? (status >> 8) & 0xFF : -(status & 0x7F)
            self?.finish("process", exit: exit)
        }.start()
    }

    private func report(_ text: String) {
        guard !text.isEmpty else { return }
        echoLock.lock()
        echo(terminal.feed(text))  // a shell launch still sees minx's stderr
        echoLock.unlock()
        notify.async { self.onDiagnostic?(text) }
    }

    /// Mirrors minx's stderr to a launching terminal, escapes and controls dropped, since model text can ride it.
    private func echo(_ ops: [TermOp]) {
        let text = ops.map { op -> String in
            switch op {
            case let .text(value): return value
            case .carriageReturn: return "\r"
            }
        }.joined()
        guard !text.isEmpty else { return }
        try? FileHandle.standardError.write(contentsOf: Data(text.utf8))  // a terminal gone away must not stop the window reading minx
    }

    /// One of the three parts ended, the process with its exit status, which the readers ending after it read under the same lock.
    private func finish(_ part: String, exit status: Int32? = nil) {
        if part == "diagnostics" {
            echoLock.lock()
            echo(terminal.finish())  // an escape stderr ended inside is let go as text
            echoLock.unlock()
        }
        lock.lock()
        if let status { code = status }
        pending.remove(part)
        let done = pending.isEmpty
        let exit = code
        lock.unlock()
        guard done else { return }
        close()
        notify.async { self.onExit?(exit) }
    }
}

/// The same descriptor, moved above the numbers a spawned child is handed.
private func lift(_ descriptor: Int32) -> Int32 {
    let high = fcntl(descriptor, F_DUPFD, max(Backend.requestFD, Backend.eventFD) + 1)
    guard high >= 0 else { return descriptor }
    Darwin.close(descriptor)
    return high
}

/// Runs body with a null-terminated C array, freeing the copies afterwards.
private func withCStrings<T>(_ values: [String],
                             _ body: (UnsafePointer<UnsafeMutablePointer<CChar>?>) -> T) -> T {
    var pointers: [UnsafeMutablePointer<CChar>?] = values.map { strdup($0) }
    pointers.append(nil)
    defer { pointers.forEach { free($0) } }
    return pointers.withUnsafeBufferPointer { body($0.baseAddress!) }
}
