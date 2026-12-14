# Independent audit and response

The enterprise security team runs this integration in a separate identity and state boundary. Domain and management writers cannot change its settings, destination grants or retention. Apply reviewed configuration from the adopting enterprise. Files under `examples/` are disposable. A separate copy of the illustrative route map and retention profile is in `platform-policies/examples/security/`.

## Run an isolated exercise

Use Python 3.10+ from this directory. No cloud credentials or external receivers are involved.

```sh
python3 -B -m unittest discover -s tests -v
python3 -B exercise.py
bash check.sh
```

The first two commands need only the standard library. The last also needs the local sibling platform-domains checkout and its dependencies, Git and local Docker with the pinned Prometheus image. It runs two synthetic Git registrations, creates rules and validates them with promtool. The HTTP exercise uses loopback and a virtual clock. Acknowledgements are simulated.

## Ingest evidence and prove receipt

1. Have an authenticated reader resolve reviewer and actor IDs, check head, deployment target, provenance, policy digest and exception state before creating a record. Use `custody.record` for reviews, access events and exceptions. `custody.decision_event` accepts the evaluated release record. Use stable pseudonymous identifiers and controlled reason codes. Free-form descriptions, justifications and secret values remain outside event payloads.
2. Only a dedicated security ingestion identity may write to the selected event-writer project. Feed `custody.write` a short-lived credential from the trusted runner. Persist the event in an independently protected queue until a separate investigator can retrieve it with `custody.lookup` from the designated destination view and compare the entire record. Retry with the same event ID after a failed delivery. Cloud Logging acceptance alone gives no receipt guarantee.
3. Run `custody.coverage` on direct and inherited audit policy readbacks for each required service. Missing audit types, exemptions or a missing ancestor snapshot need investigation. Validate actual events and principal permissions independently. Compare normalized retention and lock readbacks with `custody.drift`. The only locking interface is a simulation.
4. Keep copies on the security project through retirement. Test investigation, failed deletion and failover notification using separately authorized operators before activation. The local `Vault` exercises authenticated receipts across restarts, including conflicting IDs and tampering. It relies on a trusted filesystem and key. It supplies no IAM or immutable storage proof.

A redacted destination query selects one synthetic record with `insertId="e-1" AND jsonPayload.event_id="e-1"`. Do not log raw response bodies, tokens or plan JSON.

## Generate and route alerts

Compile on each authoritative registration or policy change. Pass verified G01 records as a JSON array, never a workload-declared owner. The trusted loader selects extensions from the matching registered repository only. A workload may contribute namespaced integer thresholds over its own `app_*` metrics. It cannot supply a complete rule file, labels or a receiver.

```sh
python3 -B alerts.py bindings.json development --extensions examples/extensions.json > rules.yml
```

Install reviewed rules in the enterprise's Prometheus-compatible backend. Supply independent observations of workload health, controller readiness, grant changes, release comparisons and last delivery times for the named `pf_*` series. Sender timestamps and collector process health alone do not establish receipt. Missing audit events and stale per-signal delivery are checked separately through `alerts.check_receipts`, using an independent destination probe and stable incident key throughout an outage.

Run the router under one active dispatcher per persistent database. Feed `Router.fire` the category, stable incident ID, trusted owner and UTC time. Drive `tick` on a separate schedule faster than the enterprise escalation deadline. A callback returning false or raising an I/O error leaves delivery queued. Backends deduplicate by `deliveryId`. Alert each owner, then the independent fallback on a missed acknowledgement. Unresolved teams go directly to fallback, then infrastructure. Infrastructure events use the platform channel. Audit loss and cross-domain security events use security. Authentication of receiver callbacks and operator identity belongs at the enterprise transport boundary. Only confirmed delivery can be acknowledged via `ack`. Call `resolve` on verified recovery, using a fresh incident ID for a later recurrence.

A nonzero pending count requires attention. An outage of the dispatcher itself needs external monitoring and manual escalation. Pause rollout on missing evidence, check receipt and credentials, preserve the last working route and verify the gap before resuming. No real pages, on-call coverage, credential issuance or live enforcement were tested here.

## Receive generated alert rules

The router stores a validated batch in one transaction before delivery. A failed receiver leaves its own page pending while the other teams still receive theirs. Retry the original batch on a delivery error. Previously confirmed deliveries are skipped. Run `tick` independently to retry every pending page and escalate missed acknowledgements.

Run `bash check.sh` for the full local example. It generates the trusted inventory from two registrations, runs promtool against [sample time series](examples/alert-tests.yml), and verifies exporter failures, audit delivery errors, a missing authentication receipt and resolution. It also ingests [a synthetic Alertmanager v4 webhook](examples/alerts.json) and dispatches to disposable receivers with simulated acknowledgements. Reuse the generated JSON rule file from the command above for just the webhook demonstration.

```sh
python3 -B ingest.py rules.yml
```

At the trusted transport boundary, authenticate the sending Alertmanager and restrict it to the designated instance and environment. Configure the receiver name `pf-security-router`, send resolved alerts and keep batches within the 1,000-item limit. Pass a decoded batch, the protected compiled inventory and the trusted receive time to `ingest.ingest`. Each alert must match a unique generated rule and all protected labels. Unrecognized, spoofed or truncated batches fail before dispatch. Keep the incident identity stable across retries. Never trust a URL, owner or free-form annotations from a sender. Keep the previous protected rule inventory available through pending resolutions when migrating registrations.

An independent backend probe must report receipt timestamps as Unix seconds. Maintain one `pf_audit_receipt_seconds` series per environment and stream (`security`, `authentication`, `audit`) plus one `pf_signal_receipt_seconds` per environment, domain, workload and signal (`metrics`, `logs`, `traces`). Missing, future or five-minute-old observations trigger the missing-delivery expressions. The separate Python probe uses the three stream names and `domain/workload/signal` as receipt keys. Keep its incident ID scoped to the environment. Map audit ingestion failures to `pf_audit_delivery_errors_total` and Collector exporter errors to `otelcol_exporter_send_failed_{metric_points,log_records,spans}_total`, using trusted scrape labels. Check the deployed version's actual names and install recording rules for any differences. This exercise tests synthetic counters and does not install enterprise scrapers or authenticate live webhook senders.
