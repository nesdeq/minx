"""The bridge protocol's contract: every event minx emits is one both windows read, and neither reads one it never sends."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from minx import bridge, settings
from minx.core import conversation, engine
from minx.tools import jobs

ROOT = Path(__file__).resolve().parent.parent
BRIDGE = ROOT / "src" / "minx" / "bridge.py"
GTK = ROOT / "src" / "minx" / "gtk"
SWIFT_PROTOCOL = ROOT / "macos" / "Sources" / "MinxKit" / "Protocol.swift"
SWIFT_SETTINGS = ROOT / "macos" / "Sources" / "Minx" / "SettingsPanel.swift"
# what the GTK window calls the snapshot it reads a field of
STATE_NAMES = {"s", "state", "self.state", "self._state", "window.state", "self._window.state"}


def emitted() -> set[str]:
    """Every event name bridge.py hands to emit, each one a literal so it can be read off the source."""
    names = set()
    for node in ast.walk(ast.parse(BRIDGE.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "emit":
            first = node.args[0] if node.args else None
            assert isinstance(first, ast.Constant) and isinstance(first.value, str), f"line {node.lineno}"
            names.add(first.value)
    return names


def test_the_bridge_emits_the_protocol_events():
    assert {"hello", "idle", "busy", "out", "delta", "confirm", "result"} <= emitted()


def test_the_gtk_window_handles_exactly_the_events_minx_emits():
    pytest.importorskip("gi")
    try:
        # app pins the GTK versions first, as a launch does; no display is needed
        from minx.gtk import app, window
    except (ImportError, ValueError) as exc:
        pytest.skip(f"the GTK window cannot load here: {exc}")
    assert app.MainWindow is window.MainWindow
    handled = {name.removeprefix("_ev_") for name in vars(window.MainWindow) if name.startswith("_ev_")}
    assert handled == emitted()


def test_the_macos_window_decodes_exactly_the_events_minx_emits():
    source = SWIFT_PROTOCOL.read_text(encoding="utf-8")
    decoder = source[source.index("public init?(line: Data)"):source.index("public enum Request")]
    assert set(re.findall(r'case "([a-z_]+)":', decoder)) == emitted()


def live_snapshot(monkeypatch) -> dict:
    """The bridge's snapshot of a session with an MCP server and a job, so every list shows its items' keys."""
    job = jobs.Job(id=1, commands=["sleep 1"], log_path=Path("/logs/job-1.log"), proc=None, started=0.0)
    monkeypatch.setattr(jobs, "listing", lambda: [job])
    session = bridge.Session(None)
    session.repl = engine.Repl(
        client=None,
        settings=settings.Settings(mcp_servers=[settings.McpServer(label="docs", url="https://d")]),
        state=conversation.StatelessState(),
        usage=conversation.SessionUsage(),
    )
    return json.loads(json.dumps(session.snapshot()))


def keys(value: object) -> set[str]:
    """Every key anywhere in a JSON value, through nested objects and list items."""
    if isinstance(value, dict):
        return set(value).union(*(keys(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(keys(item) for item in value))
    return set()


def test_the_macos_window_reads_only_fields_the_bridge_sends(monkeypatch):
    source = SWIFT_PROTOCOL.read_text(encoding="utf-8")
    hello = source[source.index("public struct Hello"):source.index("public struct ImageSettings")]
    state = source[source.index("public struct ImageSettings"):source.index("public struct Citation")]
    read = re.compile(r'value\??\["([a-z_]+)"\]')
    assert set(read.findall(hello)) <= set(bridge.hello())
    state_keys = set(read.findall(state))
    assert {"model", "usage", "jobs", "running"} <= state_keys  # the pattern sees the decoders
    assert state_keys <= keys(live_snapshot(monkeypatch))
    vocab = set(re.findall(r'hello\.values\("([a-z_]+)"\)', SWIFT_SETTINGS.read_text(encoding="utf-8")))
    assert vocab and vocab <= set(bridge.hello()["vocab"])


def test_the_gtk_window_reads_only_fields_the_bridge_sends(monkeypatch):
    read = set()
    for path in GTK.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                    and ast.unparse(node.func.value) in STATE_NAMES and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                read.add(node.args[0].value)
    assert {"model", "jobs", "attachments", "usage"} <= read  # the walk sees the reads
    assert read <= set(live_snapshot(monkeypatch))
