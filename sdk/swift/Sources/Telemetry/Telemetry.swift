import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public enum TelemetryValue: Encodable, Sendable {
    case label(String)
    case integer(Int)

    public func encode(to encoder: Encoder) throws {
        var value = encoder.singleValueContainer()
        switch self {
        case let .label(label): try value.encode(label)
        case let .integer(number): try value.encode(number)
        }
    }
}

public final class TelemetryClient: Sendable {
    private struct Event: Encodable {
        let schema_version = 1
        let event_id: String
        let event: String
        let timestamp: String
        let distinct_id: String
        let properties: [String: TelemetryValue]
    }

    private let id: String
    private let properties: [String: TelemetryValue]
    private let endpoint: URL?
    private let session: URLSession

    public init(
        appID: String, appVersion: String, appType: String,
        deviceID: String, distinctID: String, enabled: Bool = false, port: UInt16 = 17483
    ) {
        id = distinctID
        properties = [
            "app_id": .label(appID),
            "app_version": .label(appVersion),
            "app_type": .label(appType),
            "device_id": .label(deviceID),
            "session_id": .label(UUID().uuidString.lowercased()),
        ]
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 1
        configuration.timeoutIntervalForResource = 1
        configuration.connectionProxyDictionary = ["HTTPEnable": 0, "HTTPSEnable": 0, "SOCKSEnable": 0]
        session = URLSession(configuration: configuration, delegate: LoopbackDelegate(), delegateQueue: nil)
        if enabled, port > 0,
           Self.matches(EventRules.label, appID),
           Self.matches(EventRules.version, appVersion),
           EventRules.appTypes.contains(appType),
           Self.matches(EventRules.label, deviceID),
           Self.matches(EventRules.label, distinctID) {
            endpoint = URL(string: "http://127.0.0.1:\(port)/v1/events")
        } else {
            endpoint = nil
        }
    }

    deinit {
        session.invalidateAndCancel()
    }

    /// Returns true only after the local collector acknowledges a committed event.
    @discardableResult
    public func track(_ event: String, properties extra: [String: TelemetryValue] = [:]) async -> Bool {
        guard let endpoint, ProcessInfo.processInfo.environment["TELEMETRY_ENABLED"] != "0",
              let rules = EventRules.events[event], rules.keys.count == extra.count else { return false }
        for (key, rule) in rules {
            switch (rule, extra[key]) {
            case let (.label, .label(value)) where Self.matches(EventRules.label, value):
                break
            case let (.integer(range), .integer(value)) where range.contains(value):
                break
            default:
                return false
            }
        }

        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        let payload = Event(
            event_id: UUID().uuidString.lowercased(),
            event: event,
            timestamp: formatter.string(from: Date()),
            distinct_id: id,
            properties: properties.merging(extra) { common, _ in common }
        )
        guard let data = try? JSONEncoder().encode(payload), data.count <= 4096 else { return false }
        var request = URLRequest(url: endpoint)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("close", forHTTPHeaderField: "Connection")
        request.httpBody = data
        let submission = request
        return await withTaskGroup(of: Bool.self) { group in
            group.addTask { [session] in
                guard let (_, response) = try? await session.data(for: submission) else { return false }
                return (response as? HTTPURLResponse)?.statusCode == 202
            }
            group.addTask {
                try? await Task.sleep(nanoseconds: 150_000_000)
                return false
            }
            let accepted = await group.next() ?? false
            group.cancelAll()
            return accepted
        }
    }

    private static func matches(_ pattern: String, _ value: String) -> Bool {
        value.utf8.count <= 64 &&
            value.range(of: pattern, options: .regularExpression) == value.startIndex..<value.endIndex
    }
}

private final class LoopbackDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession, task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
        completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}
