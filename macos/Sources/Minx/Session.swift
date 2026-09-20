import Foundation
import MinxKit

/// Owns the minx process; routes its events to the rows and its state to the controls.
@MainActor
final class Session: ObservableObject {
    enum Phase: Equatable {
        case starting
        case chat
        case failed(String)
        case closing
    }

    /// Where a request came from, which decides where its output goes.
    enum Origin {
        case chat
        case menu
        case quiet
    }

    struct Toast: Identifiable {
        let id = UUID()
        let text: String
    }

    @Published private(set) var rows: [Row] = []
    @Published private(set) var phase = Phase.starting
    @Published private(set) var state = StateSnapshot()
    @Published private(set) var hello = Hello()
    @Published private(set) var busy = false
    @Published private(set) var ready = false
    @Published private(set) var inputHistory: [String] = []
    @Published private(set) var diagnostics = ""
    @Published private(set) var closingNote = "Waiting for minx to finish"
    @Published var banner: String?
    @Published var toast: Toast?
    @Published var needsKey = false
    @Published var confirmQuit = false
    /// Set once the quit alert has been answered, so the next terminate goes through.
    var confirmedQuit = false

    /// Called once minx has exited on purpose, so the app can finish quitting.
    var onFinished: (() -> Void)?
    let arguments: [String]
    private var backend: Backend?
    private var nextId = 0
    private var rowId = 0
    private var origins: [Int: Origin] = [:]
    private var completions: [Int: () -> Void] = [:]
    private var queries: [Int: (Bool, JSONValue) -> Void] = [:]
    private var gates: [Int: Int] = [:]
    private var current: Origin?
    private var stream: (kind: String, index: Int)?
    private var shell: Int?
    private var pendingText = ""
    private var flushing = false
    private var startupLines: [String] = []
    private var sessionDiagnostics = 0
    private var closing = false

    // the markdown of a reply is re-read from its whole text, so deltas are
    // gathered and applied on a beat rather than one at a time
    private static let flushInterval = 0.04

    init(arguments: [String]) {
        self.arguments = arguments
    }

    var idle: Bool { ready && !busy && !closing }

    var running: Bool { backend?.running ?? false }

    // -- lifecycle ----------------------------------------------------------

    func start() {
        guard let python = Install.python, Install.runnable(python) else {
            phase = .failed(Self.noInterpreter)
            return
        }
        guard let key = Install.apiKey else {
            needsKey = true
            return
        }
        needsKey = false
        startupLines = []
        sessionDiagnostics = diagnostics.count
        phase = .starting
        let backend = Backend(python: python, arguments: arguments,
                              environment: Install.environment(key: key))
        backend.onEvent = { [weak self] event in self?.handle(event) }
        backend.onDiagnostic = { [weak self] text in self?.diagnostic(text) }
        backend.onExit = { [weak self] code in self?.exited(code) }
        self.backend = backend
        do {
            try backend.start()
        } catch {
            self.backend = nil
            phase = .failed("\(error.localizedDescription)\n\nRun ./install.sh again to rebuild it.")
        }
    }

    func restart() {
        guard !running else { return }
        banner = nil
        if !rows.isEmpty { append(.divider(text: "minx restarted, in a fresh session")) }
        start()
    }

    /// EOF to minx; the window stays until it has flushed memory and exited.
    func shutDown() {
        guard !closing else { return }
        closing = true
        closingNote = "Waiting for minx to finish"
        phase = .closing
        backend?.close()
    }

    func abandonMemoryWrites() {
        backend?.interrupt()
    }

    func stop() {
        guard busy else { return }
        backend?.interrupt()
    }

    func store(key: String) {
        Keychain.write(key)
        start()
    }

    static let noInterpreter = """
        This app runs the minx you installed, and no interpreter is configured.

        Run ./install.sh in the minx checkout, or set MINX_PYTHON to the python of its venv.
        """

    // -- sending ------------------------------------------------------------

    func send(_ text: String) {
        let line = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard idle, backend != nil, !line.isEmpty else { return }
        let command = line.hasPrefix("/")
        append(.user(text: line, attachments: command ? [] : state.attachments, command: command))
        submit(line, origin: .chat, history: true, onDone: nil)
    }

