"""The minx --bridge child test_bridge_stdio drives: the OpenAI client plays a script, memory stays closed, and a library prints."""

from __future__ import annotations

import json
import os
import sys
import threading
from types import SimpleNamespace

import httpx2
from openai import APIConnectionError

from minx import cli, launch, memory


class _Item:
    """An output item as the SDK hands one over: attributes to read, model_dump to resend."""

    def __init__(self, spec: dict) -> None:
        self._spec = spec
        for key, value in spec.items():
            setattr(self, key, [SimpleNamespace(**part) for part in value] if key == "content" else value)

    def model_dump(self, **_kwargs) -> dict:
        return dict(self._spec)


class _Stream:
    """One scripted response's events; a step marked block stops after its text, as a model gone quiet does."""

    def __init__(self, step: dict) -> None:
        self._step = step

    def __iter__(self):
        items = [_Item(spec) for spec in self._step.get("output", [])]
        for item in items:
            yield SimpleNamespace(type="response.output_item.added", item=item)
            for part in getattr(item, "content", None) or ():
                yield SimpleNamespace(type="response.output_text.delta", delta=part.text)
                yield SimpleNamespace(type="response.output_text.done")
        if self._step.get("block"):
            threading.Event().wait()
        tokens = self._step.get("usage")
        usage = None if tokens is None else SimpleNamespace(
            input_tokens=tokens[0], output_tokens=tokens[1], total_tokens=sum(tokens),
            input_tokens_details=SimpleNamespace(cached_tokens=0),
            output_tokens_details=SimpleNamespace(reasoning_tokens=0),
        )
        response = SimpleNamespace(status="completed", output=items, usage=usage, service_tier=None)
        yield SimpleNamespace(type="response.completed", response=response)

    def close(self) -> None:
        pass


class _Responses:
    """responses.create, writing each request to the record as the SDK encodes it, in UTF-8 rather than escapes, one JSON line each."""

    def __init__(self, script: list[dict], record: str) -> None:
        self._script = script
        self._record = record

    def create(self, **request) -> _Stream:
        with open(self._record, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(request, ensure_ascii=False) + "\n")
        return _Stream(self._script.pop(0))

    def connect(self, **_options):
        raise APIConnectionError(request=httpx2.Request("GET", "wss://api.openai.com/v1/responses"))


def _noisy_open(_settings) -> None:
    """What mem0, spaCy or fastembed may do as the store opens: print, to sys.stdout and straight to fd 1."""
    print("noise from a library")
    os.write(1, b"noise straight to fd 1\n")


def main() -> None:
    script_path, record_path, *argv = sys.argv[1:]
    with open(script_path, encoding="utf-8") as fh:
        script = json.load(fh)
    client = SimpleNamespace(
        models=SimpleNamespace(retrieve=lambda model: None), responses=_Responses(script, record_path)
    )
    cli.OpenAI = lambda: client
    memory.configure = _noisy_open
    launch.main(argv)
