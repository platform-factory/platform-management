"""Install one local Argo CD and hand off the child cluster to its own Git root."""

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import runner
from plan import (
    check,
    child_values,
    environment,
    pin,
    project_ids,
    public_domain,
    resource,
    validate_bootstrap,
)

ARTIFACTS = {
    "kubectl": (
        "https://dl.k8s.io/release/v1.35.2/bin/linux/amd64/kubectl",
        "924eb50779153f20cb668117d141440b95df2f325a64452d78dff9469145e277",
    ),
    "helm.tgz": (
        "https://get.helm.sh/helm-v3.19.4-linux-amd64.tar.gz",
        "759c656fbd9c11e6a47784ecbeac6ad1eb16a9e76d202e51163ab78504848862",
    ),
    "argo.tgz": (
        "https://github.com/argoproj/argo-helm/releases/download/argo-cd-10.2.2/argo-cd-10.2.2.tgz",
        "4ee0aa7e01697f230c6e946fd5757f61503287db9af2d2d6bb975874ff6393b4",
    ),
}
BOUND = "platform.thecloudgeek.io/cluster-id"
HEALTH = """local h = {status = "Progressing", message = "Waiting for child"}
if obj.status ~= nil and obj.status.health ~= nil then
  if obj.status.sync == nil or obj.status.sync.status ~= "Synced" then return h end
  if obj.spec.source and obj.spec.source.targetRevision ~= "main" and
     obj.status.sync.revision ~= obj.spec.source.targetRevision then return h end
  if obj.operation ~= nil then return h end
  if obj.status.operationState and obj.status.operationState.phase ~= "Succeeded" then
    local phase = obj.status.operationState.phase
    if phase == "Failed" or phase == "Error" then
      h.status = "Degraded"
      h.message = "Child synchronization failed"
    end
    return h
  end
  h.status = obj.status.health.status or "Progressing"
  h.message = obj.status.health.message or ""
end
return h"""
# Chart 10.2.2 defaults to v3.4.6. v3.4.19 fixes the 15 December 2026 advisories.
ARGO_TAG = "v3.4.19"
INSTALL_VALUES = {
    "global": {"image": {"tag": ARGO_TAG}},
    "dex": {"enabled": False},
    "configs": {
        "cm": {
            "admin.enabled": "false",
            "resource.customizations.health.argoproj.io_Application": HEALTH,
        }
    },
}
ROOT_NAME = "workload-root"


def tools():
    for name, (url, digest) in ARTIFACTS.items():
        with urlopen(url, timeout=90) as r, open(name, "wb") as dest:
            shutil.copyfileobj(r, dest)
        with open(name, "rb") as f:
            check(
                hashlib.file_digest(f, "sha256").hexdigest() == digest,
                f"unexpected digest for {name}",
            )
    with tarfile.open("helm.tgz") as archive, open("helm", "wb") as dest:
        shutil.copyfileobj(archive.extractfile("linux-amd64/helm"), dest)
    for item in ("helm", "kubectl"):
        Path(item).chmod(0o700)


def root(cfg, cluster_id, domain=""):
    check(pin(cfg.get("fleetRevision")), "immutable fleet revision required")
    helm = {"valuesObject": child_values(cfg)}
    owner = helm["valuesObject"]["gitOwner"]
    if domain:
        # Routes render from the same reviewed revision as the cluster's root.
        helm["valuesObject"]["publicRoutes"] = {
            "domain": domain,
            "revision": cfg["fleetRevision"],
        }
    if environment(cfg) != "development":
        helm["valueFiles"] = [f"values-{environment(cfg)}.yaml"]
    return {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"name": ROOT_NAME, "namespace": "argocd", "annotations": {BOUND: cluster_id}},
        "spec": {
            "project": "default",
            "source": {
                "repoURL": f"https://github.com/{owner}/platform-config.git",
                "targetRevision": cfg["fleetRevision"],
                "path": "fleet/dev",
                "helm": helm,
            },
            "destination": {"server": "https://kubernetes.default.svc", "namespace": "argocd"},
        },
    }


def verify(cfg, env, obj, live):
    host = project_ids(cfg)[0]
    check(
        obj
        and runner.ready(obj)
        and obj["metadata"]["name"] == env["cluster"]
        and env["environment"] == environment(cfg)
        and obj["metadata"]["annotations"]["cnrm.cloud.google.com/project-id"] == host,
        "unexpected cluster owner",
    )
    check(
        live["name"] == env["cluster"]
        and live["location"] == env["region"]
        and live["id"]
        and live["status"] == "RUNNING",
        "unexpected cluster identity or status",
    )
    control = live["controlPlaneEndpointsConfig"]
    endpoint = control["dnsEndpointConfig"]["endpoint"]
    check(
        endpoint
        and endpoint.endswith(".gke.goog")
        and all(c.isalnum() or c in ".-" for c in endpoint),
        "unexpected DNS endpoint",
    )
    check(not control.get("ipEndpointsConfig", {}).get("enabled", False), "unexpected IP endpoint")
    observed = obj["status"]["observedState"]["controlPlaneEndpointsConfig"]["dnsEndpointConfig"][
        "endpoint"
    ]
    check(observed == endpoint, "Config Connector endpoint differs from GKE")
    return endpoint


