import Foundation
import MinxKit

func protocolChecks(_ t: Tester) {
    func event(_ line: String) -> MinxEvent? { MinxEvent(line: Data(line.utf8)) }

    t.test("every event the bridge emits decodes") {
        t.equal(event(#"{"ev":"out","kind":"warn","text":"careful"}"#),
                .out(kind: "warn", text: "careful"))
        t.equal(event(#"{"ev":"reply"}"#), .reply)
        t.equal(event(#"{"ev":"delta","text":"hi"}"#), .delta("hi"))
        t.equal(event(#"{"ev":"dim","kind":"reasoning","text":"x"}"#),
                .dim(kind: "reasoning", text: "x"))
        t.equal(event(#"{"ev":"break"}"#), .split)
        t.equal(event(#"{"ev":"block","title":"shell","body":"ls"}"#),
                .block(title: "shell", body: "ls"))
        t.equal(event(#"{"ev":"confirm","id":1,"prompt":"run?","choices":["yes","no"]}"#),
                .confirm(id: 1, prompt: "run?", choices: ["yes", "no"]))
        t.equal(event(#"{"ev":"confirm_end","id":1,"value":"background"}"#),
                .confirmEnd(id: 1, value: "background"))
        t.equal(event(#"{"ev":"image","path":"/out/a.png"}"#), .image(path: "/out/a.png"))
        t.equal(event(#"{"ev":"shell_start","command":"ls"}"#), .shellStart(command: "ls"))
        t.equal(event(#"{"ev":"history","items":["a","b"]}"#), .history(["a", "b"]))
        t.equal(event(#"{"ev":"busy","id":7}"#), .busy(id: 7, text: nil))
        t.equal(event(#"{"ev":"busy","id":null,"text":"from argv"}"#),
                .busy(id: nil, text: "from argv"))
    }

    t.test("shell_end carries its outcome") {
        guard case let .shellEnd(outcome, interrupted) =
            event(#"{"ev":"shell_end","outcome":{"type":"exit","exit_code":130},"interrupted":true}"#)
        else { return t.fail("not a shell_end") }
        t.isTrue(interrupted)
        t.equal(outcome.text(interrupted: true), "interrupted (exit 130)")
        t.equal(outcome.text(interrupted: false), "exit 130")
        t.equal(ShellOutcome(.object(["type": .string("timeout")])).text(interrupted: false),
                "timed out")
        t.equal(ShellOutcome(nil).text(interrupted: false), "did not run")
    }

    t.test("citations keep their order and files") {
        guard case let .citations(urls, files) = event(
            #"{"ev":"citations","urls":[{"url":"https://a","title":"A"}],"files":["f.pdf"]}"#
        ) else { return t.fail("not citations") }
        t.equal(urls, [Citation(url: "https://a", title: "A")])
        t.equal(files, ["f.pdf"])
    }

    t.test("unknown and malformed lines are ignored") {
        t.isNil(event(#"{"ev":"tomorrows_event","text":"x"}"#))
        t.isNil(event("not json"))
        t.isNil(event("[1]"))
        t.isNil(event(#"{"ev":"confirm","prompt":"no id"}"#))
    }

    t.test("hello carries the vocabularies") {
        guard case let .hello(hello) = event(
            #"{"ev":"hello","minx_version":"0.5.0","default_model":"gpt-5.6-luna","models":["a","b"],"#
                + #""model_data_verified":"2026-08-30","default_instructions":"be terse","#
                + #""vocab":{"effort":["low","high"],"tool_keys":["shell"]}}"#
        ) else { return t.fail("not hello") }
        t.equal(hello.minxVersion, "0.5.0")
        t.equal(hello.models, ["a", "b"])
        t.equal(hello.values("effort"), ["low", "high"])
        t.equal(hello.values("tool_keys"), ["shell"])
        t.equal(hello.values("absent"), [])
    }

    t.test("the idle snapshot is read whole") {
        let line = #"{"ev":"idle","id":3,"state":{"model":"gpt-5.6-luna","effort":"high","#
            + #""verbosity":null,"temperature":0.5,"top_p":null,"max_output_tokens":1000,"#
            + #""tool_choice":"auto","parallel_tool_calls":false,"cache_retention":"24h","#
            + #""cache_key":"minx-abc","enabled_tools":["functions","shell"],"#
            + #""image":{"model":null,"size":"auto","quality":"high","output_format":"png","#
            + #""background":"auto","input_fidelity":null},"#
            + #""mcp_servers":[{"label":"docs","url":"https://d","require_approval":"never","#
            + #""authorized":true}],"vector_store_ids":[],"web_allowed_domains":["a.org"],"#
            + #""web_blocked_domains":[],"out_dir":"/out","stats":false,"log_json":true,"#
            + #""log_path":"/out/log.jsonl","yes":true,"auto":false,"stall_notice_seconds":5.0,"#
            + #""auto_compact_threshold":0.8,"memory_dir":"/home/.minx","memory_user":"u","#
            + #""memory_digest":"- a fact","usertools":true,"user_tools":["weather"],"#
            + #""history_items":4,"context_tokens":1234,"context_window":null,"priced":true,"#
            + #""attachments":[],"usage":{"calls":2,"summary":"2 API calls"},"#
            + #""jobs":[{"id":1,"status":"running, 3s","running":true,"commands":["sleep 60"],"#
            + #""log":"/out/j.log"}]}}"#
        guard case let .idle(id, state) = event(line) else { return t.fail("not idle") }
        t.equal(id, 3)
        t.isTrue(state.started)
        t.equal(state.model, "gpt-5.6-luna")
        t.isNil(state.verbosity)
        t.equal(state.temperature, 0.5)
        t.equal(state.maxOutputTokens, 1000)
        t.equal(state.parallelToolCalls, false)
        t.equal(state.enabledTools, ["functions", "shell"])
        t.equal(state.image.quality, "high")
        t.isNil(state.image.model)
        t.equal(state.mcpServers.first?.label, "docs")
        t.isTrue(state.mcpServers.first?.authorized == true)
        t.equal(state.webAllowedDomains, ["a.org"])
        t.equal(state.logPath, "/out/log.jsonl")
        t.equal(state.userTools, ["weather"])
        t.isNil(state.contextWindow)
        t.equal(state.usage.summary, "2 API calls")
        t.equal(state.jobs.first?.commands, ["sleep 60"])
        t.equal(state.headline, "gpt-5.6-luna · effort high · approving y/N gates")
    }

    t.test("an empty snapshot is the state before startup") {
        guard case let .idle(_, state) = event(#"{"ev":"idle","id":null,"state":{}}"#) else {
            return t.fail("not idle")
        }
        t.isTrue(!state.started)
        t.equal(state.headline, " · effort model default")
    }

    t.test("query results carry their data") {
        guard case let .result(id, ok, data) = event(
            #"{"ev":"result","id":2,"ok":true,"data":["id:a  [2026-09-16 10:00 · core] likes tea"]}"#
        ) else { return t.fail("not a result") }
        t.equal(id, 2)
        t.isTrue(ok)
        t.equal(data.strings.count, 1)
        guard case let .result(_, failed, message) = event(
            #"{"ev":"result","id":3,"ok":false,"data":"ValueError: no job '9'"}"#
        ) else { return t.fail("not a result") }
        t.isTrue(!failed)
        t.equal(message.string, "ValueError: no job '9'")
    }

    t.test("requests encode as one json line") {
        let line = Request.line(id: 1, text: "hi", history: true).encoded()
        t.equal(line.last, 0x0A)
        let decoded = try? JSONValue.parse(line)
        t.equal(decoded?["op"]?.string, "line")
        t.equal(decoded?["id"]?.int, 1)
        t.equal(decoded?["text"]?.string, "hi")
        t.equal(decoded?["history"]?.bool, true)

        let answer = try? JSONValue.parse(Request.answer(id: 4, value: "background").encoded())
        t.equal(answer?["op"]?.string, "answer")
        t.equal(answer?["value"]?.string, "background")

        let query = try? JSONValue.parse(
            Request.query(id: 5, name: "job_log", arg: .number(2)).encoded())
        t.equal(query?["name"]?.string, "job_log")
        t.equal(query?["arg"]?.int, 2)
        let bare = try? JSONValue.parse(Request.query(id: 6, name: "jobs", arg: .null).encoded())
        t.equal(bare?["arg"], JSONValue.null)
    }

    t.test("commands quote only where minx parses with shlex") {
        t.equal(Command.tool("shell", false), "/tool shell off")
        t.equal(Command.auto(true), "/auto on")
        t.equal(Command.auto(false), "/auto off")
        t.equal(Command.resetSettings, "/set reset")
        t.equal(Command.set("temperature", nil), "/set temperature off")
        t.equal(Command.effort(nil), "/effort off")
        t.equal(Command.image("fidelity", nil), "/image fidelity default")
        t.equal(Command.addFile("/docs/a b.pdf"), "/ui-files-add /docs/a b.pdf")
        t.equal(Command.attach("/docs/a b.pdf"), "/attach /docs/a b.pdf")
        t.equal(Command.save(""), "/save")
        t.equal(Command.save("notes.md"), "/save notes.md")
        t.equal(
            Command.addServer(label: "my docs", url: "https://x/y;z", token: "t0k'en",
                              approval: "always"),
            "/mcp add 'my docs' 'https://x/y;z' auth 't0k'\"'\"'en' approve always"
        )
        t.equal(Command.addServer(label: "docs", url: "https://x", token: "", approval: "never"),
                "/mcp add docs https://x approve never")
        t.equal(Command.removeServer("my docs"), "/mcp rm 'my docs'")
        t.equal(Command.quote(""), "''")
    }
}
