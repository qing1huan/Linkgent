import http.client
import json
import os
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


def stalled_download(folder, sender):
    # Hold an actual worker open, like a network read that has not returned.
    (folder / "partial.tgz").write_bytes(b"partial")
    sender.send(("progress", 12))
    time.sleep(60)


def ready_download(folder, sender):
    binary = folder / "package/bin" / ("codex.exe" if os.name == "nt" else "codex")
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"fixture")
    sender.send(("ready", None))


class DesktopDiscovery(unittest.TestCase):
    def test_windows_desktop_without_path_and_registered_store_on_other_drive(self):
        with tempfile.TemporaryDirectory(prefix="桌面 ") as tmp:
            root = Path(tmp).resolve()
            cache = root / "local/OpenAI/Codex/bin"
            packaged = root / "other volume/WindowsApps/OpenAI.Codex/app/resources/codex.exe"
            staged = cache / ".staging-012345/codex.exe"
            gui = packaged.parent.parent / "Codex.exe"
            for entry in (packaged, staged, gui):
                entry.parent.mkdir(parents=True, exist_ok=True)
                entry.touch()
                entry.chmod(0o755)
            with (
                patch.object(native.platform, "system", return_value="Windows"),
                patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local")}),
                patch.object(native, "windows_package_roots", return_value=(packaged.parents[2],)),
                patch.object(native.shutil, "which", return_value=None),
                patch.object(Path, "home", return_value=root / "home"),
            ):
                self.assertEqual(native.codex_executable(root / "private"), str(packaged))
                cache_binary = cache / "fb2111b91430cb17/codex.exe"
                cache_binary.parent.mkdir()
                cache_binary.touch()
                cache_binary.chmod(0o755)
                self.assertEqual(native.codex_executable(root / "private"), str(cache_binary))
                cache_binary.unlink()
                packaged.unlink()
                self.assertIsNone(native.codex_executable(root / "private"))

    def test_renamed_mac_desktop_bundle_in_user_applications(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "Applications/ChatGPT.app/Contents/Resources/codex"
            exe.parent.mkdir(parents=True)
            exe.touch()
            exe.chmod(0o755)
            with (
                patch.object(native.platform, "system", return_value="Darwin"),
                patch.object(Path, "home", return_value=root),
                patch.object(native.shutil, "which", return_value=None),
            ):
                self.assertEqual(native.codex_executable(root / "private"), str(exe))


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

    def test_detected_chatgpt_session_skips_download_and_login(self):
        (self.root / "signed-in").touch()
        app = self.studio()
        with patch.object(native, "prepared_codex", side_effect=AssertionError("Unexpected download")):
            app.action("codex/install", {})
            until(lambda: not app.accounts.status()["codex"]["job"])
        self.assertEqual(app.accounts.status()["codex"]["auth"], "chatgpt")
        self.assertNotIn("account/login/start", (self.root / "calls").read_text())

    def test_stop_stalled_install_cleans_staging_and_allows_retry(self):
        app = self.studio()
        tools = app.core.root / "tools"
        tools.mkdir()
        other = tools / "keep"
        other.write_bytes(b"untouched")
        dest = tools / native.CODEX_VERSION / "bin" / ("codex.exe" if os.name == "nt" else "codex")
        (self.root / "signed-in").touch()
        with patch.object(
            native,
            "codex_executable",
            side_effect=lambda root: sys.executable if dest.exists() else None,
        ):
            with patch.object(native, "_download_worker", stalled_download):
                app.action("codex/install", {})
                until(lambda: app.accounts.status()["codex"]["percent"] == 12)
                self.assertIn(app.action("codex/cancel-install", {})["codex"]["job"], ("install", ""))
                until(lambda: not app.accounts.status()["codex"]["job"])
                self.assertEqual(app.accounts.status()["codex"]["error"], "INSTALL_CANCELLED")
                self.assertEqual(list(tools.iterdir()), [other])
            with patch.object(native, "_download_worker", ready_download):
                app.action("codex/install", {})
                until(lambda: not app.accounts.status()["codex"]["job"])
                self.assertEqual(dest.read_bytes(), b"fixture")
                self.assertEqual(app.accounts.status()["codex"]["auth"], "chatgpt")
        self.assertEqual(other.read_bytes(), b"untouched")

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

    def test_native_model_picker_switch_and_midturn_message(self):
        (self.root / "signed-in").touch()
        app = self.studio()
        models = app.accounts.status()["codex"]["models"]
        self.assertEqual([m["model"] for m in models], ["fixture-primary", "fixture-fast"])
        self.assertTrue(models[0]["isDefault"])

        def send(prompt, req, model, ident=None):
            return app.action("chat/send", dict(prompt=prompt, requestId=req, id=ident, model=model))

        with self.assertRaises(Problem):
            send("test", "invalid", "private-model")
        ident = send("一", "first", "fixture-primary")["id"]
        until(lambda: app.chats.get(ident)["status"] == "complete")
        send("暂停测试", "second", "fixture-fast", ident)
        until(lambda: app.chats.get(ident)["activeRequest"] == "second")
        with self.assertRaises(Problem):
            app.chats.steer(ident, "继续", "extra", "first")
        with self.assertRaises(Problem):
            app.chats.steer(ident, "拒绝补充", "rejected", "second")
        app.chats.steer(ident, "请举例", "extra", "second")
        until(lambda: app.chats.get(ident)["status"] == "complete")
        self.assertEqual(app.chats.steer(ident, "请举例", "extra", "second"), app.chats.get(ident))
        with self.assertRaises(Problem):
            send("暂停测试", "second", "fixture-primary", ident)
        chat = Conversations(app.core.root).get(ident)
        self.assertEqual(chat["model"], "fixture-fast")
        self.assertEqual(
            [m.get("model") for m in chat["messages"] if m["role"] == "assistant"],
            ["fixture-primary", "fixture-fast"],
        )
        self.assertEqual(chat["messages"][-2]["steers"], "second")
        self.assertEqual(chat["messages"][-1]["text"], "已补充：请举例")
        self.assertEqual(
            (self.root / "turn-models").read_text().splitlines(), ["fixture-primary", "fixture-fast"]
        )
        self.assertEqual((self.root / "calls").read_text().splitlines().count("thread/start"), 1)

    def test_missing_catalog_and_legacy_conversation_keep_working(self):
        (self.root / "signed-in").touch()
        (self.root / "no-catalog").touch()
        app = self.studio()
        status = app.accounts.status()["codex"]
        self.assertTrue(status["handshake"])
        self.assertEqual(status["modelsError"], "MODEL_LIST_UNAVAILABLE")
        row = app.action("chat/send", {"prompt": "老会话", "requestId": "first"})
        ident = row["id"]
        until(lambda: app.chats.get(ident)["status"] == "complete")
        path = app.chats.folder / (ident + ".json")
        old = json.loads(path.read_text("utf8"))
        old.pop("model")
        for m in old["messages"]:
            m.pop("model", None)
        path.write_text(json.dumps(old), encoding="utf8")
        restored = Conversations(app.core.root)
        self.assertIsNone(restored.get(ident)["model"])
        restored.send(ident, "继续", "second")
        until(lambda: restored.get(ident)["status"] == "complete")
        self.assertEqual(len(restored.get(ident)["messages"]), 4)

    def test_repository_model_survives_handoff(self):
        (self.root / "signed-in").touch()
        repo = self.root / "repository"
        base = create_fixture(repo)
        app = self.studio()
        form = dict(
            repo=str(repo),
            baseSha=base,
            gate="events",
            command="",
            owned=["src/**"],
            prompt="更新查询",
            requestId="new",
            profile="codex-local",
            model="fixture-fast",
        )
        with patch.object(provider.sandbox, "codex_probe", return_value=False):
            task = app.action("task/new", form)
        self.assertEqual(task["model"], "fixture-fast")
        self.assertEqual(task["reason"], "ISOLATION_UNAVAILABLE")
        with patch.object(native, "antigravity_path", return_value=None):
            exported = app.action("task/export", {"id": task["id"], "requestId": "export"})
        self.assertEqual(exported["model"], "fixture-fast")
        self.assertTrue(exported["handoff"])
        self.assertEqual(app.action("task/get", {"id": task["id"]})["model"], "fixture-fast")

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

        self.assertIn("今天想聊什么".encode(), request("GET", "/")[1])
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
