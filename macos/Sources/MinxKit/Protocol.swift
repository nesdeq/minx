import Foundation

/// The vocabularies and defaults the bridge sends once, before minx starts.
public struct Hello: Equatable, Sendable {
    public var minxVersion = ""
    public var defaultModel = ""
    public var defaultInstructions = ""
    public var models: [String] = []
    public var modelDataVerified = ""
    public var toolNotes: [String: String] = [:]
    public var vocab: [String: [String]] = [:]

    public init(_ value: JSONValue) {
        minxVersion = value["minx_version"]?.string ?? ""
        defaultModel = value["default_model"]?.string ?? ""
        defaultInstructions = value["default_instructions"]?.string ?? ""
        models = value["models"]?.strings ?? []
        modelDataVerified = value["model_data_verified"]?.string ?? ""
        toolNotes = (value["tool_notes"]?.object ?? [:]).compactMapValues(\.string)
        for (key, entry) in value["vocab"]?.object ?? [:] {
            vocab[key] = entry.strings
        }
    }

    public init() {}

    public func values(_ key: String) -> [String] { vocab[key] ?? [] }
}

public struct ImageSettings: Equatable, Sendable {
    public var model: String?
    public var size = "auto"
    public var quality = "auto"
    public var outputFormat = "png"
    public var background = "auto"
    public var inputFidelity: String?

    public init(_ value: JSONValue?) {
        guard let value else { return }
        model = value["model"]?.string
        size = value["size"]?.string ?? size
        quality = value["quality"]?.string ?? quality
        outputFormat = value["output_format"]?.string ?? outputFormat
        background = value["background"]?.string ?? background
        inputFidelity = value["input_fidelity"]?.string
    }

    public init() {}
}

public struct McpServer: Equatable, Identifiable, Sendable {
    public var label = ""
    public var url = ""
    public var requireApproval = "always"
    public var authorized = false
    public var id: String { label }

    public init(_ value: JSONValue) {
        label = value["label"]?.string ?? ""
        url = value["url"]?.string ?? ""
        requireApproval = value["require_approval"]?.string ?? requireApproval
        authorized = value["authorized"]?.bool ?? false
    }
}

public struct Job: Equatable, Identifiable, Sendable {
    public var id = 0
    public var status = ""
    public var running = false
    public var commands: [String] = []
    public var log = ""

    public init(_ value: JSONValue) {
        id = value["id"]?.int ?? 0
        status = value["status"]?.string ?? ""
        running = value["running"]?.bool ?? false
        commands = value["commands"]?.strings ?? []
        log = value["log"]?.string ?? ""
    }
}

public struct Usage: Equatable, Sendable {
    public var summary = ""

    public init(_ value: JSONValue?) {
        summary = value?["summary"]?.string ?? ""
    }

    public init() {}
}

/// Everything the bridge reports about the session, as of the last idle event.
public struct StateSnapshot: Equatable, Sendable {
    /// False only for the placeholder that stands in before minx's first snapshot.
    public var started = false
    public var model = ""
    public var instructions = ""
    public var effort: String?
    public var summary = "auto"
    public var showReasoning = false
    public var reasoningContext: String?
    public var verbosity: String?
    public var temperature: Double?
    public var topP: Double?
    public var maxOutputTokens: Int?
    public var toolChoice = "auto"
    public var parallelToolCalls: Bool?
    public var serviceTier: String?
    public var cacheRetention = "24h"
    public var cacheKey = ""
    public var enabledTools: [String] = []
    public var image = ImageSettings()
    public var mcpServers: [McpServer] = []
    public var vectorStoreIds: [String] = []
    public var webAllowedDomains: [String] = []
    public var webBlockedDomains: [String] = []
    public var webContextSize: String?
    public var ciMemoryLimit: String?
    public var outDir = ""
    public var stats = false
    public var logJson = false
    public var logPath: String?
    public var yes = false
    public var auto = false
    public var stallNoticeSeconds = 0.0
    public var autoCompactThreshold = 0.0
    public var memoryDir = ""
    public var memoryUser: String?
    public var usertools = true
    public var userTools: [String] = []
    public var historyItems = 0
    public var contextTokens = 0
    public var contextWindow: Int?
    public var attachments: [String] = []
    public var usage = Usage()
    public var jobs: [Job] = []

