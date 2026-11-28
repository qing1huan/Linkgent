import unittest
from pathlib import Path
from unittest.mock import patch

from linkgent import git
from linkgent.common import Problem
from tests import test_flow


class Edges(unittest.TestCase):
    setUp = test_flow.Flow.setUp
    track_database = test_flow.Flow.track_database
    call = test_flow.Flow.call
    start = test_flow.Flow.start
    tool = test_flow.Flow.tool
    submit = test_flow.Flow.submit
    manual = test_flow.Flow.manual
    review = test_flow.Flow.review

    def test_control_request_replay_same_run_no_saved_bearer(self):
        a = dict(profile="simulated", requestId="start-one")
        first = self.call("start", **a)
        self.assertEqual(first, self.call("start", **a))
        cached = self.core.s.one("SELECT result FROM control_requests WHERE request='start-one'")[
            "result"
        ]
        self.assertNotIn(first["runToken"], cached)
        with self.assertRaises(Problem):
            self.call("start", profile="antigravity-interactive", requestId="start-one")
        self.assertEqual(len(self.core.s.rows("SELECT id FROM runs")), 1)

    def test_exit_without_note_keeps_failed_check_and_untracked_file(self):
        self.start()
        self.submit()
        failed = self.call("status")["gate"]
        self.start()
        (self.work / "src/progress").write_text("partial edit")
        self.call("simulate", event="PROCESS_EXIT")
        h = self.call("export")
        page = Path(h["instructions"]).read_text()
        self.assertIn("src/progress", page)
        self.assertIn("ordered_replay = False", page)
        self.assertIn(failed["candidateSha"], page)
        self.assertEqual((Path(h["directory"]) / "src/progress").read_text(), "partial edit")

    def test_lost_dangling_candidate_restored(self):
        a, _ = self.manual("verify")
        self.call("import", **a)
        review = self.review()
        git.git(self.repo, "prune", "--expire=now")
        self.core.pump()
        self.core.pump()
        self.assertEqual(git.ref_head(self.repo), review["candidateSha"])
        self.assertEqual(self.call("status")["state"], "DONE")

    def test_contract_changed_after_review(self):
        a, _ = self.manual("verify")
        self.call("import", **a)
        self.review()
        files = git.entries(self.repo, self.base)
        files[".nexus/CONTRACTS/events.md"] = ["100644", git.save_blob(self.repo, b"changed contract")]
        newer = git.commit(self.repo, git.tree(self.repo, files), "new contract", self.base)
        git.cas(self.repo, newer, self.base)
        self.core.pump()
        self.core.pump()
        self.assertEqual(self.call("status")["reason"], "CONTRACT_CHANGED")
        self.assertEqual(git.ref_head(self.repo), newer)

    def test_live_profile_auth_block_keeps_clean_baseline(self):
        with (
            patch(
                "linkgent.provider.probe",
                return_value={
                    "handshake": True,
                    "auth": "chatgpt",
                    "plan": "unknown",
                    "eligible": False,
                },
            ),
            patch("linkgent.provider.ManagedRun") as managed,
        ):
            t = self.call("start", profile="codex-local", authorize=True)
            self.assertEqual(t["reason"], "AUTH_REQUIRED")
            managed.assert_not_called()
            self.assertEqual(git.ref_head(self.repo), self.base)
