// swift-tools-version: 6.0
import PackageDescription

// XCTest ships with Xcode, not the Command Line Tools, so the checks are an executable that needs what the app needs
let package = Package(
    name: "Minx",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "Minx", targets: ["Minx"]),
        .executable(name: "minx-icon", targets: ["MinxIcon"]),
        .executable(name: "minx-selftest", targets: ["MinxSelfTest"]),
    ],
    targets: [
        // no UI: the protocol, the minx process, the transcript, the markdown blocks, the terminal filter, the commands, the walk through past input, the toast a chain of quiet commands shares
        .target(name: "MinxKit"),
        .executableTarget(name: "Minx", dependencies: ["MinxKit"]),
        .executableTarget(name: "MinxIcon"),
        .executableTarget(name: "MinxSelfTest", dependencies: ["MinxKit"]),
    ],
    swiftLanguageModes: [.v5]
)
