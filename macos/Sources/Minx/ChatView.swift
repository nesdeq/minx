import MinxKit
import SwiftUI

/// The conversation: one view per thing minx shows, in the order it showed it.
struct ChatView: View {
    @EnvironmentObject private var session: Session
    @StateObject private var atEnd = Local(true)
    var onShowStderr: () -> Void

    private static let end = "end"

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: Layout.rowSpacing) {
                    ForEach(session.rows) { row in
                        RowView(row: row, onShowStderr: onShowStderr)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    // on screen while the view sits at the end, gone once the reader scrolls back
                    Color.clear
                        .frame(height: 1)
                        .id(Self.end)
                        .onAppear { atEnd.value = true }
                        .onDisappear { atEnd.value = false }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 18)
                .frame(maxWidth: Layout.columnWidth, alignment: .leading)
                .frame(maxWidth: .infinity)
            }
            .defaultScrollAnchor(.bottom)
            .overlay(alignment: .bottomTrailing) {
                if !atEnd.value {
                    Button { scrollToEnd(proxy) } label: {
                        Image(systemName: "arrow.down")
                    }
                    .buttonStyle(.bordered)
                    .buttonBorderShape(.circle)
                    .padding(18)  // the GTK window's jump button margin
                    .help("Scroll to the end")
                }
            }
            .onChange(of: session.sent) { _, _ in scrollToEnd(proxy) }
        }
    }

    private func scrollToEnd(_ proxy: ScrollViewProxy) {
        withAnimation { proxy.scrollTo(Self.end, anchor: .bottom) }
    }
}

struct RowView: View {
    @EnvironmentObject private var session: Session
    @Environment(\.fonts) private var fonts
    let row: Row
    var onShowStderr: () -> Void

    var body: some View {
        switch row.kind {
        case let .user(text, attachments, command):
            UserRow(text: text, attachments: attachments, command: command)
        case let .line(kind, text):
            LineRow(kind: kind, text: text)
        case let .markdown(document, reasoning):
            if reasoning {
                ReasoningRow(document: document, expanded: Binding(
                    get: { row.expanded },
                    set: { session.setExpanded(row.id, $0) }
                ))
            } else {
                BlocksView(blocks: document.blocks)
            }
        case let .code(text):
            CodeCard(title: "code interpreter", code: text)
        case let .terminal(term):
            Text(term.text)
                .font(fonts.smallMono)
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        case let .block(title, body, gate):
            VStack(alignment: .leading, spacing: 8) {
                CodeCard(title: title, code: body)
                if let gate { GateView(gate: gate) }
            }
        case let .gate(gate):
            GateView(gate: gate)
        case let .shell(run):
            ShellRowView(run: run)
        case let .citations(urls, files):
            CitationsRow(urls: urls, files: files)
        case let .image(path):
            ImageRow(path: path)
        case let .notice(count):
            NoticeRow(count: count, onShow: onShowStderr)
        case let .divider(text):
            HStack(spacing: 12) {
                Divider()
                Text(text).font(fonts.caption).foregroundStyle(.secondary)
                Divider()
            }
        }
    }
}

struct UserRow: View {
    @Environment(\.fonts) private var fonts
    let text: String
    let attachments: [String]
    let command: Bool

