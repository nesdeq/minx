"""V4A diff engine matching openai-agents-python's apply_diff.py (MIT): hunks located by context, fuzzed exact, rstrip, strip."""

from __future__ import annotations

from dataclasses import dataclass, field

EOF_MARKER = "*** End of File"


class PatchError(Exception):
    """Raised when a diff cannot be parsed or located in the target file."""


@dataclass
class _Hunk:
    anchor: str | None = None
    eof: bool = False
    lines: list[tuple[str, str]] = field(default_factory=list)  # (kind, text)


def _parse(diff: str) -> list[_Hunk]:
    lines = [line.rstrip("\r") for line in diff.split("\n")]  # tolerate CRLF diffs
    if lines and lines[-1] == "":
        lines.pop()  # the final newline is a terminator, not an empty context line
    hunks: list[_Hunk] = []
    current: _Hunk | None = None
    for raw in lines:
        if raw.startswith("@@"):
            # strip the "@@ " marker alone, so indentation still tells anchors apart; bare "@@" is anchorless
            rest = raw[2:]
            rest = rest.removeprefix(" ")
            current = _Hunk(anchor=rest or None)
            hunks.append(current)
            continue
        if raw.rstrip() == EOF_MARKER:  # leading space means a context line, not the marker
            if current is None:
                raise PatchError("end-of-file marker before any hunk")
            current.eof = True
            continue
        if current is None:
            current = _Hunk()
            hunks.append(current)
        if raw == "":
            current.lines.append((" ", ""))
        elif raw[0] in "+- ":
            current.lines.append((raw[0], raw[1:]))
        else:
            raise PatchError(f"invalid diff line: {raw!r}")
    return [h for h in hunks if h.lines or h.anchor]


def _canon(line: str, mode: int) -> str:
    if mode == 1:
        return line.rstrip()
    if mode == 2:
        return line.strip()
    return line


def _find_block(lines: list[str], block: list[str], start: int) -> int:
    if not block:
        return start
    for mode in (0, 1, 2):
        want = [_canon(b, mode) for b in block]
        for i in range(start, len(lines) - len(block) + 1):
            if [_canon(x, mode) for x in lines[i : i + len(block)]] == want:
                return i
    raise PatchError(f"context not found in file: {block[0]!r} ...")


def _find_anchor(lines: list[str], anchor: str, start: int) -> int | None:
    """Index of the anchor at or after start, or None when an earlier hunk consumed it; an anchor found nowhere raises."""
    # exact and strip only, as the reference does: an rstrip pass could land on another line than the emitter meant
    for mode in (0, 2):
        want = _canon(anchor, mode)
        # behind the cursor first, so a later recurrence is not greedily consumed past where the last hunk stopped
        if any(_canon(line, mode) == want for line in lines[:start]):
            return None
        for i in range(start, len(lines)):
            if _canon(lines[i], mode) == want:
                return i
    raise PatchError(f"@@ anchor not found in file: {anchor!r}")


def apply_create(diff: str) -> str:
    """A create_file diff's contents, lines joined and never terminated: a trailing newline is the diff's final bare "+"."""
    newline = "\r\n" if "\r\n" in diff else "\n"
    lines = diff.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # the final newline is a terminator, not a content line
    out: list[str] = []
    for raw in lines:
        if not raw.startswith("+"):
            raise PatchError(f"create_file diff line without + prefix: {raw!r}")
        out.append(raw[1:])
    return newline.join(out)


def _opening_ending(ends: list[str], lines: list[tuple[str, str]], pos: int) -> str:
    """The ending of the lines a hunk adds before it has passed a source line: the next kept line's, else the line after its removals."""
    for kind, _ in lines:
        if kind == " ":
            break
        if kind == "-":
            pos += 1
    return ends[min(pos, len(ends) - 1)]


def apply_update(original: str, diff: str) -> str:
    """Applies an update_file diff, matching lines without their endings; each kept line keeps its own ending, an unterminated last line borrowing one when text follows it."""
    parts = original.split("\n")
    src = [part.removesuffix("\r") for part in parts[:-1]] + parts[-1:]
    ends = ["\r\n" if part.endswith("\r") else "\n" for part in parts[:-1]]
    style = "\r\n" if "\r\n" in diff else "\n"
    # the unterminated final element has no ending of its own, so it takes the one above it, else the diff's style
    ends.append(ends[-1] if ends else style)
    pairs = list(zip(src, ends, strict=True))
    dest: list[tuple[str, str]] = []
    cursor = 0
    for hunk in _parse(diff):
        passed = False  # whether the hunk has passed a source line: its anchor, a kept line or a removed one
        if hunk.anchor is not None:
            anchor_idx = _find_anchor(src, hunk.anchor, cursor)
            if anchor_idx is not None:
                dest.extend(pairs[cursor : anchor_idx + 1])
                cursor = anchor_idx + 1
                passed = True
            # an anchor an earlier hunk consumed scopes nothing new; context locates it
        old = [text for kind, text in hunk.lines if kind in (" ", "-")]
        if hunk.eof:
            # split("\n") leaves a trailing "" the hunk must not anchor to
            tail_len = len(src) - 1 if src and src[-1] == "" else len(src)
            idx = tail_len - len(old)
            if idx < cursor or [_canon(x, 2) for x in src[idx:tail_len]] != [
                _canon(x, 2) for x in old
            ]:
                raise PatchError("end-of-file hunk does not match file tail")
        else:
            idx = _find_block(src, old, cursor)
        dest.extend(pairs[cursor:idx])
        opening = _opening_ending(ends, hunk.lines, idx)
        # kept lines come from the source, never the hunk: a fuzzy match can differ in whitespace
        src_pos = idx
        for kind, text in hunk.lines:
            if kind == " ":
                dest.append(pairs[src_pos])
                src_pos += 1
                passed = True
            elif kind == "-":
                src_pos += 1
                passed = True
            else:  # "+"
                dest.append((text, ends[src_pos - 1] if passed else opening))
        cursor = idx + len(old)
    dest.extend(pairs[cursor:])
    # the last element ends the file and takes no ending; after a final newline it is the empty "" element
    last = dest.pop()[0] if dest else ""
    return "".join(text + end for text, end in dest) + last
