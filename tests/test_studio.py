import http.client
import json
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

from examples.fixture import SOURCE, create_fixture
from linkgent import git, native, provider, studio_tasks
from linkgent.accounts import Accounts, official_login
from linkgent.common import Problem
from linkgent.conversations import Conversations
from linkgent.core import Core
from linkgent.studio import Studio

FIX = "SELECT seq FROM events WHERE seq > ?1 ORDER BY seq;\n"
PEER = Path(__file__).with_name("studio_peer.py").resolve()


@contextmanager
def offline_provider(root):
    original = provider.Wire
    with ExitStack() as stack:
        stack.enter_context(patch.object(native, "codex_executable", return_value=sys.executable))
        stack.enter_context(
            patch.object(
                provider,
                "Wire",
                side_effect=lambda _, cwd=None: original(
                    [sys.executable, "-I", str(PEER), str(root)], cwd=cwd
                ),
            )
        )
        yield


def until(check, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(0.03)
    raise AssertionError("Timed out waiting for local state")


class Workbench(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(offline_provider(self.root))

    def test_official_login_and_cancel(self):
        opened = []
        a = Accounts(self.root, opener=opened.append)
        a.begin("refresh")
        until(lambda: not a.status()["codex"]["job"])
        self.assertEqual(a.status()["codex"]["auth"], "signed_out")
        a.begin("login")
        until(lambda: not a.status()["codex"]["job"])
        info = a.status()["codex"]
        self.assertIsNone(info["error"])
        self.assertTrue(info["eligible"])
        self.assertEqual(opened, ["https://auth.openai.com/fixture"])
        self.assertIsNone(info["url"])
        self.assertFalse(official_login("http://localhost/login"))
        self.assertFalse(official_login("https://example.com/login"))
        (self.root / "pending-login").touch()
        a.begin("login")
        until(lambda: a.status()["codex"]["url"])
        a.cancel.set()
        until(lambda: not a.status()["codex"]["job"])
        self.assertEqual(a.status()["codex"]["error"], "LOGIN_CANCELLED")
        self.assertIn("account/login/cancel", (self.root / "calls").read_text())

    def test_native_chat_stream_resume_stop_and_reload(self):
        chats = Conversations(self.root)
        (self.root / "signed-in").touch()
        chat = chats.send(None, "第一回合", "r1")
        ident = chat["id"]
        until(lambda: chats.get(ident)["status"] == "complete")
        self.assertEqual(chats.get(ident)["messages"][-1]["text"], "收到：第一回合")
        self.assertEqual(chats.send(None, "第一回合", "r1")["id"], ident)
        with self.assertRaises(Problem):
            chats.send(None, "different", "r1")
        # Reopen the workbench and resume the existing native thread.
        chats = Conversations(self.root)
        chats.send(ident, "第二回合", "r2")
        until(lambda: chats.get(ident)["status"] == "complete")
        self.assertEqual(len(chats.get(ident)["messages"]), 4)
        chats.send(ident, "暂停测试", "r3")
        until(lambda: chats.get(ident)["messages"][-1]["text"] == "收到")
        chats.interrupt(ident)
        until(lambda: chats.get(ident)["status"] == "interrupted")
        self.assertEqual(chats.get(ident)["messages"][-1]["text"], "收到")
        calls = (self.root / "calls").read_text().splitlines()
        self.assertEqual(calls.count("thread/start"), 1)
        self.assertEqual(calls.count("thread/resume"), 2)
        self.assertEqual(calls.count("turn/interrupt"), 1)
        self.assertEqual(Conversations(self.root).get(ident), chats.get(ident))

    def test_chat_requires_native_signin(self):
        chats = Conversations(self.root)
        ident = chats.send(None, "hello", "1")["id"]
        until(lambda: chats.get(ident)["status"] == "failed")
        self.assertEqual(chats.get(ident)["error"], "AUTH_REQUIRED")
        self.assertNotIn("turn/start", (self.root / "calls").read_text())

    def studio(self):
        core = Core(self.root / "data")
        self.addCleanup(core.s.db.close)
        app = Studio(core)
        self.addCleanup(app.close)
        until(lambda: not app.accounts.status()["codex"]["job"])
        return app

    def test_loopback_session(self):
        app = self.studio()

        def request(method, path, body=None, **headers):
            client = http.client.HTTPConnection(app.host, timeout=4)
            try:
                client.request(method, path, body, headers)
                response = client.getresponse()
                return response.status, response.read()
            finally:
                client.close()

        self.assertIn("开始新的工作".encode(), request("GET", "/")[1])
        self.assertEqual(request("GET", "/", Host="example.test")[0], 403)
        headers = {
            "Content-Type": "application/json",
            "Origin": app.origin,
            "X-Linkgent-Session": app.token,
        }
        self.assertEqual(
            request("POST", "/api/state", b"{}", **dict(headers, Origin="https://example.test"))[0], 403
        )
        self.assertEqual(request("POST", "/api/state", b"{}", Origin=app.origin)[0], 403)
        status, body = request("POST", "/api/state", b"{}", **headers)
        self.assertEqual(status, 200)
        self.assertNotIn(app.token.encode(), body)
        self.assertEqual(json.loads(body)["result"]["recent"], [])

    def test_plain_git_repository_command_and_dirty_checkout(self):
        repo = self.root / "普通 仓库"
        repo.mkdir()
        git.git(repo, "init", "-q", "--initial-branch=main")
        file = repo / "code.txt"
        file.write_text("baseline")
        git.git(repo, "add", "--all")
        git.git(repo, "commit", "-qm", "baseline")
        file.write_text("local work")
        app = self.studio()
        details = app.action("repo/inspect", {"path": str(repo)})
        self.assertEqual(details["gates"], [])
        base = details["baseSha"]
        args = dict(
            repo=str(repo),
            baseSha=base,
            gate="",
            command='["python", "-V"]',
            owned=["**"],
            prompt="检查普通仓库",
            requestId="make",
            profile="antigravity-interactive",
        )
        with patch.object(native, "antigravity_path", return_value=None):
            t = app.action("task/new", args)
        self.assertEqual(t["reason"], "INTERACTIVE_HANDOFF")
        self.assertEqual((Path(t["handoff"]["directory"]) / "code.txt").read_text(), "baseline")
        self.assertIn("python", app.action("task/brief", {"id": t["id"]})["text"])
        self.assertFalse((repo / ".nexus").exists())
        self.assertEqual(file.read_text(), "local work")
        self.assertEqual(git.sha(repo, "HEAD"), base)
        app.action("task/cancel", {"id": t["id"], "requestId": "cancel"})

    def test_handoff_and_review_in_workspace(self):
        repo = self.root / "fixture"
        base = create_fixture(repo)
        app = self.studio()
        exe = str(self.root / "client")
        with (
            patch.object(native, "antigravity_path", return_value=exe),
            patch.object(native, "open_antigravity") as opened,
        ):
            with self.assertRaises(Problem):
                app.action("antigravity/confirm", {})
            app.action("antigravity/open", {})
            self.assertTrue(app.action("antigravity/confirm", {})["confirmed"])
            form = dict(
                repo=str(repo),
                baseSha=base,
                gate="events",
                command="",
                owned=["src/**"],
                prompt="修复事件游标",
                requestId="go",
                profile="antigravity-interactive",
            )
            t = app.action("task/new", form)
            opened.assert_called_with(exe, t["handoff"]["directory"])
            self.assertEqual(app.action("task/new", form)["id"], t["id"])
            self.assertEqual(opened.call_count, 2)  # Account login and one handoff.
            self.assertTrue(Accounts(app.core.root).status()["antigravity"]["confirmed"])
        (Path(t["handoff"]["directory"]) / SOURCE).write_text(FIX)
        args = dict(id=t["id"], handoff=t["handoff"]["handoffId"], requestId="preview")
        preview = app.action("task/preview", args)
        self.assertIn(SOURCE, preview["returnedChanges"])
        app.action(
            "task/import", dict(args, requestId="import", action="verify", digest=preview["digest"])
        )

        def reviewable():
            app.core.pump()
            return app.action("task/get", {"id": t["id"]})["reason"] == "REVIEW_REQUIRED"

        until(reviewable)
        diff = app.action("task/diff", {"id": t["id"]})
        self.assertIn("ORDER BY", diff["text"])
        app.action(
            "task/review",
            dict(id=t["id"], requestId="approve", candidate=diff["candidate"], decision="approve"),
        )

        def done():
            app.core.pump()
            return app.action("task/get", {"id": t["id"]})["state"] == "DONE"

        until(done)
        self.assertEqual(git.ref_head(repo), diff["candidate"])
        self.assertEqual(git.sha(repo, "HEAD"), base)

    def test_gate_command_arguments(self):
        self.assertEqual(studio_tasks.argv_for('python "test suite.py"'), ["python", "test suite.py"])
        with self.assertRaises(Problem):
            studio_tasks.argv_for("[]")
