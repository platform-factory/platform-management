"""Exercise routing through local HTTP receivers without on-call services."""

import json
import tempfile
import threading
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from routing import Router


def exercise():
    events = []

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            events.append((msg["eventId"], self.path[1:], msg["status"], msg["at"]))
            self.send_response(204)
            self.end_headers()

    with (
        tempfile.TemporaryDirectory() as temp,
        HTTPServer(("127.0.0.1", 0), Receiver) as server,
    ):
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()

        def send(channel, body):
            client = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            try:
                client.request("POST", "/" + channel, json.dumps(body))
                return client.getresponse().status == 204
            finally:
                client.close()

        config = json.loads(
            Path(__file__).with_name("examples").joinpath("routes.json").read_text()
        )
        router = Router(Path(temp) / "routes.sqlite", config, send)
        start, early, late, end = (
            "2026-12-13T12:" + minute + ":00Z" for minute in ("00", "01", "05", "06")
        )
        cases = [
            ("app", "orders-engineering", "orders"),
            ("app", "returns-engineering", "returns"),
            ("security", None, "security"),
            ("infrastructure", None, "platform"),
            ("app", "unmapped", "duty"),
            ("audit-loss", None, "security"),
        ]
        for i, (kind, owner, channel) in enumerate(cases):
            event = f"test-{i}"
            router.fire(kind, event, owner, start)
            if kind != "audit-loss":
                router.ack(event, channel, early)
                events.append((event, channel, "simulated-ack", early))
        router.tick(late)
        router.ack("test-5", "duty", late)
        events.append(("test-5", "duty", "simulated-ack", late))
        for i, (_, _, channel) in enumerate(cases):
            event = f"test-{i}"
            router.resolve(event, end)
            for status, at in (("firing", start), ("resolved", end)):
                if (event, channel, status, at) not in events:
                    raise AssertionError((event, status))
        server.shutdown()
        worker.join(3)
        if [event for event in events if event[2] == "escalated"] != [
            ("test-5", "duty", "escalated", late)
        ] or ("test-5", "duty", "resolved", end) not in events:
            raise AssertionError("unexpected escalation")
        return events


if __name__ == "__main__":
    for event in exercise():
        print(*event)