def connect(cfg, env):
    cluster = env["cluster"]
    obj = runner.call(resource("ContainerCluster", cluster))
    host = project_ids(cfg)[0]
    token_url = (
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
    )
    cluster_url = f"https://container.googleapis.com/v1/projects/{host}/locations/{env['region']}/clusters/{cluster}"
    for n in range(31):
        try:
            with urlopen(
                Request(token_url, headers={"Metadata-Flavor": "Google"}), timeout=12
            ) as response:
                token = json.load(response)["access_token"]
            with urlopen(
                Request(cluster_url, headers={"Authorization": "Bearer " + token}), timeout=20
            ) as response:
                live = json.load(response)
            break
        except HTTPError as e:
            if n == 30 or e.code not in (401, 403, 429, 500, 503):
                raise
            time.sleep(5)
    endpoint = verify(cfg, env, obj, live)
    kubeconfig = {
        "apiVersion": "v1",
        "kind": "Config",
        "current-context": "target",
        "contexts": [{"name": "target", "context": {"cluster": "target", "user": "installer"}}],
        "users": [{"name": "installer", "user": {"token": token}}],
        "clusters": [{"name": "target", "cluster": {"server": "https://" + endpoint}}],
    }
    path = Path.cwd() / "config"
    path.write_text(json.dumps(kubeconfig))
    os.environ["KUBECONFIG"] = str(path)
    return live["id"]


def kubectl(*args, doc=None):
    return subprocess.check_output(
        ["./kubectl", "--request-timeout=60s", *args],
        input=json.dumps(doc) if doc is not None else None,
        text=True,
    )


def wait_for_nodes():
    """The cluster GET can work before DNS endpoint access has propagated."""
    deadline = time.monotonic() + 150
    while True:
        try:
            nodes = json.loads(kubectl("get", "nodes", "-o", "json"))["items"]
        except subprocess.CalledProcessError:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "child API unavailable after waiting for installer access"
                ) from None
        else:
            if any(
                c["type"] == "Ready" and c["status"] == "True"
                for n in nodes
                for c in n["status"].get("conditions", [])
            ):
                return
            check(time.monotonic() < deadline, "no Ready node")
        time.sleep(10)


def install(cfg, cluster_id, domain=""):
    desired = root(cfg, cluster_id, domain)
    wait_for_nodes()
    ns = kubectl("get", "ns", "argocd", "--ignore-not-found", "-o", "json")
    if ns:
        check(
            json.loads(ns)["metadata"].get("annotations", {}).get(BOUND) == cluster_id,
            "refusing to adopt an unknown Argo CD installation",
        )
    else:
        kubectl(
            "create",
            "-f",
            "-",
            doc={
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": {"name": "argocd", "annotations": {BOUND: cluster_id}},
            },
        )
    releases = json.loads(
        subprocess.check_output(["./helm", "list", "-n", "argocd", "--all", "-o", "json"])
    )
    check(
        all(r["name"] == "argo-cd" and r["chart"] == "argo-cd-10.2.2" for r in releases),
        "unexpected Helm release",
    )
    if not releases or releases[0]["status"] != "deployed":
        Path("values.json").write_text(json.dumps(INSTALL_VALUES))
        subprocess.run(
            [
                "./helm",
                "upgrade",
                "--install",
                "argo-cd",
                "./argo.tgz",
                "--namespace",
                "argocd",
                "-f",
                "values.json",
                "--wait",
                "--timeout",
                "12m",
            ],
            check=True,
        )
    current = kubectl(
        "-n", "argocd", "get", "application", ROOT_NAME, "-o", "json", "--ignore-not-found"
    )
    if current:
        check(
            json.loads(current)["metadata"].get("annotations", {}).get(BOUND) == cluster_id,
            "refusing to replace an unknown root",
        )
        observed = json.loads(current)["spec"]
        check(
            observed.get("source") == desired["spec"]["source"]
            and "sources" not in observed
            and "automated" not in observed.get("syncPolicy", {}),
            "refusing to migrate an installed root through the bootstrap job",
        )
    kubectl(
        "apply",
        "--server-side",
        "--field-manager=child-installer",
        "-f",
        "-",
        doc=desired,
    )
    app = json.loads(kubectl("-n", "argocd", "get", "application", ROOT_NAME, "-o", "json"))
    check(
        app["spec"]["source"] == desired["spec"]["source"]
        and "sources" not in app["spec"]
        and "automated" not in app["spec"].get("syncPolicy", {}),
        "unexpected child root source or sync mode",
    )
    print("Pinned child root installed. Manual sync and independent health verification required.")


def main():
    cfg, env = runner.settings()
    validate_bootstrap(cfg, env, os.environ["INSTALLER_EMAIL"], os.environ["MANAGEMENT_PROJECT"])
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as path:
        os.chdir(path)
        tools()
        install(cfg, connect(cfg, env), public_domain(env))


if __name__ == "__main__":
    main()