    /// Runs a minx command; quiet ones answer in toasts, menu ones in the chat.
    @discardableResult
    func run(_ line: String, origin: Origin = .quiet, onDone: (() -> Void)? = nil) -> Bool {
        guard idle, backend != nil else {
            toast = Toast(text: "minx is busy; try again when it is done")
            return false
        }
        if origin == .menu { append(.user(text: line, attachments: [], command: true)) }
        submit(line, origin: origin, history: false, onDone: onDone)
        return true
    }

    /// A read-only lookup the bridge answers even mid-turn.
    func query(_ name: String, arg: JSONValue = .null,
               _ callback: @escaping (Bool, JSONValue) -> Void) {
        guard let backend, backend.running, ready else {
            callback(false, .string("minx is not running"))
            return
        }
        nextId += 1
        queries[nextId] = callback
        backend.send(.query(id: nextId, name: name, arg: arg))
    }

    func answer(gate: Int, value: String) {
        backend?.send(.answer(id: gate, value: value))
    }

    func attach(_ paths: [String]) {
        guard let first = paths.first else { return }
        run(Command.attach(first), onDone: { [weak self] in self?.attach(Array(paths.dropFirst())) })
    }

    private func submit(_ line: String, origin: Origin, history: Bool, onDone: (() -> Void)?) {
        nextId += 1
        origins[nextId] = origin
        if let onDone { completions[nextId] = onDone }
        busy = true  // at once, so a second click cannot queue behind this one
        backend?.send(.line(id: nextId, text: line, history: history))
    }

    // -- events -------------------------------------------------------------

    private func handle(_ event: MinxEvent) {
        switch event {
        case let .hello(hello):
            self.hello = hello
        case let .history(items):
            inputHistory = items
        case let .out(kind, text):
            out(kind: kind, text: text)
        case .reply:
            flush()
            openStream("reply")
        case let .delta(text):
            if stream?.kind != "reply" {
                flush()
                openStream("reply")
            }
            pendingText += text
            schedule()
        case let .dim(kind, text):
            dim(kind: kind, text: text)
        case .split:
            flush()
            stream = nil
        case let .block(title, body):
            flush()
            stream = nil
            append(.block(title: title, body: body, gate: nil))
        case let .confirm(id, prompt, choices):
            confirm(id: id, prompt: prompt, choices: choices)
        case let .confirmEnd(id, value):
            resolve(gate: id, value: value)
        case let .citations(urls, files):
            flush()
            stream = nil
            append(.citations(urls: urls, files: files))
        case let .image(path):
            flush()
            stream = nil
            append(.image(path: path))
        case let .shellStart(command):
            flush()
            stream = nil
            shell = append(.shell(ShellRun(command: command)))
        case let .shellEnd(outcome, interrupted):
            endShell(outcome: outcome, interrupted: interrupted)
        case let .busy(id, text):
            becameBusy(id: id, text: text)
        case let .idle(id, state):
            becameIdle(id: id, state: state)
        case let .result(id, ok, data):
            queries.removeValue(forKey: id)?(ok, data)
        }
    }

    private func out(kind: String, text: String) {
        if !ready { startupLines.append(text) }
        if closing { closingNote = text }
        if current == .quiet {
            toast = Toast(text: text)
            return
        }
        flush()
        stream = nil
        if Row.merged.contains(kind), let last = rows.indices.last,
           case let .line(previous, existing) = rows[last].kind, previous == kind {
            rows[last].kind = .line(kind: kind, text: existing + "\n" + text)
            return
        }
        append(.line(kind: kind, text: text))
    }

    private func dim(kind: String, text: String) {
        if kind == "shell", let index = shell {
            if stream?.index != index {
                flush()
                stream = ("shell", index)
            }
        } else if stream?.kind != kind {
            flush()
            openStream(kind)
        }
        pendingText += text
        schedule()
    }

    private func openStream(_ kind: String) {
        let index: Int
        switch kind {
        case "reply":
            index = append(.markdown(MarkdownDocument(), reasoning: false))
        case "reasoning":
            index = append(.markdown(MarkdownDocument(), reasoning: true))
        case "code":
            index = append(.code(language: "python", text: ""))
        default:
            index = append(.terminal(TermText()))
        }
        stream = (kind, index)
    }

