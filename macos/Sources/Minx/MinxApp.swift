import AppKit
import Darwin
import MinxKit
import SwiftUI
import UniformTypeIdentifiers

@main
struct MinxApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @StateObject private var session = Session(arguments: Array(CommandLine.arguments.dropFirst()))
    @AppStorage("textScale") private var textScale = 1.0
    @StateObject private var sheet = Local<Sheet?>(nil)
    @StateObject private var attaching = Local(false)

    var body: some Scene {
        WindowGroup {
            ContentView(sheet: $sheet.value, attaching: $attaching.value)
                .environmentObject(session)
                .environment(\.fonts, Fonts(scale: textScale))
                .frame(minWidth: Layout.minimumWidth, minHeight: Layout.minimumHeight)
                .background(WindowReader { delegate.guardClose($0) })
                .onAppear {
                    delegate.adopt(session)
                    session.launch()
                }
        }
        .defaultSize(Layout.window)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("New Thread") { session.run(Command.newThread, origin: .menu) }
                    .keyboardShortcut("n")
                    .disabled(!session.idle)
                Button("Attach a File…") { attaching.value = true }
                    .keyboardShortcut("o")
                    .disabled(!session.idle)
            }
            CommandGroup(replacing: .saveItem) {
                Button("Save Last Reply…") { sheet.value = .save }.disabled(!session.idle)
                Button("Save Transcript") {
                    session.run(Command.saveTranscript, origin: .menu)
                }
                .disabled(!session.idle)
            }
            CommandMenu("Session") {
                Button("Compact History") { session.run(Command.compact, origin: .menu) }
                Button("Count Input Tokens") { session.run(Command.tokens, origin: .menu) }
                Divider()
                Button("Memory") { sheet.value = .memory }
                Button("Background Jobs") { sheet.value = .jobs }
                Button("System Prompt") { sheet.value = .prompt }
                Divider()
                Button("Session Usage") { session.run(Command.usage, origin: .menu) }
                Button("Thread Info") { session.run(Command.threadInfo, origin: .menu) }
                Button("minx Commands") { session.run(Command.help, origin: .menu) }
                Button("minx Stderr") { sheet.value = .diagnostics }
                Divider()
                // Esc in a sheet closes the sheet, so Stop leaves the key alone while one is open
                Button("Stop") { session.stop() }
                    .keyboardShortcut(.escape, modifiers: [])
                    .disabled(!session.busy || sheet.value != nil || session.needsKey)
            }
            CommandGroup(after: .toolbar) {
                Button("Zoom In") { textScale = Zoom.snap(textScale + Zoom.step) }
                    .keyboardShortcut("+")
                    .disabled(textScale >= Zoom.maximum)
                Button("Zoom Out") { textScale = Zoom.snap(textScale - Zoom.step) }
                    .keyboardShortcut("-")
                    .disabled(textScale <= Zoom.minimum)
                Button("Actual Size") { textScale = 1.0 }.keyboardShortcut("0")
            }
            CommandGroup(replacing: .help) {
                Button("Keyboard Shortcuts") { sheet.value = .shortcuts }
                Button("About Minx") { sheet.value = .about }
            }
        }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var session: Session?
    private var terminating = false
    private var closeGuard: CloseGuard?  // the window holds its delegate weakly, so the guard lives here
    static let activate = Notification.Name("local.minx.activate")

    func applicationWillFinishLaunching(_ notification: Notification) {
        signal(SIGPIPE, SIG_IGN)  // a dead reader is an error at the write, not a signal
        NSApp.setActivationPolicy(.regular)
        guard claim() else {
            try? FileHandle.standardError.write(contentsOf: Data(
                "minx is already running: its window comes forward and these switches are ignored\n"
                    .utf8))
            DistributedNotificationCenter.default().postNotificationName(
                Self.activate, object: nil, deliverImmediately: true)
            exit(0)
        }
        DistributedNotificationCenter.default().addObserver(
            forName: Self.activate, object: nil, queue: .main
        ) { _ in
            NSApp.activate(ignoringOtherApps: true)
            NSApp.windows.first?.makeKeyAndOrderFront(nil)
        }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.activate(ignoringOtherApps: true)
    }

    @MainActor
    func adopt(_ session: Session) {
        guard self.session == nil else { return }
        self.session = session
        session.onFinished = { [weak self] in
            guard let self else { return }
            if terminating {
                NSApp.reply(toApplicationShouldTerminate: true)
            } else {
                NSApp.terminate(nil)
            }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    /// Quitting is minx's shutdown: the app waits while it flushes memory and exits.
    @MainActor
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let session, session.running else { return .terminateNow }
        if session.busy, !session.confirmedQuit {
            session.confirmQuit = true
            return .terminateCancel
        }
        session.confirmedQuit = false  // spent on this quit, so a later one asks again
        terminating = true
        session.shutDown()
        return .terminateLater
    }

    /// Routes the window's close button into the quit flow, so minx finishes in view instead of behind a closed window.
    @MainActor
    func guardClose(_ window: NSWindow) {
        guard !(window.delegate is CloseGuard) else { return }
        let guarded = CloseGuard(original: window.delegate) { [weak self] in
            guard let session = self?.session, session.running else { return true }
            NSApp.terminate(nil)
            return false  // the window stays, showing the confirmation or minx closing, until minx exits
        }
        closeGuard = guarded
        window.delegate = guarded
    }

    /// One window per user, because one memory store takes one writer.
    private func claim() -> Bool {
        let support = FileManager.default.urls(for: .applicationSupportDirectory,
                                               in: .userDomainMask).first
        guard let directory = support?.appendingPathComponent("minx") else { return true }
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let path = directory.appendingPathComponent("instance.lock").path
        let descriptor = open(path, O_CREAT | O_RDWR | O_CLOEXEC, 0o644)  // held for the app's life, never by what it spawns
        guard descriptor >= 0 else { return true }  // nowhere to lock: let the session decide
        guard flock(descriptor, LOCK_EX | LOCK_NB) == 0 else {
            close(descriptor)
            return false
        }
        return true
    }
}

