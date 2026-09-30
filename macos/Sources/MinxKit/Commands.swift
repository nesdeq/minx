import Foundation

/// Every line the UI sends minx. Controls name a command here rather than building one.
public enum Command {
    public static func model(_ id: String) -> String { "/model \(id)" }
    public static func effort(_ value: String?) -> String { "/effort \(value ?? "off")" }
    public static func verbosity(_ value: String?) -> String { "/verbosity \(value ?? "off")" }
    public static func summary(_ value: String) -> String { "/summary \(value)" }
    public static func reasoning(_ on: Bool) -> String { "/reasoning \(onOff(on))" }
    public static func stats(_ on: Bool) -> String { "/stats \(onOff(on))" }
    public static func json(_ on: Bool) -> String { "/json \(onOff(on))" }
    public static func auto(_ on: Bool) -> String { "/auto \(onOff(on))" }
    public static func set(_ key: String, _ value: String?) -> String { "/set \(key) \(value ?? "off")" }
    public static func tool(_ key: String, _ on: Bool) -> String { "/tool \(key) \(onOff(on))" }
    public static func removeTool(_ name: String) -> String { "/tool rm \(name)" }
    public static func image(_ key: String, _ value: String?) -> String {
        "/image \(key) \(value ?? "default")"
    }
    public static func system(_ text: String) -> String { "/system \(text)" }
    public static func attach(_ path: String) -> String { "/attach \(path)" }
    public static func detach(_ index: Int) -> String { "/ui-detach \(index)" }
    public static func addFile(_ path: String) -> String { "/ui-files-add \(path)" }
    public static func addStore(_ id: String) -> String { "/files store \(id)" }
    public static func save(_ name: String) -> String {
        name.isEmpty ? "/save" : "/save \(name)"
    }
    public static let saveTranscript = "/save all"
    public static let resetSettings = "/set reset"
    public static let newThread = "/new"
    public static let compact = "/compact"
    public static let tokens = "/tokens"
    public static let usage = "/usage"
    public static let threadInfo = "/id"
    public static let help = "/help"
    public static let memoryReload = "/memory reload"
    public static func remember(_ text: String, core: Bool) -> String {
        "/memory \(core ? "core" : "add") \(text)"
    }
    public static func forget(_ id: String) -> String { "/memory forget id:\(id)" }
    public static func stopJob(_ id: Int) -> String { "/jobs stop \(id)" }

    public static func addServer(label: String, url: String, token: String, approval: String) -> String {
        var line = "/mcp add \(quote(label)) \(quote(url))"
        if !token.isEmpty { line += " auth \(quote(token))" }
        return line + " approve \(approval)"
    }

    public static func removeServer(_ label: String) -> String { "/mcp rm \(quote(label))" }

    private static func onOff(_ on: Bool) -> String { on ? "on" : "off" }

    /// shlex.quote: /mcp is the one command minx parses with shlex.
    public static func quote(_ value: String) -> String {
        if value.isEmpty { return "''" }
        let safe = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyz"
            + "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@%+=:,./-_")
        if value.unicodeScalars.allSatisfy(safe.contains) { return value }
        return "'" + value.replacingOccurrences(of: "'", with: "'\"'\"'") + "'"
    }
}

/// minx's own switches, as the window hands them over.
public enum Switches {
    /// The switches less --prompt, whose message a restarted minx must not send a second time.
    public static func withoutPrompt(_ arguments: [String]) -> [String] {
        var kept: [String] = []
        var value = false
        for argument in arguments {
            if value {
                value = false
            } else if argument == "--prompt" {
                value = true  // the parser takes the next token as the prompt, whatever it looks like
            } else if !argument.hasPrefix("--prompt=") {
                kept.append(argument)
            }
        }
        return kept
    }
}