    public init() {}

    public init(_ value: JSONValue) {
        started = true
        model = value["model"]?.string ?? ""
        instructions = value["instructions"]?.string ?? ""
        effort = value["effort"]?.string
        summary = value["summary"]?.string ?? summary
        showReasoning = value["show_reasoning"]?.bool ?? false
        reasoningContext = value["reasoning_context"]?.string
        verbosity = value["verbosity"]?.string
        temperature = value["temperature"]?.double
        topP = value["top_p"]?.double
        maxOutputTokens = value["max_output_tokens"]?.int
        toolChoice = value["tool_choice"]?.string ?? toolChoice
        parallelToolCalls = value["parallel_tool_calls"]?.bool
        serviceTier = value["service_tier"]?.string
        cacheRetention = value["cache_retention"]?.string ?? cacheRetention
        cacheKey = value["cache_key"]?.string ?? ""
        enabledTools = value["enabled_tools"]?.strings ?? []
        image = ImageSettings(value["image"])
        mcpServers = (value["mcp_servers"]?.array ?? []).map(McpServer.init)
        vectorStoreIds = value["vector_store_ids"]?.strings ?? []
        webAllowedDomains = value["web_allowed_domains"]?.strings ?? []
        webBlockedDomains = value["web_blocked_domains"]?.strings ?? []
        webContextSize = value["web_context_size"]?.string
        ciMemoryLimit = value["ci_memory_limit"]?.string
        outDir = value["out_dir"]?.string ?? ""
        stats = value["stats"]?.bool ?? false
        logJson = value["log_json"]?.bool ?? false
        logPath = value["log_path"]?.string
        yes = value["yes"]?.bool ?? false
        auto = value["auto"]?.bool ?? false
        stallNoticeSeconds = value["stall_notice_seconds"]?.double ?? 0
        autoCompactThreshold = value["auto_compact_threshold"]?.double ?? 0
        memoryDir = value["memory_dir"]?.string ?? ""
        memoryUser = value["memory_user"]?.string
        usertools = value["usertools"]?.bool ?? true
        userTools = value["user_tools"]?.strings ?? []
        historyItems = value["history_items"]?.int ?? 0
        contextTokens = value["context_tokens"]?.int ?? 0
        contextWindow = value["context_window"]?.int
        attachments = value["attachments"]?.strings ?? []
        usage = Usage(value["usage"])
        jobs = (value["jobs"]?.array ?? []).map(Job.init)
    }

    /// The subtitle the window carries: model, effort, and any standing approval answer.
    public var headline: String {
        var parts = [model, "effort \(effort ?? "model default")"]
        if auto {
            parts.append("answering every gate")
        } else if yes {
            parts.append("approving y/N gates")
        }
        return parts.joined(separator: " · ")
    }
}

public struct Citation: Equatable, Sendable {
    public let url: String
    public let title: String

    public init(url: String, title: String) {
        self.url = url
        self.title = title
    }
}

/// How a finished shell command ended, in the words minx's shell contract uses.
public struct ShellOutcome: Equatable, Sendable {
    public var kind = ""
    public var exitCode: Int?

    public init(_ value: JSONValue?) {
        kind = value?["type"]?.string ?? ""
        exitCode = value?["exit_code"]?.int
    }

    public func text(interrupted: Bool) -> String {
        switch kind {
        case "exit":
            let code = exitCode.map(String.init) ?? "?"
            return interrupted ? "interrupted (exit \(code))" : "exit \(code)"
        case "timeout":
            return "timed out"
        default:
            return "did not run"
        }
    }
}

