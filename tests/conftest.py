"""Test isolation: every test leaves the module singletons as it found them, and mem0 never writes into the real home."""

import copy
import threading

import pytest

from minx import memory, ui
from minx.tools import builtin_tools, jobs, usertools

_BINDINGS = (
    (memory, "_backend"),
    (memory, "_digest_listener"),
    (memory, "_last_digest"),
    (ui, "_line_start"),
    (ui, "_dirty"),
    (ui, "_prompt"),
    (usertools, "_dir"),
    (usertools, "_held"),
    (builtin_tools, "_workdir"),
    (jobs, "_next_id"),
)
_CONTAINERS = (
    (memory, "_writes"),
    (ui, "_held"),
    (usertools, "_registry"),
    (jobs, "_jobs"),
)


@pytest.fixture(scope="session", autouse=True)
def _mem0_home(tmp_path_factory):
    """mem0 writes its config under MEM0_DIR the moment it is imported; tests keep that out of the real home."""
    patch = pytest.MonkeyPatch()
    patch.setenv("MEM0_DIR", str(tmp_path_factory.mktemp("mem0")))
    yield
    patch.undo()


@pytest.fixture
def drain():
    """Waits for every background memory write queued so far, which lands after the call that queued it returns."""

    def wait() -> None:
        for thread in list(memory._writes):
            thread.join()

    return wait


@pytest.fixture(autouse=True)
def _isolated_singletons(monkeypatch):
    """Rebinds each singleton so teardown restores it, hands containers over as copies so in-place edits stay local, starts color off, and lets no job's reaper outlive its test."""
    for module, name in _BINDINGS:
        monkeypatch.setattr(module, name, getattr(module, name))
    for module, name in _CONTAINERS:
        monkeypatch.setattr(module, name, copy.copy(getattr(module, name)))
    # ui reads the terminal at import, so pytest -s on a tty would otherwise paint every line; a test wanting color sets it
    monkeypatch.setattr(ui, "_color", False)
    yield
    # a reaper's last act is a status line, which the next test would take for its own job's
    for thread in threading.enumerate():
        if thread.name.endswith(f"({jobs._reap.__name__})"):
            thread.join()
