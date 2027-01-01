"""The comparison of the five repositories, on small made-up copies of the other four. No external calls."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

from test_declared import LARGE, installed
from test_handoff import EXAMPLES, ROOT, plan, settings, use

SCRIPT = ROOT / "scripts/check_repositories.py"
VALUES = "platform-config/fleet/dev/values.yaml"
CATALOG = "platform-domains/catalog.yaml"
ORDERS = "platform-domains/domains/orders/domain.yaml"
NETWORK, ACCESS = "platform-network/scripts/check.py", "platform-access/scripts/check.py"
EDGE = "platform-network/live/network.yaml"
# The real scripts/check.py also reads the files. Here only the lists at the top matter.
LISTS = """from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
PREFIX = "example"
def problems(root):
    return []
"""


def comparison():
    spec = importlib.util.spec_from_file_location("check_repositories", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compare = comparison()


def write(path, *docs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n".join(yaml.safe_dump(doc, sort_keys=False) for doc in docs))


def build(root):
    """Write four repositories that agree with the declared environments."""
    marks = {name: plan.load(plan.HERE / (folder + ".json")) for name, folder in plan.TARGETS.items()}
    live, dev = marks["live"]["ranges"], marks["development"]["ranges"]
    write(root / VALUES, {
        "environments": {name: {"folder": folder, "production": marks[name]["production"]} for name, folder in plan.TARGETS.items()},
        "workloadRegistry": "us-central1-docker.pkg.dev/example-mgmt/workloads",
        "connection": {"receiver": "live", "region": "us-central1", "range": "10.43.0.0/24",
                       "senders": {"development": {"address": "10.20.0.250"}}},
    })
    for name in plan.TARGETS:
        if name != "development":
            write(root / f"platform-config/fleet/dev/values-{name}.yaml", {"releaseEnvironment": name})
    write(root / CATALOG, {"organization": "example-enterprise", "environments": list(plan.TARGETS)})
    write(root / ORDERS, {"name": "orders", "ownerGroup": "orders-engineering", "environments": list(plan.TARGETS)})

    pulls = []
    for name, folder in plan.TARGETS.items():
        cfg = dict(settings(), environment=name)
        (row,) = cfg["registry"]["domains"]
        row["environments"] = list(plan.TARGETS)
        objects = plan.standing_network(cfg, marks[name])
        place = {"namespace": "environments"}
        if name == "development":
            objects.append({"kind": "ComputeAddress", "metadata": place | {"name": "dev-shared"},
                            "spec": {"address": "10.20.0.250", "location": "us-central1"}})
        if name == "live":
            objects.append({"kind": "ComputeSubnetwork", "metadata": place | {"name": "live-connection"},
                            "spec": {"ipCidrRange": "10.43.0.0/24", "region": "us-central1"}})
        write(root / f"platform-network/{folder}/network.yaml", *objects)
        write(root / f"platform-access/{folder}/nodes.yaml", *plan.standing_grants(cfg))
        pulls.append({"kind": "IAMPolicyMember", "metadata": {"name": folder + "-image-pull"}})
    write(root / "platform-access/images/pull.yaml", *pulls)

    masters = {folder: marks[name]["ranges"]["master"] for name, folder in plan.TARGETS.items()}
    for file, lists in (
        (NETWORK, {"ENVIRONMENTS": masters, "PUBLIC": ["live"], "MANAGEMENT": list(plan.MANAGEMENT_RANGES),
                   "SENDERS": ["dev"], "RECEIVER": "live"}),
        (ACCESS, {"ENVIRONMENTS": {folder: ["orders"] for folder in masters}, "SCANNING": {folder: "201" for folder in masters},
                  "REGISTRY": "projects/example-mgmt/locations/us-central1/repositories/workloads"}),
    ):
        (root / file).parent.mkdir(parents=True, exist_ok=True)
        (root / file).write_text(LISTS + "".join(f"{name} = {value!r}\n" for name, value in lists.items()))


def without(*lines):
    """Take one line out of a file's contents. The names lead to it."""
    def change(doc):
        *way, last = lines
        for line in way:
            doc = doc[line]
        del doc[last]
    return change


