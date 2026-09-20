import Darwin
import Foundation

/// One minx process: events and stderr in, requests out, SIGINT for Stop.
///
/// The protocol rides two pipes of its own rather than stdin and stdout, because
/// a shell command minx runs inherits those and must never reach the protocol.
public final class Backend {
    // -I keeps the working directory off sys.path, so nothing there can shadow minx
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

        // out of the range the child's own descriptors will occupy, so no dup2 below
        // is a same-number no-op (which macOS leaves close-on-exec) and every original
        // can be closed by number afterwards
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
        // the child keeps 0 to 4 and nothing else: a second handle on the write end of
        // its own request pipe would keep it from ever seeing EOF, and it would outlive
        // the window that started it
        for descriptor in request + events + errors {
            posix_spawn_file_actions_addclose(&actions, descriptor)
        }
        var attributes: posix_spawnattr_t?
        posix_spawnattr_init(&attributes)
        // its own session, so Stop reaches minx and its children, as Ctrl+C does
        posix_spawnattr_setflags(&attributes, Int16(POSIX_SPAWN_SETSID))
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
                    self.close()  // the bridge is gone; its exit reports why
                    return
                }
                data.removeFirst(written)
            }
        }
    }

    /// Ctrl+C for the minx process group.
    public func interrupt() {
        guard pid > 0, running else { return }
        killpg(pid, SIGINT)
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
            } else {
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

    /// One reader thread per pipe: a blocking read is what a pipe wants, and the
    /// bridge's own output is the only thing that ends it.
    private func read(_ descriptor: Int32, part: String, onData: @escaping (Data) -> Void) {
        let thread = Thread { [weak self] in
            var held = Data()
            var buffer = [UInt8](repeating: 0, count: 64 * 1024)
            while true {
                let count = Darwin.read(descriptor, &buffer, buffer.count)
                if count < 0 && errno == EINTR { continue }
                guard count > 0 else { break }
                held.append(contentsOf: buffer[0..<count])
                if part == "events" {
                    // whole lines only: a delta may arrive split across reads
                    while let newline = held.firstIndex(of: 0x0A) {
                        let line = held[held.startIndex..<newline]
                        held.removeSubrange(held.startIndex...newline)
                        onData(Data(line))
                    }
                } else {
                    onData(held)
                    held.removeAll(keepingCapacity: true)
                }
            }
            if !held.isEmpty { onData(held) }
            Darwin.close(descriptor)
            self?.finish(part)
        }
        thread.stackSize = 512 * 1024
        thread.start()
    }

    private func reap() {
        let child = pid
        Thread { [weak self] in
            var status: Int32 = 0
            while waitpid(child, &status, 0) < 0 && errno == EINTR {}
            // WIFEXITED and friends are macros the importer drops, so read the bits
            let exit = (status & 0x7F) == 0 ? (status >> 8) & 0xFF : -(status & 0x7F)
            self?.code = exit
            self?.finish("process")
        }.start()
    }

    private func report(_ text: String) {
        guard !text.isEmpty else { return }
        FileHandle.standardError.write(Data(text.utf8))  // a shell launch sees stderr as ever
        notify.async { self.onDiagnostic?(text) }
    }

    private func finish(_ part: String) {
        lock.lock()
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
    let high = fcntl(descriptor, F_DUPFD, 10)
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
