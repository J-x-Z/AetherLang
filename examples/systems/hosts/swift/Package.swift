// swift-tools-version: 5.9
import PackageDescription
import Foundation

let package = Package(
    name: "SystemsHost",
    platforms: [.macOS(.v12)],
    dependencies: [
        .package(name: "AetherSystems",
                 path: ProcessInfo.processInfo.environment["AETHER_SYSTEMS_SDK"] ?? "../../..")
    ],
    targets: [
        .executableTarget(name: "Host", dependencies: [
            .product(name: "AetherSystems", package: "AetherSystems")
        ])
    ]
)
