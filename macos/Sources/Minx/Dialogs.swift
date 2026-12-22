import MinxKit
import SwiftUI

enum Sheet: String, Identifiable {
    case memory, jobs, prompt, diagnostics, save, shortcuts, about
    var id: String { rawValue }
}

/// What the memory dialog is showing, and the queries that fill it.
@MainActor
final class MemoryModel: ObservableObject {
    @Published var entries: [MemoryEntry] = []
    @Published var status = ""
    @Published var digest = ""
    @Published var query = ""
    @Published private(set) var searched = ""  // the search whose results are shown; empty while the listing is
    @Published var fact = ""
    @Published var core = false
    @Published var forgetting: MemoryEntry?
    private var newest = Latest()
    private var newestDigest = Latest()

    /// Asks again for everything shown.
    func refresh(_ session: Session) {
        refreshStored(session)
        guard !searched.isEmpty else { return }
        let number = newest.next()
        session.query("memory_search", arg: .string(searched)) { [weak self] ok, data in
            guard let self, newest.isCurrent(number) else { return }
            (entries, status) = MemoryEntry.found(ok: ok, data: data, query: searched)
        }
    }

    /// Asks again for what the store answers alone, the digest and the listing; a search shown stays, since each one is a call at OpenAI.
    func refreshStored(_ session: Session) {
        let asked = newestDigest.next()
        session.query("memory_digest") { [weak self] ok, data in
            guard let self, newestDigest.isCurrent(asked) else { return }
            digest = MemoryEntry.digest(ok: ok, data: data)
        }
        guard searched.isEmpty else { return }
        let number = newest.next()
        session.query("memory_list") { [weak self] ok, data in
            guard let self, newest.isCurrent(number) else { return }
            (entries, status) = MemoryEntry.listing(ok: ok, data: data)
        }
    }

    /// Shows the results of the search in the field, or the listing when it is empty.
    func submit(_ session: Session) {
        searched = query.trimmingCharacters(in: .whitespaces)
        if !searched.isEmpty { status = "Searching..." }
        refresh(session)
    }
}

/// The mem0 archive: list, search, forget, save, and the core digest.
struct MemoryDialog: View {
    @EnvironmentObject private var session: Session
    @Environment(\.dismiss) private var dismiss
    @Environment(\.fonts) private var fonts
    @StateObject private var model = MemoryModel()

    var body: some View {
        // a command's idle refreshes the dialog, and so does the status line of a save that lands after it, so none asks again when done
        DialogFrame(title: "Memory", dismiss: { dismiss() }) {
            Button {
                session.run(Command.memoryReload)
            } label: {
                Image(systemName: "arrow.clockwise")
            }
            .help("Reload the digest from the store")
            .disabled(!session.idle)
        } content: {
            TabView {
                archive.tabItem { Label("Archive", systemImage: "list.bullet") }
                digest.tabItem { Label("Core Digest", systemImage: "star") }
                save.tabItem { Label("Save", systemImage: "plus") }
            }
            .padding(12)
        }
        .onAppear { model.refresh(session) }
        .onChange(of: session.idles) { _, _ in model.refresh(session) }
        .onChange(of: session.statusLines) { _, _ in model.refreshStored(session) }
        .alert("Forget this memory?", isPresented: Binding(
            get: { model.forgetting != nil },
            set: { shown in if !shown { model.forgetting = nil } }
        )) {
            Button("Cancel", role: .cancel) { model.forgetting = nil }
            Button("Forget", role: .destructive) {
                if let entry = model.forgetting {
                    session.run(Command.forget(entry.id))
                }
                model.forgetting = nil
            }
        } message: {
            Text(model.forgetting?.text ?? "")
        }
    }

    private var archive: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                TextField("Search the archive (Return runs it)", text: $model.query)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit { model.submit(session) }
                if !model.searched.isEmpty {
                    Button("Clear") {
                        model.query = ""
                        model.submit(session)
                    }
                }
            }
            Text(model.status).font(fonts.caption).foregroundStyle(.secondary)
            // by position: search hits carry no id, so every one of theirs is the same empty one
            List(Array(model.entries.enumerated()), id: \.offset) { _, entry in
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(entry.text).textSelection(.enabled)
                        if !entry.meta.isEmpty {
                            Text(entry.meta).font(fonts.caption).foregroundStyle(.secondary)
                        }
                    }
                    Spacer()
                    if !entry.id.isEmpty {
                        Button(role: .destructive) { model.forgetting = entry } label: {
                            Image(systemName: "trash")
                        }
                        .buttonStyle(.borderless)
                        .help("Forget this memory")
                        .disabled(!session.idle)
                    }
                }
            }
        }
    }

    private var digest: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                Text("Core facts ride every request as the digest.")
                    .font(fonts.caption).foregroundStyle(.secondary)
                Text(model.digest)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(4)
        }
    }

    private var save: some View {
        Form {
            TextField("Fact", text: $model.fact)
            Toggle("Core Fact", isOn: $model.core)
            Text("Explicit saves are stored verbatim. A core fact joins the digest as soon as it is written.")
                .font(fonts.caption).foregroundStyle(.secondary)
            Button("Save") {
                let text = model.fact.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !text.isEmpty else { return }
                if session.run(Command.remember(text, core: model.core)) { model.fact = "" }
            }
            .disabled(!session.idle)
        }
        .formStyle(.grouped)
    }
}

