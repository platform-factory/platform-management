"""Validate environment-specific assignments. Send cleartext to kubeseal only over stdin."""

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from security.custody import encode

from .access import SLUG, require


def declarations(values, approved):
    """Attach independently reviewed declarations to a strict registered handoff only."""
    env = values["environment"]
    require(
        values.get("controllers", {}).get("environment") == env
        and re.fullmatch("[a-f0-9]{40}", values["controllers"]["secretsRevision"]),
        "sealing_unavailable",
    )
    requested = {}
    for row in approved:
        require(
            set(row) == {"environment", "domain", "workload", "secret"}
            and row["environment"] == env,
            "wrong_secret_environment",
        )
        workload, domain, name = row["workload"], row["domain"], row["secret"]
        require(
            SLUG.fullmatch(workload)
            and SLUG.fullmatch(domain)
            and name in {workload + "-app", workload + "-otlp"},
            "secret_scope_mismatch",
        )
        names = requested.setdefault((domain, workload), [])
        require(name not in names, "ambiguous_secret")
        names.append(name)
    domains = []
    for scope in values["approvedDomains"]:
        rows = []
        for binding in scope["bindings"]:
            names = requested.pop((scope["name"], binding["name"]), [])
            rows.append(dict(binding, secretNames=sorted(names)))
        domains.append(dict(scope, bindings=rows))
    require(not requested, "unregistered_secret_target")
    return dict(values, approvedDomains=domains)


def seal(assignment, data, certificate, trusted_certificates):
    """The platform pins one distinct public certificate per environment, outside workload Git."""
    env, domain, workload, name = (
        assignment[k] for k in ("environment", "domain", "workload", "secret")
    )
    require(
        SLUG.fullmatch(env)
        and SLUG.fullmatch(domain)
        and SLUG.fullmatch(workload)
        and not domain.startswith(("platform-", "kube-", "gke-", "cnrm-"))
        and domain
        not in {"default", "observability", "environments", "monitoring", "argocd"}
        and name in {workload + "-app", workload + "-otlp"},
        "wrong_secret_scope",
    )
    require(
        len(set(trusted_certificates.values())) == len(trusted_certificates)
        and hashlib.sha256(certificate).hexdigest() == trusted_certificates.get(env)
        and b"PRIVATE KEY" not in certificate,
        "wrong_certificate",
    )
    require(
        data
        and all(
            re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,125}", key)
            and isinstance(value, bytes)
            and value
            for key, value in data.items()
        )
        and sum(map(len, data.values())) <= 524288,
        "invalid_secret_fields",
    )
    if name.endswith("-otlp"):
        require(set(data) == {"ca.crt", "tls.crt", "tls.key"}, "wrong_telemetry_fields")
    metadata = {"namespace": domain, "name": name}
    plain = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": metadata,
        "type": "Opaque",
        "data": {k: base64.b64encode(v).decode("ascii") for k, v in data.items()},
    }
    with tempfile.TemporaryDirectory() as home:
        path = Path(home) / "cert.pem"
        path.write_bytes(certificate)
        process = subprocess.run(
            ["kubeseal", "--cert", str(path), "--scope", "strict", "-o", "json"],
            input=encode(plain),
            capture_output=True,
            check=False,
            timeout=30,
            env={"PATH": os.environ["PATH"], "KUBECONFIG": os.devnull},
        )
    require(process.returncode == 0, "sealing_failed")
    doc = json.loads(process.stdout)
    encrypted = doc["spec"]["encryptedData"]
    require(
        set(encrypted) == set(data)
        and all(
            len(base64.b64decode(v, validate=True)) > 256 for v in encrypted.values()
        )
        and doc
        == {
            "kind": "SealedSecret",
            "apiVersion": "bitnami.com/v1alpha1",
            "metadata": metadata,
            "spec": {
                "template": {"metadata": metadata, "type": "Opaque"},
                "encryptedData": encrypted,
            },
        },
        "invalid_seal",
    )
    doc["spec"]["template"]["metadata"]["labels"] = {
        "platform.thecloudgeek.io/workload": workload
    }
    validate_sealed(assignment, doc)
    return doc


def validate_sealed(assignment, doc):
    """Disallow permissive scopes, extra templates, user annotations and plaintext."""
    metadata = {"namespace": assignment["domain"], "name": assignment["secret"]}
    template = dict(
        metadata, labels={"platform.thecloudgeek.io/workload": assignment["workload"]}
    )
    encrypted = doc["spec"]["encryptedData"]
    require(
        encrypted
        and all(
            re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,125}", k)
            and len(base64.b64decode(v, validate=True)) > 256
            for k, v in encrypted.items()
        )
        and doc
        == {
            "kind": "SealedSecret",
            "apiVersion": "bitnami.com/v1alpha1",
            "metadata": metadata,
            "spec": {
                "template": {"metadata": template, "type": "Opaque"},
                "encryptedData": encrypted,
            },
        },
        "invalid_secret_proposal",
    )
