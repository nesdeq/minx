"""minx --bridge end to end: a program on stdin and stdout, client tools answered and interrupted, typed events, and nothing stray on the event stream."""

from __future__ import annotations

import base64
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from minx.memory.backends import EMBEDDING_MODEL, LLM_CONFIG
from minx.tools import executors

TESTS = Path(__file__).resolve().parent
# run isolated like the windows' own launch; the tests folder rides argv so the child imports its helper
CHILD = "import sys; sys.path.insert(0, sys.argv.pop(1)); from bridge_child import main; main()"
# the bound test_jobs.py's waits use; every step here answers in milliseconds
WAIT_SECONDS = 5.0
PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n").decode()

_NO_ARGS = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
CLIENT_TOOLS = [
    {
        "type": "function", "name": "perform", "description": "Move the body.", "strict": True, "terminal": True,
        "parameters": {"type": "object", "properties": {"move": {"type": "string"}}, "required": ["move"],
                       "additionalProperties": False},
    },
    {"type": "function", "name": "look", "description": "See the room.", "strict": True, "ephemeral": True,
     "parameters": _NO_ARGS},
]


def _call(name: str, call_id: str, arguments: dict) -> dict:
    return {"type": "function_call", "id": f"fc_{call_id}", "call_id": call_id, "name": name,
            "arguments": json.dumps(arguments)}


def _message(text: str) -> dict:
    return {"type": "message", "id": f"msg_{text}", "role": "assistant", "content": [{"type": "output_text", "text": text}]}


SCRIPT = [
    {"output": [_message("On it."), _call("perform", "p1", {"move": "wave"})], "usage": [1_000, 50]},
    {"output": [_call("get_local_time", "t1", {"timezone": "UTC"}), _call("look", "l1", {})]},  # no usage block
    {"output": [_message("A cat.")], "usage": [1_200, 20]},
    {"output": [_message("Still a cat.")], "usage": [1_300, 10]},
    {"output": [_call("perform", "p4", {"move": "slow"})], "usage": [1_400, 10]},
    {"output": [_message("Hmm")], "block": True},
    {"output": [_message("Hi.")], "usage": [1_500, 10]},
]


class Client:
    """The program's side: writes requests to minx's stdin and reads its events off stdout as they come."""

    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc = proc
        self.seen: list[dict] = []
        self.stray: list[bytes] = []
        self._events: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            try:
                self._events.put(json.loads(raw))
            except ValueError:
                self.stray.append(raw)

    def send(self, op: str, **fields) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps({"op": op, **fields}) + "\n").encode())
        self.proc.stdin.flush()

    def expect(self, ev: str, **fields) -> dict:
        """The next event of that name whose fields match, every event on the way kept in seen."""
        while True:
            try:
                event = self._events.get(timeout=WAIT_SECONDS)
            except queue.Empty:
                pytest.fail(f"no {ev} {fields} within {WAIT_SECONDS}s; seen {self.seen[-5:]}")
            self.seen.append(event)
            if event["ev"] == ev and all(event.get(key) == value for key, value in fields.items()):
                return event

    def of(self, ev: str) -> list[dict]:
        return [event for event in self.seen if event["ev"] == ev]


def _requests(record: Path) -> list[dict]:
    return [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]


def _outputs(request: dict) -> dict:
    return {item["call_id"]: item["output"] for item in request["input"] if item.get("type") == "function_call_output"}


