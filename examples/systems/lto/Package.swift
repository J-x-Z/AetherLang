// swift-tools-version: 5.9
import Foundation
import PackageDescription

guard let sdk = ProcessInfo.processInfo.environment["AETHER_LTO_SDK"] else {
    fatalError("Set AETHER_LTO_SDK to the absolute QueueKit directory")
}
let package = Package(
    name: "QueueClient",
    platforms: [.macOS(ProcessInfo.processInfo.environment["MACOSX_DEPLOYMENT_TARGET"] ?? "12.0")],
    targets: [
        .executableTarget(
            name: "queue-swift", path: ".",
            exclude: ["Cargo.toml", "CMakeLists.txt", "build.rs", "host.c", "host.cpp",
                      "host.rs", "QueueKit.h", "queue.aeth"],
            sources: ["host.swift"],
            swiftSettings: [.unsafeFlags(["-I", sdk + "/include"])],
            linkerSettings: [.unsafeFlags([sdk + "/lib/libQueueKit.a"])]
        )
    ]
)
