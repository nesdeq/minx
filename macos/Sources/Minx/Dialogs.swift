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
    @Published var query = ""
    @Published var searching = false
    @Published var fact = ""
    @Published var core = false
    @Published var forgetting: MemoryEntry?
    private var asked = 0

    /// Numbers a lookup; only the newest one's answer is shown, since an older one can arrive after it.
    private func ask() -> Int {
        asked += 1
        return asked
    }

    func refresh(_ session: Session) {
        guard !searching else { return search(session) }
        let number = ask()
        session.query("memory_list") { [weak self] ok, data in
            guard let self, number == asked else { return }
            guard ok, let lines = data.array?.compactMap(\.string) else {
                entries = [MemoryEntry(id: "", meta: "", text: "error: \(data.string ?? "failed")")]
                status = ""
                return
            }
            entries = lines.map { MemoryEntry.listed($0) ?? MemoryEntry(id: "", meta: "", text: $0) }
            let counted = entries.filter { !$0.id.isEmpty }.count
            status = counted == 0 ? "No memories stored yet."
                : "\(counted) entr\(counted == 1 ? "y" : "ies")"
        }
    }

    func search(_ session: Session) {
        let text = query.trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty else {
            searching = false
            return refresh(session)
        }
        searching = true
        status = "Searching..."
        let number = ask()
        session.query("memory_search", arg: .string(text)) { [weak self] ok, data in
            guard let self, number == asked else { return }
            let body = ok ? (data.string ?? "") : "error: \(data.string ?? "failed")"
            entries = body.components(separatedBy: "\n").filter { !$0.isEmpty }.map { line in
                let parts = MemoryEntry.split(line)
                return MemoryEntry(id: "", meta: parts.meta, text: parts.text)
            }
            status = "Results for “\(text)”, best match first"
        }
    }
}

/// The mem0 archive: list, search, forget, save, and the core digest.
struct MemoryDialog: View {
    @EnvironmentObject private var session: Session
    @Environment(\.dismiss) private var dismiss
    @Environment(\.fonts) private var fonts
    @StateObject private var model = MemoryModel()

    var body: some View {
        // a command's own idle refreshes the dialog, so none of them asks again when done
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
                    .onSubmit { model.search(session) }
                if model.searching {
                    Button("Clear") {
                        model.query = ""
                        model.searching = false
                        model.refresh(session)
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
                Text(session.state.memoryDigest ?? "The digest is empty: no core facts yet.")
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
            Text("Explicit saves are stored verbatim. A core fact joins the digest at once.")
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
    private var asked = 0

    /// Numbers a log lookup; only the newest one's answer is shown, since an older one can arrive after it.
    private func ask() -> Int {
        asked += 1
        return asked
    }

    /// A fresh listing; the open job's log reloads once that job has ended, and a running one's on Reload.
    func show(_ listed: [MinxKit.Job], _ session: Session) {
        let wasRunning = jobs.first(where: { $0.id == opened })?.running == true
        jobs = listed
        if wasRunning, jobs.first(where: { $0.id == opened })?.running != true { load(session) }
    }

    func refresh(_ session: Session) {
        session.query("jobs") { [weak self] ok, data in
            guard let self, ok, let listed = data.array else { return }
            show(listed.map(MinxKit.Job.init), session)
        }
    }

    func load(_ session: Session) {
        guard let id = opened else { return }
        let number = ask()
        session.query("job_log", arg: .number(Double(id))) { [weak self] ok, data in
            guard let self, number == asked else { return }
            // a log is whatever the commands printed, escapes included
            log = TermText(ok ? (data.string ?? "") : "error: \(data.string ?? "failed")").text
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
        .onChange(of: session.idles) { _, _ in model.show(session.state.jobs, session) }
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

    var body: some View {
        // stderr can carry escapes and model text, shown the way a terminal would leave them
        let shown = TermText(session.diagnostics).text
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
        .frame(width: 420)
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
        .frame(width: 360)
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
        .frame(width: 360)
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
