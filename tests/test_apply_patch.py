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
    base = ORIGINAL.rstrip("\n").replace('return msg + name\n\ndef', 'return msg + name\n\ndef')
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