    private func schedule() {
        guard !flushing else { return }
        flushing = true
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.flushInterval) { [weak self] in
            self?.flushing = false
            self?.flush()
        }
    }

    private func flush() {
        let text = pendingText
        pendingText = ""
        guard !text.isEmpty, let stream, rows.indices.contains(stream.index) else { return }
        switch rows[stream.index].kind {
        case .markdown(var document, let reasoning):
            document.append(text)
            rows[stream.index].kind = .markdown(document, reasoning: reasoning)
        case let .code(language, existing):
            rows[stream.index].kind = .code(language: language, text: existing + text)
        case var .terminal(term):
            term.feed(text)
            rows[stream.index].kind = .terminal(term)
        case var .shell(run):
            run.output.feed(text)
            rows[stream.index].kind = .shell(run)
        default:
            break
        }
    }

    private func confirm(id: Int, prompt: String, choices: [String]) {
        flush()
        stream = nil
        let gate = Gate(id: id, prompt: prompt, choices: choices)
        if let last = rows.indices.last, case let .block(title, body, existing) = rows[last].kind,
           existing == nil {
            rows[last].kind = .block(title: title, body: body, gate: gate)  // under what it reviews
            gates[id] = last
        } else {
            gates[id] = append(.gate(gate))
        }
    }

    private func resolve(gate id: Int, value: String) {
        guard let index = gates.removeValue(forKey: id), rows.indices.contains(index) else { return }
        switch rows[index].kind {
        case .block(let title, let body, var gate):
            gate?.answer = value
            rows[index].kind = .block(title: title, body: body, gate: gate)
        case var .gate(gate):
            gate.answer = value
            rows[index].kind = .gate(gate)
        default:
            break
        }
    }

    /// Gates still open when minx went idle were abandoned with their turn.
    private func retractGates() {
        for id in gates.keys { resolve(gate: id, value: "interrupted") }
        gates.removeAll()
    }

    private func endShell(outcome: ShellOutcome, interrupted: Bool) {
        flush()
        guard let index = shell, rows.indices.contains(index),
              case var .shell(run) = rows[index].kind else { return }
        run.output.finish()
        run.outcome = outcome
        run.interrupted = interrupted
        rows[index].kind = .shell(run)
        shell = nil
        if stream?.index == index { stream = nil }
    }

    private func becameBusy(id: Int?, text: String?) {
        current = id.flatMap { origins.removeValue(forKey: $0) } ?? .chat
        if let text {  // a --prompt from the command line
            append(.user(text: text, attachments: [], command: false))
        }
        busy = true
    }

    private func becameIdle(id: Int?, state: StateSnapshot) {
        flush()
        stream = nil
        shell = nil
        self.state = state
        current = nil
        retractGates()
        busy = false
        if !ready {
            ready = true
            phase = .chat
        }
        if let id, let onDone = completions.removeValue(forKey: id) { onDone() }
    }

    private func diagnostic(_ text: String) {
        diagnostics += text
        guard ready, !closing else { return }
        if let last = rows.indices.last, case let .notice(count) = rows[last].kind {
            rows[last].kind = .notice(count: count + 1)
        } else {
            append(.notice(count: 1))
        }
    }

    private func exited(_ code: Int32) {
        flush()
        stream = nil
        shell = nil
        let hadSession = ready
        origins.removeAll()
        completions.removeAll()
        for callback in queries.values { callback(false, .string("minx exited")) }
        queries.removeAll()
        retractGates()
        busy = false
        ready = false
        backend = nil
        if closing || (hadSession && code == 0) {
            onFinished?()  // a close, or /exit typed in the chat
            return
        }
        if hadSession {
            banner = "minx exited unexpectedly (exit code \(code)) and its thread is gone"
            return
        }
        let tail = String(diagnostics.dropFirst(sessionDiagnostics))
            .trimmingCharacters(in: .whitespacesAndNewlines)
        phase = .failed(([startupLines.joined(separator: "\n"), tail, "exit code \(code)"])
            .filter { !$0.isEmpty }.joined(separator: "\n"))
    }

    @discardableResult
    private func append(_ kind: Row.Kind) -> Int {
        rowId += 1
        rows.append(Row(id: rowId, kind: kind))
        return rows.count - 1
    }
}
