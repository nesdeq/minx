import AppKit
import MinxKit
import SwiftUI

/// Inline markdown as text: code spans take the monospace font, links keep theirs.
struct InlineText: View {
    @Environment(\.fonts) private var fonts
    let source: String
    var font: Font?

    init(_ source: String, font: Font? = nil) {
        self.source = source
        self.font = font
    }

    var body: some View {
        Text(styled)
            .font(font ?? fonts.body)
            .textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var styled: AttributedString {
        var text = Markdown.inline(source)
        let code = text.runs.compactMap { run -> Range<AttributedString.Index>? in
            run.inlinePresentationIntent?.contains(.code) == true ? run.range : nil
        }
        for range in code {
            text[range].font = fonts.mono
            text[range].backgroundColor = Color.secondary.opacity(0.18)
        }
        return text
    }
}

/// Read-only text in a card, under a title with a copy button.
struct CodeCard: View {
    @Environment(\.fonts) private var fonts
    let title: String
    let code: String

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(title)
                    .font(fonts.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                Spacer()
                CopyButton(text: code)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            ScrollView(.horizontal) {
                Text(code)
                    .font(fonts.mono)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 10)
                    .padding(.bottom, 8)
            }
        }
        .background(Color.secondary.opacity(0.10), in: RoundedRectangle(cornerRadius: 8))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.secondary.opacity(0.18)))
    }
}

struct CopyButton: View {
    private static let copiedSeconds = 1.2  // how long the checkmark says the copy happened
    let text: String
    @StateObject private var copied = Local(false)

    var body: some View {
        Button {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            copied.value = true
            DispatchQueue.main.asyncAfter(deadline: .now() + Self.copiedSeconds) { copied.value = false }
        } label: {
            Image(systemName: copied.value ? "checkmark" : "doc.on.doc")
        }
        .buttonStyle(.borderless)
        .help("Copy")
    }
}

/// A markdown document as views, one per block.
struct BlocksView: View {
    let blocks: [MDBlock]

    var body: some View {
        VStack(alignment: .leading, spacing: Layout.rowSpacing) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                BlockView(block: block)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct BlockView: View {
    @Environment(\.fonts) private var fonts
    let block: MDBlock

    var body: some View {
        switch block {
        case let .paragraph(text):
            InlineText(text)
        case let .heading(level, text):
            InlineText(text, font: fonts.heading(level))
        case let .code(language, code):
            CodeCard(title: language.isEmpty ? "code" : language, code: code)
        case let .quote(inner):
            HStack(alignment: .top, spacing: 10) {
                Rectangle()
                    .fill(Color.secondary.opacity(0.35))
                    .frame(width: 3)
                AnyView(BlocksView(blocks: inner))
            }
            .opacity(0.85)
        case let .list(ordered, start, delimiter, items):
            ListBlock(ordered: ordered, start: start, delimiter: delimiter, items: items)
        case let .table(header, rows, alignment):
            TableBlock(header: header, rows: rows, alignment: alignment)
        case .rule:
            Divider()
        }
    }
}

struct ListBlock: View {
    @Environment(\.fonts) private var fonts
    let ordered: Bool
    let start: Int
    let delimiter: Character
    let items: [[MDBlock]]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(items.enumerated()), id: \.offset) { index, item in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(verbatim: ordered ? "\(start + index)\(delimiter)" : "•")
                        .font(fonts.body)
                        .foregroundStyle(.secondary)
                        .frame(minWidth: ordered ? 22 : 10, alignment: .trailing)
                    AnyView(BlocksView(blocks: item))
                }
            }
        }
    }
}

struct TableBlock: View {
    let header: [String]
    let rows: [[String]]
    let alignment: [MDAlign]

    var body: some View {
        ScrollView(.horizontal) {
            Grid(alignment: .topLeading, horizontalSpacing: 18, verticalSpacing: 6) {
                GridRow {
                    ForEach(Array(header.enumerated()), id: \.offset) { column, cell in
                        InlineText(cell)
                            .bold()
                            .gridColumnAlignment(align(column))
                    }
                }
                Divider()
                ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                    GridRow {
                        ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
                            InlineText(cell)
                        }
                    }
                }
            }
        }
    }

    private func align(_ column: Int) -> HorizontalAlignment {
        switch column < alignment.count ? alignment[column] : .left {
        case .left: return .leading
        case .center: return .center
        case .right: return .trailing
        }
    }
}
