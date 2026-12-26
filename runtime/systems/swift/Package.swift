// swift-tools-version: 5.9
import PackageDescription
import Foundation

let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
let package = Package(
    name: "AetherSystems",
    platforms: [.macOS(.v12)],
    products: [.library(name: "AetherSystems", targets: ["AetherSystems"])],
    targets: [
        .target(name: "CAetherSystems", path: ".", sources: ["Sources/CAetherSystems/abi.c"],
                publicHeadersPath: "include"),
        .target(
            name: "AetherSystems",
            dependencies: ["CAetherSystems"],
            linkerSettings: [
                .unsafeFlags(["-L", root.appendingPathComponent("lib").path]),
                .linkedLibrary("aether_ir"),
                .linkedLibrary("aether_queue"),
                .linkedLibrary("aether_devices"),
                .linkedLibrary("aether_device"),
                .linkedLibrary("pthread", .when(platforms: [.linux]))
            ]
        )
    ]
)
