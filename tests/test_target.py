import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import yaml
from test_handoff import ROOT, plan, env, settings


class Target(unittest.TestCase):
    def test_scoped_jobs(self):
        cfg = settings()
        project = "example-mgmt"
        req = dict(env(), managementTarget=hashlib.sha256(project.encode()).hexdigest())

        def installer(p):
            return f"pf-child-installer@{p}.iam.gserviceaccount.com"

        plan.validate_bootstrap(cfg, req, installer(project), project)
        for prefix, other in (("example", "other-mgmt"), ("other", project)):
            with self.assertRaisesRegex(ValueError, "target"):
                plan.validate_bootstrap(dict(cfg, projectPrefix=prefix), req, installer(other), other)
        with tempfile.TemporaryDirectory() as tmp:
            chart = Path(tmp) / "apps"
            shutil.copytree(ROOT / "apps", chart)
            (chart / "files/staging.json").write_text(json.dumps(dict(env("staging"), bootstrap=False)))
            for target in (project, "other-mgmt"):
                (chart / "files/dev.json").write_text(json.dumps(req))
                cmd = [os.environ.get("HELM", "helm"), "template", "management-root", str(chart),
                       "--set", f"gitOwner=example-enterprise,managementProject={target},installerEmail={installer(target)},"
                       f"kccEmail=pf-management-kcc@{target}.iam.gserviceaccount.com"]
                docs = list(yaml.safe_load_all(subprocess.check_output(cmd)))
                self.assertEqual(len([d for d in docs if d["kind"] == "Job"]), 2 if target == project else 0)
                if target != project:
                    self.assertEqual([d["rules"] for d in docs if d["kind"] == "Role"
                                      and d["metadata"].get("namespace") in ("environments", "platform-access")],
                                     [[], [], []])
            for bad in ("", None, False, "x" * 64):
                (chart / "files/dev.json").write_text(json.dumps(dict(req, managementTarget=bad)))
                self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
