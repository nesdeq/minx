"""Background shell jobs: detached shell calls logged under out_dir/jobs/, reaped by a thread that announces the end."""

from __future__ import annotations

import os
import shlex
import signal
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from minx import ui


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

# rw for the owner alone: a job log holds whatever its commands printed
_LOG_MODE = stat.S_IRUSR | stat.S_IWUSR


def shell_status(returncode: int) -> int:
    """A returncode as the shell reports it: a death by signal N is 128+N, never Popen's -N."""
    return 128 - returncode if returncode < 0 else returncode


def _new_log(jobs_dir: Path, job_id: int) -> tuple[Path, int]:
    """Creates this job's log exclusively, under the first name no earlier session's job holds."""
    n = 1
    while True:
        path = jobs_dir / (f"job-{job_id}.log" if n == 1 else f"job-{job_id}-{n}.log")
        try:
            return path, os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _LOG_MODE)
        except FileExistsError:
            n += 1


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
    log_path, fd = _new_log(jobs_dir, job_id)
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
    except FileNotFoundError:  # the reaper may not have created it yet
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
