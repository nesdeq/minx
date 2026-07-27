"""read_file bounds and the calc evaluator's arithmetic-only sandbox."""

import pytest

from minx.tools import builtin_tools as bt


def _read(tmp_path, start, end):
    p = tmp_path / "f.txt"
    p.write_text("L1\nL2\nL3\nL4\nL5\n")
    return bt.call_function(
        "read_file", f'{{"path": "{p}", "start_line": {start}, "end_line": {end}}}'
    )


def test_read_file_zero_and_negative_start_clamp_to_top(tmp_path):
    assert _read(tmp_path, 0, 2) == "L1\nL2\n"        # 0 clamps to line 1
    assert _read(tmp_path, -3, 2) == "L1\nL2\n"       # negative does not index from end
    assert _read(tmp_path, 2, "null") == "L2\nL3\nL4\nL5\n"
    assert _read(tmp_path, 2, -1) == "L2\nL3\nL4\nL5\n"  # negative end clamps to EOF


def test_read_file_missing_returns_error(tmp_path):
    out = bt.call_function(
        "read_file", '{"path": "/no/such/file", "start_line": null, "end_line": null}'
    )
    assert out.startswith("error:")


def test_calc_rejects_non_arithmetic():
    hostile = [
        "__import__('os').system('id')", "().__class__", "open('x')", "abs(-1)",
        "(1).bit_length()", "x", "[1,2][0]", "lambda: 0", "1 if 2 else 3",
        "1 < 2", "1 and 2", "1 << 2", "~1", "1 ^ 2", "'a' * 3", "1j",
    ]
    for expr in hostile:
        with pytest.raises(ValueError):
            bt.evaluate_expression(expr)


def test_calc_rejects_boolean_literals():
    # bool is an int subclass; the arithmetic-only grammar must not admit it.
    for expr in ("True", "False", "True + 1", "-False", "True ** 2"):
        with pytest.raises(ValueError):
            bt.evaluate_expression(expr)


def test_calc_correctness_and_zero_division():
    assert bt.evaluate_expression("(2**10 - 1) // 7") == "146"
    assert bt.evaluate_expression("2**64") == "18446744073709551616"
    assert "ZeroDivisionError" in bt._calc({"expression": "1/0"})


def test_calc_runs_to_completion_with_no_deadline(monkeypatch):
    # No timeout is passed: arithmetic the user asked for is not cut off at
    # some span, and Ctrl+C reaches the child through subprocess.run.
    seen = {}
    real = bt.subprocess.run

    def record(*args, **kwargs):
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(bt.subprocess, "run", record)
    assert bt._calc({"expression": "2**2"}) == "4"
    assert "timeout" not in seen


def test_calc_reports_a_spawn_failure(monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("Argument list too long")

    monkeypatch.setattr(bt.subprocess, "run", boom)
    out = bt._calc({"expression": "1+1"})
    assert out.startswith("error:") and "could not be run" in out


def test_run_python_passes_no_deadline(monkeypatch):
    seen = {}

    def record(*args, **kwargs):
        seen.update(kwargs)
        return __import__("types").SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(bt.subprocess, "run", record)
    bt.run_python("pass")
    assert "timeout" not in seen


def test_run_python_reports_streams_and_exit():
    out = bt.run_python("import sys; print('o'); print('e', file=sys.stderr); sys.exit(2)")
    assert "exit_code: 2" in out and "stdout:\no" in out and "stderr:\ne" in out
