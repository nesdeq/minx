"""The bridge protocol's contract: every event minx emits but a program's own is one both windows read, and neither reads one it never sends."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from minx import bridge, commands, settings, ui
from minx.core import conversation, engine
from minx.tools import jobs

ROOT = Path(__file__).resolve().parent.parent
BRIDGE = ROOT / "src" / "minx" / "bridge.py"
GTK = ROOT / "src" / "minx" / "gtk"
SWIFT_PROTOCOL = ROOT / "macos" / "Sources" / "MinxKit" / "Protocol.swift"
SWIFT_SETTINGS = ROOT / "macos" / "Sources" / "Minx" / "SettingsPanel.swift"
SWIFT_COMMANDS = ROOT / "macos" / "Sources" / "MinxKit" / "Commands.swift"
SWIFT_DIALOGS = ROOT / "macos" / "Sources" / "Minx" / "Dialogs.swift"
# what the GTK window calls the snapshot, the hello and the hello's vocabularies it reads a field of
STATE_NAMES = {"s", "state", "self.state", "self._state", "window.state", "self._window.state"}
HELLO_NAMES = {"hello", "self.hello", "window.hello", "self._window.hello"}
VOCAB_NAMES = {"vocab"}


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
    assert set(bridge.MACHINE_EVENTS) <= emitted()  # a name the bridge no longer sends would hide a window's gap


def window_events() -> set[str]:
    """The events a window is sent and must read: all but the ones only a program reads."""
    return emitted() - set(bridge.MACHINE_EVENTS)


def test_the_gtk_window_handles_exactly_the_events_minx_emits():
    pytest.importorskip("gi")
    try:
        # app pins the GTK versions first, as a launch does; no display is needed
        from minx.gtk import app, window
    except (ImportError, ValueError) as exc:
        pytest.skip(f"the GTK window cannot load here: {exc}")
    assert app.MainWindow is window.MainWindow
    handled = {name.removeprefix("_ev_") for name in vars(window.MainWindow) if name.startswith("_ev_")}
    assert handled == window_events()


def test_the_macos_window_decodes_exactly_the_events_minx_emits():
    source = SWIFT_PROTOCOL.read_text(encoding="utf-8")
    decoder = source[source.index("public init?(line: Data)"):source.index("public enum Request")]
    assert set(re.findall(r'case "([a-z_]+)":', decoder)) == window_events()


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
    hello_keys = set(read.findall(hello))
    assert {"vocab", "tool_notes"} <= hello_keys  # the pattern sees the decoder
    assert hello_keys <= set(bridge.hello())
    state_keys = set(read.findall(state))
    assert {"model", "usage", "jobs", "running"} <= state_keys  # the pattern sees the decoders
    assert state_keys <= keys(live_snapshot(monkeypatch))
    vocab = set(re.findall(r'hello\.values\("([a-z_]+)"\)', SWIFT_SETTINGS.read_text(encoding="utf-8")))
    assert vocab and vocab <= set(bridge.hello()["vocab"])


def _is_get(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" and bool(node.args)


def _loop_values(parents: dict, node: ast.AST, name: str) -> list[str]:
    """The strings a name takes in the nearest for loop around node that binds it from a literal tuple."""
    current = node
    while current in parents:
        current = parents[current]
        if not isinstance(current, ast.For) or not isinstance(current.iter, (ast.Tuple, ast.List)):
            continue
        targets = current.target.elts if isinstance(current.target, ast.Tuple) else [current.target]
        names = [target.id if isinstance(target, ast.Name) else None for target in targets]
        if name in names:
            index = names.index(name)
            elements = [item.elts[index] if isinstance(item, ast.Tuple) else item for item in current.iter.elts]
            return [e.value for e in elements if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


def _keys(parents: dict, arg: ast.AST, where: str) -> list[str]:
    """The keys a .get argument can be: a literal, a loop variable bound from literals, or an f-string prefixing one."""
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return [arg.value]
    values: list[str] = []
    if isinstance(arg, ast.Name):
        values = _loop_values(parents, arg, arg.id)
    elif (isinstance(arg, ast.JoinedStr) and len(arg.values) == 2 and isinstance(arg.values[0], ast.Constant)
          and isinstance(arg.values[1], ast.FormattedValue) and isinstance(arg.values[1].value, ast.Name)):
        values = [arg.values[0].value + value for value in _loop_values(parents, arg, arg.values[1].value.id)]
    assert values, f"{where}: this test cannot tell which key {ast.unparse(arg)} reads, so it cannot check it"
    return values


def gtk_reads(receivers: set[str]) -> set[tuple[tuple[str, ...], str]]:
    """(path, key) for every .get the GTK window makes on one of receivers; a .get on such a .get's answer reads below its key."""
    reads = set()
    for path in GTK.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not _is_get(node):
                continue
            where, receiver = f"{path.name}:{node.lineno}", node.func.value
            if ast.unparse(receiver) in receivers:
                reads |= {((), key) for key in _keys(parents, node.args[0], where)}
            elif _is_get(receiver) and ast.unparse(receiver.func.value) in receivers:
                for outer in _keys(parents, receiver.args[0], where):
                    reads |= {((outer,), key) for key in _keys(parents, node.args[0], where)}
    return reads


def unsent(reads: set[tuple[tuple[str, ...], str]], sent: dict) -> set[tuple[tuple[str, ...], str]]:
    missing = set()
    for path, key in reads:
        level = sent
        for part in path:
            level = level.get(part) if isinstance(level, dict) else None
        if not isinstance(level, dict) or key not in level:
            missing.add((path, key))
    return missing


