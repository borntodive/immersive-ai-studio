// swift-tools-version: 6.0
import PackageDescription

// Immersive AI Studio for macOS. The app drives the Python engine only through the
// `ias serve` contract (ADR-0008): no target here reads the engine's files or store.
let package = Package(
    name: "ImmersiveAIStudio",
    defaultLocalization: "it",
    platforms: [.macOS(.v15)],
    products: [
        .executable(name: "ImmersiveAIStudio", targets: ["ImmersiveAIStudio"]),
        .library(name: "IASBridge", targets: ["IASBridge"]),
        .library(name: "StudioKit", targets: ["StudioKit"]),
    ],
    dependencies: [
        // MIT licence. Used only to read brief YAML for the form; edits are text patches.
        .package(url: "https://github.com/jpsim/Yams.git", exact: "6.3.0"),
    ],
    targets: [
        // Client of the `ias serve` JSON-lines bridge. Foundation only, no UI.
        .target(name: "IASBridge"),
        // App state and logic without views: project library, brief document, validation.
        .target(name: "StudioKit", dependencies: ["IASBridge", .product(name: "Yams", package: "Yams")]),
        // SwiftUI views and the composition root.
        .executableTarget(
            name: "ImmersiveAIStudio",
            dependencies: ["IASBridge", "StudioKit"],
            resources: [.process("Resources")]
        ),
        .testTarget(name: "IASBridgeTests", dependencies: ["IASBridge"]),
        .testTarget(name: "StudioKitTests", dependencies: ["StudioKit"]),
    ]
)
