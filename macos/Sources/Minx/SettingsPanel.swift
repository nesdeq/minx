import MinxKit
import SwiftUI
import UniformTypeIdentifiers

/// What the sidebar's own forms hold until they are sent as a command.
@MainActor
final class SettingsDraft: ObservableObject {
    @Published var label = ""
    @Published var url = ""
    @Published var token = ""
    @Published var approval = "always"
    @Published var storeId = ""
    @Published var deleting: String?
    @Published var uploading = false
    @Published var resetting = false
}

/// The settings sidebar: every control runs one of minx's commands and shows what it reports back.
struct SettingsPanel: View {
    @EnvironmentObject private var session: Session
    @Environment(\.openURL) private var openURL
    @Environment(\.fonts) private var fonts
    @StateObject private var draft = SettingsDraft()

    private var state: StateSnapshot { session.state }
    private var hello: Hello { session.hello }

    var body: some View {
        Form {
            model
            reasoning
            sampling
            request
            tools
            userTools
            gates
            image
            servers
            stores
            output
            sessionInfo
            defaults
        }
        .formStyle(.grouped)
        .disabled(!session.idle)
        .fileImporter(isPresented: $draft.uploading, allowedContentTypes: [.item]) { picked in
            if case let .success(file) = picked { session.run(Command.addFile(file.path)) }
        }
        .alert("Delete user tool?", isPresented: Binding(
            get: { draft.deleting != nil },
            set: { shown in if !shown { draft.deleting = nil } }
        )) {
            Button("Cancel", role: .cancel) { draft.deleting = nil }
            Button("Delete", role: .destructive) {
                if let name = draft.deleting { session.run(Command.removeTool(name)) }
                draft.deleting = nil
            }
        } message: {
            Text("\(draft.deleting ?? "") is removed from the tools folder for good.")
        }
    }

    // -- groups -------------------------------------------------------------

    private var model: some View {
        Section {
            ChoiceRow(title: "Model", options: named(hello.models), selection: state.model) {
                session.run(Command.model($0 ?? hello.defaultModel))
            }
            ValueRow(title: "Other Model ID", value: "") { text in
                guard !text.isEmpty else { return }
                session.run(Command.model(text))
            }
        } header: {
            Text("Model")
        } footer: {
            Text("Prices and context windows verified \(hello.modelDataVerified)")
                .font(fonts.caption).foregroundStyle(.secondary)
        }
    }

