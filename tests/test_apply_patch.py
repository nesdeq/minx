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
    # Lines are joined, never terminated: the trailing "+" IS the final newline.
    # Appending one as well would give every created file a blank last line.
    assert apply_patch.apply_create("+line one\n+line two\n+") == "line one\nline two\n"
    assert apply_patch.apply_create("+line one\n+line two") == "line one\nline two"


def test_create_rejects_unprefixed_lines():
    with pytest.raises(apply_patch.PatchError):
        apply_patch.apply_create("no prefix")


def test_create_rejects_a_blank_body_line_not_just_the_terminator():
    # Only the trailing split("\n") sentinel is a terminator; a blank line in
    # the body is not +-prefixed and must raise, never be silently dropped.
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
    # split("\n") leaves a "" sentinel for the final newline; the EOF hunk
    # must anchor to the content lines above it.
    assert apply_patch.apply_update("a\nb\nc\n", "@@\n-c\n+C\n*** End of File\n") == "a\nb\nC\n"


def test_eof_insertion_keeps_trailing_newline():
    assert apply_patch.apply_update("a\nb\nc\n", "@@\n+d\n*** End of File\n") == "a\nb\nc\nd\n"


def test_anchor_preserves_whitespace_to_disambiguate():
    # An anchor with trailing whitespace must locate the whitespace-bearing line,
    # not a bare sibling that only matches after stripping.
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
    # A context line whose text is the marker carries the leading kind space;
    # only a bare marker line ends a hunk, so this patch must apply, not raise.
    original = "a\n*** End of File\nb\n"
    diff = "@@\n a\n *** End of File\n-b\n+B\n"
    assert apply_patch.apply_update(original, diff) == "a\n*** End of File\nB\n"


def test_anchor_never_fuzzes_at_the_rstrip_level():
    # Two candidate anchors, one matching only after rstrip and one only after
    # strip. The reference algorithm skips the rstrip pass, so the strip match
    # wins; fuzzing at rstrip would silently place the edit at the other line.
    original = "  foo\nX\nfoo  \nX\n"
    assert apply_patch.apply_update(original, "@@ foo\n X\n+INS\n") == "  foo\nX\nINS\nfoo  \nX\n"


def test_fuzzy_context_keeps_source_bytes():
    # A context (kept) line that matches only after stripping whitespace must be
    # re-emitted from the file, not from the diff: it is unchanged, so its exact
    # indentation survives even though the diff's context text lacks it.
    patched = apply_patch.apply_update(
        "def f():\n    return 1\nx\n", " return 1\n-x\n+y\n"
    )
    assert patched == "def f():\n    return 1\ny\n"


def test_reused_anchor_applies_both_hunks():
    # Two hunks scoped to one repeated anchor (the '@@ class Foo:' twice pattern)
    # must both apply; the second sees the anchor already behind the cursor.
    patched = apply_patch.apply_update(
        "K\na\nb\n", "@@ K\n-a\n+A\n@@ K\n-b\n+B\n"
    )
    assert patched == "K\nA\nB\n"


def test_absent_anchor_still_raises():
    # An anchor that appears nowhere is an error, never a silent misplacement.
    with pytest.raises(apply_patch.PatchError):
        apply_patch.apply_update("t\nx\nt\n", "@@ ZZZ\n-x\n+Y\n")


def test_recurring_anchor_is_not_greedily_reconsumed():
    # An anchor whose text also recurs AFTER the cursor must not be grabbed as a
    # fresh scope: the second hunk is located by context from where the first
    # left the cursor, so a valid patch applies instead of being misplaced or
    # spuriously rejected.
    src = "one\none\nthree\ntwo\ntwo\none\nzero\nthree\nfour\nfour\nthree\nzero\ntwo\nzero\n"
    diff = "@@ two\n two\n one\n-zero\n three\n four\n@@ three\n three\n zero\n-two\n-zero\n"
    patched = apply_patch.apply_update(src, diff)
    assert patched == "one\none\nthree\ntwo\ntwo\none\nthree\nfour\nfour\nthree\nzero\n"
    assert patched.count("zero") == 1  # exactly the two deletions happened


def test_newlineless_original_adopts_diff_crlf():
    # A file with no newline of its own takes the diff's newline style, so a
    # CRLF diff producing multiple lines is re-emitted with CRLF, not LF.
    assert apply_patch.apply_update("x", "-x\r\n+y\r\n+z\r\n") == "y\r\nz"


def _v4a(before: list[str], after: list[str], context: int = 2) -> str:
    """V4A diff between two line lists: unified-diff hunk groups rendered as
    anchorless hunks located purely by context, the engine's hardest mode."""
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
    """Random deletes, inserts, and substitutions; unique lines throughout so
    every context block locates exactly one place in the file."""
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
    """Files drawn from a tiny alphabet, where the generators above cannot reach.

    A context block can then occur more than once, so the diff is genuinely
    ambiguous and 'first match from the cursor' may legally land somewhere other
    than where difflib meant. The result is therefore not comparable to `after`;
    what must hold is that the patch applies and moves exactly as many lines as
    the hunks say, never dropping or duplicating any.
    """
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
