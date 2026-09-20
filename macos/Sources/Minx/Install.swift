import Foundation

/// Where this app's minx lives. A shell launch is told; the Dock falls back to
/// what install.sh recorded, since an app started from Finder inherits no shell.
enum Install {
    static let pythonEnv = "MINX_PYTHON"
    static let pythonDefault = "pythonPath"
    static let keyEnv = "OPENAI_API_KEY"

    static var python: String? {
        if let named = ProcessInfo.processInfo.environment[pythonEnv], !named.isEmpty {
            return named
        }
        let stored = UserDefaults.standard.string(forKey: pythonDefault)
        return stored.flatMap { $0.isEmpty ? nil : $0 }
    }

    static func rememberPython(_ path: String) {
        UserDefaults.standard.set(path, forKey: pythonDefault)
    }

    static func runnable(_ path: String?) -> Bool {
        guard let path else { return false }
        return FileManager.default.isExecutableFile(atPath: path)
    }

    /// The child's environment: this one, plus the key minx reads from it.
    static func environment(key: String?) -> [String: String] {
        var environment = ProcessInfo.processInfo.environment
        if let key, !key.isEmpty { environment[keyEnv] = key }
        environment.removeValue(forKey: pythonEnv)
        return environment
    }

    /// The key to run minx with: the one in the environment, else the Keychain's.
    static var apiKey: String? {
        if let inherited = ProcessInfo.processInfo.environment[keyEnv], !inherited.isEmpty {
            return inherited
        }
        return Keychain.read()
    }
}
