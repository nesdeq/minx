"""V4A diff engine tests."""

import difflib
import itertools
import random

import pytest

from minx.tools import apply_patch

ORIGINAL = """def greet(name):
    msg = "hello"
    return msg + name

def farewell(name):
    msg = "bye"
    return msg + name
"""


def test_create_strips_plus_prefixes():
    # lines are joined, never terminated: the trailing "+" IS the final newline, so none is appended
    assert apply_patch.apply_create("+line one\n+line two\n+") == "line one\nline two\n"
    assert apply_patch.apply_create("+line one\n+line two") == "line one\nline two"


def test_create_rejects_unprefixed_lines():
    with pytest.raises(apply_patch.PatchError):
        apply_patch.apply_create("no prefix")


def test_create_rejects_a_blank_body_line_not_just_the_terminator():
    # only split("\n")'s trailing sentinel is a terminator; a blank body line lacks its "+" and must raise
    with pytest.raises(apply_patch.PatchError):
        apply_patch.apply_create("+a\n\n+b\n")


def test_update_with_anchors():
    diff = """@@ def greet(name):
-    msg = "hello"
+    msg = "hello, "
@@ def farewell(name):
     msg = "bye"
-    return msg + name
+    return msg + ", " + name
"""
    patched = apply_patch.apply_update(ORIGINAL, diff)
    assert 'msg = "hello, "' in patched
    assert 'return msg + ", " + name' in patched
    assert patched.count("def ") == 2


def test_update_eof_hunk():
    diff = """@@
-    return msg + name
+    return (msg + name).upper()
*** End of File
"""
    patched = apply_patch.apply_update(ORIGINAL.rstrip("\n"), diff)
    assert patched.rstrip("\n").endswith("return (msg + name).upper()")


def test_update_fuzzy_whitespace_matching():
    patched = apply_patch.apply_update("a\n  b  \nc", " a\n-  b\n+B\n c")
    assert patched == "a\nB\nc"


def test_update_missing_context_raises():
    with pytest.raises(apply_patch.PatchError):
        apply_patch.apply_update("x", "-not there\n+y")


def test_trailing_newline_is_terminator_not_context():
    # A newline-terminated diff must not grow a phantom empty context line.
    diff = "@@\n-c\n+C\n*** End of File\n"
    assert apply_patch.apply_update("a\nb\nc", diff) == "a\nb\nC"


def test_eof_hunk_on_newline_terminated_file():
    # split("\n") leaves a "" sentinel for the final newline; the EOF hunk anchors to the content above it
    assert apply_patch.apply_update("a\nb\nc\n", "@@\n-c\n+C\n*** End of File\n") == "a\nb\nC\n"


def test_eof_insertion_keeps_trailing_newline():
    assert apply_patch.apply_update("a\nb\nc\n", "@@\n+d\n*** End of File\n") == "a\nb\nc\nd\n"


def test_anchor_preserves_whitespace_to_disambiguate():
    # an anchor with trailing whitespace locates the line carrying it, not a sibling that matches only once stripped
    original = "top\na  \nmid\na\nbot\n"
    diff = "@@ a  \n mid\n+INSERTED\n"
    assert apply_patch.apply_update(original, diff) == "top\na  \nmid\nINSERTED\na\nbot\n"


def test_crlf_file_keeps_consistent_line_endings():
    patched = apply_patch.apply_update("a\r\nb\r\nc\r\n", "@@\n-b\n+B\n")
    assert patched == "a\r\nB\r\nc\r\n"  # replacement line is CRLF, not a stray LF


def test_crlf_create_uses_crlf():
    assert apply_patch.apply_create("+a\r\n+b\r\n") == "a\r\nb"
    assert apply_patch.apply_create("+a\r\n+b\r\n+") == "a\r\nb\r\n"


def test_eof_marker_as_file_content_is_context_not_a_marker():
    # a context line whose text is the marker carries the kind space; only a bare marker line ends a hunk
    original = "a\n*** End of File\nb\n"
    diff = "@@\n a\n *** End of File\n-b\n+B\n"
    assert apply_patch.apply_update(original, diff) == "a\n*** End of File\nB\n"


