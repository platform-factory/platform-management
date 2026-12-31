"""Synthetic settings and mocked local context queries only."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_handoff import ROOT  # noqa: E402  Also brings the tests' own environments.

sys.path.insert(0, str(ROOT / "scripts"))
import installer_window  # noqa: E402

NOW = datetime(2030, 1, 2, 12, tzinfo=timezone.utc)
CONTEXT = "private-management-context"


class InstallerWindow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = Path(tmp.name) / "settings.json"
        self.previous = Path(tmp.name) / "prior.json"
        self.cfg = json.loads((ROOT / "settings.example.json").read_text())
        self.cfg.update(enabled=True, installerExpiresAt="2030-01-02T18:00:00Z")
        self.previous.write_text(
            json.dumps(dict(self.cfg, installerExpiresAt="2030-01-01T12:00:00Z"))
        )

    def inspect(self, *, local=CONTEXT, compare=False, **changes):
        data = json.dumps(dict(self.cfg, **changes))
        self.settings.write_text(data)
        args = [CONTEXT, str(self.settings)]
        if compare:
            args.extend(["--previous", str(self.previous)])
        output = io.StringIO()
        response = subprocess.CompletedProcess([], 0, local + "\n")
        with patch("installer_window.subprocess.run", return_value=response) as command:
            with redirect_stdout(output), redirect_stderr(output):
                status = installer_window.main(args, now=NOW)
        command.assert_called_once_with(
            ["kubectl", "config", "get-contexts", "-o", "name", "--", CONTEXT],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(self.settings.read_text(), data)
        for private in (
            CONTEXT,
            self.cfg["billingAccount"],
            self.cfg["projectPrefix"],
            self.cfg["folderId"],
            str(self.settings),
            "private-value",
        ):
            self.assertNotIn(private, output.getvalue())
        return status, output.getvalue()

    def test_exact_cutoffs(self):
        status, text = self.inspect(compare=True)
        self.assertEqual(status, 0)
        self.assertIn("ACTIVE", text)
        self.assertIn("distinct grant", text)
        status, text = self.inspect(installerExpiresAt="2030-01-02T12:00:00Z")
        self.assertEqual(status, 1)
        self.assertIn("EXPIRED", text)
        self.assertEqual(self.inspect(installerExpiresAt="2030-01-02T18:00:01Z")[0], 2)
        self.assertIn(
            "deadlines", self.inspect(installerExpiresAt="2030-01-02T12:01:00Z")[1]
        )

    def test_stop_on_non_window_change(self):
        status, text = self.inspect(compare=True, reserveOrdersOnly=True)
        self.assertEqual(status, 2)
        self.assertIn("STOP", text)
        self.assertEqual(self.inspect(compare=True, reserveOrdersOnly=False)[0], 0)
        self.assertEqual(self.inspect(compare=True, environment="staging")[0], 2)
        self.assertEqual(self.inspect(environment="staging")[0], 0)

    def test_unknown_target_and_invalid_input(self):
        self.assertEqual(self.inspect(local="another-context")[0], 2)
        self.assertEqual(self.inspect(installerExpiresAt="private-value")[0], 2)
        self.assertEqual(self.inspect(unexpected="private-value")[0], 2)
        self.assertEqual(self.inspect(enabled=False)[0], 2)
