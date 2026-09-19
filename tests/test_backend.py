"""The GUI half of the bridge: spawning, events, stderr, requests, Stop, and EOF."""

from __future__ import annotations

import os
import signal
import sys

import pytest

pytest.importorskip("gi")

from gi.repository import GLib

from minx.gtk import backend

# stands in for the bridge: same argv shape, same fds, scripted behavior
FAKE_BRIDGE = r"""
import json, os, signal, sys
sys.argv.pop(1)
requests, events = int(sys.argv[1]), int(sys.argv[2])
def emit(**event):
    os.write(events, (json.dumps(event) + "\n").encode())
emit(ev="hello", argv=sys.argv[3:], stdin=sys.stdin.read())
print("noise on stdout", flush=True)
sys.stderr.buffer.write(b"bad \xff byte\n")
sys.stderr.flush()
os.write(events, b"not json\n[1]\n")
with os.fdopen(requests, "rb") as stream:
    for line in stream:
        request = json.loads(line)
        if request.get("op") == "wait":
            emit(ev="waiting")
            signal.pause()
        emit(ev="echo", request=request)
emit(ev="bye")
sys.exit(int(sys.argv[3]))
"""


def run(monkeypatch, argv, on_event, boot=FAKE_BRIDGE):
    """Spawns the fake bridge and spins the main loop until it has exited."""
    monkeypatch.setattr(backend, "BOOT", boot)
    process = backend.Backend(sys.executable, argv)
    loop = GLib.MainLoop()
    seen: dict = {"events": [], "stderr": [], "code": None}

    def event(_process, data):
        seen["events"].append(data)
        on_event(process, data)

    def exited(_process, code):
        seen["code"] = code
        loop.quit()

    process.connect("event", event)
    process.connect("stderr", lambda _process, text: seen["stderr"].append(text))
    process.connect("exited", exited)
    process.start()
    assert process.running
    loop.run()
    return process, seen


def test_events_requests_stderr_and_exit(monkeypatch):
    def on_event(process, data):
        if data["ev"] == "hello":
            process.send("line", id=1, text="hi")
            process.close()

    process, seen = run(monkeypatch, ["7"], on_event)
    assert seen["events"] == [
        {"ev": "hello", "argv": ["7"], "stdin": ""},
        {"ev": "echo", "request": {"op": "line", "id": 1, "text": "hi"}},
        {"ev": "bye"},
    ]
    stderr = "".join(seen["stderr"])
    assert "noise on stdout" in stderr
    assert "bad " + chr(0xFFFD) + " byte" in stderr
    assert "[minx.gtk] unreadable event: not json" in stderr
    assert seen["code"] == 7
    assert not process.running
    process.send("line", id=2, text="after the end")
    process.interrupt()
    process.close()


def test_stop_interrupts_the_process_group(monkeypatch):
    def on_event(process, data):
        if data["ev"] == "hello":
            process.send("wait")
        elif data["ev"] == "waiting":
            process.interrupt()

    _process, seen = run(monkeypatch, ["0"], on_event)
    assert seen["code"] == -signal.SIGINT
    assert seen["events"][-1] == {"ev": "waiting"}


def test_a_missing_interpreter_raises_and_leaks_no_descriptor():
    before = sorted(os.listdir("/proc/self/fd"))
    with pytest.raises(OSError):
        backend.Backend("/nonexistent/python", []).start()
    assert sorted(os.listdir("/proc/self/fd")) == before


def test_the_real_bootstrap_runs_the_bridge_in_this_install(monkeypatch):
    # --help makes minx print its switches and exit, so the whole boot is
    # exercised (path fix, bridge import, hello, cli.main) without an API key
    _process, seen = run(monkeypatch, ["--help"], lambda _process, _data: None, boot=backend.BOOT)
    assert [event["ev"] for event in seen["events"]] == ["hello"]
    assert "--cli" in "".join(seen["stderr"])
    assert seen["code"] == 0
