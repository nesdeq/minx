"""Background job registry and check_job tests."""

import signal
import time

from minx import ui
from minx.tools import builtin_tools, jobs


def _wait(job, seconds=5.0):
    deadline = time.monotonic() + seconds
    while job.exit_code is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert job.exit_code is not None, "job did not finish in time"


def test_job_runs_detached_and_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "status", lambda msg: None)  # silence the reaper
    job = jobs.start(["echo one", "echo two"], tmp_path)
    _wait(job)
    assert job.exit_code == 0
    log = jobs.read_log(job)
    assert "one" in log and "two" in log
    assert jobs.get(job.id) is job
    assert job in jobs.listing()
    assert job not in jobs.running()
    assert "exit 0" in jobs.describe(job)


def test_job_runs_in_the_output_folder(tmp_path, monkeypatch):
    # A backgrounded download lands in the day's folder, not wherever minx was launched.
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["touch marker"], tmp_path)
    _wait(job)
    assert (tmp_path / "marker").exists()


def test_check_job_reports_and_caps(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["echo hello-marker"], tmp_path)
    _wait(job)
    full = builtin_tools.call_function(
        "check_job", f'{{"job_id": {job.id}, "max_output_length": null}}'
    )
    assert "hello-marker" in full and f"job {job.id}" in full
    capped = builtin_tools.call_function(
        "check_job", f'{{"job_id": {job.id}, "max_output_length": 3}}'
    )
    assert "hello-marker" not in capped.rsplit("output:\n", 1)[1]


def test_check_job_unknown_id():
    out = builtin_tools.call_function(
        "check_job", '{"job_id": 999999, "max_output_length": null}'
    )
    assert out.startswith("error:")


def test_check_job_cap_zero_returns_no_output(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["echo VISIBLE_MARKER"], tmp_path)
    _wait(job)
    out = builtin_tools.call_function(
        "check_job", f'{{"job_id": {job.id}, "max_output_length": 0}}'
    )
    # cap 0 must return nothing, not the whole log via the log[-0:] trap.
    assert "VISIBLE_MARKER" not in out.rsplit("output:\n", 1)[1]


def test_failing_job_exit_code(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["exit 3"], tmp_path)
    _wait(job)
    assert job.exit_code == 3


def test_failed_spawn_leaves_no_orphan_log(tmp_path, monkeypatch):
    # the log opens before Popen; a spawn that raises must not leave a file no registry entry points at
    import pytest

    def boom(*args, **kwargs):
        raise OSError("cannot spawn")

    monkeypatch.setattr(jobs.subprocess, "Popen", boom)
    with pytest.raises(OSError):
        jobs.start(["true"], tmp_path)
    assert list((tmp_path / "jobs").glob("*.log")) == []


def test_check_job_says_when_it_truncated(tmp_path, monkeypatch):
    # a shortened log must say it was shortened, or the model reads a tail as the whole
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["printf 'aaaaaaaaaaaaaaaaaaaa'"], tmp_path)
    _wait(job)
    capped = builtin_tools.call_function(
        "check_job", f'{{"job_id": {job.id}, "max_output_length": 4}}'
    )
    assert "showing the last 4" in capped
    zero = builtin_tools.call_function(
        "check_job", f'{{"job_id": {job.id}, "max_output_length": 0}}'
    )
    assert "suppressed" in zero and "(no output yet)" not in zero


def test_read_log_returns_the_whole_file(tmp_path):
    # no cap of its own: check_job applies max_output_length and /jobs shows the user their own file
    from types import SimpleNamespace

    log = tmp_path / "big.log"
    body = "HEAD" + "x" * 100_000 + "TAIL"
    log.write_text(body)
    assert jobs.read_log(SimpleNamespace(log_path=log)) == body


def test_read_log_of_a_missing_file_is_empty(tmp_path):
    from types import SimpleNamespace

    assert jobs.read_log(SimpleNamespace(log_path=tmp_path / "gone.log")) == ""


def test_a_later_session_never_truncates_an_earlier_jobs_log(tmp_path, monkeypatch):
    # job numbers restart at 1 in every process, and the day's folder is shared by every session of that day
    monkeypatch.setattr(ui, "status", lambda msg: None)
    (tmp_path / "jobs").mkdir()
    earlier = tmp_path / "jobs" / "job-1.log"
    earlier.write_text("yesterday's evidence\n")
    job = jobs.start(["echo today"], tmp_path)
    _wait(job)
    assert earlier.read_text() == "yesterday's evidence\n"
    assert job.log_path == tmp_path / "jobs" / "job-1-2.log"
    assert "today" in jobs.read_log(job)


def test_job_logs_are_private_to_their_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["echo secret"], tmp_path)
    _wait(job)
    assert job.log_path.stat().st_mode & 0o777 == 0o600


def test_each_background_command_runs_in_its_own_shell(tmp_path, monkeypatch):
    # the foreground runs each command alone, so a cd in one never moves the next; the background must agree
    monkeypatch.setattr(ui, "status", lambda msg: None)
    (tmp_path / "sub").mkdir()
    job = jobs.start(["cd sub", "pwd", "echo 'quoted; $HOME'"], tmp_path)
    _wait(job)
    lines = jobs.read_log(job).splitlines()
    assert lines[0] == str(tmp_path)
    assert lines[1] == "quoted; $HOME"


def test_a_job_never_reads_the_terminal(tmp_path, monkeypatch):
    # a pipe nobody closes stands in for the terminal a job must never wait on
    import os

    monkeypatch.setattr(ui, "status", lambda msg: None)
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        job = jobs.start(["cat", "echo after"], tmp_path)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end):
            os.close(fd)
    _wait(job)
    os.close(write_end)
    assert jobs.read_log(job) == "after\n"


def test_a_job_killed_by_a_signal_reports_as_the_shell_does(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["kill -9 $$"], tmp_path)
    _wait(job)
    assert job.exit_code == 137


def test_stop_ends_a_running_job_and_not_a_finished_one(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["sleep 60"], tmp_path)
    assert jobs.stop(job) is True
    _wait(job)
    assert job.exit_code == 128 + int(signal.SIGTERM)  # as the shell reports it
    assert jobs.stop(job) is False


def test_check_job_is_the_jobs_modules_own_tool():
    assert jobs.TOOL["name"] == "check_job"
    assert builtin_tools._HANDLERS["check_job"] is jobs.run
    assert "check_job" not in [d["name"] for d in builtin_tools.FUNCTION_DEFINITIONS]
    assert "answered a shell approval" not in jobs.TOOL["description"]  # --auto backgrounds without asking