@MainActor
final class JobsModel: ObservableObject {
    @Published var jobs: [MinxKit.Job] = []
    @Published var opened: Int?
    @Published var log = ""
    private var newestListing = Latest()
    private var newestLog = Latest()

    /// A fresh listing; the open job's log reloads once that job has ended, and a running one's on Reload.
    private func show(_ listed: [MinxKit.Job], _ session: Session) {
        let wasRunning = jobs.first(where: { $0.id == opened })?.running == true
        jobs = listed
        if wasRunning, jobs.first(where: { $0.id == opened })?.running != true { load(session) }
    }

    /// The listing from a snapshot's jobs, or asked of minx without one; either leaves an answer still on its way stale.
    func refresh(_ session: Session, jobs snapshot: [MinxKit.Job]? = nil) {
        let number = newestListing.next()
        if let snapshot { return show(snapshot, session) }
        session.query("jobs") { [weak self] ok, data in
            // a failed lookup keeps the last listing: its jobs are detached and may well still run
            guard let self, newestListing.isCurrent(number), ok, let listed = data.array else { return }
            show(listed.map(MinxKit.Job.init), session)
        }
    }

    func load(_ session: Session) {
        guard let id = opened else { return }
        let number = newestLog.next()
        session.query("job_log", arg: .number(Double(id))) { [weak self] ok, data in
            guard let self, newestLog.isCurrent(number) else { return }
            // a log is whatever the commands printed, escapes included
            log = TermText(ok ? data.string ?? "" : MinxEvent.failure(data)).text
        }
    }
}

/// Background shell jobs and their logs, each running one stoppable.
struct JobsDialog: View {
    @EnvironmentObject private var session: Session
    @Environment(\.dismiss) private var dismiss
    @Environment(\.fonts) private var fonts
    @Environment(\.openURL) private var openURL
    @StateObject private var model = JobsModel()

