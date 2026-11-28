import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from examples.fixture import ROOT
from linkgent import provider
from linkgent.cli import doctor
from linkgent.common import Problem
from linkgent.sqlgate import checks

STUB = str(ROOT / "tests/app_server_stub.py")


class Protocol(unittest.TestCase):
    def test_probe_missing_and_simulation(self):
        self.assertEqual(doctor(False, "linkgent-absent-codex")["codex"]["status"], "missing_cli")
        self.assertEqual(doctor(True)["codex"]["status"], "simulated")

    def test_real_wire_against_subscription_fixtures(self):
        for plan, kind, eligible in (
            ("signed_out", "signed_out", False),
            ("free", "chatgpt", False),
            ("apiKey", "apiKey", False),
            ("unknown", "chatgpt", False),
            ("plus", "chatgpt", True),
        ):
            with self.subTest(plan=plan):
                wire = provider.Wire([sys.executable, "-I", STUB, plan])
                try:
                    info = wire.handshake()
                    self.assertEqual((info["auth"], info["eligible"]), (kind, eligible))
                finally:
                    wire.close()

    def test_turn_permissions_limit_interrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            observed = []
            app = provider.ManagedRun(
                work,
                "fixture-token",
                "fixture-endpoint",
                "fixture-task",
                lambda k, d: observed.append((k, d)),
                model="fixture-fast",
            )
            wire = provider.Wire([sys.executable, "-I", STUB, "plus", str(work / "interrupt")])
            # Exercise the adapter's actual protocol methods; only the process and OS probe are fixtures.
            with (
                patch("linkgent.provider.sandbox.codex_probe", return_value=True),
                patch("linkgent.provider.Wire", return_value=wire),
            ):
                self.assertTrue(app.start()["eligible"])
                app.run()
                self.assertIn(("fault", {"reason": "RATE_LIMIT", "resetsAt": 123}), observed)
                self.assertIn(("permission", {"reason": "PERMISSION_DENIED"}), observed)
                self.assertIn(("activity", {"kind": "fileChange"}), observed)
                app.stop()
                self.assertTrue((work / "interrupt").exists())
                self.assertEqual(
                    json.loads((work / "interrupt").read_text())["params"],
                    {"threadId": "t", "turnId": "u"},
                )

    def test_timeout_terminates_owned_process(self):
        wire = provider.Wire([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            with self.assertRaises(Problem) as e:
                wire.call("initialize", {}, timeout=0.05)
            self.assertEqual(e.exception.code, "PROVIDER_TIMEOUT")
        finally:
            wire.close()
        self.assertIsNotNone(wire.proc.returncode)

    def test_query_gate_read_only(self):
        config = {
            "setup": ["CREATE TABLE events(seq INTEGER)"],
            "cases": [{"name": "read", "args": [], "rows": []}],
        }
        self.assertTrue(checks(config, "SELECT seq FROM events")[0]["passed"])
        self.assertEqual(checks(config, "DELETE FROM events")[0]["error"], "QUERY_REJECTED")