def test_anchor_never_fuzzes_at_the_rstrip_level():
    # one candidate matches at rstrip, one at strip; anchors skip rstrip, so the strip match wins
    original = "  foo\nX\nfoo  \nX\n"
    assert apply_patch.apply_update(original, "@@ foo\n X\n+INS\n") == "  foo\nX\nINS\nfoo  \nX\n"


def test_fuzzy_context_keeps_source_bytes():
    # a kept line matching only after a strip comes from the file, not the diff, so its indentation survives
    patched = apply_patch.apply_update(
        "def f():\n    return 1\nx\n", " return 1\n-x\n+y\n"
    )
    assert patched == "def f():\n    return 1\ny\n"


def test_reused_anchor_applies_both_hunks():
    # two hunks under one repeated anchor ('@@ class Foo:' twice) both apply; the second finds it behind the cursor
    patched = apply_patch.apply_update(
        "K\na\nb\n", "@@ K\n-a\n+A\n@@ K\n-b\n+B\n"
    )
    assert patched == "K\nA\nB\n"


def test_absent_anchor_still_raises():
    # An anchor that appears nowhere is an error, never a silent misplacement.
    with pytest.raises(apply_patch.PatchError):
        apply_patch.apply_update("t\nx\nt\n", "@@ ZZZ\n-x\n+Y\n")


def test_recurring_anchor_is_not_greedily_reconsumed():
    # an anchor recurring after the cursor is no fresh scope: the second hunk locates by context from where the first stopped
    src = "one\none\nthree\ntwo\ntwo\none\nzero\nthree\nfour\nfour\nthree\nzero\ntwo\nzero\n"
    diff = "@@ two\n two\n one\n-zero\n three\n four\n@@ three\n three\n zero\n-two\n-zero\n"
    patched = apply_patch.apply_update(src, diff)
    assert patched == "one\none\nthree\ntwo\ntwo\none\nthree\nfour\nfour\nthree\nzero\n"
    assert patched.count("zero") == 1  # exactly the two deletions happened


def test_newlineless_original_adopts_diff_crlf():
    # a file with no newline of its own takes the diff's style, so a CRLF diff comes back CRLF
    assert apply_patch.apply_update("x", "-x\r\n+y\r\n+z\r\n") == "y\r\nz"


def test_a_bare_blank_diff_line_is_an_empty_context_line():
    # an editor that strips trailing spaces drops the lone space a blank context line carries
    assert apply_patch.apply_update("a\n\nb\n", "@@\n a\n\n-b\n+B\n") == "a\n\nB\n"
    assert apply_patch.apply_update("a\n\nb\n", "-a\n\n-b\n+B\n") == apply_patch.apply_update("a\n\nb\n", "-a\n \n-b\n+B\n")


@pytest.mark.parametrize(
    ("original", "diff", "why"),
    [
        ("a\nb\n", "*** End of File\n", "end-of-file marker before any hunk"),
        ("a\nb\n", "@@\nx\n", "invalid diff line: 'x'"),
        ("a\nb\n", "@@\n-a\n+A\n*** End of File\n", "end-of-file hunk does not match file tail"),
    ],
)
def test_a_diff_the_engine_cannot_place_is_refused_by_name(original, diff, why):
    # these texts are what the model reads back, so each refusal says which rule it broke
    with pytest.raises(apply_patch.PatchError, match=why.replace("(", r"\(")):
        apply_patch.apply_update(original, diff)


def _v4a(before: list[str], after: list[str], context: int = 2) -> str:
    """V4A diff between two line lists: difflib's hunk groups as anchorless hunks, the engine's hardest mode."""
    out: list[str] = []
    matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
    for group in matcher.get_grouped_opcodes(context):
        out.append("@@")
        for tag, i1, i2, j1, j2 in group:
            if tag in ("equal", "delete", "replace"):
                prefix = " " if tag == "equal" else "-"
                out.extend(prefix + line for line in before[i1:i2])
            if tag in ("insert", "replace"):
                out.extend("+" + line for line in after[j1:j2])
    return "\n".join(out) + "\n"


