"""Background job registry and check_job tests."""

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
    # The log is opened before Popen; a spawn that raises must not leave a file
    # behind that no registry entry will ever point at.
    import pytest

    def boom(*args, **kwargs):
        raise OSError("cannot spawn")

    monkeypatch.setattr(jobs.subprocess, "Popen", boom)
    with pytest.raises(OSError):
        jobs.start(["true"], tmp_path)
    assert list((tmp_path / "jobs").glob("*.log")) == []


def test_check_job_says_when_it_truncated(tmp_path, monkeypatch):
    # Slicing the tail also cuts read_log's own truncation banner, so the model
    # would see a shortened log with nothing marking it as shortened.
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
    # No cap of its own: check_job applies the model's max_output_length and
    # /jobs shows the user their own file, so one here would only hide output.
    from types import SimpleNamespace

    log = tmp_path / "big.log"
    body = "HEAD" + "x" * 100_000 + "TAIL"
    log.write_text(body)
    assert jobs.read_log(SimpleNamespace(log_path=log)) == body


def test_read_log_of_a_missing_file_is_empty(tmp_path):
    from types import SimpleNamespace

    assert jobs.read_log(SimpleNamespace(log_path=tmp_path / "gone.log")) == ""
