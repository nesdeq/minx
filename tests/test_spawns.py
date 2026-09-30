"""Every process minx starts has its standard streams chosen: none reads the user's terminal or writes past minx's own output."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parent.parent / "src" / "minx"
SPAWNS = {"Popen", "run", "call", "check_call", "check_output"}
# os functions that start a process with the caller's streams, which minx never uses
UNSTREAMED = {"system", "popen", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe"}


def calls() -> list[tuple[Path, ast.Call]]:
    """Every call of a name's attribute in minx's source, module.function style."""
    return [
        (path, node)
        for path in sorted(SOURCE.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
    ]


def spawns() -> list[tuple[Path, ast.Call]]:
    return [(path, call) for path, call in calls() if call.func.value.id == "subprocess" and call.func.attr in SPAWNS]


def test_the_spawns_found_are_every_one_minx_has():
    # a new spawn site fails here first, so it gets the stream check below by name
    assert {path.relative_to(SOURCE).as_posix() for path, _ in spawns()} == {
        "gtk/backend.py", "tools/builtin_tools.py", "tools/executors.py", "tools/jobs.py", "tools/usertools.py",
    }


@pytest.mark.parametrize(("path", "call"), spawns(), ids=lambda value: str(getattr(value, "lineno", value)))
def test_every_spawn_chooses_its_standard_streams(path, call):
    named = {keyword.arg for keyword in call.keywords}
    where = f"{path.relative_to(SOURCE)}:{call.lineno}"
    # input= is a pipe too: run() opens stdin as one to write it
    assert named & {"stdin", "input"}, f"{where} would read the terminal minx reads its input from"
    assert "capture_output" in named or {"stdout", "stderr"} <= named, f"{where} would write around minx's output"


def test_nothing_starts_a_process_on_the_callers_streams():
    unstreamed = [
        f"{path.relative_to(SOURCE)}:{call.lineno}"
        for path, call in calls()
        if call.func.value.id == "os" and call.func.attr in UNSTREAMED
    ]
    assert unstreamed == []
