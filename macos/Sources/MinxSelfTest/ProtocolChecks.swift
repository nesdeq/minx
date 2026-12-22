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

    t.test("a review card drops the newline that ends its body, and only that one") {
        t.equal(MinxEvent.cardText("print(1)\nprint(2)\n"), "print(1)\nprint(2)")
        t.equal(MinxEvent.cardText("a\n\n"), "a\n")
        t.equal(MinxEvent.cardText("ls"), "ls")
        t.equal(MinxEvent.cardText(""), "")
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
            #"{"ev":"hello","minx_version":"0.5.0","default_model":"gpt-6-luna","models":["a","b"],"#
                + #""model_data_verified":"2026-09-30","default_instructions":"be terse","#
                + #""tool_notes":{"shell":"every call gated","odd":5},"#
                + #""vocab":{"effort":["low","high"],"tool_keys":["shell"]}}"#
        ) else { return t.fail("not hello") }
        t.equal(hello.toolNotes, ["shell": "every call gated"])
        t.equal(hello.defaultModel, "gpt-6-luna")
        t.equal(hello.minxVersion, "0.5.0")
        t.equal(hello.models, ["a", "b"])
        t.equal(hello.values("effort"), ["low", "high"])
        t.equal(hello.values("tool_keys"), ["shell"])
        t.equal(hello.values("absent"), [])
    }

    t.test("the idle snapshot is read whole") {
        // every field differs from its default and from its neighbours, so a field read into the wrong property shows; booleans can only differ from their default, so each is read alone below
        let line = #"{"ev":"idle","id":3,"state":{"model":"gpt-6-luna","instructions":"be brief","#
            + #""effort":"high","summary":"detailed","show_reasoning":true,"reasoning_context":"all_turns","#
            + #""verbosity":"medium","temperature":0.5,"top_p":0.9,"max_output_tokens":1000,"#
            + #""tool_choice":"required","parallel_tool_calls":false,"service_tier":"flex","#
            + #""cache_retention":"in_memory","cache_key":"minx-abc","enabled_tools":["functions","shell"],"#
            + #""image":{"model":"gpt-image-2","size":"1024x1024","quality":"high","output_format":"webp","#
            + #""background":"opaque","input_fidelity":"low"},"#
            + #""mcp_servers":[{"label":"docs","url":"https://d","require_approval":"never","#
            + #""authorized":true}],"vector_store_ids":["vs_1"],"web_allowed_domains":["a.org"],"#
            + #""web_blocked_domains":["b.org"],"web_context_size":"low","ci_memory_limit":"4g","#
            + #""out_dir":"/out","stats":true,"log_json":true,"#
            + #""log_path":"/out/log.jsonl","yes":true,"auto":true,"stall_notice_seconds":5.5,"#
            + #""auto_compact_threshold":0.8,"memory_dir":"/home/.minx","memory_user":"u","#
            + #""usertools":false,"user_tools":["weather"],"#
            + #""history_items":4,"context_tokens":1234,"context_window":272000,"#
            + #""attachments":["/a.png"],"usage":{"summary":"2 API calls"},"#
            + #""jobs":[{"id":1,"status":"running, 3s","running":true,"commands":["sleep 60"],"#
            + #""log":"/out/j.log"}]}}"#
        guard case let .idle(id, state) = event(line) else { return t.fail("not idle") }
        t.equal(id, 3)
        var image = ImageSettings()
        image.model = "gpt-image-2"
        image.size = "1024x1024"
        image.quality = "high"
        image.outputFormat = "webp"
        image.background = "opaque"
        image.inputFidelity = "low"
        var server = McpServer(.object([:]))
        server.label = "docs"
        server.url = "https://d"
        server.requireApproval = "never"
        server.authorized = true
        var job = Job(.object([:]))
        job.id = 1
        job.status = "running, 3s"
        job.running = true
        job.commands = ["sleep 60"]
        job.log = "/out/j.log"
        var usage = Usage()
        usage.summary = "2 API calls"
        var expected = StateSnapshot()
        expected.started = true
        expected.model = "gpt-6-luna"
        expected.instructions = "be brief"
        expected.effort = "high"
        expected.summary = "detailed"
        expected.showReasoning = true
        expected.reasoningContext = "all_turns"
        expected.verbosity = "medium"
        expected.temperature = 0.5
        expected.topP = 0.9
        expected.maxOutputTokens = 1000
        expected.toolChoice = "required"
        expected.parallelToolCalls = false
        expected.serviceTier = "flex"
        expected.cacheRetention = "in_memory"
        expected.cacheKey = "minx-abc"
        expected.enabledTools = ["functions", "shell"]
        expected.image = image
        expected.mcpServers = [server]
        expected.vectorStoreIds = ["vs_1"]
        expected.webAllowedDomains = ["a.org"]
        expected.webBlockedDomains = ["b.org"]
        expected.webContextSize = "low"
        expected.ciMemoryLimit = "4g"
        expected.outDir = "/out"
        expected.stats = true
        expected.logJson = true
        expected.logPath = "/out/log.jsonl"
        expected.yes = true
        expected.auto = true
        expected.stallNoticeSeconds = 5.5
        expected.autoCompactThreshold = 0.8
        expected.memoryDir = "/home/.minx"
        expected.memoryUser = "u"
        expected.usertools = false
        expected.userTools = ["weather"]
        expected.historyItems = 4
        expected.contextTokens = 1234
        expected.contextWindow = 272000
        expected.attachments = ["/a.png"]
        expected.usage = usage
        expected.jobs = [job]
        t.equal(state, expected)
        t.equal(state.headline, "gpt-6-luna · effort high · answering every gate")
        expected.auto = false
        t.equal(expected.headline, "gpt-6-luna · effort high · approving y/N gates")
        let unset = StateSnapshot()
        let booleans: [(String, KeyPath<StateSnapshot, Bool>)] = [
            ("show_reasoning", \.showReasoning), ("stats", \.stats), ("log_json", \.logJson), ("yes", \.yes),
            ("auto", \.auto), ("usertools", \.usertools),
        ]
        for (key, field) in booleans {
            let read = StateSnapshot(.object([key: .bool(!unset[keyPath: field])]))
            t.isTrue(read[keyPath: field] != unset[keyPath: field], key)
        }
    }

    t.test("only the placeholder before minx's first snapshot is not started") {
        // minx sends a snapshot only once it has started, so every decoded one is
        t.isTrue(!StateSnapshot().started)
        t.equal(StateSnapshot().headline, " · effort model default")
        guard case let .idle(_, state) = event(#"{"ev":"idle","id":null,"state":{"model":"m"}}"#) else {
            return t.fail("not idle")
        }
        t.isTrue(state.started)
    }

    t.test("numbers read as Int only when they are one exactly") {
        t.equal(JSONValue.number(3).int, 3)
        t.equal(JSONValue.number(-130).int, -130)
        t.isNil(JSONValue.number(2.5).int)
        t.isNil(JSONValue.number(1e300).int)  // past Int's range, where Int(_:) traps
        t.isNil(JSONValue.number(.infinity).int)
        t.isNil(JSONValue.string("3").int)
    }

    t.test("query results carry their data") {
        guard case let .result(id, ok, data) = event(
            #"{"ev":"result","id":2,"ok":true,"data":["id:a  [2026-09-16 10:00 · core] likes tea"]}"#
        ) else { return t.fail("not a result") }
        t.equal(id, 2)
        t.isTrue(ok)
        t.equal(data.strings, ["id:a  [2026-09-16 10:00 · core] likes tea"])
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
        // the bridge reads a job id with int(), which takes 2 and refuses 2.0; read back here, both are 2
        let sent = String(decoding: Request.query(id: 5, name: "job_log", arg: .number(2)).encoded(), as: UTF8.self)
        t.isTrue(sent.contains(#""arg":2,"#) || sent.contains(#""arg":2}"#), "a job id is sent whole: \(sent)")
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
        t.equal(Command.addFile("/docs/a b.pdf"), "/files add /docs/a b.pdf")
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
        t.equal(Command.stopJob(3), "/jobs stop 3")
    }

    t.test("a restart leaves out the prompt already sent") {
        t.equal(Switches.withoutPrompt(["--prompt", "hi", "--effort", "low"]), ["--effort", "low"])
        t.equal(Switches.withoutPrompt(["--effort", "low", "--prompt=hi there"]), ["--effort", "low"])
        t.equal(Switches.withoutPrompt(["--prompt", "-5 apples", "--stats"]), ["--stats"])
        t.equal(Switches.withoutPrompt(["--system=--prompt", "--stats"]), ["--system=--prompt", "--stats"])
        t.equal(Switches.withoutPrompt([]), [])
    }
}
