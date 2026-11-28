import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from examples.fixture import CONTRACT, SOURCE, create_fixture, task_args
from linkgent import git
from linkgent.common import Problem
from linkgent.core import Core

FIX = "SELECT seq FROM events WHERE seq > ?1 ORDER BY seq;\n"


class Flow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "测试 空格"
        self.base = create_fixture(self.repo)
        self.core = Core(self.root / "private")
        self.track_database(self.core)
        self.call("init", repo=str(self.repo), base="HEAD")
        self.tid = self.call("create", **task_args(self.repo))["id"]
        self.call("lock")

    def track_database(self, core):
        self.addCleanup(core.s.db.close)

    def call(self, cmd, **a):
        return self.core.handle(cmd, dict(task=getattr(self, "tid", ""), **a))

    def start(self):
        run = self.call("start", profile="simulated")
        self.token = run["runToken"]
        self.work = Path(run["directory"])
        return run

    def tool(self, name, **a):
        return self.core.handle("nexus_" + name, dict(taskId=self.tid, **a), self.token, True)

    def submit(self, request="s1"):
        result = self.tool("submit_task", requestId=request, commitMessage="candidate")
        self.core.pump()
        return result

    def manual(self, mode="resume"):
        hand = self.call("export")
        work = Path(hand["directory"])
        (work / SOURCE).write_text(FIX)
        a = dict(handoff=hand["handoffId"], action=mode)
        preview = self.call("preview", **a)
        a["confirm"] = preview["digest"]
        return a, work

    def review(self):
        self.core.pump()
        status = self.call("status")
        self.call("review", decision="approve", candidate=status["candidateSha"])
        return status

    def test_closed_loop_failure_repairs_and_review(self):
        self.start()
        self.submit()
        t = self.call("status")
        self.assertEqual((t["state"], t["failures"]), ("READY", 1))
        self.assertFalse(t["gate"]["checks"][0]["passed"])
        self.start()
        self.assertEqual(self.tool("read_context")["latestGate"]["id"], t["lastGate"])
        (self.work / SOURCE).write_text(FIX)
        self.submit("s2")
        status = self.review()
        self.core.pump()
        self.core.pump()
        self.assertEqual(self.call("status")["state"], "DONE")
        self.assertEqual(git.ref_head(self.repo), status["candidateSha"])
        self.assertEqual(git.sha(self.repo, "HEAD"), self.base)

    def test_snapshots_restore_head_index_binary_untracked_and_links(self):
        self.start()
        path = self.work / SOURCE
        path.rename(self.work / "src/moved.sql")
        git.git(self.work, "add", "-A")
        git.git(self.work, "commit", "-qm", "rename")
        (self.work / "src/moved.sql").unlink()
        path.write_text("staged")
        git.git(self.work, "add", "--", SOURCE)
        path.write_text("unstaged")
        binary = bytes(range(256))
        (self.work / "src/new.bin").write_bytes(binary)
        (self.work / "src/.env").write_text("omitted test data")
        if os.name != "nt":
            (self.work / "src/run").write_text("text")
            (self.work / "src/run").chmod(0o755)
            (self.work / "src/link").symlink_to("events.sql")
        self.call("simulate", event="PROCESS_EXIT")
        h = self.call("export")
        copy = Path(h["directory"])
        self.assertEqual((copy / "src/new.bin").read_bytes(), binary)
        self.assertEqual((copy / SOURCE).read_text(), "unstaged")
        self.assertEqual(git.git(copy, "show", ":" + SOURCE), b"staged")
        self.assertFalse((copy / "src/moved.sql").exists())
        self.assertFalse((copy / "src/.env").exists())
        self.assertEqual(git.git(copy, "remote"), b"")
        self.assertFalse((copy / ".git/objects/info/alternates").exists())
        if os.name != "nt":
            self.assertTrue((copy / "src/link").is_symlink())
            self.assertTrue(os.access(copy / "src/run", os.X_OK))
        hand = json.loads(Path(h["manifest"]).read_text())
        self.assertEqual(hand["omitted"].get("credential"), 1)
        self.assertEqual(hand["noteSource"], "unknown")
        with self.assertRaisesRegex(Problem, "no longer active"):
            self.tool("write_handoff", summary="", nextStep="", blockers=[], requestId="late")

    def test_boundary_outside_unchanged_ref(self):
        self.start()
        (self.work / CONTRACT).write_text("unapproved")
        self.submit()
        self.assertEqual(self.call("status")["reason"], "OUTSIDE_OWNED_PATHS")
        self.assertEqual(git.ref_head(self.repo), self.base)
        self.assertIsNone(self.core.s.one("SELECT * FROM leases"))

    def test_import_replay_and_changed_copy(self):
        a, copy = self.manual()
        result = self.call("import", **a)
        self.assertEqual(self.call("import", **a), result)
        with self.assertRaises(Problem):
            self.call("import", **dict(a, action="verify"))
        (copy / SOURCE).write_text("late edit\n")
        with self.assertRaises(Problem):
            self.call("import", **a)
        self.start()
        self.assertEqual((self.work / SOURCE).read_text(), FIX)

    def test_mcp_binding_idempotent_submit_and_registry(self):
        self.start()
        with self.assertRaises(Problem):
            self.core.handle("nexus_read_context", dict(taskId="wrong"), self.token, True)
        leases = self.tool("check_lease", targetPaths=[SOURCE, CONTRACT])
        self.assertEqual(leases["paths"], {SOURCE: True, CONTRACT: False})
        a = dict(requestId="one", commitMessage="submit")
        first = self.tool("submit_task", **a)
        self.assertEqual(self.tool("submit_task", **a), first)
        with self.assertRaises(Problem):
            self.tool("submit_task", **dict(a, commitMessage="changed"))
        self.core.pump()
        self.assertEqual(len(self.core.s.rows("SELECT * FROM gate_results")), 1)
        with self.assertRaises(Problem):
            self.call("create", **task_args(self.repo))

    def test_budget_backoff_permission(self):
        self.start()
        t = self.call("simulate", event="RATE_LIMIT")
        self.assertEqual((t["failures"], t["rateLimits"], t["state"]), (0, 1, "COOLDOWN_WAIT"))
        with patch("linkgent.core.now", return_value=t["retryAt"] + 1):
            self.core.pump()
        self.start()
        t = self.call("simulate", event="PERMISSION_DENIED")
        self.assertEqual(t["failures"], 0)
        self.call("resume", profile="antigravity-interactive")
        h = self.call("export")
        a = dict(handoff=h["handoffId"], action="verify")
        self.call("import", **a, confirm=self.call("preview", **a)["digest"])
        self.core.pump()
        for i in range(2):
            self.start()
            self.submit(str(i))
        self.assertEqual(self.call("status")["reason"], "REPAIR_BUDGET")

    def test_review_binds_rebased_candidate(self):
        a, _ = self.manual("verify")
        self.call("import", **a)
        old = self.review()
        head = git.commit(
            self.repo, git.tree(self.repo, git.entries(self.repo, self.base)), "advance", self.base
        )
        git.cas(self.repo, head, self.base)
        self.core.pump()
        self.core.pump()
        t = self.call("status")
        self.assertEqual(t["reason"], "REVIEW_REQUIRED")
        self.assertNotEqual(old["candidateSha"], t["candidateSha"])
        with self.assertRaises(Problem):
            self.call("review", decision="approve", candidate=old["candidateSha"])

    def test_decisions_and_new_contract(self):
        self.start()
        first = self.tool(
            "record_decision",
            decision="Use ordered events",
            alternatives=[],
            evidenceRefs=[],
            requestId="dec",
        )
        self.call("decide", item=first["itemId"], version=1, decision="approve")
        self.start()
        self.assertIn("Use ordered events", self.tool("read_context")["decisions"])
        old = self.call("status")["contractSha"]
        change = self.tool(
            "propose_contract_change",
            contractFile=CONTRACT,
            proposal="New event contract",
            reason="user request",
            requestId="c",
        )
        self.call("decide", item=change["itemId"], version=1, decision="approve")
        self.assertNotEqual(old, self.call("status")["contractSha"])
        self.start()
        self.assertEqual((self.work / CONTRACT).read_text(), "New event contract")
        with self.assertRaises(Problem):
            self.call("decide", item=change["itemId"], version=1, decision="approve")

    def test_corrupt_artifact_stops_recovery(self):
        self.start()
        record = self.core.s.one("SELECT manifest FROM checkpoints WHERE task=?", self.tid)
        (self.core.root / "artifacts" / record["manifest"]).write_bytes(b"changed")
        self.core.recover()
        self.assertEqual(self.call("status")["reason"], "CORRUPT_ARTIFACT")
        self.assertEqual(git.ref_head(self.repo), self.base)
