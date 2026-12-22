"""Background jobs: detached runs and their logs, exit codes, stop, the processes a shell leaves behind, and check_job."""

import os
import signal
import subprocess
import sys
import time

from minx import ui
from minx.tools import builtin_tools, jobs


def _until(done, failure, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert done(), failure


def _wait(job):
    _until(lambda: job.exit_code is not None, "job did not finish in time")


def _gone(job):
    _until(lambda: not jobs.alive(job), "the job's processes did not end in time")


def _kill_group(job):
    # a failed test must not leave its processes running
    try:
        os.killpg(job.proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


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


def test_the_end_of_a_job_is_said_in_a_status_line(tmp_path, monkeypatch):
    # both windows refresh their jobs dialog on a status line, so an end said any other way would leave the job listed as running
    said = []
    monkeypatch.setattr(ui, "status", said.append)
    job = jobs.start(["exit 3"], tmp_path)
    _until(lambda: said, "the reaper said nothing in time")
    assert said == [f"job {job.id} finished (exit 3); /jobs {job.id} for the log"]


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
    try:
        assert jobs.stop(job) is True
        _wait(job)
        assert job.exit_code == 128 + int(signal.SIGTERM)  # as the shell reports it
        assert jobs.stop(job) is False
    finally:
        _kill_group(job)


def test_killing_a_group_that_already_ended_raises_nothing():
    proc = subprocess.Popen([sys.executable, "-c", ""], stdin=subprocess.DEVNULL, start_new_session=True)
    proc.wait()
    jobs.kill_group(proc)  # there is nothing left to signal


def test_a_job_runs_every_command_and_exits_with_the_first_failure(tmp_path, monkeypatch):
    # the foreground reports each command's own code; the job has one, and a later success must not hide a failure
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["exit 2", "echo done"], tmp_path)
    _wait(job)
    assert job.exit_code == 2
    assert "done" in jobs.read_log(job)


def test_the_first_of_several_failures_is_the_jobs_exit_code(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["true", "exit 3", "exit 4"], tmp_path)
    _wait(job)
    assert job.exit_code == 3


def test_a_job_whose_shell_left_processes_behind_stays_visible_and_stoppable(tmp_path, monkeypatch):
    # a trailing & ends the shell and leaves its child in the job's process group
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["sleep 30 &"], tmp_path)
    try:
        _wait(job)
        assert job.exit_code == 0
        assert jobs.alive(job)
        assert "processes still running" in jobs.describe(job)
        assert job in jobs.running()
        assert jobs.stop(job) is True
        _gone(job)
        assert "processes still running" not in jobs.describe(job)
        assert job not in jobs.running()
        assert jobs.stop(job) is False
    finally:
        _kill_group(job)


def test_a_finished_job_with_nothing_left_is_not_alive(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["echo hi"], tmp_path)
    _wait(job)
    assert not jobs.alive(job)
    assert "processes still running" not in jobs.describe(job)
    assert jobs.stop(job) is False


def test_stop_answers_false_when_the_group_cannot_be_signalled(tmp_path, monkeypatch):
    # macOS raises PermissionError for a group whose only member is an exited, unreaped process
    monkeypatch.setattr(ui, "status", lambda msg: None)

    def denied(*args):
        raise PermissionError

    job = jobs.start(["sleep 60"], tmp_path)
    try:
        with monkeypatch.context() as patched:
            patched.setattr(jobs.os, "killpg", denied)
            assert jobs.stop(job) is False
    finally:
        _kill_group(job)
        _wait(job)


def test_a_finished_jobs_number_held_by_another_program_is_never_signalled(tmp_path, monkeypatch):
    # the number is free for any new process once the shell is reaped, and its group is not the job's to end
    from types import SimpleNamespace

    import pytest

    def denied(*args):
        raise PermissionError

    def finished_job():
        return jobs.Job(
            id=1, commands=[], log_path=tmp_path / "job-1.log", proc=SimpleNamespace(pid=os.getpid()),
            started=0.0, finished=1.0, exit_code=0,
        )

    monkeypatch.setattr(jobs.os, "killpg", lambda *args: pytest.fail("signalled a group that is not the job's"))
    ours = finished_job()
    assert not jobs.alive(ours)  # a process of ours holds the number
    assert jobs.stop(ours) is False
    monkeypatch.setattr(jobs.os, "kill", denied)
    theirs = finished_job()
    assert not jobs.alive(theirs)  # a process of another user's does
    assert jobs.stop(theirs) is False


def test_a_job_seen_with_nothing_left_never_answers_for_a_later_group_of_its_number(tmp_path, monkeypatch):
    # process numbers are reused, so a group that later forms under the shell's old number is another program's
    import pytest

    monkeypatch.setattr(ui, "status", lambda msg: None)
    job = jobs.start(["echo hi"], tmp_path)
    _wait(job)
    assert not jobs.alive(job)

    def gone(*args):
        raise ProcessLookupError

    def probe_finds_a_group(pid, sig):
        if sig:
            pytest.fail("signalled a group that is not the job's")

    monkeypatch.setattr(jobs.os, "kill", gone)  # no process holds the number, yet a group of that number answers
    monkeypatch.setattr(jobs.os, "killpg", probe_finds_a_group)
    assert not jobs.alive(job)
    assert "processes still running" not in jobs.describe(job)
    assert jobs.stop(job) is False


def test_a_group_left_with_only_a_zombie_is_not_alive(tmp_path, monkeypatch):
    # macOS probes a group whose only member is an exited, unreaped process with PermissionError, not ProcessLookupError
    from types import SimpleNamespace

    def gone(*args):
        raise ProcessLookupError

    def denied(*args):
        raise PermissionError

    monkeypatch.setattr(jobs.os, "kill", gone)  # no process holds the shell's number
    monkeypatch.setattr(jobs.os, "killpg", denied)
    job = jobs.Job(
        id=1, commands=[], log_path=tmp_path / "job-1.log", proc=SimpleNamespace(pid=os.getpid()),
        started=0.0, finished=1.0, exit_code=0,
    )
    assert not jobs.alive(job)
    assert jobs.stop(job) is False


def test_check_job_is_the_jobs_modules_own_tool():
    assert jobs.TOOL["name"] == "check_job"
    assert builtin_tools._HANDLERS["check_job"] is jobs.run
    assert "check_job" not in [d["name"] for d in builtin_tools.FUNCTION_DEFINITIONS]
    assert "answered a shell approval" not in jobs.TOOL["description"]  # --auto backgrounds without asking
    assert "first failing" in jobs.TOOL["description"]  # the exit code it reports with several commands
