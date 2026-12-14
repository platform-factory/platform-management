import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from test_routing import BINDING, CONFIG, NOW

from alerts import rules
from ingest import ingest
from routing import Router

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