def _mutate(before: list[str], rng: random.Random, fresh) -> list[str]:
    """Random deletes, inserts and substitutions over unique lines, so every context block has one place."""
    after = list(before)
    for _ in range(rng.randint(1, 6)):
        roll = rng.random()
        if roll < 0.4 and len(after) > 1:
            del after[rng.randrange(len(after))]
        elif roll < 0.7:
            after.insert(rng.randint(0, len(after)), f"new {next(fresh)}")
        elif after:
            after[rng.randrange(len(after))] = f"sub {next(fresh)}"
    return after


def test_fuzz_round_trip_generated_diffs():
    rng = random.Random(20260711)
    fresh = itertools.count()
    for trial in range(150):
        before = [f"t{trial} line {i}" for i in range(rng.randint(1, 30))]
        after = _mutate(before, rng, fresh)
        if after == before:
            continue
        patched = apply_patch.apply_update("\n".join(before) + "\n", _v4a(before, after))
        assert patched == "\n".join(after) + "\n", f"trial {trial} diverged"


def test_fuzz_duplicate_lines_apply_without_corruption():
    """Tiny-alphabet files, where context recurs and the result need not equal `after`: it applies and moves exactly the hunks' lines."""
    rng = random.Random(4242)
    fresh = itertools.count()
    for trial in range(300):
        alphabet = [f"L{i}" for i in range(rng.randint(2, 5))]
        before = [rng.choice(alphabet) for _ in range(rng.randint(2, 20))]
        after = _mutate(before, rng, fresh)
        if after == before:
            continue
        diff = _v4a(before, after)
        patched = apply_patch.apply_update("\n".join(before) + "\n", diff)
        delta = sum(
            line.startswith("+") - line.startswith("-")
            for line in diff.split("\n")
            if not line.startswith("@@")
        )
        assert len(patched.split("\n")) == len(before) + 1 + delta, f"trial {trial}"
        for inserted in (line[1:] for line in diff.split("\n") if line.startswith("+")):
            assert inserted in patched, f"trial {trial} lost {inserted!r}"


def test_fuzz_round_trip_crlf_files():
    rng = random.Random(711)
    fresh = itertools.count()
    for trial in range(30):
        before = [f"c{trial} line {i}" for i in range(rng.randint(2, 20))]
        after = _mutate(before, rng, fresh)
        if after == before:
            continue
        # LF diff applied to a CRLF file must come back CRLF throughout.
        patched = apply_patch.apply_update("\r\n".join(before) + "\r\n", _v4a(before, after))
        assert patched == "\r\n".join(after) + "\r\n", f"trial {trial} diverged"


def test_one_crlf_line_does_not_rewrite_the_lines_the_diff_never_touched():
    assert apply_patch.apply_update("a\nb\r\nc\n", "-c\n+C\n") == "a\nb\r\nC\n"


def test_a_file_opening_in_crlf_keeps_its_lf_lines_lf():
    assert apply_patch.apply_update("a\r\nb\nc\n", "-c\n+C\n") == "a\r\nb\nC\n"


def test_lines_an_anchor_skips_over_keep_their_own_endings():
    assert apply_patch.apply_update("a\nb\r\nc\nd\r\ne\n", "@@ c\n-d\n+D\n e\n") == "a\nb\r\nc\nD\r\ne\n"


def test_an_added_line_takes_the_ending_of_the_last_source_line_the_hunk_passed():
    original = "a\r\nb\nc\n"
    assert apply_patch.apply_update(original, "@@\n a\n+X\n b\n") == "a\r\nX\r\nb\nc\n"
    assert apply_patch.apply_update(original, "@@\n b\n+Y\n c\n") == "a\r\nb\nY\nc\n"
    # an anchor line is a source line the hunk passed, though the diff never lists it
    assert apply_patch.apply_update(original, "@@ a\n+Z\n") == "a\r\nZ\r\nb\nc\n"


def test_a_line_opening_a_hunk_takes_the_ending_of_its_next_kept_line_not_of_the_line_above_the_hunk():
    original = "a\r\nb\nc\n"
    assert apply_patch.apply_update(original, "@@\n+X\n b\n") == "a\r\nX\nb\nc\n"
    # the same hunk behind an anchor has passed the anchor line, which lends its ending
    assert apply_patch.apply_update(original, "@@ a\n+X\n b\n") == "a\r\nX\r\nb\nc\n"


