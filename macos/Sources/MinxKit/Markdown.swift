import Foundation

public enum MDAlign: Equatable, Sendable { case left, center, right }

/// One block of a reply.
public indirect enum MDBlock: Equatable, Sendable {
    case paragraph(String)
    case heading(level: Int, text: String)
    case code(language: String, code: String)
    case quote([MDBlock])
    case list(ordered: Bool, start: Int, delimiter: Character = ".", items: [[MDBlock]])
    case table(header: [String], rows: [[String]], alignment: [MDAlign])
    case rule
}

/// A growing reply's blocks, as `Markdown.blocks` gives them for the whole text, parsed again only from the last point later text cannot reach back past.
public struct MarkdownStream: Sendable {
    private var closed: [MDBlock] = []
    private var tail = ""  // the text from the first block still open

    public init() {}

    /// Takes the next chunk; returns every block of the text so far.
    public mutating func append(_ chunk: String) -> [MDBlock] {
        tail += chunk
        var lines = tail.components(separatedBy: "\n")
        let complete = lines.count - 1  // the last line is still being written, or empty after a final newline
        if lines.last == "" { lines.removeLast() }
        let found = Markdown.located(lines)
        let blocks = closed + found.map(\.block)
        // a block on a complete line after a blank one is past every continuation and lookahead, and cannot turn into one
        let cut = found.indices.dropFirst().last { index in
            let line = found[index].line
            return line < complete && Markdown.blank(lines[line - 1])
        }
        if let cut {
            closed += found[..<cut].map(\.block)
            tail = tail.components(separatedBy: "\n").dropFirst(found[cut].line).joined(separator: "\n")
        }
        return blocks
    }
}

public enum Markdown {
    public static let linkSchemes = ["http", "https", "mailto"]
    /// Quotes and lists nest this deep, then read as text: markdown-it's commonmark preset, which the GTK window parses under, stops at the same depth.
    public static let maxNesting = 20

    /// The top-level blocks of a markdown document, by CommonMark's block rules and GFM's tables.
    public static func blocks(_ source: String) -> [MDBlock] {
        var lines = source.components(separatedBy: "\n")
        if lines.last == "" { lines.removeLast() }  // the final newline terminates, it is not a line
        return located(lines).map(\.block)
    }

