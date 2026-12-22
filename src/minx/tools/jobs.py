"""Background shell jobs: detached shell calls logged under out_dir/jobs/, reaped by a thread that announces the end."""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from minx import ui
from minx.core import content


@dataclass
class Job:
    id: int
    commands: list[str]
    log_path: Path
    proc: subprocess.Popen
    started: float
    finished: float | None = None
    exit_code: int | None = None  # None while running
    group_gone: bool = False  # set once the reaped shell's group is seen empty; its number is then free for another program


_jobs: dict[int, Job] = {}
_next_id = 1
_lock = threading.Lock()


def shell_status(returncode: int) -> int:
    """A returncode as the shell reports it: a death by signal N is 128+N, never Popen's -N."""
    return 128 - returncode if returncode < 0 else returncode


def kill_group(proc: subprocess.Popen) -> None:
    """Ends a child started in a session of its own, with everything it started there, and reaps it."""
    try:
        # its own session made it a group leader, so the pid names the group even after the leader was reaped
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


def start(commands: list[str], out_dir: Path) -> Job:
    """Launches the commands in order as one detached job, each in its own shell as the foreground runs them."""
    global _next_id
    # every command runs, and the job exits with the first failing command's status, as the foreground reports each one's own
    script = "\n".join([
        "code=0",
        *(f'/bin/sh -c {shlex.quote(command)}; status=$?; [ "$code" -ne 0 ] || code=$status' for command in commands),
        'exit "$code"',
    ])
    jobs_dir = out_dir / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    with _lock:
        job_id = _next_id
        _next_id += 1
    # job numbers restart in every session and the day's folder is shared, so an earlier session's log keeps its name; owner-only, since a log holds whatever its commands printed
    log_path, fd = content.claim(jobs_dir / f"job-{job_id}.log", content.PRIVATE_FILE)
    log = os.fdopen(fd, "wb")
    try:
        proc = subprocess.Popen(
            script,
            shell=True,
            stdin=subprocess.DEVNULL,  # detached from the terminal, so it can never read the user's keystrokes
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # detached: REPL Ctrl+C and minx exit leave it running
            cwd=out_dir,  # whatever the job downloads or writes lands in the output folder
        )
    except BaseException:  # a spawn that never happened leaves no log behind
        log.close()
        log_path.unlink(missing_ok=True)
        raise
    job = Job(id=job_id, commands=commands, log_path=log_path, proc=proc, started=time.monotonic())
    with _lock:
        _jobs[job_id] = job
    threading.Thread(target=_reap, args=(job, log), daemon=True).start()
    return job


def _reap(job: Job, log) -> None:
    code = shell_status(job.proc.wait())
    log.close()
    job.group_gone = not _group_lives(job.proc.pid)
    # finished lands before exit_code, and describe() reads exit_code first, so it never sees a code without its end time
    job.finished, job.exit_code = time.monotonic(), code
    ui.status(f"job {job.id} finished (exit {code}); /jobs {job.id} for the log")


def _group_lives(pid: int) -> bool:
    """Whether the process group a reaped shell led still has a member to signal."""
    # a process holding the reaped shell's number is another program's, and so is its group
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        pass
    except PermissionError:
        return False
    else:
        return False
    try:
        os.killpg(pid, 0)
    except (ProcessLookupError, PermissionError):  # macOS answers PermissionError for a group left with only a zombie
        return False
    return True


def alive(job: Job) -> bool:
    """Whether a process of the job is left to signal: its shell, or what the shell left behind in its process group."""
    if job.exit_code is None:
        return True
    if not job.group_gone:
        job.group_gone = not _group_lives(job.proc.pid)  # asked until the group is seen empty, never after
    return not job.group_gone


def stop(job: Job) -> bool:
    """Sends SIGTERM to the job's whole process group; False when nothing of it is left."""
    if not alive(job):
        return False
    try:
        os.killpg(job.proc.pid, signal.SIGTERM)  # its own session, so the group id is its pid
    except (ProcessLookupError, PermissionError):
        return False
    return True


def get(job_id: int) -> Job | None:
    return _jobs.get(job_id)


def listing() -> list[Job]:
    return [_jobs[k] for k in sorted(_jobs)]


def running() -> list[Job]:
    return [j for j in listing() if alive(j)]


def describe(job: Job) -> str:
    code = job.exit_code
    status = "running" if code is None else f"exit {code}"
    elapsed = (job.finished or time.monotonic()) - job.started
    left = ", processes still running" if code is not None and alive(job) else ""
    return f"{status}, {elapsed:.0f}s{left}"


def read_log(job: Job) -> str:
    """The job's whole log; a caller that wants less says so itself, as check_job does with max_output_length."""
    try:
        with job.log_path.open("rb") as fh:
            return fh.read().decode("utf-8", errors="replace")
    except FileNotFoundError:  # deleted by hand since the job made it
        return ""


TOOL: dict = {
    "type": "function",
    "name": "check_job",
    "description": (
        "Status and output of a background shell job, one a shell call was sent to "
        "the background as. Returns whether it is still running, its exit code (the "
        "first failing command's when several ran), and the log."
    ),
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {
            "job_id": {"type": "integer", "description": "The job number."},
            "max_output_length": {
                "type": ["integer", "null"],
                "description": "Return only the last N characters of the log; null returns all of it.",
            },
        },
        "required": ["job_id", "max_output_length"],
        "additionalProperties": False,
    },
}


def run(args: dict) -> str:
    job = get(args["job_id"])
    if job is None:
        return f"error: no job {args['job_id']}"
    log = read_log(job)
    cap = args.get("max_output_length")  # the model's own bound, the only one there is
    note = ""
    if cap is not None:
        if cap <= 0:  # cap 0 means none, not log[-0:]==all
            note = f"\n[max_output_length={cap} suppressed {len(log):,} characters]"
            log = ""
        elif len(log) > cap:
            note = f"\n[showing the last {cap:,} of {len(log):,} characters]"
            log = log[-cap:]
    body = log or ("" if note else "(no output yet)")
    return (
        f"job {job.id}: {describe(job)}\n"
        f"commands: {'; '.join(job.commands)}\n"
        f"output:{note}\n{body}"
    )