struct ContentView: View {
    private static let toastSeconds = 3  // how long a toast stays before it clears itself
    @EnvironmentObject private var session: Session
    @Environment(\.fonts) private var fonts
    @Binding var sheet: Sheet?
    @Binding var attaching: Bool
    @StateObject private var showSettings = Local(false)
    @StateObject private var choosing = Local(false)
    @StateObject private var key = Local("")
    @FocusState private var retry: Bool

    var body: some View {
        VStack(spacing: 0) {
            if let mismatch = session.mismatch {
                Text(mismatch)
                    .font(fonts.caption)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 6)
                    .background(.orange.opacity(0.18))
            }
            if let banner = session.banner {
                HStack {
                    Text(banner).font(fonts.caption)
                    Spacer()
                    Button("Restart") { session.restart() }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .background(.orange.opacity(0.18))
            }
            HStack(spacing: 0) {
                if showSettings.value {
                    SettingsPanel()
                        .frame(width: Layout.sidebarWidth)
                    Divider()
                }
                page
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .toolbar {
            ToolbarItem(placement: .navigation) {
                Button {
                    withAnimation { showSettings.value.toggle() }
                } label: {
                    Image(systemName: "sidebar.leading")
                }
                .help("Settings (⌘,)")
                .keyboardShortcut(",")
            }
            ToolbarItem {
                if session.busy {
                    ProgressView().controlSize(.small).help("minx is working")
                }
            }
        }
        .navigationTitle("Minx")
        .navigationSubtitle(session.state.started ? session.state.headline : "")
        .fileImporter(isPresented: $attaching, allowedContentTypes: [.item],
                      allowsMultipleSelection: true) { picked in
            if case let .success(files) = picked { session.attach(files.map(\.path)) }
        }
        .sheet(item: $sheet) { which in
            switch which {
            case .memory: MemoryDialog().environmentObject(session)
            case .jobs: JobsDialog().environmentObject(session)
            case .prompt: SystemPromptDialog().environmentObject(session)
            case .diagnostics: DiagnosticsDialog().environmentObject(session)
            case .save: SaveReplyDialog().environmentObject(session)
            case .shortcuts: ShortcutsDialog()
            case .about: AboutDialog().environmentObject(session)
            }
        }
        // a dismissed key sheet would leave the start page spinning with nothing to wait for
        .sheet(isPresented: $session.needsKey) { apiKey.interactiveDismissDisabled() }
        .alert("Stop and quit?", isPresented: $session.confirmQuit) {
            Button("Cancel", role: .cancel) {}
            Button("Quit", role: .destructive) {
                session.confirmedQuit = true
                NSApp.terminate(nil)
            }
        } message: {
            Text("minx is still working. Quitting stops it first.")
        }
        .overlay(alignment: .bottom) {
            if let toast = session.toast {
                Text(toast.text)
                    .font(fonts.caption)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(.thickMaterial, in: Capsule())
                    .padding(.bottom, 90)
                    .transition(.opacity)
                    .task(id: toast.id) {
                        // a newer toast cancels this task; only an uncancelled one clears, and only its own toast
                        do { try await Task.sleep(for: .seconds(Self.toastSeconds)) } catch { return }
                        if session.toast?.id == toast.id { session.toast = nil }
                    }
            }
        }
    }

    @ViewBuilder
    private var page: some View {
        switch session.phase {
        case .starting:
            VStack(spacing: 12) {
                ProgressView()
                Text("Starting minx").font(fonts.emphasis)
                Text("Checking the model and opening the memory store")
                    .font(fonts.caption).foregroundStyle(.secondary)
            }
        case .chat:
            VStack(spacing: 0) {
                ChatView(onShowStderr: { sheet = .diagnostics })
                Divider()
                Composer(onAttach: { attaching = true })
            }
            .onDrop(of: [.fileURL], isTargeted: nil) { providers in
                load(providers)
                return true
            }
        case let .failed(text):
            VStack(spacing: 14) {
                Image(systemName: "exclamationmark.triangle").font(.largeTitle)
                Text("minx Did Not Start").font(fonts.heading(3))
                ScrollView {
                    Text(text)
                        .font(fonts.smallMono)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(10)
                }
                .frame(maxHeight: 260)
                .background(Color.secondary.opacity(0.10), in: RoundedRectangle(cornerRadius: 8))
                HStack {
                    Button("Choose Interpreter…") { choosing.value = true }
                    Button("Change API Key…") { session.needsKey = true }
                    Button("Try Again") { session.start() }
                        .keyboardShortcut(.defaultAction)
                        .focused($retry)
                }
            }
            .frame(maxWidth: Layout.columnWidth)
            .padding(24)
            .defaultFocus($retry, true)  // or the message takes focus and selects itself whole
            .fileImporter(isPresented: $choosing.value, allowedContentTypes: [.unixExecutable]) {
                picked in
                guard case let .success(file) = picked else { return }
                session.use(python: file.path)
            }
        case .closing:
            VStack(spacing: 12) {
                ProgressView()
                Text("Closing minx").font(fonts.emphasis)
                Text(session.closingNote).font(fonts.caption).foregroundStyle(.secondary)
                Button(session.abandoned ? "Force Quit" : "Abandon Memory Writes", role: .destructive) {
                    session.abandonMemoryWrites()
                }
            }
        }
    }

    private var apiKey: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("OpenAI API Key").font(fonts.emphasis)
            Text("minx reads OPENAI_API_KEY from its environment. A window opened from the Dock "
                + "inherits no shell, so the key is kept in your Keychain and handed to minx.")
                .font(fonts.caption).foregroundStyle(.secondary)
            SecureField("sk-...", text: $key.value)
                .onSubmit { store() }
            HStack {
                Spacer()
                if case .failed = session.phase {
                    Button("Cancel") {
                        key.value = ""  // an abandoned half-typed key is not kept for the next sheet
                        session.needsKey = false
                    }
                } else {
                    Button("Quit") { NSApp.terminate(nil) }
                }
                Button("Save", action: store)
                    .keyboardShortcut(.defaultAction)
                    .disabled(key.value.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
        .padding(18)
        .frame(width: Layout.keySheetWidth)
    }

    private func store() {
        let value = key.value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty else { return }
        key.value = ""
        session.store(key: value)
    }

    private func load(_ providers: [NSItemProvider]) {
        let found = Found()
        let group = DispatchGroup()
        for provider in providers {
            group.enter()
            _ = provider.loadObject(ofClass: URL.self) { url, _ in
                if let url, url.isFileURL { found.add(url.path) }
                group.leave()
            }
        }
        group.notify(queue: .main) {
            let paths = found.paths
            guard !paths.isEmpty else { return }
            session.attach(paths.sorted())
        }
    }
}

/// Paths a drop's providers hand back, from callbacks on any thread, taken one at a time.
private final class Found: @unchecked Sendable {
    private let lock = NSLock()
    private var items: [String] = []

    func add(_ path: String) {
        lock.lock()
        items.append(path)
        lock.unlock()
    }

    var paths: [String] {
        lock.lock()
        defer { lock.unlock() }
        return items
    }
}

/// Hands over the window a view lands in, the one way to reach the window SwiftUI makes.
struct WindowReader: NSViewRepresentable {
    let found: (NSWindow) -> Void

    func makeNSView(context: Context) -> NSView { Probe(found: found) }

    func updateNSView(_ view: NSView, context: Context) {}

    final class Probe: NSView {
        let found: (NSWindow) -> Void

        init(found: @escaping (NSWindow) -> Void) {
            self.found = found
            super.init(frame: .zero)
        }

        required init?(coder: NSCoder) { nil }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if let window { found(window) }
        }
    }
}

/// The window's delegate for its close button, handing everything else to the delegate SwiftUI set.
final class CloseGuard: NSObject, NSWindowDelegate {
    private weak var original: NSWindowDelegate?
    private let mayClose: () -> Bool

    init(original: NSWindowDelegate?, mayClose: @escaping () -> Bool) {
        self.original = original
        self.mayClose = mayClose
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        mayClose() && (original?.windowShouldClose?(sender) ?? true)
    }

    override func responds(to selector: Selector!) -> Bool {
        super.responds(to: selector) || (original?.responds(to: selector) ?? false)
    }

    override func forwardingTarget(for selector: Selector!) -> Any? {
        original?.responds(to: selector) == true ? original : super.forwardingTarget(for: selector)
    }
}