def test_a_replacement_takes_the_ending_of_the_last_line_it_removed():
    assert apply_patch.apply_update("a\r\nb\nc\n", "@@\n a\n-b\n+B1\n+B2\n c\n") == "a\r\nB1\nB2\nc\n"
    # a hunk opening on the removal has passed that line just the same
    assert apply_patch.apply_update("a\nb\r\nc\n", "@@\n-b\n+B\n c\n") == "a\nB\r\nc\n"


def test_a_line_added_at_the_top_takes_the_ending_of_the_next_kept_line():
    assert apply_patch.apply_update("a\r\nb\n", "@@\n+X\n a\n") == "X\r\na\r\nb\n"
    # a removed line is stepped over: the first kept one lends its ending
    assert apply_patch.apply_update("a\r\nb\n", "@@\n+X\n-a\n b\n") == "X\nb\n"
    # the removals run past the last source line, so the ending comes from the last element instead of an index past it
    assert apply_patch.apply_update("a", "@@\n+X\n-a") == "X"


def test_the_final_line_keeps_its_state_in_a_mixed_file():
    # no trailing newline stays none; a line that stops being last takes the ending above it
    assert apply_patch.apply_update("a\nb\r\nc", "-c\n+C") == "a\nb\r\nC"
    assert apply_patch.apply_update("a\nb\r\nc", "@@\n+d\n*** End of File") == "a\nb\r\nc\r\nd"
    assert apply_patch.apply_update("a\nb\r\nc\n", "@@\n+d\n*** End of File") == "a\nb\r\nc\nd\n"
    # a file with no ending at all borrows the diff's style, LF when the diff has no CRLF
    assert apply_patch.apply_update("x", "-x\n+y\n+z\n") == "y\nz"


class _CountedLines(list):
    """A hunk's lines counting every iteration and slice taken of them."""

    def __init__(self, items=()):
        super().__init__(items)
        self.passes = 0

    def __iter__(self):
        self.passes += 1
        return super().__iter__()

    def __getitem__(self, index):
        self.passes += 1
        return super().__getitem__(index)


def _passes_over_the_hunk(monkeypatch, added: int) -> int:
    """How often apply_update walks a hunk of `added` leading added lines before one context line."""
    real_parse = apply_patch._parse
    counted: list[_CountedLines] = []

    def parse(diff):
        hunks = real_parse(diff)
        for hunk in hunks:
            hunk.lines = _CountedLines(hunk.lines)
            counted.append(hunk.lines)
        return hunks

    with monkeypatch.context() as patch:
        patch.setattr(apply_patch, "_parse", parse)
        apply_patch.apply_update("x\ny\n", "@@\n" + "+new\n" * added + " x\n")
    return counted[0].passes


def test_leading_added_lines_cost_one_scan_of_the_hunk_not_one_each(monkeypatch):
    assert _passes_over_the_hunk(monkeypatch, 3) == _passes_over_the_hunk(monkeypatch, 40)


def _mixed_result(before: list[str], after: list[str], ends: list[str], terminated: bool) -> str:
    """The patched text by the rule: an equal line keeps its ending, a new one takes that of the source line before it (the first line's at the top)."""
    out: list[tuple[str, str]] = []
    matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            out.extend(zip(after[j1:j2], ends[i1:i2], strict=True))
        elif tag != "delete":
            out.extend((line, ends[max(i2 - 1, 0)]) for line in after[j1:j2])
    text = "".join(line + end for line, end in out)
    return text if terminated else text.removesuffix(out[-1][1])


def test_fuzz_round_trip_mixed_ending_files():
    rng = random.Random(20260716)
    fresh = itertools.count()
    for trial in range(150):
        before = [f"m{trial} line {i}" for i in range(rng.randint(1, 20))]
        after = _mutate(before, rng, fresh)
        if after == before:
            continue
        ends = [rng.choice(("\n", "\r\n")) for _ in before]
        original = "".join(line + end for line, end in zip(before, ends, strict=True))
        terminated = rng.random() < 0.5
        if not terminated:
            original = original.removesuffix(ends[-1])
            # the last line has no ending to lend: it takes the one above it, else the diff's LF
            ends[-1] = ends[-2] if len(ends) > 1 else "\n"
        patched = apply_patch.apply_update(original, _v4a(before, after))
        assert patched == _mixed_result(before, after, ends, terminated), f"trial {trial} diverged"
