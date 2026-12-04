"""Exercise the real collector and three short-lived SDK clients."""
import copy
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = Draft202012Validator(
    json.loads((ROOT / "schema/event.schema.json").read_text()), format_checker=FormatChecker()
)
FIXTURE = json.loads((ROOT / "tests/fixtures/command_completed.json").read_text())


class CollectorIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.work = Path(directory.name)
        cls.collector = cls.work / "collector"
        demo = cls.work / "go-demo"
        subprocess.run(["go", "build", "-o", cls.collector, "./collector/cmd/telemetry-collector"], cwd=ROOT, check=True)
        subprocess.run(["go", "build", "-o", demo, "./examples/go"], cwd=ROOT, check=True)
        swift_args = ["swift", "build", "--package-path", str(ROOT / "examples/swift/demo"), "--scratch-path", str(cls.work / "swift")]
        subprocess.run(swift_args, cwd=ROOT, check=True)
        swift_bin = subprocess.check_output([*swift_args, "--show-bin-path"], cwd=ROOT, text=True).strip()
        cls.demos = [
            ([demo, "private-search-input"], "matches: 0"),
            ([sys.executable, ROOT / "examples/python/demo.py", "private-search-input"], "matches: 0"),
            ([Path(swift_bin) / "telemetry-swift-demo"], "screen: home"),
        ]

    def start(self, capacity=20, device="demo-mac"):
        config = json.loads((ROOT / "config/collector.example.json").read_text())
        config.update(max_events=capacity, device_id=device)
        self.config_path.write_text(json.dumps(config))
        process = subprocess.Popen(
            [self.collector, "--config", self.config_path, "--queue", self.db, "--port", "0", "--queue-only"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "TELEMETRY_ENABLED": "1"},
        )
        self.addCleanup(self.stop, process)
        startup = process.stderr.readline().strip()
        self.assertIn("collector listening on 127.0.0.1:", startup)
        return process, int(startup.rsplit(":", 1)[1])

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        process.stderr.close()

    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=self.work)
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "pending.sqlite"
        self.config_path = Path(directory.name) / "config.json"

    def submit(self, port, event, extra=None):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            connection.request("POST", "/v1/events", json.dumps(event), {"Content-Type": "application/json", **(extra or {})})
            return connection.getresponse().status
        finally:
            connection.close()

    def pending(self):
        with sqlite3.connect(self.db) as db:
            return [json.loads(row[0]) for row in db.execute("SELECT body FROM pending ORDER BY seq")]

    def run_demos(self, port, enabled, version="1.0.0", device="demo-mac"):
        env = {
            **os.environ, "TELEMETRY_ENABLED": enabled, "TELEMETRY_DEMO_PORT": str(port),
            "TELEMETRY_DEMO_VERSION": version, "TELEMETRY_DEMO_DEVICE": device,
            "PYTHONPATH": str(ROOT / "sdk/python"),
        }
        for command, expected in self.demos:
            with self.subTest(command=command[0], enabled=enabled):
                out = subprocess.check_output(command, env=env, text=True, cwd=ROOT, timeout=3)
                self.assertEqual(out.strip(), expected)

    def test_short_lived_sdks_restart_and_opt_out(self):
        process, port = self.start()
        self.run_demos(port, "0")
        self.assertEqual(self.pending(), [])
        self.run_demos(port, "1")
        self.assertEqual(len(self.pending()), 6)
        self.stop(process)

        self.run_demos(port, "1")
        _, port = self.start(device="second-mac")
        self.assertEqual(len(self.pending()), 6)
        self.run_demos(port, "1", version="2.0.0", device="second-mac")
        events = self.pending()
        self.assertEqual(len(events), 12)
        self.assertEqual(len({event["event_id"] for event in events}), 12)
        dimensions = set()
        for event in events:
            CONTRACT.validate(event)
            properties = event["properties"]
            dimensions.add((properties["app_id"], properties["app_version"], properties["device_id"]))
        self.assertEqual(len(dimensions), 6)
        self.assertNotIn("private-search-input", json.dumps(events))

    def test_privacy_and_queue_limit(self):
        _, port = self.start(capacity=1)
        CONTRACT.validate(FIXTURE)
        wrong_label = copy.deepcopy(FIXTURE)
        wrong_label["properties"]["command"] = "secret"
        extra = copy.deepcopy(FIXTURE)
        extra["properties"]["argv"] = "private-value"
        missing = copy.deepcopy(FIXTURE)
        del missing["properties"]["duration_ms"]
        bad_time = copy.deepcopy(FIXTURE)
        bad_time["timestamp"] = "2026-02-30T00:00:00Z"
        for invalid in (wrong_label, extra, missing, bad_time):
            self.assertEqual(self.submit(port, invalid), 422)
        self.assertEqual(self.submit(port, FIXTURE, {"Origin": "https://example.com"}), 403)
        self.assertEqual(self.submit(port, FIXTURE, {"Host": "example.com"}), 403)
        self.assertEqual(self.submit(port, FIXTURE), 202)
        self.assertEqual(self.submit(port, FIXTURE), 202)
        new = {**FIXTURE, "event_id": "330e8400-e29b-41d4-a716-446655440000"}
        self.assertEqual(self.submit(port, new), 429)
        self.assertEqual(self.pending(), [FIXTURE])

    def test_hung_receiver_does_not_block_app(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(10)
            stop = threading.Event()

            def ignore_requests():
                listener.settimeout(0.05)
                while not stop.is_set():
                    try:
                        connection, _ = listener.accept()
                    except TimeoutError:
                        continue
                    with connection:
                        stop.wait(2)

            worker = threading.Thread(target=ignore_requests)
            worker.start()
            try:
                start = time.monotonic()
                self.run_demos(listener.getsockname()[1], "1")
                self.assertLess(time.monotonic() - start, 3)
            finally:
                stop.set()
                worker.join(2)


if __name__ == "__main__":
    unittest.main()
