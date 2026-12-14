"""The JSONL wire log, a full transcript: an MCP bearer token never reaches it, and nobody but the user may read it."""

import json
import stat
from types import SimpleNamespace

from minx.core import engine
from minx.core.conversation import SessionUsage, StatelessState
from minx.settings import McpServer, Settings


def _repl(tmp_path, **overrides):
    settings = Settings()
    settings.out_dir = tmp_path / "out"
    for key, value in overrides.items():
        setattr(settings, key, value)
    return engine.Repl(
        SimpleNamespace(responses=None), settings, StatelessState(), SessionUsage()
    )


def _records(repl):
    return [json.loads(line) for line in repl.log_path.read_text().splitlines()]


def _with_mcp(repl):
    repl.settings.mcp_servers.append(
        McpServer(label="lab", url="https://mcp.example", authorization="sk-secret")
    )
    repl.settings.enable_tool("mcp")
    return engine.build_request(repl.settings, [])


def test_logging_off_writes_nothing(tmp_path):
    repl = _repl(tmp_path)  # log_json defaults off
    engine._log(repl, "request", {"model": "m"})
    assert repl.log_path is None
    assert not (tmp_path / "out").exists()  # not even the directory


def test_log_file_is_created_private_to_its_owner(tmp_path, capsys):
    repl = _repl(tmp_path, log_json=True)
    engine._log(repl, "request", {"model": "m"})
    assert repl.log_path.parent == tmp_path / "out"
    assert repl.log_path.name.startswith("minx-") and repl.log_path.suffix == ".jsonl"
    mode = repl.log_path.stat().st_mode & 0o777
    assert mode & stat.S_IRUSR  # 0600 as asked for, whatever the umask trims
    assert not mode & (stat.S_IRWXG | stat.S_IRWXO)  # never other accounts
    assert "logging JSON to" in capsys.readouterr().out


def test_the_log_never_lands_in_a_file_it_did_not_create(tmp_path, monkeypatch):
    # an earlier session's log under the same stamp, or a link planted at the name, keeps its bytes and its mode
    class _Clock(engine.dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 14, 12, 0, 0, tzinfo=tz)

    monkeypatch.setattr(engine.dt, "datetime", _Clock)
    out = tmp_path / "out"
    out.mkdir()
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("not a log\n")
    (out / "minx-20261114-120000.jsonl").symlink_to(elsewhere)
    repl = _repl(tmp_path, log_json=True)
    engine._log(repl, "request", {"model": "m"})
    assert repl.log_path == out / "minx-20261114-120000-2.jsonl"
    assert elsewhere.read_text() == "not a log\n"
    assert repl.log_path.stat().st_mode & 0o777 == stat.S_IRUSR | stat.S_IWUSR
    assert [r["kind"] for r in _records(repl)] == ["request"]


def test_a_log_removed_mid_session_is_never_recreated_or_followed(tmp_path):
    # reopened by name, the next record would land in a new file under the umask's mode, or wherever a link put there points
    repl = _repl(tmp_path, log_json=True)
    engine._log(repl, "request", {"model": "m"})
    path = repl.log_path
    path.unlink()
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("not a log\n")
    path.symlink_to(elsewhere)
    engine._log(repl, "response", {"status": "completed"})
    assert elsewhere.read_text() == "not a log\n"
    assert path.is_symlink()


def test_mcp_authorization_is_redacted_in_the_log(tmp_path):
    repl = _repl(tmp_path, log_json=True)
    engine._log(repl, "request", _with_mcp(repl))
    assert "sk-secret" not in repl.log_path.read_text()
    logged = _records(repl)[0]["payload"]
    mcp = next(t for t in logged["tools"] if t["type"] == "mcp")
    assert mcp["authorization"] == "[redacted]"
    assert mcp["server_url"] == "https://mcp.example"  # only the token goes


def test_redaction_never_reaches_the_live_request(tmp_path):
    # the redaction rebuilds the tools it touches; writing into the caller's dict would send "[redacted]" as the token
    repl = _repl(tmp_path, log_json=True)
    request = _with_mcp(repl)
    engine._log(repl, "request", request)
    mcp = next(t for t in request["tools"] if t["type"] == "mcp")
    assert mcp["authorization"] == "sk-secret"


def test_tools_without_a_token_are_logged_untouched(tmp_path):
    repl = _repl(tmp_path, log_json=True)
    engine._log(repl, "request", engine.build_request(repl.settings, []))
    tools = _records(repl)[0]["payload"]["tools"]
    assert tools and all("authorization" not in t for t in tools)
    assert any(t["type"] == "shell" for t in tools)


def test_records_append_one_json_object_per_line(tmp_path):
    repl = _repl(tmp_path, log_json=True)
    engine._log(repl, "request", {"model": "m"})
    first = repl.log_path
    engine._log(repl, "response", {"status": "completed"})
    assert repl.log_path is first  # one file per session, not one per record
    records = _records(repl)
    assert [r["kind"] for r in records] == ["request", "response"]
    assert all(r["ts"] for r in records)


class _Response:
    """A completed response that records each dump asked of it."""

    status = "completed"
    output: tuple = ()
    usage = None

    def __init__(self):
        self.dumped = []

    def model_dump(self, **kwargs):
        self.dumped.append(kwargs)
        return {"status": "completed"}


def test_a_turn_dumps_its_response_into_the_log_and_only_while_logging(tmp_path):
    for log_json in (False, True):
        response = _Response()
        repl = _repl(tmp_path, log_json=log_json, stall_notice_seconds=0)
        replies = [SimpleNamespace(type="response.completed", response=response)]
        repl.client = SimpleNamespace(responses=SimpleNamespace(create=lambda replies=replies, **request: replies))
        assert engine.run_turn(repl, [{"role": "user", "content": "hi"}]) is True
        if log_json:
            assert [r["kind"] for r in _records(repl)] == ["request", "response"]
            assert _records(repl)[1]["payload"] == {"status": "completed"}
            # by alias: the wire's async is the SDK's async_, and the log is a record of the wire
            assert response.dumped == [{"mode": "json", "exclude_none": True, "warnings": False, "by_alias": True}]
        else:
            assert response.dumped == [] and repl.log_path is None  # nothing built for a log nobody keeps


def test_a_payload_json_cannot_encode_still_lands(tmp_path):
    # default=str: a stray SDK object must not take the turn down with a TypeError from the logger
    repl = _repl(tmp_path, log_json=True)
    engine._log(repl, "response", {"usage": SimpleNamespace(total_tokens=5)})
    assert "total_tokens=5" in repl.log_path.read_text()