    var body: some View {
        DialogFrame(title: "Background Jobs", dismiss: { dismiss() }) {
            Button { model.refresh(session) } label: {
                Image(systemName: "arrow.clockwise")
            }
            .help("Refresh")
        } content: {
            VStack(alignment: .leading, spacing: 10) {
                if model.jobs.isEmpty {
                    Spacer()
                    VStack(spacing: 8) {
                        Image(systemName: "terminal").font(.largeTitle)
                        Text("No Background Jobs").font(fonts.emphasis)
                        Text("Answer a shell approval with Run in Background to start one.")
                            .font(fonts.caption).foregroundStyle(.secondary)
                    }
                    .frame(maxWidth: .infinity)
                    Spacer()
                } else {
                    List(model.jobs, selection: $model.opened) { job in
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Job \(job.id) (\(job.status))")
                            Text(job.commands.joined(separator: "; "))
                                .font(fonts.caption).foregroundStyle(.secondary)
                        }
                        .tag(job.id)
                    }
                    .frame(maxHeight: 180)
                    .onChange(of: model.opened) { _, _ in model.load(session) }
                }
                if let id = model.opened, let job = model.jobs.first(where: { $0.id == id }) {
                    HStack {
                        Text("Job \(job.id)").font(fonts.emphasis)
                        Spacer()
                        if job.running {
                            Button("Stop", role: .destructive) { session.run(Command.stopJob(job.id)) }
                                .help("End the job: SIGTERM to its process group")
                                .disabled(!session.idle)
                        }
                        Button("Reload") { model.load(session) }
                        Button("Open Log") { openURL(URL(fileURLWithPath: job.log)) }
                    }
                    ScrollView {
                        Text(model.log.isEmpty ? "(no output yet)" : model.log)
                            .font(fonts.smallMono)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
            .padding(12)
        }
        .onAppear {
            model.jobs = session.state.jobs
            model.refresh(session)  // a job can end after the last snapshot
        }
        .onChange(of: session.idles) { _, _ in model.refresh(session, jobs: session.state.jobs) }
        // a job that ends while minx is idle announces it in a status line, with no idle after it
        .onChange(of: session.statusLines) { _, _ in model.refresh(session) }
    }
}

/// The instructions minx sends, editable; Apply runs /system with them.
struct SystemPromptDialog: View {
    @EnvironmentObject private var session: Session
    @Environment(\.dismiss) private var dismiss
    @Environment(\.fonts) private var fonts
    @StateObject private var text = Local("")

    var body: some View {
        DialogFrame(title: "System Prompt", dismiss: { dismiss() }) {
            Button("Default") { text.value = session.hello.defaultInstructions }
                .help("Fill in minx's built-in instructions")
            Button("Apply") {
                let instructions = text.value.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !instructions.isEmpty else {
                    session.toast = Session.Toast(text: "the system prompt cannot be empty")
                    return
                }
                if session.run(Command.system(instructions)) { dismiss() }
            }
            .keyboardShortcut(.defaultAction)
            .disabled(!session.idle)
        } content: {
            TextEditor(text: $text.value)
                .font(fonts.mono)
                .padding(8)
        }
        .onAppear { text.value = session.state.instructions }
    }
}

/// Everything minx wrote to stderr while this window was open.
struct DiagnosticsDialog: View {
    @EnvironmentObject private var session: Session
    @Environment(\.dismiss) private var dismiss
    @Environment(\.fonts) private var fonts

    /// stderr as a terminal would leave it, since it can carry escapes and model text; a finished copy, so the session's filter feeds on.
    private var filtered: String {
        var term = session.shownDiagnostics
        term.finish()
        return term.text
    }

    var body: some View {
        let shown = filtered
        DialogFrame(title: "minx Stderr", dismiss: { dismiss() }) {
            CopyButton(text: shown)
        } content: {
            ScrollView {
                Text(shown.isEmpty ? "(nothing yet)" : shown)
                    .font(fonts.smallMono)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(12)
            }
        }
    }
}

struct SaveReplyDialog: View {
    @EnvironmentObject private var session: Session
    @Environment(\.dismiss) private var dismiss
    @Environment(\.fonts) private var fonts
    @StateObject private var name = Local("")

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Save Last Reply").font(fonts.emphasis)
            Text("Leave the name empty and the model names the file. "
                + "Either way it lands in the output folder.")
                .font(fonts.caption).foregroundStyle(.secondary)
            TextField("name.md (optional)", text: $name.value)
                .onSubmit(save)
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }
                Button("Save", action: save).keyboardShortcut(.defaultAction)
            }
        }
        .padding(18)
        .frame(width: Layout.saveSheetWidth)
    }

    private func save() {
        session.run(Command.save(name.value.trimmingCharacters(in: .whitespaces)), origin: .menu)
        dismiss()
    }
}

struct ShortcutsDialog: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.fonts) private var fonts

    static let shortcuts = [
        ("Send", "Return"), ("New line", "⇧Return or ⌥Return"), ("Stop minx", "Esc"),
        ("Earlier input", "Up"), ("Later input", "Down"), ("Attach a file", "⌘O"),
        ("Settings sidebar", "⌘,"), ("Zoom in", "⌘+"), ("Zoom out", "⌘−"),
        ("Reset zoom", "⌘0"), ("New thread", "⌘N"), ("Quit", "⌘Q"),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Keyboard Shortcuts").font(fonts.emphasis)
            Grid(alignment: .leading, horizontalSpacing: 24, verticalSpacing: 6) {
                ForEach(Self.shortcuts, id: \.0) { title, keys in
                    GridRow {
                        Text(title)
                        Text(keys).foregroundStyle(.secondary)
                    }
                }
            }
            HStack {
                Spacer()
                Button("Done") { dismiss() }.keyboardShortcut(.defaultAction)
            }
        }
        .padding(18)
        .frame(width: Layout.smallDialogWidth)
    }
}

struct AboutDialog: View {
    @EnvironmentObject private var session: Session
    @Environment(\.dismiss) private var dismiss
    @Environment(\.fonts) private var fonts

    var body: some View {
        VStack(spacing: 10) {
            Image(systemName: "bubble.left.and.text.bubble.right")
                .font(.largeTitle)
                .foregroundStyle(.tint)
            Text("Minx").font(fonts.heading(2))
            Text("The macOS window of minx \(session.hello.minxVersion), "
                + "the OpenAI Responses API chat harness.")
                .font(fonts.caption)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
            Button("Done") { dismiss() }.keyboardShortcut(.defaultAction)
        }
        .padding(24)
        .frame(width: Layout.smallDialogWidth)
    }
}

/// A dialog one reading column wide, under a title bar with its own actions.
struct DialogFrame<Actions: View, Content: View>: View {
    @Environment(\.fonts) private var fonts
    let title: String
    let dismiss: () -> Void
    @ViewBuilder var actions: Actions
    @ViewBuilder var content: Content

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Text(title).font(fonts.emphasis)
                Spacer()
                actions
                Button("Done", action: dismiss).keyboardShortcut(.cancelAction)
            }
            .padding(12)
            Divider()
            content
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(width: Layout.dialogWidth, height: Layout.dialogHeight)
    }
}
