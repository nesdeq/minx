"""read_file bounds and gate, output-folder path resolution, argument shapes, the isolated child, and the calc evaluator's arithmetic-only sandbox."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from minx.tools import builtin_tools as bt
from minx.tools.arith import evaluate_expression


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


def _read_bytes(tmp_path, data, start="null", end="null"):
    p = tmp_path / "f.txt"
    p.write_bytes(data)
    return bt.call_function("read_file", f'{{"path": "{p}", "start_line": {start}, "end_line": {end}}}')


def test_read_file_numbers_lines_as_grep_and_apply_patch_do(tmp_path):
    # the model takes line numbers from grep -n and sed -n, which end a line at \n alone
    assert _read_bytes(tmp_path, b"int a;\n\x0c\nint b;\nint c;\n", 4, 4) == "int c;\n"
    progress = b"start\n10%\r20%\r30%\ndone\n"
    assert _read_bytes(tmp_path, progress, 3, 3) == "done\n"
    assert _read_bytes(tmp_path, progress, 2, 2) == "10%\r20%\r30%\n"  # a lone CR inside a line stays
    assert _read_bytes(tmp_path, "a\nb c\x85d\nd\n".encode(), 3, 3) == "d\n"
    assert _read_bytes(tmp_path, b"a\r\nb\r\nc", 2, 3) == "b\nc"  # a CRLF reads as LF; the unterminated last line stays so
    assert _read_bytes(tmp_path, b"a\r\nb\r\nc") == "a\nb\nc"


def test_a_range_read_stops_at_its_last_line(tmp_path):
    # read lazily, a range never decodes what lies past it
    assert _read_bytes(tmp_path, b"one\ntwo\n\xff\xfe not text\n", 1, 2) == "one\ntwo\n"
    assert _read_bytes(tmp_path, b"one\ntwo\n\xff\xfe not text\n").startswith("error: UnicodeDecodeError")


def test_relative_paths_resolve_against_the_output_folder(tmp_path, monkeypatch):
    # the model's shell runs in the output folder, so a relative path names the same file here; an absolute one stands
    monkeypatch.setattr(bt, "_workdir", tmp_path / "out")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "f.txt").write_text("inside\n")
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("outside\n")
    assert bt.call_function(
        "read_file", '{"path": "f.txt", "start_line": null, "end_line": null}'
    ) == "inside\n"
    assert bt.call_function(
        "read_file", f'{{"path": "{elsewhere}", "start_line": null, "end_line": null}}'
    ) == "outside\n"
    assert bt.call_function("list_dir", '{"path": "."}') == "f.txt"


def test_unconfigured_workdir_leaves_relative_paths_to_the_process(monkeypatch):
    monkeypatch.setattr(bt, "_workdir", None)
    assert bt.resolve_path("x/y.txt") == Path("x/y.txt")
    assert bt.workdir() is None


def test_run_python_writes_into_the_output_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(bt, "_workdir", tmp_path / "out")
    assert not (tmp_path / "out").exists()  # created for the run
    out = bt.run_python("open('made.txt', 'w').write('x')")
    assert "exit_code: 0" in out
    assert (tmp_path / "out" / "made.txt").read_text() == "x"


def test_run_python_is_isolated_from_the_output_folder(tmp_path, monkeypatch):
    # the user reviews the script, not the folder: a module saved there must not stand in for what it imports
    monkeypatch.setattr(bt, "_workdir", tmp_path)
    (tmp_path / "json.py").write_text("raise SystemExit('shadowed')\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    out = bt.run_python("import json; print(json.dumps([1]))")
    assert out == "exit_code: 0\nstdout:\n[1]\n"


def test_read_file_missing_returns_error():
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
            evaluate_expression(expr)


def test_calc_rejects_boolean_literals():
    # bool is an int subclass; the arithmetic-only grammar must not admit it.
    for expr in ("True", "False", "True + 1", "-False", "True ** 2"):
        with pytest.raises(ValueError):
            evaluate_expression(expr)


def test_calc_correctness_and_zero_division():
    assert evaluate_expression("(2**10 - 1) // 7") == "146"
    assert evaluate_expression("2**64") == "18446744073709551616"
    assert "ZeroDivisionError" in bt._calc({"expression": "1/0"})


def test_calc_integers_stay_exact_past_the_interpreters_digit_cap():
    # 2**20000 has 6021 digits, over the 4300 the interpreter's default cap allows in a str conversion
    out = bt._calc({"expression": "2**20000"})
    assert len(out) == 6021
    assert out.endswith(f"{pow(2, 20000, 10**20):020d}")


def test_calc_ignores_whitespace_around_the_expression():
    assert bt._calc({"expression": "  (2+3)*4 "}) == "20"


def test_calc_child_is_isolated_from_the_working_directory(tmp_path, monkeypatch):
    # a module left where minx runs must not shadow what the evaluator imports
    (tmp_path / "ast.py").write_text("raise SystemExit('shadowed')\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    assert bt._calc({"expression": "6*7"}) == "42"


def test_arith_imports_nothing_of_minx():
    # a leaf, so the calc child starts without loading the tools chain
    import ast as syntax

    from minx.tools import arith

    tree = syntax.parse(Path(arith.__file__).read_text())
    imported = [n.module or "" for n in syntax.walk(tree) if isinstance(n, syntax.ImportFrom)]
    imported += [a.name for n in syntax.walk(tree) if isinstance(n, syntax.Import) for a in n.names]
    assert not any(name.startswith("minx") for name in imported)


def test_arguments_that_are_not_an_object_answer_as_errors():
    assert bt.call_function("get_local_time", "[1]") == "error: arguments must be a JSON object"
    assert bt.call_function("get_local_time", "[" * 100_000) == "error: arguments are nested too deeply to parse"
    assert bt.call_function("get_local_time", "not json").startswith("error: arguments were not valid JSON")


def test_a_function_minx_does_not_have_answers_as_an_error():
    assert bt.call_function("nope", "{}") == "error: unknown function 'nope'"


def test_a_gate_asks_nothing_about_arguments_that_will_not_parse():
    # nothing runs, and call_function answers the model; a question here would ask the user about a call that only errors
    assert bt.approval("read_file", "not json") is None


def test_read_file_refuses_what_is_not_a_regular_file(tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)  # a writer never comes: a plain open would wait for one forever
    out = bt.call_function("read_file", f'{{"path": "{fifo}", "start_line": null, "end_line": null}}')
    assert out.startswith("error:") and "not a regular file" in out


def test_read_file_on_a_directory_answers_an_error_and_leaks_no_descriptor(tmp_path):
    call = f'{{"path": "{tmp_path}", "start_line": null, "end_line": null}}'
    before = len(os.listdir("/dev/fd"))
    answers = [bt.call_function("read_file", call) for _ in range(25)]
    assert all(a.startswith("error:") for a in answers)
    assert len(os.listdir("/dev/fd")) == before
    assert "directories" in answers[0]


def test_only_reads_and_listings_outside_the_output_folder_ask(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(bt, "_workdir", out)
    assert bt.approval("read_file", '{"path": "x.txt", "start_line": null, "end_line": null}') is None
    assert bt.approval("list_dir", '{"path": "."}') is None
    assert bt.approval("list_dir", f'{{"path": "{tmp_path}"}}') == f"list {tmp_path.resolve()}?"
    assert bt.approval("read_file", '{"path": "../x", "start_line": null, "end_line": null}') == (
        f"read {(tmp_path / 'x').resolve()}?"
    )
    assert bt.approval("get_local_time", '{"timezone": null}') is None
    assert bt.approval("read_file", '{"path": 5}').startswith("run read_file(")  # undecidable asks


def test_with_no_output_folder_every_read_asks(monkeypatch):
    monkeypatch.setattr(bt, "_workdir", None)
    assert bt.approval("list_dir", '{"path": "."}') == f"list {Path.cwd()}?"


def test_run_python_gets_no_terminal_input(tmp_path, monkeypatch):
    # a pipe nobody closes stands in for the terminal; reading an inherited one would wait forever
    monkeypatch.setattr(bt, "_workdir", tmp_path)
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        out = bt.run_python("import sys; print(repr(sys.stdin.read()))")
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end, write_end):
            os.close(fd)
    assert "exit_code: 0" in out and "stdout:\n''" in out


def test_run_python_output_that_is_not_utf8_still_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(bt, "_workdir", tmp_path)
    out = bt.run_python("import sys; sys.stdout.buffer.write(b'latin \\xe9 ok')")
    assert out.startswith("exit_code: 0") and "ok" in out


def test_python_source_reads_line_endings_as_python_does():
    assert bt.python_source("a\r\nb\rc\n") == "a\nb\nc\n"


def test_a_child_runs_to_its_end_with_no_deadline(monkeypatch):
    # work asked for is not cut off: Ctrl+C is the bound
    deadlines = []

    class _Recorded(subprocess.Popen):
        def wait(self, timeout=None):
            deadlines.append(timeout)
            return super().wait(timeout)

    monkeypatch.setattr(bt.subprocess, "Popen", _Recorded)
    assert bt._calc({"expression": "2**2"}) == "4"
    assert deadlines == [None]


def _until(done, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert done()


def _ended(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def test_a_script_that_leaves_a_process_running_returns_when_it_exits(tmp_path, monkeypatch):
    # what it left behind holds its output open, so reading that to its end would wait the process out
    monkeypatch.setattr(bt, "_workdir", tmp_path)
    out = bt.run_python("import subprocess; print(subprocess.Popen(['sleep', '5']).pid)")
    pid = int(out.removeprefix("exit_code: 0\nstdout:\n"))
    assert not _ended(pid)  # it runs on, as one a shell command leaves behind does
    os.kill(pid, signal.SIGKILL)


def test_an_interrupt_ends_a_script_and_what_it_started(tmp_path, monkeypatch):
    monkeypatch.setattr(bt, "_workdir", tmp_path)
    started = tmp_path / "pid"

    class _Interrupted(subprocess.Popen):
        """A child whose first wait Ctrl+C breaks, once it has started a process of its own."""

        broken = False

        def wait(self, timeout=None):
            if not self.broken:
                self.broken = True
                _until(lambda: started.exists() and started.read_text())
                raise KeyboardInterrupt
            return super().wait(timeout)

    monkeypatch.setattr(bt.subprocess, "Popen", _Interrupted)
    with pytest.raises(KeyboardInterrupt):
        bt.run_python(
            "import subprocess; p = subprocess.Popen(['sh', '-c', 'sleep 5; touch finished']); open('pid', 'w').write(str(p.pid)); p.wait()"
        )
    pid = int(started.read_text())
    _until(lambda: _ended(pid))
    assert not (tmp_path / "finished").exists()  # killed, not waited out


def test_a_script_prints_any_character_under_a_legacy_locale(tmp_path, monkeypatch):
    monkeypatch.setattr(bt, "_workdir", tmp_path)
    # macOS and Fedora spell it differently; where neither is installed the child falls back to C, which is UTF-8 already
    monkeypatch.setenv("LC_ALL", "en_US.ISO8859-1" if sys.platform == "darwin" else "en_US.iso88591")
    assert bt.run_python("print('\u00fc \u2713')") == "exit_code: 0\nstdout:\n\u00fc \u2713\n"


def test_calc_reports_a_spawn_failure(monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("Argument list too long")

    monkeypatch.setattr(bt.subprocess, "Popen", boom)
    out = bt._calc({"expression": "1+1"})
    assert out.startswith("error:") and "could not be run" in out


def test_run_python_reports_a_script_that_cannot_start(monkeypatch, tmp_path):
    monkeypatch.setattr(bt, "_workdir", tmp_path)
    out = bt.run_python("print(1)\0")  # the source rides argv, where a NUL fails at spawn
    assert out.startswith("error: the script could not be run: ValueError")

    def boom(*args, **kwargs):
        raise OSError("Argument list too long")

    monkeypatch.setattr(bt.subprocess, "Popen", boom)
    assert bt.run_python("print(1)") == "error: the script could not be run: OSError: Argument list too long"


def test_run_python_reports_streams_and_exit():
    out = bt.run_python("import sys; print('o'); print('e', file=sys.stderr); sys.exit(2)")
    assert "exit_code: 2" in out and "stdout:\no" in out and "stderr:\ne" in out
