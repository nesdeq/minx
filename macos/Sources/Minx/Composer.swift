import AppKit
import MinxKit
import SwiftUI

/// The message box: Return sends, Shift+Return breaks the line, Up and Down walk past input.
struct Composer: View {
    @EnvironmentObject private var session: Session
    @Environment(\.fonts) private var fonts
    @StateObject private var input = Local(InputWalk())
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

                TextField("Message minx, or type /help", text: $input.value.text, axis: .vertical)
                    .textFieldStyle(.plain)
                    .font(fonts.body)
                    .lineLimit(1...Layout.composerLines)
                    .focused($typing)
                    .disabled(!session.ready)  // a minx that exited cannot take the message; the text stays
                    .onSubmit(submit)
                    .onKeyPress(.upArrow) { walk(-1) }
                    .onKeyPress(.downArrow) { walk(1) }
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
            input.value.history = session.inputHistory
            typing = true
        }
        .onChange(of: session.inputHistory) { _, items in input.value.history = items }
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
        guard session.send(input.value.text) else { return }  // refused, so the text stays to send once minx can take it
        input.value.sent()
        typing = true
    }

    private func walk(_ step: Int) -> KeyPress.Result {
        let editor = NSApp.keyWindow?.firstResponder as? NSTextView  // what edits the focused field
        // an input method composing owns the arrows, which pick among its candidates
        guard editor?.hasMarkedText() != true else { return .ignored }
        let caret = editor?.selectedRange() ?? NSRange(location: input.value.text.utf16.count, length: 0)
        return input.value.walk(step, selection: caret) ? .handled : .ignored
    }
}
