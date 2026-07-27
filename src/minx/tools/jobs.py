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

# bounds one log read; the tail is where a job's status and errors live
LOG_TAIL_BYTES = 2_000_000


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
    """The job's log, capped to its tail so a runaway job cannot balloon a
    /jobs view or a check_job tool result."""
    if not job.log_path.exists():
        return ""
    size = job.log_path.stat().st_size
    with job.log_path.open("rb") as fh:
        if size <= LOG_TAIL_BYTES:
            return fh.read().decode("utf-8", errors="replace")
        fh.seek(size - LOG_TAIL_BYTES)
        tail = fh.read().decode("utf-8", errors="replace")
    return f"[log truncated to the last {LOG_TAIL_BYTES:,} bytes]\n" + tail
