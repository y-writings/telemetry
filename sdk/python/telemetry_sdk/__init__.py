"""Record explicit telemetry events without depending on PostHog."""
import json
import os
import re
import socket
import time
import uuid
from datetime import datetime, timezone

from . import _rules

DEFAULT_PORT = 17483
_TIMEOUT = 0.150
_MAX_EVENT_BYTES = 4096


def _matches(pattern: str, value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


class Client:
    def __init__(
        self,
        *,
        app_id: str,
        app_version: str,
        app_type: str,
        device_id: str,
        distinct_id: str,
        enabled: bool = False,
        port: int = DEFAULT_PORT,
    ):
        self._common = {
            "app_id": app_id,
            "app_version": app_version,
            "app_type": app_type,
            "device_id": device_id,
            "session_id": str(uuid.uuid4()),
        }
        self._distinct_id = distinct_id
        self._port = port
        self._enabled = (
            enabled
            and type(port) is int
            and 1 <= port <= 65535
            and _matches(_rules.LABEL, app_id)
            and _matches(_rules.VERSION, app_version)
            and app_type in _rules.APP_TYPES
            and _matches(_rules.LABEL, device_id)
            and _matches(_rules.LABEL, distinct_id)
        )

    def track(self, event: str, **properties: str | int) -> bool:
        """Return True only for an event acknowledged by the local collector."""
        if not self._enabled or os.getenv("TELEMETRY_ENABLED") == "0":
            return False
        rules = _rules.EVENTS.get(event) if isinstance(event, str) else None
        if rules is None or properties.keys() != rules.keys():
            return False
        for key, kind in rules.items():
            value = properties[key]
            if kind == "label":
                if not _matches(_rules.LABEL, value):
                    return False
            else:
                lower, upper = _rules.LIMITS[kind]
                if type(value) is not int or not lower <= value <= upper:
                    return False
        event_body = {
            "schema_version": 1,
            "event_id": str(uuid.uuid4()),
            "event": event,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "distinct_id": self._distinct_id,
            "properties": {**self._common, **properties},
        }
        data = json.dumps(event_body, separators=(",", ":")).encode()
        if len(data) > _MAX_EVENT_BYTES:
            return False
        try:
            return _submit(self._port, data)
        except OSError:
            return False


def _submit(port: int, payload: bytes) -> bool:
    # Read only the status line and use one deadline even if a peer sends it slowly.
    host = "127.0.0.1"
    deadline = time.monotonic() + _TIMEOUT
    header = (
        f"POST /v1/events HTTP/1.1\r\nHost: {host}:{port}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        connection.settimeout(_TIMEOUT)
        connection.connect((host, port))
        connection.settimeout(max(deadline - time.monotonic(), 0))
        connection.sendall(header + payload)
        status = bytearray()
        while len(status) < 512:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            connection.settimeout(remaining)
            chunk = connection.recv(512 - len(status))
            if not chunk:
                return False
            status.extend(chunk)
            if b"\r\n" in status:
                line = status.split(b"\r\n", 1)[0]
                return re.match(rb"HTTP/1\.[01] 202(?: |$)", line) is not None
    return False
