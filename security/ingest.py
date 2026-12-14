"""Match authenticated Alertmanager notifications to the trusted generated rule inventory."""

import argparse
import hashlib
import json
import tempfile
from datetime import datetime
from pathlib import Path

from custody import encode, utc
from routing import Router


def ingest(router, inventory, notification, received_at):
    """Transport authenticates the dedicated Alertmanager. No response URL is followed."""
    now = utc(received_at)
    batch = notification["alerts"]
    if (
        notification["version"] != "4"
        or notification["receiver"] != "pf-security-router"
        or notification.get("truncatedAlerts", 0) != 0
        or not isinstance(batch, list)
        or not 1 <= len(batch) <= 1000
    ):
        raise ValueError("invalid, truncated or unexpected Alertmanager notification")
    catalog = {}
    for group in inventory["groups"]:
        for rule in group["rules"]:
            catalog.setdefault(rule["alert"], []).append(rule["labels"])
    prepared = {}
    for row in batch:
        labels = row["labels"]
        matched = [
            known
            for known in catalog.get(labels["alertname"], ())
            if all(labels.get(k) == v for k, v in known.items())
        ]
        if len(matched) != 1 or row["status"] not in ("firing", "resolved"):
            raise ValueError("alert outside the trusted registration or category")
        # Fingerprint the trusted scope, start and remaining series labels locally.
        # Never expose alert annotations, endpoints or free text to the transport.
        start = datetime.fromisoformat(row["startsAt"].replace("Z", "+00:00"))
        if start.tzinfo is None or start > now:
            raise ValueError("invalid alert start")
        if row["status"] == "resolved":
            end = datetime.fromisoformat(row["endsAt"].replace("Z", "+00:00"))
            if end.tzinfo is None or not start <= end <= now:
                raise ValueError("invalid recovery time")
        key = hashlib.sha256(encode([labels, row["startsAt"]])).hexdigest()
        if key in prepared:
            raise ValueError("duplicate alert instance")
        prepared[key] = (row["status"], matched[0])

    for key, (state, rule) in prepared.items():
        if state == "firing":
            pending = router.fire(rule["category"], key, rule.get("owner"), received_at)
        else:
            pending = router.resolve(key, received_at)
        if pending:
            raise OSError("notification pending, retry with the same alert identity")
    return list(prepared)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inventory", type=Path)
    args = cli.parse_args()
    examples = Path(__file__).with_name("examples")
    inventory = json.loads(args.inventory.read_text())
    notification = json.loads((examples / "alerts.json").read_text())
    channels = []

    def deliver(channel, payload):
        channels.append((channel, payload["status"]))
        print(channel, payload["status"], payload["eventId"][:12])
        return True

    with tempfile.TemporaryDirectory() as temp:
        router = Router(
            Path(temp) / "local.db",
            json.loads((examples / "routes.json").read_text()),
            deliver,
        )
        keys = ingest(router, inventory, notification, "2026-12-13T12:00:00Z")
        for key, (recipient, _) in zip(keys, channels, strict=True):
            router.ack(key, recipient, "2026-12-13T12:01:00Z")
        for alert in notification["alerts"]:
            alert.update(status="resolved", endsAt="2026-12-13T12:02:00Z")
        ingest(router, inventory, notification, "2026-12-13T12:02:01Z")
        if channels != [
            (route, status)
            for status in ("firing", "resolved")
            for route in ("security", "platform", "orders")
        ]:
            raise RuntimeError("unexpected local receiver")
