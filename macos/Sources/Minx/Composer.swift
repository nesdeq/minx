import AppKit
import MinxKit
import SwiftUI

/// What the composer holds between keystrokes: the draft and the walk through past input.
@MainActor
final class ComposerState: ObservableObject {
    @Published var text = ""
    @Published var history: [String] = []
    var cursor: Int?
    var draft = ""
}

/// The message box: Return sends, Shift+Return breaks the line, Up and Down walk past input.
struct Composer: View {
    @EnvironmentObject private var session: Session
    @Environment(\.fonts) private var fonts
    @StateObject private var input = ComposerState()
    @FocusState private var typing: Bool
    var onAttach: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if !session.state.attachments.isEmpty {
                attachments
            }
            HStack(alignment: .bottom, spacing: 8) {
                Button(action: onAttach) {
                    Image(systemName: "paperclip")
                }
                .buttonStyle(.borderless)
                .frame(width: fonts.control, height: fonts.control)
                .help("Attach a file for the next message (⌘O)")
                .disabled(!session.idle)

                TextField("Message minx, or type /help", text: $input.text, axis: .vertical)
                    .textFieldStyle(.plain)
                    .font(fonts.body)
                    .lineLimit(1...Layout.composerLines)
                    .focused($typing)
                    .disabled(!session.ready)  // a minx that exited cannot take the message; the text stays
                    .onSubmit(submit)
                    // an input method composing owns the arrows, which pick among its candidates
                    .onKeyPress(.upArrow) { !composing && walk(-1) ? .handled : .ignored }
                    .onKeyPress(.downArrow) { !composing && walk(1) ? .handled : .ignored }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .frame(minHeight: fonts.control)
                    .background(Color.secondary.opacity(0.10),
                                in: RoundedRectangle(cornerRadius: 10))
                    .overlay(RoundedRectangle(cornerRadius: 10)
                        .stroke(Color.secondary.opacity(0.25)))

                Button(action: action) {
                    Image(systemName: session.busy ? "stop.fill" : "arrow.up")
                }
                .buttonStyle(.borderedProminent)
                .buttonBorderShape(.roundedRectangle(radius: 10))
                .frame(width: fonts.control, height: fonts.control)
                .tint(session.busy ? .red : .accentColor)
                .help(session.busy ? "Stop (Esc)" : "Send (Return)")
                .disabled(!session.busy && !session.idle)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
        .frame(maxWidth: Layout.columnWidth)
        .onAppear {
            // minx hands its history over during startup, before this view exists to watch for it
            input.history = session.inputHistory
            typing = true
        }
        .onChange(of: session.inputHistory) { _, items in input.history = items }
        .onChange(of: session.busy) { _, busy in
            if !busy { typing = true }  // the turn is over; the caret belongs back here
        }
    }

    private var attachments: some View {
        HStack(spacing: 6) {
            ForEach(Array(session.state.attachments.enumerated()), id: \.offset) { index, path in
                HStack(spacing: 4) {
                    Image(systemName: "paperclip")
                    Text((path as NSString).lastPathComponent)
                        .font(fonts.caption)
                        .help(path)
                    Button {
                        session.run(Command.detach(index))
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                    }
                    .buttonStyle(.borderless)
                    .help("Remove")
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Color.secondary.opacity(0.12), in: Capsule())
            }
        }
    }

    private func action() {
        if session.busy {
            session.stop()
        } else {
            submit()
        }
    }

    private func submit() {
        let line = input.text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !session.busy, !line.isEmpty else { return }
        guard session.send(input.text) else { return }  // refused, so the text stays to send once minx can take it
        if input.history.last != line { input.history.append(line) }
        input.cursor = nil
        input.text = ""
        typing = true
    }

    /// Whether an input method has marked text in the focused field.
    private var composing: Bool {
        (NSApp.keyWindow?.firstResponder as? NSTextView)?.hasMarkedText() ?? false
    }

    /// Up and Down walk past input, the draft coming back at the end; only an empty field starts.
    private func walk(_ step: Int) -> Bool {
        if input.cursor == nil {
            guard step < 0, input.text.isEmpty, !input.history.isEmpty else { return false }
            input.draft = input.text
            input.cursor = input.history.count
        }
        guard let position = input.cursor else { return false }
        let target = position + step
        if target < 0 { return true }
        if target >= input.history.count {
            input.cursor = nil
            input.text = input.draft
        } else {
            input.cursor = target
            input.text = input.history[target]
        }
        return true
    }
}
