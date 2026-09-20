import Foundation

public enum MDAlign: Equatable, Sendable { case left, center, right }

/// One block of a reply. Blocks are rebuilt from the text as it streams, and only
/// the ones whose content changed are new, so a growing reply keeps its widgets.
public indirect enum MDBlock: Equatable, Sendable {
    case paragraph(String)
    case heading(level: Int, text: String)
    case code(language: String, code: String)
    case quote([MDBlock])
    case list(ordered: Bool, start: Int, items: [[MDBlock]])
    case table(header: [String], rows: [[String]], alignment: [MDAlign])
    case rule
}

public enum Markdown {
    public static let linkSchemes = ["http", "https", "mailto"]

    /// The top-level blocks of a markdown document.
    public static func blocks(_ source: String) -> [MDBlock] {
        var lines = source.components(separatedBy: "\n")
        if lines.last == "" { lines.removeLast() }  // the final newline terminates, it is not a line
        return parse(lines)
    }

    /// Inline markdown as an attributed string; targets a click must not open lose their link.
    public static func inline(_ source: String) -> AttributedString {
        var options = AttributedString.MarkdownParsingOptions()
        options.interpretedSyntax = .inlineOnlyPreservingWhitespace
        options.failurePolicy = .returnPartiallyParsedIfPossible
        guard var text = try? AttributedString(markdown: source, options: options) else {
            return AttributedString(source)
        }
        let unsafe = text.runs.compactMap { run -> Range<AttributedString.Index>? in
            guard let link = run.link, !safe(link) else { return nil }
            return run.range
        }
        for range in unsafe { text[range].link = nil }
        return text
    }

    public static func safe(_ url: URL) -> Bool {
        linkSchemes.contains(url.scheme?.lowercased() ?? "")
    }

    // -- blocks ------------------------------------------------------------

    private static func parse(_ lines: [String]) -> [MDBlock] {
        var blocks: [MDBlock] = []
        var index = 0
        while index < lines.count {
            let line = lines[index]
            if line.trimmingCharacters(in: .whitespaces).isEmpty {
                index += 1
                continue
            }
            if let fence = fence(line) {
                let (block, next) = readFence(lines, from: index, marker: fence)
                blocks.append(block)
                index = next
                continue
            }
            if let heading = heading(line) {
                blocks.append(heading)
                index += 1
                continue
            }
            if isRule(line) {
                blocks.append(.rule)
                index += 1
                continue
            }
            if quoted(line) != nil {
                let (block, next) = readQuote(lines, from: index)
                blocks.append(block)
                index = next
                continue
            }
            if marker(line) != nil {
                let (block, next) = readList(lines, from: index)
                blocks.append(block)
                index = next
                continue
            }
            if isRow(line), index + 1 < lines.count, isSeparatorRow(lines[index + 1]) {
                let (block, next) = readTable(lines, from: index)
                blocks.append(block)
                index = next
                continue
            }
            let (block, next) = readParagraph(lines, from: index)
            blocks.append(block)
            index = next
        }
        return blocks
    }

    private static func indent(_ line: String) -> Int {
        line.prefix(while: { $0 == " " }).count
    }

    private static func body(_ line: String) -> String {
        String(line.drop(while: { $0 == " " }))
    }

    // fences: the marker line is markup and never becomes content, and an
    // unclosed fence is a block still streaming, not a broken one
    private static func fence(_ line: String) -> (run: Int, character: Character, info: String)? {
        let text = body(line)
        guard let first = text.first, first == "`" || first == "~" else { return nil }
        let run = text.prefix(while: { $0 == first }).count
        guard run >= 3 else { return nil }
        let info = String(text.dropFirst(run)).trimmingCharacters(in: .whitespaces)
        if first == "`", info.contains("`") { return nil }
        return (run, first, info)
    }

    private static func readFence(
        _ lines: [String], from start: Int, marker: (run: Int, character: Character, info: String)
    ) -> (MDBlock, Int) {
        let opening = indent(lines[start])
        var code: [String] = []
        var index = start + 1
        while index < lines.count {
            let line = lines[index]
            let text = body(line)
            let run = text.prefix(while: { $0 == marker.character }).count
            if run >= marker.run, text.dropFirst(run).allSatisfy({ $0 == " " }) {
                index += 1
                break
            }
            code.append(String(line.dropFirst(min(opening, indent(line)))))
            index += 1
        }
        let language = marker.info.split(separator: " ").first.map { language(String($0)) } ?? ""
        return (.code(language: language, code: code.joined(separator: "\n")), index)
    }

    private static func heading(_ line: String) -> MDBlock? {
        let text = body(line)
        let hashes = text.prefix(while: { $0 == "#" }).count
        guard (1...6).contains(hashes), text.dropFirst(hashes).first == " " else { return nil }
        let title = String(text.dropFirst(hashes + 1)).trimmingCharacters(in: .whitespaces)
        return .heading(level: hashes, text: title)
    }

    private static func isRule(_ line: String) -> Bool {
        let text = body(line).replacingOccurrences(of: " ", with: "")
        guard text.count >= 3, let first = text.first, "-*_".contains(first) else { return false }
        return text.allSatisfy { $0 == first }
    }

    private static func quoted(_ line: String) -> String? {
        let text = body(line)
        guard text.hasPrefix(">") else { return nil }
        let rest = text.dropFirst()
        return String(rest.hasPrefix(" ") ? rest.dropFirst() : rest)
    }