def put(value, *lines):
    """Write another value on one line."""
    def change(doc):
        *way, last = lines
        for line in way:
            doc = doc[line]
        doc[last] = value
    return change


class Repositories(unittest.TestCase):
    def setUp(self):
        self.enterContext(installed(LARGE))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        build(self.root)

    def edit(self, file, change, kind=None):
        """Change one file, look at the answer, and put the file back. Returns every line of the answer."""
        path = self.root / file
        before = path.read_text()
        docs = list(yaml.safe_load_all(before))
        change(next(doc for doc in docs if kind is None or doc["kind"] == kind))
        write(path, *docs)
        try:
            return compare.problems(self.root)
        finally:
            path.write_text(before)

    def test_five_repositories_that_agree(self):
        self.assertEqual(compare.problems(self.root), [])

    def test_a_certificate_for_another_domain(self):
        for change in (put(["*.example.com"], "spec", "managed", "domains"), without("spec", "managed", "domains"),
                       without("spec", "managed")):
            self.assertEqual(
                self.edit(EDGE, change, "CertificateManagerCertificate"),
                ["live: CertificateManagerCertificate/live-edge in platform-network does not match this environment's settings."],
            )

    def test_a_service_that_gets_a_bucket_needs_its_allowance(self):
        live = "platform-config/fleet/dev/values-live.yaml"
        expected = "live: platform-config does not let orders/ledger reach a bucket: see allowances in fleet/dev/values-live.yaml"
        with installed(LARGE | {"live": LARGE["live"] | {"buckets": {"services": ["orders/ledger"]}}}):
            self.assertEqual(self.edit(live, put({"orders": {"ledger": {"bucket": True}}}, "allowances")), [])
            for given in (None, "x", {"orders": None}, {"orders": {"ledger": None}}, {"orders": {"ledger": {"bucket": False}}}):
                with self.subTest(given=given):
                    self.assertEqual(self.edit(live, put(given, "allowances")), [expected])
        # An empty line is the same as no line, as in the chart.
        with installed(LARGE | {"live": LARGE["live"] | {"buckets": None}}):
            self.assertEqual(compare.problems(self.root), [])
        for buckets in ("x", {"services": None}, {"services": [None]}):
            with self.subTest(buckets=buckets), installed(LARGE | {"live": LARGE["live"] | {"buckets": buckets}}):
                (line,) = compare.problems(self.root)
                self.assertTrue(line.startswith("live.json: buckets: "), line)

    def test_an_environment_that_is_left_over(self):
        folder = " has moon in scripts/check.py, but apps/files has no moon.json"
        name = " lists moon, which has no file in apps/files"
        for file, old, new, expected in (
            (NETWORK, "ENVIRONMENTS = {", "ENVIRONMENTS = {'moon': '172.24.0.0/28', ", "platform-network" + folder),
            (ACCESS, "ENVIRONMENTS = {", "ENVIRONMENTS = {'moon': ['orders'], ", "platform-access" + folder),
            (ACCESS, "SCANNING = {", "SCANNING = {'moon': '202', ", "platform-access" + folder),
            (VALUES, "environments:\n", "environments:\n  moon: {folder: moon, production: false}\n", "platform-config" + name),
            (CATALOG, "environments:\n", "environments:\n- moon\n", "platform-domains" + name),
        ):
            path = self.root / file
            before = path.read_text()
            self.assertIn(old, before)
            path.write_text(before.replace(old, new))
            with self.subTest(file=file):
                self.assertEqual(compare.problems(self.root), [expected])
            path.write_text(before)

    def test_a_file_that_is_not_complete_is_named(self):
        connection = f"{VALUES}: connection"
        for file, change, expected in (
            (VALUES, without("environments"), f"{VALUES}: environments should be a group of lines"),
            (VALUES, without("workloadRegistry"), f"{VALUES}: workloadRegistry should be text"),
            (VALUES, put(None, "connection"), f"{connection}: expected lines"),
            (VALUES, without("connection", "range"), f"{connection}: range should be text"),
            (VALUES, without("connection", "senders", "development", "address"), f"{connection}: development: address should be text"),
            (CATALOG, without("organization"), f"{CATALOG}: organization should be text"),
            (CATALOG, without("environments"), f"{CATALOG}: environments should be a list of names"),
            # YAML reads a name such as "no" as false.
            (CATALOG, put([False], "environments"), f"{CATALOG}: environments should be a list of names"),
            (ORDERS, without("name"), f"{ORDERS}: name should be text"),
            (ORDERS, without("ownerGroup"), f"{ORDERS}: ownerGroup should be text"),
            (ORDERS, without("environments"), f"{ORDERS}: environments should be a list of names"),
        ):
            with self.subTest(expected):
                (line,) = self.edit(file, change)
                self.assertTrue(line.startswith(expected), line)
        for file in (VALUES, CATALOG, ORDERS, NETWORK, "platform-config/fleet/dev/values-live.yaml"):
            path = self.root / file
            before = path.read_text()
            if path.suffix == ".yaml":
                for text in ("", "- a list\n", "not: [closed\n"):
                    path.write_text(text)
                    with self.subTest(file=file, text=text):
                        self.assertTrue([line for line in compare.problems(self.root) if line.startswith(file + ": ")])
            if "values-" not in file and file != ORDERS:  # Those two may be missing. Other lines say so.
                path.unlink()
                with self.subTest(file=file, text=None):
                    self.assertTrue([line for line in compare.problems(self.root) if file in line])
            path.write_text(before)

    def test_a_connection_that_differs(self):
        address, line = "platform-network has 10.20.0.250 in us-central1", "platform-network has 10.43.0.0/24 in us-central1"
        for change, expected in (
            (put("quality-checks", "connection", "receiver"), ["lets others into live"]),
            (put({}, "connection", "senders"), ["platform-network lets in ['dev']"]),
            (put("10.20.0.251", "connection", "senders", "development", "address"), [address]),
            (put("10.44.0.0/24", "connection", "range"), [line]),
            (put("europe-west1", "connection", "region"), [address, line]),
        ):
            with self.subTest(expected):
                found = self.edit(VALUES, change)
                self.assertEqual([said.endswith(end) for said, end in zip(found, expected, strict=True)], [True] * len(found), found)

    def test_a_values_file_for_another_environment(self):
        file = "platform-config/fleet/dev/values-live.yaml"
        expected = ["live: platform-config needs fleet/dev/values-live.yaml with releaseEnvironment: live"]
        self.assertEqual(self.edit(file, put("quality-checks", "releaseEnvironment")), expected)
        (self.root / file).unlink()
        self.assertEqual(compare.problems(self.root), expected)

    def test_a_connection_to_an_environment_that_is_gone(self):
        for change in (put({"address": "10.9.0.250"}, "connection", "senders", "moon"), put("moon", "connection", "receiver")):
            self.assertEqual(self.edit(VALUES, change), ["platform-config connects moon, which has no file in apps/files"])

    def test_a_declaration_that_is_not_complete_is_named(self):
        # In a copy, because the installer's code reads the real ones as soon as it is loaded.
        for contents in ([], {}, dict(LARGE["live"], ranges=None), "not JSON"):
            with self.subTest(contents=contents), tempfile.TemporaryDirectory() as tmp:
                for file in ("scripts/check_repositories.py", "apps/files/plan.py", "apps/files/runner.py"):
                    (Path(tmp) / file).parent.mkdir(parents=True, exist_ok=True)
                    (Path(tmp) / file).write_text((ROOT / file).read_text())
                text = contents if isinstance(contents, str) else json.dumps(contents)
                (Path(tmp) / "apps/files/live.json").write_text(text)
                done = subprocess.run([sys.executable, "-B", Path(tmp) / "scripts/check_repositories.py", self.root],
                                      capture_output=True, text=True)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn("Traceback", done.stderr)
                self.assertIn("live.json: ", done.stderr)


if __name__ == "__main__":
    unittest.main()
