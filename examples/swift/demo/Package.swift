// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "TelemetryDemo",
    platforms: [.macOS(.v12)],
    products: [.executable(name: "telemetry-swift-demo", targets: ["Demo"])],
    dependencies: [.package(name: "Telemetry", path: "../../../sdk/swift")],
    targets: [.executableTarget(name: "Demo", dependencies: ["Telemetry"])]
)
