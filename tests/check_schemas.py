"""Validate rendered KCC resources against verified upstream CRDs without applying them."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.request import urlopen

import jsonschema
import yaml

from test_handoff import env, plan, resources, settings
from test_adoption import example

UPSTREAM = "https://raw.githubusercontent.com/GoogleCloudPlatform/k8s-config-connector/e054b6f9780990ef3e60aa0cd17be8fa964cfdc0/config/crds/resources/apiextensions.k8s.io_v1_customresourcedefinition_"


def strict(schema):
    if not isinstance(schema, dict):
        return
    if schema.get("properties"):
        schema.setdefault("additionalProperties", False)
        for field in schema["properties"].values():
            strict(field)
    if "items" in schema:
        strict(schema["items"])


def download(url):
    # GitHub's file server answers 503 when it is busy, so try again before giving up.
    for wait in (2, 5, 10, 20, None):
        try:
            return urlopen(url, timeout=20).read()
        except HTTPError as exc:
            if exc.code < 500 or wait is None:
                raise
            time.sleep(wait)


def get_schema(kind):
    plural = plan.plural(kind)
    filename = plural + ".yaml"
    url = UPSTREAM + plural + "." + plan.GROUPS[kind] + ".cnrm.cloud.google.com.yaml"
    data = (args.cache / filename).read_bytes() if args.cache else download(url)
    plan.check(hashlib.sha256(data).hexdigest() == hashes[filename], "incorrect hash for " + kind)
    obj = yaml.safe_load(data)["spec"]
    plan.check(
        obj["names"]["plural"] == plural and obj["scope"] == "Namespaced",
        "unexpected scope or resource name",
    )
    version = next(v for v in obj["versions"] if v["name"] == "v1beta1" and v["served"])
    schema = version["schema"]["openAPIV3Schema"]
    strict(schema)
    return kind, jsonschema.Draft7Validator(schema)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cache", type=Path, help="directory holding CRD files named in schema-sha256.json"
    )
    args = parser.parse_args()
    hashes = plan.load(Path(__file__).with_name("schema-sha256.json"))
    with ThreadPoolExecutor(max_workers=4) as pool:
        schemas = dict(pool.map(get_schema, plan.GROUPS))
    for environment, slug in plan.TARGETS.items():
        for groups in ({}, {"orders-engineering": "orders@example.org"}):
            cfg = dict(settings(), groups=groups, environment=environment)
            target = env(slug)
            if environment == "production":
                snapshot = cfg["registry"]
                snapshot["domains"][0]["environments"].append(environment)
                target.update(domainRevision=snapshot["revision"],
                              registryDigest=plan.registry_digest(snapshot))
            docs = resources(cfg, target)
            for doc in docs:
                schemas[doc["kind"]].validate(doc)
            print(f"{environment}: {len(docs)} resources pass {len(schemas)} pinned schemas")
        candidate, request = example(environment)
        docs = resources(candidate, request)
        for doc in docs:
            schemas[doc["kind"]].validate(doc)
        print(f"Two domains in {environment}: {len(docs)} resources pass {len(schemas)} pinned schemas")
    for doc in resources(dict(settings(), reserveOrdersOnly=True)):
        schemas[doc["kind"]].validate(doc)
