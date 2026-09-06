"""Background shell jobs: shell calls the user chose to background at the
approval gate. The job detaches (own session, survives minx exit), its output
spools to a log under out_dir/jobs/, and a reaper thread announces completion.
The model reads results via the check_job tool; the user via /jobs."""

from __future__ import annotations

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


_jobs: dict[int, Job] = {}
_next_id = 1
_lock = threading.Lock()


def start(commands: list[str], out_dir: Path) -> Job:
    """Launches the commands sequentially as one detached job."""
    global _next_id
    jobs_dir = out_dir / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    with _lock:
        job_id = _next_id
        _next_id += 1
    log_path = jobs_dir / f"job-{job_id}.log"
    log = log_path.open("wb")
    try:
        proc = subprocess.Popen(
            "\n".join(commands),
            shell=True,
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
    code = job.proc.wait()
    log.close()
    # one statement: describe() reads exit_code for status and finished for
    # elapsed, and must never see one set without the other
    job.finished, job.exit_code = time.monotonic(), code
    ui.status(f"job {job.id} finished (exit {code}); /jobs {job.id} for the log")


def get(job_id: int) -> Job | None:
    return _jobs.get(job_id)


def listing() -> list[Job]:
    return [_jobs[k] for k in sorted(_jobs)]


def running() -> list[Job]:
    return [j for j in listing() if j.exit_code is None]


def describe(job: Job) -> str:
    status = "running" if job.exit_code is None else f"exit {job.exit_code}"
    elapsed = (job.finished or time.monotonic()) - job.started
    return f"{status}, {elapsed:.0f}s"


def read_log(job: Job) -> str:
    """The job's log, whole. Callers that want less say so themselves: the
    model through check_job's max_output_length, the user by reading their own
    file. Neither is served by this deciding a limit on their behalf."""
    try:
        with job.log_path.open("rb") as fh:
            return fh.read().decode("utf-8", errors="replace")
    except FileNotFoundError:  # the reaper may not have created it yet
        return ""
