// swift-tools-version: 6.0
import PackageDescription

// XCTest ships with Xcode, not with the Command Line Tools, so the checks are an
// executable: `swift run minx-selftest` needs exactly what building the app needs.
let package = Package(
    name: "Minx",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "Minx", targets: ["Minx"]),
        .executable(name: "minx-icon", targets: ["MinxIcon"]),
        .executable(name: "minx-selftest", targets: ["MinxSelfTest"]),
        .library(name: "MinxKit", targets: ["MinxKit"]),
    ],
    targets: [
        // pure: the protocol, the markdown blocks, the terminal filter, the commands
        .target(name: "MinxKit", swiftSettings: [.swiftLanguageMode(.v5)]),
        .executableTarget(name: "Minx", dependencies: ["MinxKit"],
                          swiftSettings: [.swiftLanguageMode(.v5)]),
        .executableTarget(name: "MinxIcon", swiftSettings: [.swiftLanguageMode(.v5)]),
        .executableTarget(name: "MinxSelfTest", dependencies: ["MinxKit"],
                          swiftSettings: [.swiftLanguageMode(.v5)]),
    ]
)