    private var reasoning: some View {
        Section("Reasoning") {
            ChoiceRow(title: "Effort", options: cleared(hello.values("effort")),
                      selection: state.effort) { session.run(Command.effort($0)) }
            ChoiceRow(title: "Verbosity", options: cleared(hello.values("verbosity")),
                      selection: state.verbosity) { session.run(Command.verbosity($0)) }
            Toggle(isOn: bind(state.showReasoning) { session.run(Command.reasoning($0)) }) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("Show Summaries")
                    Text("requests reasoning summaries and shows them")
                        .font(fonts.caption).foregroundStyle(.secondary)
                }
            }
            ChoiceRow(title: "Summary Style", options: plain(hello.values("summary")),
                      selection: state.summary) { session.run(Command.summary($0 ?? "auto")) }
            ChoiceRow(title: "Reasoning Context",
                      options: cleared(hello.values("reasoning_context"), label: "Unset"),
                      selection: state.reasoningContext,
                      subtitle: "which reasoning items replay on later turns") {
                session.run(Command.set("reasoning_context", $0))
            }
        }
    }

    private var sampling: some View {
        Section {
            ValueRow(title: "Temperature", value: number(state.temperature)) {
                session.run(Command.set("temperature", $0.isEmpty ? nil : $0))
            }
            ValueRow(title: "Top P", value: number(state.topP)) {
                session.run(Command.set("top_p", $0.isEmpty ? nil : $0))
            }
            ValueRow(title: "Max Output Tokens", value: state.maxOutputTokens.map(String.init) ?? "") {
                session.run(Command.set("max_output_tokens", $0.isEmpty ? nil : $0))
            }
        } header: {
            Text("Sampling")
        } footer: {
            Text("Temperature and Top P are sent only at effort none; an empty value clears a field")
                .font(fonts.caption).foregroundStyle(.secondary)
        }
    }

    private var request: some View {
        Section("Request") {
            ChoiceRow(title: "Service Tier",
                      options: cleared(hello.values("service_tier"), label: "Unset"),
                      selection: state.serviceTier) { session.run(Command.set("service_tier", $0)) }
            ChoiceRow(title: "Cache Retention", options: plain(hello.values("cache_retention")),
                      selection: state.cacheRetention) {
                session.run(Command.set("cache_retention", $0))
            }
            ChoiceRow(title: "Tool Choice", options: plain(hello.values("tool_choice")),
                      selection: state.toolChoice) { session.run(Command.set("tool_choice", $0)) }
            ChoiceRow(
                title: "Parallel Tool Calls",
                options: [Option(nil, "API default"), Option("true", "On"), Option("false", "Off")],
                selection: state.parallelToolCalls.map { $0 ? "true" : "false" }
            ) { session.run(Command.set("parallel", $0)) }
            ChoiceRow(title: "Web Search Context",
                      options: cleared(hello.values("web_context"), label: "Unset"),
                      selection: state.webContextSize) { session.run(Command.set("web_context", $0)) }
            ValueRow(title: "Stall Notice Seconds (0 disables)",
                     value: number(state.stallNoticeSeconds)) {
                session.run(Command.set("stall_notice", $0.isEmpty ? nil : $0))
            }
            ValueRow(title: "Auto-Compact Fraction (0 disables)",
                     value: number(state.autoCompactThreshold)) {
                session.run(Command.set("auto_compact", $0.isEmpty ? nil : $0))
            }
            InfoRow(title: "Web Search Domains", value: domains)
        }
    }

    private var tools: some View {
        Section {
            ForEach(hello.values("tool_keys"), id: \.self) { key in
                Toggle(isOn: bind(state.enabledTools.contains(key)) {
                    session.run(Command.tool(key, $0))
                }) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(key)
                        Text(note(key)).font(fonts.caption).foregroundStyle(.secondary)
                    }
                }
            }
        } header: {
            Text("Tools")
        } footer: {
            Text("Toggling a group changes the prompt prefix; the cache restarts next call")
                .font(fonts.caption).foregroundStyle(.secondary)
        }
    }

    private var userTools: some View {
        Section {
            // with create_tool off there are none to show; the Session group says it is off
            if !state.usertools || state.userTools.isEmpty {
                Text("None").foregroundStyle(.secondary)
            } else {
                ForEach(state.userTools, id: \.self) { name in
                    HStack {
                        Text(name)
                        Spacer()
                        Button(role: .destructive) { draft.deleting = name } label: {
                            Image(systemName: "trash")
                        }
                        .buttonStyle(.borderless)
                        .help("Delete this tool")
                    }
                }
            }
        } header: {
            Text("User Tools")
        } footer: {
            Text("Tools the model wrote with create_tool")
                .font(fonts.caption).foregroundStyle(.secondary)
        }
    }

    private var gates: some View {
        Section("Approvals") {
            Toggle(isOn: bind(state.auto) { session.run(Command.auto($0)) }) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("Answer Every Gate")
                    Text(approvals).font(fonts.caption).foregroundStyle(.secondary)
                }
            }
        }
    }

    private var image: some View {
        Section("Image Generation") {
            ValueRow(title: "Image Model (empty: server default)", value: state.image.model ?? "") {
                session.run(Command.image("model", $0.isEmpty ? nil : $0))
            }
            ChoiceRow(title: "Size", options: plain(hello.values("image_size")),
                      selection: state.image.size) { session.run(Command.image("size", $0)) }
            ChoiceRow(title: "Quality", options: plain(hello.values("image_quality")),
                      selection: state.image.quality) { session.run(Command.image("quality", $0)) }
            ChoiceRow(title: "Format", options: plain(hello.values("image_format")),
                      selection: state.image.outputFormat) { session.run(Command.image("format", $0)) }
            ChoiceRow(title: "Background", options: plain(hello.values("image_background")),
                      selection: state.image.background) {
                session.run(Command.image("background", $0))
            }
            ChoiceRow(title: "Input Fidelity",
                      options: cleared(hello.values("image_fidelity"), label: "Unset"),
                      selection: state.image.inputFidelity) {
                session.run(Command.image("fidelity", $0))
            }
        }
    }

    private var servers: some View {
        Section {
            if state.mcpServers.isEmpty {
                Text("None").foregroundStyle(.secondary)
            }
            ForEach(state.mcpServers) { server in
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(server.label)
                        Text("\(server.url) (approval \(server.requireApproval)"
                            + (server.authorized ? ", token set)" : ")"))
                            .font(fonts.caption).foregroundStyle(.secondary).textSelection(.enabled)
                    }
                    Spacer()
                    Button(role: .destructive) {
                        session.run(Command.removeServer(server.label))
                    } label: {
                        Image(systemName: "trash")
                    }
                    .buttonStyle(.borderless)
                    .help("Remove this server")
                }
            }
            DisclosureGroup("Add an MCP Server") {
                TextField("Label", text: $draft.label)
                TextField("URL", text: $draft.url)
                SecureField("Bearer Token (optional)", text: $draft.token)
                Picker("Approval", selection: $draft.approval) {
                    ForEach(hello.values("mcp_approval"), id: \.self) { value in
                        Text(value).tag(value)
                    }
                }
                Button("Add Server") {
                    let name = draft.label.trimmingCharacters(in: .whitespaces)
                    let address = draft.url.trimmingCharacters(in: .whitespaces)
                    guard !name.isEmpty, !address.isEmpty else { return }
                    session.run(Command.addServer(
                        label: name, url: address,
                        token: draft.token.trimmingCharacters(in: .whitespaces),
                        approval: draft.approval
                    ))
                    draft.label = ""
                    draft.url = ""
                    draft.token = ""
                }
            }
        } header: {
            Text("MCP Servers")
        } footer: {
            Text("Remote servers the mcp tool group reaches")
                .font(fonts.caption).foregroundStyle(.secondary)
        }
    }

    private var stores: some View {
        Section {
            if state.vectorStoreIds.isEmpty {
                Text("None").foregroundStyle(.secondary)
            }
            ForEach(state.vectorStoreIds, id: \.self) { id in
                Text(id).textSelection(.enabled)
            }
            Button("Upload a File…") { draft.uploading = true }
            HStack {
                TextField("Attach a Store by ID", text: $draft.storeId)
                Button("Attach") {
                    let id = draft.storeId.trimmingCharacters(in: .whitespaces)
                    guard !id.isEmpty else { return }
                    session.run(Command.addStore(id))
                    draft.storeId = ""
                }
            }
        } header: {
            Text("Vector Stores")
        } footer: {
            Text("Stores the file_search tool group searches")
                .font(fonts.caption).foregroundStyle(.secondary)
        }
    }

    private var output: some View {
        Section("Output and Logging") {
            HStack {
                InfoRow(title: "Output Folder", value: state.outDir)
                Button {
                    openURL(URL(fileURLWithPath: state.outDir))
                } label: {
                    Image(systemName: "folder")
                }
                .buttonStyle(.borderless)
                .help("Open the output folder")
            }
            Toggle(isOn: bind(state.stats) { session.run(Command.stats($0)) }) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("Per-Turn Stats")
                    Text("token and cost line after every response")
                        .font(fonts.caption).foregroundStyle(.secondary)
                }
            }
            Toggle(isOn: bind(state.logJson) { session.run(Command.json($0)) }) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("JSON Wire Log")
                    Text(state.logPath ?? "requests and responses as JSONL in the output folder")
                        .font(fonts.caption).foregroundStyle(.secondary)
                }
            }
        }
    }

    private var sessionInfo: some View {
        Section {
            InfoRow(title: "Memory",
                    value: "\(state.memoryDir) (user \(state.memoryUser ?? "from the OS"))")
            InfoRow(title: "Prompt Cache Key", value: state.cacheKey)
            InfoRow(title: "Code Interpreter Memory",
                    value: state.ciMemoryLimit ?? "container default")
            InfoRow(title: "Model Tools",
                    value: state.usertools ? "create_tool on" : "create_tool off (--no-usertools)")
            InfoRow(title: "Thread", value: thread)
            InfoRow(title: "Usage", value: state.usage.summary)
        } header: {
            Text("Session")
        } footer: {
            Text("Fixed at launch by minx's switches")
                .font(fonts.caption).foregroundStyle(.secondary)
        }
    }

    private var defaults: some View {
        Section("Defaults") {
            HStack {
                VStack(alignment: .leading, spacing: 1) {
                    Text("Reset All Settings")
                    Text("back to the built-in defaults; memory, user tools and this thread are kept")
                        .font(fonts.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Button("Reset", role: .destructive) { draft.resetting = true }
            }
        }
        .alert("Reset all settings?", isPresented: $draft.resetting) {
            Button("Cancel", role: .cancel) {}
            Button("Reset", role: .destructive) { session.run(Command.resetSettings) }
        } message: {
            Text("Every setting in this panel goes back to its built-in default and the saved settings file "
                + "is deleted. MCP servers and vector stores are detached. Memory, user tools and this "
                + "conversation are kept.")
        }
    }

    // -- helpers ------------------------------------------------------------

    private func bind(_ value: Bool, _ send: @escaping (Bool) -> Void) -> Binding<Bool> {
        Binding(get: { value }, set: send)
    }

    private func named(_ values: [String]) -> [Option] {
        values.map { Option($0, $0 == hello.defaultModel ? "\($0) (default)" : $0) }
    }

    private func plain(_ values: [String]) -> [Option] {
        values.map { Option($0, $0) }
    }

    private func cleared(_ values: [String], label: String = "Model default") -> [Option] {
        [Option(nil, label)] + plain(values)
    }

    /// A reported number at full precision, a whole one without its .0, as the GTK window shows it; no value traps.
    private func number(_ value: Double?) -> String {
        guard let value else { return "" }
        let text = String(value)
        return text.hasSuffix(".0") ? String(text.dropLast(2)) : text
    }

    private var domains: String {
        var parts: [String] = []
        if !state.webAllowedDomains.isEmpty {
            parts.append("only " + state.webAllowedDomains.joined(separator: ", "))
        }
        if !state.webBlockedDomains.isEmpty {
            parts.append("never " + state.webBlockedDomains.joined(separator: ", "))
        }
        return parts.isEmpty ? "any (set with --allow-domain and --block-domain)"
            : parts.joined(separator: "; ")
    }

    private var approvals: String {
        if state.auto { return "shell calls go to the background, every other gate is approved" }
        if state.yes { return "y/N gates approved unasked, tool creation still asks (--yes)" }
        return "asks at every gate"
    }

    private var thread: String {
        let tokens = state.contextTokens.formatted()
        guard let window = state.contextWindow else {
            return "\(state.historyItems) items, \(tokens) context tokens (no window data for this model)"
        }
        return "\(state.historyItems) items, \(tokens) of \(window.formatted()) context tokens"
    }

    private func note(_ key: String) -> String {
        var text = Self.toolNotes[key] ?? ""
        if key == "file_search", state.vectorStoreIds.isEmpty { text += " (needs a vector store)" }
        if key == "mcp", state.mcpServers.isEmpty { text += " (needs a server)" }
        return text
    }

    static let toolNotes = [
        "functions": "get_local_time, calc, read_file and list_dir, gated outside the output folder",
        "python": "run_python, every run gated",
        "news": "fetch_news behind the !news, !games and !finance bangs",
        "web_search": "hosted search; sources listed under the reply",
        "image_generation": "images land in the output folder",
        "shell": "local shell with check_job, every call gated; excludes code_interpreter",
        "apply_patch": "file edits, every patch gated",
        "code_interpreter": "hosted container billed per minute; excludes shell",
        "file_search": "searches the vector stores below",
        "mcp": "the remote MCP servers below",
        "programmatic_tool_calling": "a hosted runtime drives the tools; gpt-5.6 and later",
    ]
}

struct Option: Identifiable {
    let value: String?
    let label: String
    var id: String { value ?? "" }

    init(_ value: String?, _ label: String) {
        self.value = value
        self.label = label
    }
}

/// A picker over minx's own vocabulary; picking runs the command built from the value.
struct ChoiceRow: View {
    @Environment(\.fonts) private var fonts
    let title: String
    let options: [Option]
    let selection: String?
    var subtitle = ""
    let send: (String?) -> Void

    var body: some View {
        Picker(selection: Binding(get: { selection ?? "" },
                                  set: { send($0.isEmpty ? nil : $0) })) {
            ForEach(listed) { option in
                Text(option.label).tag(option.id)
            }
        } label: {
            VStack(alignment: .leading, spacing: 1) {
                Text(title)
                if !subtitle.isEmpty {
                    Text(subtitle).font(fonts.caption).foregroundStyle(.secondary)
                }
            }
        }
    }

    /// A value minx accepted outside this list, such as an unlisted model, still shows.
    private var listed: [Option] {
        guard let selection, !selection.isEmpty,
              !options.contains(where: { $0.value == selection })
        else { return options }
        return options + [Option(selection, selection)]
    }
}

/// A typed value applied on Return; an empty value clears the setting.
struct ValueRow: View {
    @EnvironmentObject private var session: Session
    let title: String
    let value: String
    let send: (String) -> Void
    @StateObject private var draft = Local("")
    @FocusState private var editing: Bool

    var body: some View {
        TextField(title, text: $draft.value)
            .focused($editing)
            .onSubmit { send(draft.value.trimmingCharacters(in: .whitespaces)) }
            .onAppear { draft.value = value }
            .onChange(of: value) { _, reported in
                if !editing { draft.value = reported }  // what minx reports is not an edit
            }
            // a value minx refused leaves its report unchanged, so each idle puts the report back
            .onChange(of: session.idles) { _, _ in
                if !editing { draft.value = value }
            }
    }
}

struct InfoRow: View {
    @Environment(\.fonts) private var fonts
    let title: String
    let value: String

    var body: some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(title)
            Text(value).font(fonts.caption).foregroundStyle(.secondary).textSelection(.enabled)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
