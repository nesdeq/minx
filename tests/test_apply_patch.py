"""V4A diff engine tests."""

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
    created = apply_patch.apply_create("+line one\n+line two\n+")
    assert created == "line one\nline two\n\n"


def test_create_rejects_unprefixed_lines():
    with pytest.raises(apply_patch.PatchError):
        apply_patch.apply_create("no prefix")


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
    assert apply_patch.apply_create("+a\r\n+b\r\n") == "a\r\nb\r\n"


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


def test_newlineless_original_adopts_diff_crlf():
    # A file with no newline of its own takes the diff's newline style, so a
    # CRLF diff producing multiple lines is re-emitted with CRLF, not LF.
    assert apply_patch.apply_update("x", "-x\r\n+y\r\n+z\r\n") == "y\r\nz"
