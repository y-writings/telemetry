import Foundation
import Telemetry

@main
struct Demo {
    static func main() async {
        let environment = ProcessInfo.processInfo.environment
        let client = TelemetryClient(
            appID: "swift-demo", appVersion: environment["TELEMETRY_DEMO_VERSION"] ?? "1.0.0",
            appType: "gui", deviceID: environment["TELEMETRY_DEMO_DEVICE"] ?? "demo-mac",
            distinctID: "demo-person", enabled: environment["TELEMETRY_ENABLED"] == "1",
            port: UInt16(environment["TELEMETRY_DEMO_PORT"] ?? "") ?? 17483
        )
        await client.track("app_launched")
        await client.track("screen_viewed", properties: ["screen": .label("home")])
        print("screen: home")
    }
}
