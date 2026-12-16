import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from alerts import rules
from ingest import ingest
from routing import Router
from test_routing import BINDING, CONFIG, NOW

EXAMPLE = json.loads(
    Path(__file__).parents[1].joinpath("examples/alerts.json").read_text()
)


class Ingestion(unittest.TestCase):
    def setUp(self):
        self.pages = []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.router = Router(
            Path(tmp.name) / "pager.db",
            CONFIG,
            lambda channel, payload: self.pages.append((channel, payload["status"])),
        )
        self.inventory = rules([BINDING], "development")

    def test_replay_and_recovery(self):
        ids = ingest(self.router, self.inventory, EXAMPLE, NOW)
        self.assertEqual(ids, ingest(self.router, self.inventory, EXAMPLE, NOW))
        self.assertEqual(
            self.pages,
            [("security", "firing"), ("platform", "firing"), ("orders", "firing")],
        )
        end = deepcopy(EXAMPLE)
        for item in end["alerts"]:
            item.update(status="resolved", endsAt=NOW)
        self.assertEqual(ingest(self.router, self.inventory, end, NOW), ids)
        self.assertEqual(self.pages[-1], ("orders", "resolved"))

    def test_first_receiver_outage_does_not_starve_other_teams(self):
        attempts = []

        def send(channel, payload):
            attempts.append((channel, payload["deliveryId"]))
            return channel != "security"

        self.router.send = send
        with self.assertRaises(OSError):
            ingest(self.router, self.inventory, EXAMPLE, NOW)
        self.assertEqual(
            [channel for channel, _ in attempts], ["security", "platform", "orders"]
        )
        self.assertEqual(self.router.fire("app", "other", "orders-engineering", NOW), 0)
        self.assertEqual(attempts[-1][0], "orders")
        self.assertEqual(len(attempts), 4)
        retried = []
        restarted = Router(
            self.router.path,
            CONFIG,
            lambda channel, payload: retried.append((channel, payload["deliveryId"])),
        )
        ingest(restarted, self.inventory, EXAMPLE, NOW)
        self.assertEqual(retried, [attempts[0]])

    def test_missing_resolution_rolls_back_entire_batch(self):
        notification = deepcopy(EXAMPLE)
        notification["alerts"][-1].update(status="resolved", endsAt=NOW)
        with self.assertRaises(ValueError):
            ingest(self.router, self.inventory, notification, NOW)
        self.assertEqual(self.router.tick(NOW), 0)
        self.assertEqual(self.pages, [])

    def test_tampered_or_truncated_batch_rejected_before_routing(self):
        for key, value in (
            ("owner", "foreign"),
            ("category", "security"),
            ("alertname", "unknown"),
            ("environment", "staging"),
            ("domain", "returns"),
        ):
            batch = deepcopy(EXAMPLE)
            batch["alerts"][-1]["labels"][key] = value
            with self.assertRaises(ValueError):
                ingest(self.router, self.inventory, batch, NOW)
        for change in (
            {"truncatedAlerts": 1},
            {"receiver": "different"},
            {"version": "3"},
        ):
            with self.assertRaises(ValueError):
                ingest(self.router, self.inventory, EXAMPLE | change, NOW)
        self.assertEqual(self.pages, [])