    var body: some View {
        HStack {
            Spacer(minLength: 40)
            VStack(alignment: .trailing, spacing: 6) {
                Text(text)
                    .font(command ? fonts.mono : fonts.body)
                    .textSelection(.enabled)
                    .multilineTextAlignment(.leading)
                // by position: the same file attached twice is two attachments
                ForEach(Array(attachments.enumerated()), id: \.offset) { _, path in
                    Label((path as NSString).lastPathComponent, systemImage: "paperclip")
                        .font(fonts.caption)
                        .help(path)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(bubble, in: RoundedRectangle(cornerRadius: 12))
        }
    }

    private var bubble: Color {
        command ? Color.secondary.opacity(0.12) : Color.accentColor.opacity(0.20)
    }
}

struct LineRow: View {
    @Environment(\.fonts) private var fonts
    let kind: String
    let text: String

    var body: some View {
        HStack(alignment: .top, spacing: 6) {
            if let icon {
                Image(systemName: icon).foregroundStyle(tint)
            }
            Text(text)
                .font(font)
                .foregroundStyle(tint)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var icon: String? {
        switch kind {
        case "warn": return "exclamationmark.triangle"
        case "error": return "xmark.octagon"
        default: return nil
        }
    }

    private var font: Font {
        switch kind {
        case "status": return fonts.caption
        case "info", "raw", "line": return fonts.smallMono
        default: return fonts.body
        }
    }

    private var tint: Color {
        switch kind {
        case "warn": return .orange
        case "error": return .red
        case "plain": return .primary
        default: return .secondary
        }
    }
}

struct ReasoningRow: View {
    @Environment(\.fonts) private var fonts
    let document: MarkdownDocument
    @Binding var expanded: Bool

    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
            BlocksView(blocks: document.blocks)
                .foregroundStyle(.secondary)
                .padding(.top, 4)
        } label: {
            Text("Reasoning").font(fonts.caption).foregroundStyle(.secondary)
        }
    }
}

/// A gate: the question minx asks, one button per answer, then what it was given.
struct GateView: View {
    @EnvironmentObject private var session: Session
    @Environment(\.fonts) private var fonts
    @StateObject private var picked = Local(false)
    let gate: Gate

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(gate.prompt)
                .font(fonts.emphasis)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
            if let answer = gate.answer {
                let outcome = Gate.outcome(answer)
                Label(outcome.text, systemImage: outcome.icon)
                    .font(fonts.caption)
                    .foregroundStyle(.secondary)
            } else {
                // no default button: Return must never approve what runs on this machine
                HStack(spacing: 6) {
                    ForEach(gate.choices, id: \.self) { choice in
                        Button(gate.label(choice)) {
                            picked.value = true  // one answer per gate; minx confirms it
                            session.answer(gate: gate.id, value: choice)
                        }
                    }
                }
                .disabled(picked.value)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
    }
}

struct ShellRowView: View {
    @Environment(\.fonts) private var fonts
    let run: ShellRun

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                if !run.finished {
                    ProgressView().controlSize(.small)
                }
                Text("$ \(run.command)")
                    .font(fonts.mono)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if let ending = run.ending {
                    Text(ending)
                        .font(fonts.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            if !run.output.text.isEmpty {
                ScrollView(.horizontal) {
                    Text(run.output.text)
                        .font(fonts.smallMono)
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 10)
                        .padding(.bottom, 8)
                }
            }
        }
        .background(Color.secondary.opacity(0.10), in: RoundedRectangle(cornerRadius: 8))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.secondary.opacity(0.18)))
    }
}

struct CitationsRow: View {
    @Environment(\.fonts) private var fonts
    let urls: [Citation]
    let files: [String]

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            if !urls.isEmpty {
                Text("Sources").font(fonts.caption).bold().foregroundStyle(.secondary)
            }
            ForEach(Array(urls.enumerated()), id: \.offset) { index, source in
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text("\(index + 1).").font(fonts.caption).foregroundStyle(.secondary)
                    if let url = URL(string: source.url), Markdown.safe(url) {
                        Link(source.title.isEmpty ? source.url : source.title, destination: url)
                            .font(fonts.caption)
                            .help(source.url)
                    } else {
                        Text(source.title.isEmpty ? source.url : source.title)
                            .font(fonts.caption)
                            .help(source.url)
                    }
                }
            }
            if !files.isEmpty {
                Text("Files cited: " + files.joined(separator: ", "))
                    .font(fonts.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }
}

struct ImageRow: View {
    @Environment(\.fonts) private var fonts
    @Environment(\.openURL) private var openURL
    let path: String

    private var file: URL { URL(fileURLWithPath: path) }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            AsyncImage(url: file) { image in
                image
                    .resizable()
                    .scaledToFit()
                    .frame(maxWidth: Layout.columnWidth, maxHeight: Layout.imageHeight,
                           alignment: .leading)
                    .clipShape(RoundedRectangle(cornerRadius: 8))
            } placeholder: {
                ProgressView().controlSize(.small)
            }
            HStack {
                Text(path)
                    .font(fonts.caption)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                Spacer()
                Button {
                    openURL(file)
                } label: {
                    Image(systemName: "arrow.up.forward.app")
                }
                .buttonStyle(.borderless)
                .help("Open")
            }
        }
    }
}

struct NoticeRow: View {
    @Environment(\.fonts) private var fonts
    let count: Int
    var onShow: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: "terminal")
            Text("minx wrote to stderr (\(count) chunk\(count > 1 ? "s" : ""))")
                .font(fonts.caption)
            Spacer()
            Button("Show", action: onShow).buttonStyle(.borderless)
        }
        .foregroundStyle(.secondary)
    }
}
