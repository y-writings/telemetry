import os
import sys
import time

from telemetry_sdk import Client


def main():
    try:
        port = int(os.getenv("TELEMETRY_DEMO_PORT", "17483"))
    except ValueError:
        port = 0
    client = Client(
        app_id="python-demo",
        app_version=os.getenv("TELEMETRY_DEMO_VERSION", "1.0.0"),
        app_type="cli",
        device_id=os.getenv("TELEMETRY_DEMO_DEVICE", "demo-mac"),
        distinct_id="demo-person",
        enabled=os.getenv("TELEMETRY_ENABLED") == "1",
        port=port,
    )
    query = sys.argv[1] if len(sys.argv) > 1 else "go"
    client.track("command_started", command="search")
    start = time.monotonic_ns()
    print(f"matches: {sum(query in name for name in ('go', 'python', 'swift'))}")
    client.track(
        "command_completed",
        command="search",
        duration_ms=(time.monotonic_ns() - start) // 1_000_000,
        exit_code=0,
    )


if __name__ == "__main__":
    main()
