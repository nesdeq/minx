"""Client tools: the declaration's checks, the flags kept off the wire, the outputs the API takes, and where a call goes."""

import base64
import json
from types import SimpleNamespace

import pytest

from minx.settings import Settings
from minx.tools import clienttools, executors

PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n").decode()


def _tool(name="perform", **extra):
    return {
        "type": "function", "name": name, "description": "Act.", "strict": True,
        "parameters": {
            "type": "object", "properties": {"move": {"type": "string"}},
            "required": ["move"], "additionalProperties": False,
        },
        **extra,
    }


def _call(name, call_id="c1", arguments="{}"):
    return SimpleNamespace(type="function_call", call_id=call_id, name=name, arguments=arguments)


def test_a_declaration_is_a_json_array_of_strict_function_tools_with_their_flags():
    declared = clienttools.parse(json.dumps([_tool(terminal=True), _tool("look-around", ephemeral=True)]))
    assert declared == [_tool(terminal=True), _tool("look-around", ephemeral=True)]
    assert clienttools.parse("[]") == []


@pytest.mark.parametrize(("declared", "why"), [
    ("not json", "--client-tools is not valid JSON"),
    ('{"name": "perform"}', "--client-tools expects a JSON array"),
    ("[5]", "--client-tools[0]: a tool must be a JSON object"),
    (json.dumps([_tool("two words")]), "--client-tools[0]: name must match [a-zA-Z0-9_-]+ and be at most 128"),
    (json.dumps([_tool("x" * 129)]), "be at most 128 characters"),
    (json.dumps([_tool("read_file")]), "--client-tools[0]: 'read_file' collides with a built-in tool"),
    (json.dumps([_tool("save_memory")]), "collides with a built-in tool"),
    (json.dumps([_tool("create_tool")]), "collides with a built-in tool"),
    (json.dumps([_tool("run_python")]), "collides with a built-in tool"),
    (json.dumps([_tool(), _tool()]), "--client-tools[1]: 'perform' is declared twice"),
    (json.dumps([_tool(terminal="yes")]), "'perform': terminal must be true or false"),
    (json.dumps([_tool(ephemeral=1)]), "'perform': ephemeral must be true or false"),
    (json.dumps([_tool(strict=False)]), "'perform': not a strict function tool"),
    (json.dumps([{**_tool(), "description": None}]), "description must be a string"),
    (json.dumps([{**_tool(), "parameters": {"type": "object", "properties": {"a": {"type": "string"}}}}]),
     "parameters are not in strict form"),
    (json.dumps([{**_tool(), "parameters": {
        "type": "object", "properties": {"x": {"type": "number", "maximum": float("inf")}},
        "required": ["x"], "additionalProperties": False,
    }}]), "numbers must be finite"),  # json.dumps writes Infinity, and json.loads takes it back
    (json.dumps([{**_tool(), "description": "half \ud83d"}]), "'perform': the text holds a lone surrogate"),
    (json.dumps([{**_tool(), "parameters": {**_tool()["parameters"], "allOf": []}}]),
     "'allOf' is not a supported strict-mode keyword"),
    (json.dumps([{**_tool(), "parameters": {**_tool()["parameters"], "anyOf": []}}]), "with no anyOf at its root"),
])
def test_a_declaration_the_api_would_refuse_stops_the_launch(declared, why):
    with pytest.raises(ValueError) as refused:
        clienttools.parse(declared)
    assert why in str(refused.value)


def test_the_flags_never_reach_the_api_and_the_declared_order_holds():
    s = Settings(client_tools=[_tool("perform", terminal=True), _tool("look", ephemeral=True, terminal=False)])
    assert clienttools.definitions(s) == [_tool("perform"), _tool("look")]
    assert clienttools.names(s) == frozenset({"perform", "look"})
    assert clienttools.flagged(s, "perform", "terminal") and not clienttools.flagged(s, "look", "terminal")
    assert clienttools.flagged(s, "look", "ephemeral") and not clienttools.flagged(s, "ghost", "ephemeral")
    assert clienttools.find(s, "look") == _tool("look", ephemeral=True, terminal=False)
    assert clienttools.find(s, "ghost") is None