def test_the_gtk_window_reads_only_vocabularies_the_bridge_sends():
    read = gtk_reads(VOCAB_NAMES)
    assert {((), "effort"), ((), "tool_keys"), ((), "mcp_approval"), ((), "image_size")} <= read  # the walk sees the reads
    assert unsent(read, bridge.hello()["vocab"]) == set()


def test_the_gtk_window_reads_only_hello_fields_the_bridge_sends():
    read = gtk_reads(HELLO_NAMES)
    assert {((), "vocab"), ((), "tool_notes"), ((), "default_instructions"), ((), "minx_version")} <= read
    assert unsent(read, bridge.hello()) == set()


def test_the_gtk_window_reads_only_fields_the_bridge_sends(monkeypatch):
    read = gtk_reads(STATE_NAMES)
    # literal reads, loop-variable reads and reads nested under a field, each seen by the walk
    assert {((), "model"), ((), "jobs"), ((), "top_p"), (("image",), "output_format"), (("usage",), "summary")} <= read
    assert unsent(read, live_snapshot(monkeypatch)) == set()


def _bridge_function(name: str) -> ast.FunctionDef:
    tree = ast.parse(BRIDGE.read_text(encoding="utf-8"))
    return next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)


def test_both_windows_ask_exactly_the_queries_the_bridge_answers():
    answered = {
        node.comparators[0].value for node in ast.walk(_bridge_function("answer_query"))
        if isinstance(node, ast.Compare) and ast.unparse(node.left) == "name"
        and isinstance(node.comparators[0], ast.Constant)
    }
    asked_gtk = {
        node.args[0].value for path in GTK.glob("*.py") for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "query"
        and node.args and isinstance(node.args[0], ast.Constant)
    }
    asked_swift = set(re.findall(r'session\.query\("([a-z_]+)"', SWIFT_DIALOGS.read_text(encoding="utf-8")))
    assert answered == {"memory_list", "memory_search", "memory_digest", "jobs", "job_log"}  # the walk sees the dispatch
    assert asked_gtk == answered
    assert asked_swift == answered


def gtk_command_lines() -> set[str]:
    """Each command the GTK window sends, as text up to its first argument, loop-variable keys resolved from their tuples."""
    lines = set()
    for path in GTK.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.match(r"/[a-z]", node.value):
                lines.add(node.value)
            elif (isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant)
                  and isinstance(node.values[0].value, str) and re.match(r"/(set|image) $", node.values[0].value)
                  and len(node.values) > 1 and isinstance(node.values[1], ast.FormattedValue)
                  and isinstance(node.values[1].value, ast.Name)):
                head = node.values[0].value
                lines |= {head + key for key in _loop_values(parents, node, node.values[1].value.id)}
            elif (isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant)
                  and isinstance(node.values[0].value, str) and re.match(r"/[a-z]", node.values[0].value)):
                lines.add(node.values[0].value)
    return {line for line in lines if re.match(r"/[a-z][a-z-]*( |$)", line)}


def swift_command_lines() -> set[str]:
    """Each command line Commands.swift spells, and the /set and /image keys the sidebar hands it."""
    spelled = set(re.findall(r'"(/[a-z][a-z-]*(?: [a-z_]+)?)', SWIFT_COMMANDS.read_text(encoding="utf-8")))
    sidebar = SWIFT_SETTINGS.read_text(encoding="utf-8")
    keyed = {f"/{verb} {key}" for verb, key in re.findall(r'Command\.(set|image)\("([a-z_]+)"', sidebar)}
    return spelled | keyed


def _verbs_minx_answers() -> set[str]:
    added = {
        node.slice.value for node in ast.walk(_bridge_function("bind"))
        if isinstance(node, ast.Subscript) and ast.unparse(node.value) == "commands._COMMANDS"
        and isinstance(node.slice, ast.Constant)
    }
    return set(commands._COMMANDS) | added


def _refusals(monkeypatch, handler, arg: str) -> list[str]:
    """The warnings a /set or /image handler gives for arg, run against throwaway settings."""
    said: list[str] = []
    monkeypatch.setattr(ui, "warn", said.append)
    monkeypatch.setattr(ui, "status", lambda _text: None)
    handler(SimpleNamespace(settings=settings.Settings(), saved=None, client=None), arg)
    return said


@pytest.mark.parametrize("source", ["gtk", "swift"])
def test_every_command_a_window_sends_is_one_minx_takes(monkeypatch, source):
    # a renamed verb or /set or /image key would leave a sidebar control answering with a usage warning, every other test green
    lines = gtk_command_lines() if source == "gtk" else swift_command_lines()
    assert {"/set temperature", "/image size", "/memory forget", "/jobs stop"} <= {
        " ".join(line.split()[:2]) for line in lines
    }  # the scrape sees the commands
    verbs = _verbs_minx_answers()
    for line in lines:
        verb, _, rest = line[1:].partition(" ")
        assert verb in verbs, line
        key = rest.split()[0] if rest.split() else ""
        if verb == "set" and key and key != "reset":
            assert not [w for w in _refusals(monkeypatch, commands._set, f"{key} off") if w.startswith("unknown key")], line
        if verb == "image" and key:
            assert not [w for w in _refusals(monkeypatch, commands._image, f"{key} default") if w.startswith("unknown image key")], line


def test_the_hello_describes_every_tool_group():
    # a group added to TOOL_KEYS without its note would show a blank subtitle in both windows, which read the hello's
    assert list(bridge.hello()["tool_notes"]) == list(settings.TOOL_KEYS)
    assert all(note.strip() for note in settings.TOOL_NOTES.values())