def test_a_program_drives_minx_over_stdin_and_stdout(tmp_path):
    script, record = tmp_path / "script.json", tmp_path / "requests.jsonl"
    script.write_text(json.dumps(SCRIPT), encoding="utf-8")
    argv = [
        "--bridge", "--memory-dir", str(tmp_path / "memory"), "--stall-notice", "0", "--no-usertools",
        "--system", "Be brief.", "--memory-instructions", " Keep names only.",
        "--tool", "python=off", "--tool", "shell=off", "--tool", "apply_patch=off",
        "--function", "read_file=off", "--function", "list_dir=off", "--function", "calc=off",
        "--client-tools", json.dumps(CLIENT_TOOLS),
    ]
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", CHILD, str(TESTS), str(script), str(record), *argv],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={**os.environ, "HOME": str(tmp_path / "home")},
    )
    client = Client(proc)
    try:
        assert client.expect("hello")["minx_version"]
        assert client.expect("idle", id=None)["state"]["usage"]["cost"] == 0.0

        # a terminal client tool: its output ends the turn, and no second request answers it
        client.send("line", id=1, text="wave", history=True)
        client.expect("busy", id=1)
        assert client.expect("tool", name="perform") == {"ev": "tool", "name": "perform", "kind": "client"}
        call = client.expect("call")
        assert call == {"ev": "call", "id": 1, "name": "perform", "arguments": {"move": "wave"}}
        # cut in the middle of an emoji, as a program that counts UTF-16 units cuts
        client.send("result", id=1, output=[{"type": "input_text", "text": "waved \ud83d"}, {"type": "input_image", "image_url": PNG}])
        usage = client.expect("idle", id=1)["state"]["usage"]
        assert usage["cost"] == pytest.approx((1_000 * 0.10 + 50 * 0.50) / 1e6) and usage["unpriced"] == 0
        assert usage["memory"] == {"searches": 0, "saves": 0, "extractions": 0,
                                   "llm_model": LLM_CONFIG["model"], "embedding_model": EMBEDDING_MODEL}
        [first] = _requests(record)
        tools = {tool.get("name", tool["type"]): tool for tool in first["tools"]}
        assert tools["perform"] == {key: value for key, value in CLIENT_TOOLS[0].items() if key != "terminal"}
        assert {"get_local_time", "fetch_news", "look", "web_search"} <= set(tools)
        assert not {"read_file", "list_dir", "calc", "run_python", "shell", "create_tool"} & set(tools)
        assert first["instructions"] == "Be brief. Keep names only."  # no memory policy of minx's, no working directory

        # a built-in and an ephemeral client tool in one round; the model sees the picture, then the history drops it
        client.send("line", id=2, text="look", history=True)
        client.expect("tool", name="get_local_time", kind="builtin")
        client.expect("tool", name="look", kind="client")
        assert client.expect("call")["id"] == 2
        client.send("result", id=2, output=[{"type": "input_image", "image_url": PNG, "detail": "low"}])
        assert client.expect("idle", id=2)["state"]["usage"]["unpriced"] == 1  # the response with no usage block
        client.send("line", id=3, text="again \ud83d", history=True)
        client.expect("idle", id=3)
        _first, _round, answered, again = _requests(record)
        assert _outputs(again)["p1"][0]["text"] == "waved ?" and again["input"][-1]["content"] == "again ?"
        assert _outputs(answered)["l1"] == [{"type": "input_image", "image_url": PNG, "detail": "low"}]
        assert "dropped from history" in _outputs(again)["l1"]
        assert _outputs(again)["t1"] == _outputs(answered)["t1"]  # the built-in's output stays

        # an interrupt for another request does nothing; one for the running request ends its wait for the client
        client.send("line", id=4, text="wave slowly", history=True)
        assert client.expect("call", name="perform")["arguments"] == {"move": "slow"}
        client.send("interrupt", id=99)
        client.send("interrupt", id=4)
        client.expect("idle", id=4)
        client.send("result", id=3, output="too late")  # its call is stubbed; a late result is dropped

        # an interrupt breaks a stream that has gone quiet
        client.send("line", id=5, text="think", history=True)
        client.expect("delta", text="Hmm")
        client.send("interrupt", id=5)
        client.expect("idle", id=5)

        client.send("line", id=6, text="hello", history=True)
        client.expect("idle", id=6)
        last = _requests(record)[-1]
        assert _outputs(last)["p4"] == executors._INTERRUPT_NOTE
        assert {"role": "user", "content": "think"} in last["input"]  # the interrupted turn is kept

        assert [event["id"] for event in client.of("idle")] == [None, 1, 2, 3, 4, 5, 6]  # never a second idle
        assert proc.stdin is not None
        proc.stdin.close()
        assert proc.wait(WAIT_SECONDS) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert client.stray == []  # every stdout line was an event
    stderr = proc.stderr.read().decode() if proc.stderr is not None else ""
    assert "noise from a library" in stderr and "noise straight to fd 1" in stderr
