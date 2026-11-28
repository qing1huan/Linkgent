import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from examples.fixture import ROOT, SOURCE
from linkgent import git
from linkgent.common import Problem
from linkgent.core import Core
from tests import test_flow
from tests.test_flow import FIX


class Recovery(unittest.TestCase):
    setUp = test_flow.Flow.setUp
    track_database = test_flow.Flow.track_database
    call = test_flow.Flow.call
    start = test_flow.Flow.start
    tool = test_flow.Flow.tool
    submit = test_flow.Flow.submit
    manual = test_flow.Flow.manual
    review = test_flow.Flow.review

    def interrupted(self, point, diverge=False):
        a, _ = self.manual("verify")
        self.call("import", **a)
        candidate = self.review()["candidateSha"]
        self.core.s.db.close()
        # This is a disposable daemon kernel process, terminated at an exact persistence boundary.
        code = """
import os,sys
from pathlib import Path
from linkgent.core import Core
core = Core(Path(sys.argv[1]), fault=lambda point: os._exit(81) if point==sys.argv[2] else None)
core.recover()
core.pump()
"""
        proc = subprocess.run(
            [sys.executable, "-c", code, str(self.root / "private"), point], cwd=ROOT, timeout=20
        )
        self.assertEqual(proc.returncode, 81)
        if diverge:
            head = git.ref_head(self.repo)
            third = git.commit(
                self.repo, git.tree(self.repo, git.entries(self.repo, head)), "external update", head
            )
            git.cas(self.repo, third, head)
        self.core = Core(self.root / "private")
        self.track_database(self.core)
        self.core.recover()
        self.core.pump()
        if diverge:
            self.assertEqual(self.call("status")["reason"], "MERGE_DIVERGED")
            self.assertEqual(git.ref_head(self.repo), third)
        else:
            self.assertEqual(git.ref_head(self.repo), candidate)
            self.assertEqual(self.call("status")["state"], "DONE")
            self.assertEqual(
                len(self.core.s.rows("SELECT id FROM integration_ops WHERE status='done'")), 1
            )
            self.assertEqual(len(self.core.s.rows("SELECT seq FROM events WHERE kind='integrated'")), 1)
        self.assertFalse(self.core.s.rows("SELECT * FROM leases"))

    def test_kill_before_intent(self):
        self.interrupted("before_intent")

    def test_kill_after_intent(self):
        self.interrupted("after_intent")

    def test_kill_after_ref(self):
        self.interrupted("after_ref")

    def test_third_head_never_rolled_back(self):
        self.interrupted("after_ref", True)

    def test_checked_out_integration_waits(self):
        a, _ = self.manual("verify")
        self.call("import", **a)
        self.review()
        other = self.root / "checked-out"
        git.git(self.repo, "worktree", "add", str(other), "linkgent/integration")
        self.core.pump()
        self.core.pump()
        self.assertEqual(self.call("status")["reason"], "REF_CHECKED_OUT")
        self.assertEqual(git.ref_head(self.repo), self.base)
        git.git(self.repo, "worktree", "remove", str(other))
        self.call("reconcile")
        self.assertEqual(git.ref_head(self.repo), self.call("status")["candidateSha"])

    def test_mutation_during_capture(self):
        h = self.call("export")
        path = Path(h["directory"]) / SOURCE
        original = git.sample
        first = True

        def changing(*args):
            nonlocal first
            result = original(*args)
            if first:
                path.write_text(FIX)
                first = False
            return result

        with patch("linkgent.git.sample", changing), self.assertRaises(Problem) as error:
            self.call("preview", handoff=h["handoffId"])
        self.assertEqual(error.exception.code, "SOURCE_CHANGED")
        self.assertEqual(self.call("status")["reason"], "INTERACTIVE_HANDOFF")

    def test_stable_point_after_unconfirmed_writer(self):
        self.start()
        (self.work / "src/before").write_text("captured")
        self.call("checkpoint")
        (self.work / "src/after").write_text("still writing")
        self.core.recover()
        self.assertEqual(self.call("status")["reason"], "RECOVERED_CHECKPOINT")
        h = self.call("export")
        copy = Path(h["directory"])
        self.assertTrue((copy / "src/before").exists())
        self.assertFalse((copy / "src/after").exists())
        self.assertTrue((self.work / "src/after").exists())
        self.assertFalse(self.core.s.rows("SELECT * FROM leases"))

        receipt = dict(handoff=h["handoffId"], action="resume")
        self.call("import", **receipt, confirm=self.call("preview", **receipt)["digest"])
        self.start()
        (self.work / SOURCE).write_text(FIX)
        self.submit("after-recovery")
        self.assertEqual(self.call("status")["reason"], "REVIEW_REQUIRED")

    def test_windows_names_protected_rename_and_nested_repo(self):
        for path in ("../else", "src/CON.txt", "src/file:stream", "src/file. ", ".GIT/config"):
            with self.subTest(path=path), self.assertRaises(Problem):
                git.safe_parts(path)
        with self.assertRaises(Problem):
            git.portable({"src/Foo/a", "src/foo/b"})
        self.start()
        (self.work / ".nexus/SPEC.md").rename(self.work / "src/spec.md")
        with self.assertRaises(Problem):
            self.call("export")
        self.assertFalse(self.core.s.rows("SELECT * FROM leases"))

    def test_external_symlink_refused(self):
        if os.name == "nt":
            self.skipTest("POSIX link creation")
        self.start()
        (self.work / "src/link").symlink_to(self.repo / SOURCE)
        self.submit()
        self.assertEqual(self.call("status")["reason"], "UNSAFE_LINK")

    def test_nested_repo_and_gitlink(self):
        self.start()
        path = self.work / "src/nested"
        path.mkdir()
        git.git(path, "init", "--template=", "-q")
        with self.assertRaises(Problem) as err:
            self.call("checkpoint")
        self.assertEqual(err.exception.code, "NESTED_REPO")
        path.rename(self.root / "moved")
        head = git.sha(self.work, "HEAD")
        git.git(self.work, "update-index", "--add", "--cacheinfo", f"160000,{head},src/module")
        with self.assertRaises(Problem):
            self.call("checkpoint")

    def test_broken_external_gate_is_infrastructure(self):
        self.start()
        (self.work / SOURCE).write_text(FIX)
        evidence = {"candidateSha": "unused", "checks": [], "error": "ISOLATION_UNAVAILABLE"}
        with patch("linkgent.gates.run", return_value=("infra_error", evidence)):
            self.submit()
        st = self.call("status")
        self.assertEqual(
            (st["reason"], st["failures"], st["infraErrors"]), ("ISOLATION_UNAVAILABLE", 0, 1)
        )