def test_a_round_ends_the_turn_only_when_every_call_is_a_terminal_client_tool():
    s = Settings(client_tools=[_tool("perform", terminal=True), _tool("look")])
    assert clienttools.ends_turn([_call("perform"), _call("perform", "c2")], s)
    assert not clienttools.ends_turn([_call("perform"), _call("look")], s)
    assert not clienttools.ends_turn([_call("perform"), _call("get_local_time")], s)
    assert not clienttools.ends_turn([_call("perform"), SimpleNamespace(type="shell_call", call_id="s1")], s)


def test_without_a_bridge_no_client_answers():
    with pytest.raises(RuntimeError, match="no bridge client is bound to answer perform"):
        clienttools.ask("perform", {})


def test_the_clients_output_reaches_the_model_as_given_when_the_api_takes_it(monkeypatch):
    asked = []
    image = [{"type": "input_text", "text": "a cat"}, {"type": "input_image", "image_url": PNG, "detail": "low"}]
    outputs = iter(["done", image])
    monkeypatch.setattr(clienttools, "ask", lambda name, args: asked.append((name, args)) or next(outputs))
    assert clienttools.dispatch("perform", '{"move": "wave"}') == "done"
    assert clienttools.dispatch("look", "{}") == image
    assert asked == [("perform", {"move": "wave"}), ("look", {})]
    assert clienttools.dispatch("perform", "not json").startswith("error: arguments were not valid JSON")
    assert len(asked) == 2  # arguments that do not parse never reach the client


@pytest.mark.parametrize(("output", "why"), [
    (None, "expected a string or a non-empty list"),
    ([], "expected a string or a non-empty list"),
    ({"type": "input_text", "text": "x"}, "expected a string or a non-empty list"),
    ([5], "each item must be an object of type input_text or input_image"),
    ([{"type": "input_file", "file_data": "x"}], "each item must be an object of type input_text or input_image"),
    ([{"type": "input_text", "text": 5}], "input_text needs its text as a string"),
    ([{"type": "input_text", "text": "x", "prompt_cache_breakpoint": {}}], "input_text takes no prompt_cache_breakpoint"),
    ([{"type": "input_image", "image_url": "https://example.com/a.png"}], "input_image needs image_url as a base64 data URL"),
    ([{"type": "input_image", "image_url": "data:image/bmp;base64,AAAA"}], "input_image needs image_url as a base64 data URL"),
    ([{"type": "input_image", "image_url": "image/png;base64,AAAA"}], "input_image needs image_url as a base64 data URL"),
    ([{"type": "input_image"}], "input_image needs image_url as a base64 data URL"),
    ([{"type": "input_image", "image_url": "data:image/png;base64,not*base64"}], "holds invalid base64"),
    ([{"type": "input_image", "image_url": "data:image/png;base64,"}], "holds no image"),
    ([{"type": "input_image", "image_url": PNG, "detail": "huge"}], "detail must be one of low, high, auto, original"),
])
def test_an_output_the_api_would_refuse_reaches_the_model_as_an_error(monkeypatch, capsys, output, why):
    # sent as given, it would fail the next request and every one after, since the history carries it
    monkeypatch.setattr(clienttools, "ask", lambda name, args: output)
    result = clienttools.dispatch("look", "{}")
    assert result.startswith("error: the client answered with an output the API does not take: ")
    assert why in result
    assert "look: the client's output was refused" in capsys.readouterr().out


def test_a_client_tools_call_goes_to_the_client_and_its_output_rides_the_function_output(monkeypatch):
    s = Settings(client_tools=[_tool("perform")])
    image = [{"type": "input_image", "image_url": PNG}]
    monkeypatch.setattr(clienttools, "ask", lambda name, args: image)
    assert executors._execute(_call("perform"), s) == {"type": "function_call_output", "call_id": "c1", "output": image}
    # declared by no client, the name is no tool of minx's either
    assert executors._execute(_call("perform"), Settings())["output"] == "error: unknown function 'perform'"


def test_an_ephemeral_client_tools_output_is_marked_for_eviction():
    s = Settings(client_tools=[_tool("look", ephemeral=True), _tool("perform")])
    work = [_call("look", "c1"), _call("perform", "c2"), _call("fetch_news", "c3")]
    assert executors.ephemeral_call_ids(work, s) == {"c1", "c3"}
