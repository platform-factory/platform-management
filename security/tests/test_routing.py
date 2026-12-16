import json
import tempfile
import unittest
from pathlib import Path

from alerts import check_receipts, rules
from routing import Router

NOW = "2026-12-13T12:00:00Z"
LATER = "2026-12-13T12:05:00Z"
BINDING = {
    "domain": "orders",
    "name": "hello-world",
    "profile": "http",
    "ownerGroup": "orders-engineering",
    "registryRevision": "a" * 40,
    "environments": ["development"],
}
CONFIG = json.loads(
    Path(__file__).parents[1].joinpath("examples/routes.json").read_text()
)


class Routing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "alerts.sqlite"
        self.pages = []

    def send(self, channel, body):
        self.pages.append((channel, body["status"]))

    def test_failed_delivery_and_missing_ack_survive_restart(self):
        r = Router(self.db, CONFIG, lambda channel, body: False)
        self.assertEqual(r.fire("app", "event", "orders-engineering", NOW), 1)
        with self.assertRaises(PermissionError):
            r.ack("event", "orders", NOW)
        r = Router(self.db, CONFIG, self.send)
        r.tick(LATER)
        r.tick(LATER)
        r.fire("app", "event", "orders-engineering", NOW)
        self.assertEqual(self.pages, [("orders", "firing"), ("duty", "escalated")])
        with self.assertRaises(PermissionError):
            r.ack("event", "returns", LATER)
        with self.assertRaises(ValueError):
            r.fire("app", "event", "returns-engineering", LATER)
        r.ack("event", "duty", LATER)
        r.resolve("event", LATER)
        r.resolve("event", LATER)
        self.assertEqual(len(self.pages), 4)

    def test_missing_telemetry_and_audit(self):
        router = Router(self.db, CONFIG, self.send)
        receipts = {"orders/hello-world/" + name: LATER for name in ("logs", "metrics")}
        receipts.update(audit=NOW, authentication=LATER, security=LATER)
        self.assertEqual(
            check_receipts(router, [BINDING], receipts, LATER, 300, "test"),
            ["audit", "orders/hello-world/traces"],
        )
        self.assertEqual(self.pages, [("security", "firing"), ("platform", "firing")])

    def test_trusted_baselines(self):
        rows = [BINDING, dict(BINDING, name="orders-api")]
        baseline = rules(rows, "development")["groups"][0]
        self.assertEqual(
            {
                r["labels"]["owner"]
                for r in baseline["rules"]
                if r["labels"]["category"] == "app"
            },
            {"orders-engineering"},
        )
        good = {"name": "QueueDepth", "metric": "app_pending", "above": 10}

        def extend(*conditions):
            return rules(rows, "development", {"orders/orders-api": list(conditions)})

        self.assertEqual(extend(good)["groups"][0], baseline)
        for bad in (
            dict(good, disable="PFReleaseMismatch"),
            dict(good, category="security"),
            dict(good, metric="app_a{} or vector(1)"),
            dict(good, above=False),
        ):
            with self.assertRaises(ValueError):
                extend(bad)
        with self.assertRaises(ValueError):
            rules(rows, "development", {"other/team": [good]})
        with self.assertRaises(ValueError):
            rules(rows, "production")
