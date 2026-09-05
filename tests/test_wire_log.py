"""The JSONL wire log. It is a full transcript of the session, so the two
things worth pinning are what it must never spill (an MCP bearer token) and who
may read it (nobody but the user)."""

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
    return engine.build_request(repl.settings, repl.state, [])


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


def test_mcp_authorization_is_redacted_in_the_log(tmp_path):
    repl = _repl(tmp_path, log_json=True)
    engine._log(repl, "request", _with_mcp(repl))
    assert "sk-secret" not in repl.log_path.read_text()
    logged = _records(repl)[0]["payload"]
    mcp = next(t for t in logged["tools"] if t["type"] == "mcp")
    assert mcp["authorization"] == "[redacted]"
    assert mcp["server_url"] == "https://mcp.example"  # only the token goes


def test_redaction_never_reaches_the_live_request(tmp_path):
    # The redaction rebuilds the tools it touches; scribbling into the caller's
    # dict instead would send "[redacted]" as the real bearer token.
    repl = _repl(tmp_path, log_json=True)
    request = _with_mcp(repl)
    engine._log(repl, "request", request)
    mcp = next(t for t in request["tools"] if t["type"] == "mcp")
    assert mcp["authorization"] == "sk-secret"


def test_tools_without_a_token_are_logged_untouched(tmp_path):
    repl = _repl(tmp_path, log_json=True)
    engine._log(repl, "request", engine.build_request(repl.settings, repl.state, []))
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


def test_a_payload_json_cannot_encode_still_lands(tmp_path):
    # default=str: a stray SDK object must not take the turn down with a
    # TypeError raised from the logger of all places.
    repl = _repl(tmp_path, log_json=True)
    engine._log(repl, "response", {"usage": SimpleNamespace(total_tokens=5)})
    assert "total_tokens=5" in repl.log_path.read_text()