    private static func readQuote(_ lines: [String], from start: Int) -> (MDBlock, Int) {
        var inner: [String] = []
        var index = start
        while index < lines.count, let text = quoted(lines[index]) {
            inner.append(text)
            index += 1
        }
        return (.quote(parse(inner)), index)
    }

    /// (marker width, ordered, number) for a list line.
    private static func marker(_ line: String) -> (width: Int, ordered: Bool, number: Int)? {
        let text = body(line)
        if let first = text.first, "-*+".contains(first), text.dropFirst().first == " " {
            return (indent(line) + 2, false, 1)
        }
        let digits = text.prefix(while: \.isNumber)
        guard !digits.isEmpty, digits.count <= 9 else { return nil }
        let after = text.dropFirst(digits.count)
        guard let dot = after.first, dot == "." || dot == ")", after.dropFirst().first == " " else {
            return nil
        }
        return (indent(line) + digits.count + 2, true, Int(digits) ?? 1)
    }

    private static func readList(_ lines: [String], from start: Int) -> (MDBlock, Int) {
        guard let first = marker(lines[start]) else { return (.rule, start + 1) }
        var items: [[MDBlock]] = []
        var index = start
        while index < lines.count {
            guard let current = marker(lines[index]), current.ordered == first.ordered else { break }
            var item = [String(lines[index].dropFirst(current.width))]
            index += 1
            while index < lines.count {
                let line = lines[index]
                if line.trimmingCharacters(in: .whitespaces).isEmpty {
                    // a blank line belongs to the item only when indented content follows it
                    let next = index + 1
                    guard next < lines.count, indent(lines[next]) >= current.width else { break }
                    item.append("")
                    index += 1
                    continue
                }
                if marker(line) != nil, indent(line) < current.width { break }
                guard indent(line) >= current.width || lazyContinuation(line) else { break }
                item.append(String(line.dropFirst(min(current.width, indent(line)))))
                index += 1
            }
            items.append(parse(item))
        }
        return (.list(ordered: first.ordered, start: first.number, items: items), index)
    }

    /// A plain line under a list item continues its paragraph; a new construct does not.
    private static func lazyContinuation(_ line: String) -> Bool {
        marker(line) == nil && heading(line) == nil && fence(line) == nil
            && quoted(line) == nil && !isRule(line) && !isRow(line)
    }

    private static func isRow(_ line: String) -> Bool { body(line).hasPrefix("|") }

    private static func cells(_ line: String) -> [String] {
        var text = body(line).trimmingCharacters(in: .whitespaces)
        if text.hasPrefix("|") { text.removeFirst() }
        if text.hasSuffix("|") { text.removeLast() }
        return text.components(separatedBy: "|").map { $0.trimmingCharacters(in: .whitespaces) }
    }

    private static func isSeparatorRow(_ line: String) -> Bool {
        guard isRow(line) else { return false }
        let parts = cells(line)
        guard !parts.isEmpty else { return false }
        return parts.allSatisfy { cell in
            let core = cell.dropFirst(cell.hasPrefix(":") ? 1 : 0)
            let dashes = core.dropLast(core.hasSuffix(":") ? 1 : 0)
            return !dashes.isEmpty && dashes.allSatisfy { $0 == "-" }
        }
    }

    private static func alignment(_ cell: String) -> MDAlign {
        if cell.hasPrefix(":") && cell.hasSuffix(":") { return .center }
        if cell.hasSuffix(":") { return .right }
        return .left
    }

    private static func readTable(_ lines: [String], from start: Int) -> (MDBlock, Int) {
        let header = cells(lines[start])
        let alignment = cells(lines[start + 1]).map(Self.alignment)
        var rows: [[String]] = []
        var index = start + 2
        while index < lines.count, isRow(lines[index]) {
            rows.append(cells(lines[index]))
            index += 1
        }
        let width = max(header.count, rows.map(\.count).max() ?? 0)
        let padded = rows.map { row in row + Array(repeating: "", count: width - row.count) }
        return (.table(header: header + Array(repeating: "", count: width - header.count),
                       rows: padded,
                       alignment: alignment + Array(repeating: .left, count: max(0, width - alignment.count))),
                index)
    }

    private static func readParagraph(_ lines: [String], from start: Int) -> (MDBlock, Int) {
        var text: [String] = []
        var index = start
        while index < lines.count {
            let line = lines[index]
            if line.trimmingCharacters(in: .whitespaces).isEmpty { break }
            if index > start, !lazyContinuation(line) { break }
            text.append(line.trimmingCharacters(in: .whitespaces))
            index += 1
        }
        return (.paragraph(text.joined(separator: "\n")), index)
    }

    // the fence info string as a language name the highlighter knows
    private static let aliases = [
        "py": "python", "python3": "python", "bash": "shell", "zsh": "shell", "sh": "shell",
        "console": "shell", "shellsession": "shell", "js": "javascript", "ts": "typescript",
        "yml": "yaml", "md": "markdown",
    ]

    public static func language(_ info: String) -> String {
        let name = info.lowercased()
        return aliases[name] ?? name
    }

    /// The language of a block minx shows for review, read off its title.
    public static func blockLanguage(_ title: String) -> String {
        if title == "python" || title.hasPrefix("create_tool") { return "python" }
        if title == "shell" { return "shell" }
        if title.hasPrefix("apply_patch") { return "diff" }
        if title.hasPrefix("MCP ") { return "json" }
        return ""
    }
}
