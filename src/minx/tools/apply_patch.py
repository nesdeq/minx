"""V4A diff engine for the apply_patch tool.

Implements the diff dialect the apply_patch tool emits, matching the reference
algorithm in openai-agents-python (src/agents/apply_diff.py, MIT): hunks are
located by context lines rather than line numbers, "@@ anchor" lines scope the
search cursor, and context matching is fuzzy in three passes (exact, rstrip,
strip). "*** End of File" anchors a hunk to the end of the file.
"""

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
            # Strip only the "@@ " marker and its single separating space; the
            # anchor keeps its own leading/trailing whitespace so it is located
            # by exact match first and can disambiguate lines that differ only
            # in whitespace. Bare "@@" introduces an anchorless hunk.
            rest = raw[2:]
            if rest.startswith(" "):
                rest = rest[1:]
            current = _Hunk(anchor=rest or None)
            hunks.append(current)
            continue
        if raw.strip() == EOF_MARKER:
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


def _find_anchor(lines: list[str], anchor: str, start: int) -> int:
    for mode in (0, 1, 2):
        want = _canon(anchor, mode)
        for i in range(start, len(lines)):
            if _canon(lines[i], mode) == want:
                return i
    raise PatchError(f"@@ anchor not found in file: {anchor!r}")


def apply_create(diff: str) -> str:
    """File contents from a create_file diff, where every line is +-prefixed."""
    newline = "\r\n" if "\r\n" in diff else "\n"
    out: list[str] = []
    for raw in diff.replace("\r\n", "\n").split("\n"):
        if raw == "":
            continue
        if not raw.startswith("+"):
            raise PatchError(f"create_file diff line without + prefix: {raw!r}")
        out.append(raw[1:])
    return newline.join(out) + newline


def apply_update(original: str, diff: str) -> str:
    """Applies an update_file diff to original and returns the new contents.

    CRLF files are matched in LF and re-emitted in their original newline style,
    so replacement lines keep the file's line endings rather than turning LF.
    """
    newline = "\r\n" if "\r\n" in original else "\n"
    src = original.replace("\r\n", "\n").split("\n")
    dest: list[str] = []
    cursor = 0
    for hunk in _parse(diff):
        if hunk.anchor is not None:
            idx = _find_anchor(src, hunk.anchor, cursor)
            dest.extend(src[cursor : idx + 1])
            cursor = idx + 1
        old = [text for kind, text in hunk.lines if kind in (" ", "-")]
        new = [text for kind, text in hunk.lines if kind in (" ", "+")]
        if hunk.eof:
            # split("\n") leaves a trailing "" for the final newline; the
            # hunk anchors to the last content lines, not that sentinel.
            tail_len = len(src) - 1 if src and src[-1] == "" else len(src)
            idx = tail_len - len(old)
            if idx < cursor or [_canon(x, 2) for x in src[idx:tail_len]] != [
                _canon(x, 2) for x in old
            ]:
                raise PatchError("end-of-file hunk does not match file tail")
        else:
            idx = _find_block(src, old, cursor)
        dest.extend(src[cursor:idx])
        dest.extend(new)
        cursor = idx + len(old)
    dest.extend(src[cursor:])
    return newline.join(dest)