    /// Inline markdown as an attributed string, with unsafe link targets dropped; an image is a link to its source, labelled by its alt text or else the source itself, as the GTK window shows one.
    public static func inline(_ source: String) -> AttributedString {
        var options = AttributedString.MarkdownParsingOptions()
        options.interpretedSyntax = .inlineOnlyPreservingWhitespace
        options.failurePolicy = .returnPartiallyParsedIfPossible
        guard var text = try? AttributedString(markdown: source, options: options) else {
            return AttributedString(source)
        }
        let images = text.runs.compactMap { run -> (Range<AttributedString.Index>, URL)? in
            run.imageURL.map { (run.range, $0) }
        }
        for (range, url) in images.reversed() {  // from the end, so replacing one leaves the earlier ranges valid
            let unlabelled = String(text[range].characters) == "\u{FFFC}"  // what an image with no alt text parses to
            if !safe(url) {
                if unlabelled { text.removeSubrange(range) }
            } else if unlabelled {
                var shown = AttributedString(url.absoluteString)
                shown.link = url
                text.replaceSubrange(range, with: shown)
            } else {
                text[range].link = url
            }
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

    /// A line as the quote or item around it hands it down; a lazy one lacks their marker or indent, so only a paragraph still open takes it.
    private struct Line {
        let text: String
        var lazy = false
    }

    /// Each top-level block with the line it starts on.
    static func located(_ lines: [String]) -> [(block: MDBlock, line: Int)] {
        parse(lines.map { Line(text: $0) }, depth: 0).blocks
    }

    /// The blocks with the line each starts on, and the line they end before: a lazy one no paragraph took, or past the last; depth counts the quotes and list items around them.
    private static func parse(_ lines: [Line], depth: Int) -> (blocks: [(block: MDBlock, line: Int)], end: Int) {
        var blocks: [(block: MDBlock, line: Int)] = []
        var index = 0
        while let line = own(lines, index) {
            if blank(line) {
                index += 1
                continue
            }
            let (block, next) = read(lines, from: index, depth: depth)
            blocks.append((block, index))
            index = next
        }
        return (blocks, index)
    }

    /// The line at index, unless there is none or it is lazy.
    private static func own(_ lines: [Line], _ index: Int) -> String? {
        index < lines.count && !lines[index].lazy ? lines[index].text : nil
    }

    /// The block starting at a line that is not blank, and the line after it.
    private static func read(_ lines: [Line], from index: Int, depth: Int) -> (MDBlock, Int) {
        let line = lines[index].text
        if indent(line) >= 4 { return readIndented(lines, from: index) }
        if let fence = fence(line) { return readFence(lines, from: index, marker: fence) }
        if let heading = heading(line) { return (heading, index + 1) }
        if isRule(line) { return (.rule, index + 1) }
        let nests = depth < maxNesting
        if nests, quoted(line) != nil { return readQuote(lines, from: index, depth: depth) }
        if nests, let first = marker(line) { return readList(lines, from: index, first: first, depth: depth) }
        if let alignment = tableStart(lines, at: index) {
            return readTable(lines, from: index, alignment: alignment)
        }
        return readParagraph(lines, from: index)
    }

    /// Spaces and tabs alone, as CommonMark has it: a no-break or ideographic space is text.
    static func blank(_ line: String) -> Bool {
        line.allSatisfy { $0 == " " || $0 == "\t" }
    }

    /// Columns of leading whitespace, a tab reaching the next multiple of four as CommonMark counts it.
    private static func indent(_ line: String) -> Int {
        var column = 0
        for character in line {
            if character == " " {
                column += 1
            } else if character == "\t" {
                column += 4 - column % 4
            } else {
                break
            }
        }
        return column
    }

    /// The line less up to columns of leading whitespace; a tab straddling the cut leaves its remaining columns as spaces.
    private static func dropIndent(_ line: String, _ columns: Int) -> String {
        var column = 0
        var rest = Substring(line)
        while column < columns, let first = rest.first, first == " " || first == "\t" {
            let width = first == "\t" ? 4 - column % 4 : 1
            if column + width > columns {
                return String(repeating: " ", count: column + width - columns) + rest.dropFirst()
            }
            column += width
            rest = rest.dropFirst()
        }
        return String(rest)
    }

    private static func body(_ line: String) -> String {
        String(line.drop(while: { $0 == " " || $0 == "\t" }))
    }

    /// Text's leading tabs as the spaces they reach from column, so what a marker leaves measures its indent as the whole line does.
    private static func expanded(_ text: Substring, from column: Int) -> String {
        var current = column
        var rest = text
        while let first = rest.first, first == " " || first == "\t" {
            current += first == "\t" ? 4 - current % 4 : 1
            rest = rest.dropFirst()
        }
        return String(repeating: " ", count: current - column) + rest
    }

    /// Lines four or more spaces in, outside a paragraph: code, with the blank lines inside it kept.
    private static func readIndented(_ lines: [Line], from start: Int) -> (MDBlock, Int) {
        var code: [String] = []
        var index = start
        var end = start
        while let line = own(lines, index), blank(line) || indent(line) >= 4 {
            code.append(dropIndent(line, 4))
            index += 1
            if !blank(line) { end = index }
        }
        // blank lines after the last code line belong to what follows
        return (.code(language: "", code: code.prefix(end - start).joined(separator: "\n")), end)
    }

    /// A fence marker line, which is markup and never becomes content.
    private static func fence(_ line: String) -> (run: Int, character: Character, info: String)? {
        guard indent(line) < 4 else { return nil }
        let text = body(line)
        guard let first = text.first, first == "`" || first == "~" else { return nil }
        let run = text.prefix(while: { $0 == first }).count
        guard run >= 3 else { return nil }
        let info = String(text.dropFirst(run)).trimmingCharacters(in: .whitespaces)
        if first == "`", info.contains("`") { return nil }
        return (run, first, info)
    }

    private static func readFence(
        _ lines: [Line], from start: Int, marker: (run: Int, character: Character, info: String)
    ) -> (MDBlock, Int) {
        let opening = indent(lines[start].text)
        var code: [String] = []
        var index = start + 1
        while let line = own(lines, index) {
            let text = body(line)
            let run = text.prefix(while: { $0 == marker.character }).count
            if indent(line) < 4, run >= marker.run, text.dropFirst(run).allSatisfy({ $0 == " " || $0 == "\t" }) {
                index += 1
                break
            }
            code.append(dropIndent(line, opening))
            index += 1
        }
        let language = marker.info.split(separator: " ").first.map { language(String($0)) } ?? ""
        return (.code(language: language, code: code.joined(separator: "\n")), index)
    }

    private static func heading(_ line: String) -> MDBlock? {
        guard indent(line) < 4 else { return nil }
        let text = body(line)
        let hashes = text.prefix(while: { $0 == "#" }).count
        guard (1...6).contains(hashes) else { return nil }
        let rest = text.dropFirst(hashes)
        guard rest.isEmpty || rest.first == " " || rest.first == "\t" else { return nil }
        var title = rest.trimmingCharacters(in: .whitespaces)
        // a closing run of #s goes when a space sets it off, or when it is all there is
        let closing = title.reversed().prefix(while: { $0 == "#" }).count
        if closing == title.count {
            title = ""
        } else if closing > 0, let before = title.dropLast(closing).last, before == " " || before == "\t" {
            title = title.dropLast(closing).trimmingCharacters(in: .whitespaces)
        }
        return .heading(level: hashes, text: title)
    }

    /// The level a setext underline gives the paragraph above it: = for 1, - for 2.
    private static func underline(_ line: String) -> Int? {
        guard indent(line) < 4 else { return nil }
        let text = body(line).trimmingCharacters(in: .whitespaces)
        guard let first = text.first, first == "=" || first == "-",
              text.allSatisfy({ $0 == first })
        else { return nil }
        return first == "=" ? 1 : 2
    }

    private static func isRule(_ line: String) -> Bool {
        guard indent(line) < 4 else { return false }
        let text = body(line).filter { $0 != " " && $0 != "\t" }
        guard text.count >= 3, let first = text.first, "-*_".contains(first) else { return false }
        return text.allSatisfy { $0 == first }
    }

    private static func quoted(_ line: String) -> String? {
        guard indent(line) < 4 else { return nil }
        let text = body(line)
        guard text.hasPrefix(">") else { return nil }
        // the space after > is one column, so a tab there gives up one column and keeps the rest, as markdown-it reads it
        let rest = expanded(text.dropFirst(), from: indent(line) + 1)
        return rest.hasPrefix(" ") ? String(rest.dropFirst()) : rest
    }

    private static func readQuote(_ lines: [Line], from start: Int, depth: Int) -> (MDBlock, Int) {
        var inner: [Line] = []
        for line in lines[start...] {
            if let text = quoted(line.text) {
                inner.append(Line(text: text))
            } else if let last = inner.last, !blank(last.text), plain(line.text) {
                inner.append(Line(text: line.text, lazy: true))
            } else {
                break
            }
        }
        let (blocks, end) = parse(inner, depth: depth + 1)
        return (.quote(blocks.map(\.block)), start + end)
    }

    /// (content column, ordered, number, the bullet or the delimiter, the column past the marker) for a list line.
    private typealias ListMarker = (width: Int, ordered: Bool, number: Int, symbol: Character, end: Int)

    /// The marker a list line opens with; a changed bullet or delimiter starts another list, as CommonMark has it.
    private static func marker(_ line: String) -> ListMarker? {
        guard indent(line) < 4 else { return nil }
        let text = body(line)
        let start = indent(line)
        if let first = text.first, "-*+".contains(first), separates(text.dropFirst()) {
            return (contentColumn(text.dropFirst(), end: start + 1), false, 1, first, start + 1)
        }
        let digits = text.prefix(while: { $0.isASCII && $0.isNumber })  // 0 to 9 alone number a list
        guard !digits.isEmpty, digits.count <= 9 else { return nil }
        let after = text.dropFirst(digits.count)
        guard let delimiter = after.first, delimiter == "." || delimiter == ")", separates(after.dropFirst()) else {
            return nil
        }
        let end = start + digits.count + 1
        return (contentColumn(after.dropFirst(), end: end), true, Int(digits) ?? 1, delimiter, end)
    }

    /// Where an item's content starts: past one to four columns of whitespace after its marker, or one column past it when there are more or none.
    private static func contentColumn(_ rest: Substring, end: Int) -> Int {
        let spaced = expanded(rest, from: end)
        let gap = spaced.prefix(while: { $0 == " " }).count
        return end + (gap > 4 || gap == spaced.count ? 1 : gap)
    }

    /// What may follow a list marker: a space, a tab, or the end of the line, which leaves the item empty.
    private static func separates(_ rest: Substring) -> Bool {
        rest.first.map { $0 == " " || $0 == "\t" } ?? true
    }

    /// An item line's text past its content column, a tab straddling that column kept as the spaces it has left.
    private static func itemText(_ line: String, _ marker: ListMarker) -> String {
        let past = body(line).dropFirst(marker.end - indent(line))
        return String(expanded(past, from: marker.end).dropFirst(marker.width - marker.end))
    }

    private static func readList(_ lines: [Line], from start: Int, first: ListMarker, depth: Int) -> (MDBlock, Int) {
        var items: [[MDBlock]] = []
        var index = start
        while let line = own(lines, index), let current = marker(line), current.ordered == first.ordered,
              current.symbol == first.symbol, !isRule(line) {
            var item = [Line(text: itemText(line, current))]
            var next = index + 1
            while next < lines.count {
                let content = pastBlanks(lines, from: next)
                let bare = blank(item[item.count - 1].text)  // a marker with no text yet, whose item a blank line ends
                if let text = own(lines, content), indent(text) >= current.width, content == next || !bare {
                    item += lines[next...content].map { Line(text: dropIndent($0.text, current.width)) }
                    next = content + 1
                } else if content == next, !bare, plain(lines[next].text) {
                    item.append(Line(text: lines[next].text, lazy: true))
                    next += 1
                } else {
                    break
                }
            }
            let (blocks, end) = parse(item, depth: depth + 1)
            items.append(blocks.map(\.block))
            index = pastBlanks(lines, from: index + end)  // blank lines do not end a list
        }
        let delimiter = first.ordered ? first.symbol : "."
        return (.list(ordered: first.ordered, start: first.number, delimiter: delimiter, items: items), index)
    }

    /// The first line from index on that is not blank, or the end.
    private static func pastBlanks(_ lines: [Line], from index: Int) -> Int {
        lines[index...].firstIndex { !blank($0.text) } ?? lines.count
    }

    private static func readParagraph(_ lines: [Line], from start: Int) -> (MDBlock, Int) {
        var text: [String] = []
        var index = start
        while index < lines.count {
            if let line = own(lines, index) {
                if blank(line) { break }
                if index > start {
                    if let level = underline(line) {
                        return (.heading(level: level, text: text.joined(separator: "\n")), index + 1)
                    }
                    if interrupts(lines, at: index) { break }
                }
            }
            text.append(lines[index].text.trimmingCharacters(in: .whitespaces))
            index += 1
        }
        return (.paragraph(text.joined(separator: "\n")), index)
    }

    /// Text that opens no list, fence, heading, rule or quote: it may run on a paragraph whose quote or item it has left, or be a table's row.
    private static func plain(_ line: String) -> Bool {
        !blank(line) && marker(line) == nil && fence(line) == nil && heading(line) == nil && !isRule(line)
            && quoted(line) == nil
    }

    /// Whether a line ends the paragraph above it; an ordered list does only from 1, and no list does with an empty first item.
    private static func interrupts(_ lines: [Line], at index: Int) -> Bool {
        let line = lines[index].text
        if let item = marker(line) {
            return (!item.ordered || item.number == 1) && !blank(itemText(line, item))
        }
        return !plain(line) || tableStart(lines, at: index) != nil
    }

    // -- tables, as GFM reads them ----------------------------------------

    /// The column alignments when a header row and its delimiter row start at index, with as many cells as columns.
    private static func tableStart(_ lines: [Line], at index: Int) -> [MDAlign]? {
        guard let header = own(lines, index), let below = own(lines, index + 1), indent(header) < 4,
              header.contains("|"), let alignment = delimiter(below), cells(header).count == alignment.count
        else { return nil }
        return alignment
    }

    /// The alignments a delimiter row such as |:--|--:| sets; nil for any other line.
    private static func delimiter(_ line: String) -> [MDAlign]? {
        guard indent(line) < 4 else { return nil }
        let text = body(line)
        let characters = Array(text)
        guard characters.count >= 2, "|-:".contains(characters[0]), "|-: \t".contains(characters[1]),
              !(characters[0] == "-" && (characters[1] == " " || characters[1] == "\t")),
              characters.allSatisfy({ "|-: \t".contains($0) })
        else { return nil }
        let columns = text.components(separatedBy: "|")
        var alignment: [MDAlign] = []
        for (position, column) in columns.enumerated() {
            let cell = column.trimmingCharacters(in: .whitespaces)
            if cell.isEmpty {
                // an empty column may only be the outer pipes' own, as in | a |
                guard position == 0 || position == columns.count - 1 else { return nil }
                continue
            }
            let dashes = cell.dropFirst(cell.hasPrefix(":") ? 1 : 0).dropLast(cell.hasSuffix(":") ? 1 : 0)
            guard !dashes.isEmpty, dashes.allSatisfy({ $0 == "-" }) else { return nil }
            alignment.append(cell.hasSuffix(":") ? (cell.hasPrefix(":") ? .center : .right) : .left)
        }
        return alignment
    }

    /// A row's cells: split at every pipe no backslash escapes, a code span's included, the outer pipes optional.
    private static func cells(_ line: String) -> [String] {
        var columns: [String] = []
        var current = ""
        var escaped = false
        for character in body(line).trimmingCharacters(in: .whitespaces) {
            if character == "|" && escaped {
                current.removeLast()  // the backslash, whose pipe is text
                current.append("|")
            } else if character == "|" {
                columns.append(current)
                current = ""
            } else {
                current.append(character)
            }
            escaped = character == "\\"
        }
        columns.append(current)
        if columns.first == "" { columns.removeFirst() }
        if columns.last == "" { columns.removeLast() }
        return columns.map { $0.trimmingCharacters(in: .whitespaces) }
    }

    private static func readTable(_ lines: [Line], from start: Int,
                                  alignment: [MDAlign]) -> (MDBlock, Int) {
        let width = alignment.count
        // every row takes the header's width: missing cells are empty, extra ones are dropped
        func fitted(_ row: [String]) -> [String] {
            Array((row + Array(repeating: "", count: max(0, width - row.count))).prefix(width))
        }
        var rows: [[String]] = []
        var index = start + 2
        // rows run to a blank line or the start of another construct
        while let line = own(lines, index), plain(line), indent(line) < 4 {
            rows.append(fitted(cells(line)))
            index += 1
        }
        return (.table(header: fitted(cells(lines[start].text)), rows: rows, alignment: alignment), index)
    }

    // the fence info string as the name the code card's title shows
    private static let aliases = [
        "py": "python", "python3": "python", "bash": "shell", "zsh": "shell", "sh": "shell",
        "console": "shell", "shellsession": "shell", "js": "javascript", "ts": "typescript",
        "yml": "yaml", "md": "markdown",
    ]

    public static func language(_ info: String) -> String {
        let name = info.lowercased()
        return aliases[name] ?? name
    }
}