/// One event from the bridge; an unknown one decodes to nil and is skipped, as the GTK window skips it.
public enum MinxEvent: Equatable, Sendable {
    case hello(Hello)
    case history([String])
    case out(kind: String, text: String)
    case reply
    case delta(String)
    case dim(kind: String, text: String)
    case split
    case block(title: String, body: String)
    case confirm(id: Int, prompt: String, choices: [String])
    case confirmEnd(id: Int, value: String)
    case citations(urls: [Citation], files: [String])
    case image(path: String)
    case shellStart(command: String)
    case shellEnd(outcome: ShellOutcome, interrupted: Bool)
    case busy(id: Int?, text: String?)
    case idle(id: Int?, state: StateSnapshot)
    case result(id: Int, ok: Bool, data: JSONValue)

    public init?(line: Data) {
        guard let value = try? JSONValue.parse(line), let name = value["ev"]?.string else { return nil }
        switch name {
        case "hello":
            self = .hello(Hello(value))
        case "history":
            self = .history(value["items"]?.strings ?? [])
        case "out":
            self = .out(kind: value["kind"]?.string ?? "info", text: value["text"]?.string ?? "")
        case "reply":
            self = .reply
        case "delta":
            self = .delta(value["text"]?.string ?? "")
        case "dim":
            self = .dim(kind: value["kind"]?.string ?? "dim", text: value["text"]?.string ?? "")
        case "break":
            self = .split
        case "block":
            self = .block(title: value["title"]?.string ?? "", body: value["body"]?.string ?? "")
        case "confirm":
            guard let id = value["id"]?.int else { return nil }
            self = .confirm(id: id, prompt: value["prompt"]?.string ?? "",
                            choices: value["choices"]?.strings ?? [])
        case "confirm_end":
            guard let id = value["id"]?.int else { return nil }
            self = .confirmEnd(id: id, value: value["value"]?.string ?? "")
        case "citations":
            let urls = (value["urls"]?.array ?? []).map {
                Citation(url: $0["url"]?.string ?? "", title: $0["title"]?.string ?? "")
            }
            self = .citations(urls: urls, files: value["files"]?.strings ?? [])
        case "image":
            self = .image(path: value["path"]?.string ?? "")
        case "shell_start":
            self = .shellStart(command: value["command"]?.string ?? "")
        case "shell_end":
            self = .shellEnd(outcome: ShellOutcome(value["outcome"]),
                             interrupted: value["interrupted"]?.bool ?? false)
        case "busy":
            self = .busy(id: value["id"]?.int, text: value["text"]?.string)
        case "idle":
            self = .idle(id: value["id"]?.int, state: StateSnapshot(value["state"] ?? .null))
        case "result":
            guard let id = value["id"]?.int else { return nil }
            self = .result(id: id, ok: value["ok"]?.bool ?? false, data: value["data"] ?? .null)
        default:
            return nil
        }
    }
}

public extension MinxEvent {
    /// A review block's body as its card shows it: the newline that ends it terminates the last line rather than adding a blank one, as in the GTK window.
    static func cardText(_ body: String) -> String {
        body.hasSuffix("\n") ? String(body.dropLast()) : body
    }

    /// The data of a query that failed, as the dialogs show it.
    static func failure(_ data: JSONValue) -> String { "error: \(data.string ?? "failed")" }
}

/// A request to the bridge: a line to run, an answer to a gate, or a read-only query.
public enum Request: Equatable, Sendable {
    case line(id: Int, text: String, history: Bool)
    case answer(id: Int, value: String)
    case query(id: Int, name: String, arg: JSONValue)

    public var payload: JSONValue {
        switch self {
        case let .line(id, text, history):
            return .object([
                "op": .string("line"), "id": .number(Double(id)),
                "text": .string(text), "history": .bool(history),
            ])
        case let .answer(id, value):
            return .object(["op": .string("answer"), "id": .number(Double(id)), "value": .string(value)])
        case let .query(id, name, arg):
            return .object([
                "op": .string("query"), "id": .number(Double(id)), "name": .string(name), "arg": arg,
            ])
        }
    }

    /// One JSON line, newline included: the bridge reads the pipe line by line.
    public func encoded() -> Data {
        var data = (try? JSONEncoder().encode(payload)) ?? Data()
        data.append(0x0A)
        return data
    }
}
