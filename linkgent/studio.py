"""Authenticated loopback UI attached to the existing single-user daemon."""

import contextlib
import json
import secrets
import shutil
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, native, studio_tasks
from .accounts import Accounts
from .common import Problem, encoded, require
from .conversations import Conversations

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/favicon.ico": (None, "image/x-icon"),
}


class Studio:
    def __init__(self, core):
        self.core = core
        self.accounts = Accounts(core.root)
        self.chats = Conversations(core.root, self.accounts.check_model)
        self.token = secrets.token_urlsafe(32)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.studio = self
        self.host = f"127.0.0.1:{self.server.server_port}"
        self.origin = "http://" + self.host
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.accounts.begin("refresh")

    def launch_url(self):
        return self.origin + "/#session=" + self.token

    def close(self):
        self.accounts.close()
        self.chats.close()
        self.server.shutdown()
        self.server.server_close()

    def action(self, cmd, a):
        if cmd == "state":
            recent = [dict(c, kind="chat") for c in self.chats.summaries()] + studio_tasks.summaries(
                self.core
            )
            return dict(
                accounts=self.accounts.status(),
                recent=sorted(recent, key=lambda c: c.get("updated") or 0, reverse=True)[:80],
                git=bool(shutil.which("git")),
                version=__version__,
            )
        if cmd in ("accounts/refresh", "codex/install", "codex/login"):
            self.accounts.begin(cmd.split("/")[1])
            return self.accounts.status()
        if cmd in ("codex/cancel-login", "codex/cancel-install"):
            self.accounts.stop(cmd.removeprefix("codex/cancel-"))
            return self.accounts.status()
        if cmd in ("antigravity/open", "antigravity/confirm", "antigravity/locate"):
            return self.accounts.ag(cmd.split("/")[1], a.get("path"))
        if cmd == "chat/send":
            return self.chats.send(a.get("id"), a["prompt"], a["requestId"], a.get("model"))
        if cmd == "chat/get":
            return self.chats.get(a["id"])
        if cmd == "chat/steer":
            return self.chats.steer(a["id"], a["prompt"], a["requestId"], a["activeRequest"])
        if cmd == "chat/stop":
            return self.chats.interrupt(a["id"])
        if cmd == "repo/choose":
            return {"path": native.choose_folder()}
        if cmd == "repo/inspect":
            return studio_tasks.inspect_repo(a["path"])
        if cmd == "task/new":
            profile = a["profile"]
            require(
                profile in ("codex-local", "antigravity-interactive"),
                "INVALID_PROFILE",
                "Choose an official agent",
            )
            request = a["requestId"]
            require(
                isinstance(request, str) and 0 < len(request) <= 80,
                "BAD_REQUEST_ID",
                "Invalid operation ID",
            )
            args = {
                k: a[k] for k in ("repo", "prompt", "baseSha", "gate", "command", "owned", "requestId")
            }
            if a.get("model") is not None:
                require(
                    profile == "codex-local",
                    "INVALID_PROFILE",
                    "Select the model in the official client",
                )
                self.accounts.check_model(a["model"])
                args["model"] = a["model"]
            t = self.core.handle("studio-create", args)
            tid = t["id"]
            started = self.core.handle(
                "start",
                {"task": tid, "profile": profile, "authorize": True, "requestId": "start-" + request},
            )
            return self.task_detail(
                tid,
                initial_handoff=started.get("handoffId")
                if profile == "antigravity-interactive"
                else None,
            )
        tid = a.get("id")
        if cmd == "task/get":
            return self.task_detail(tid)
        if cmd == "task/brief":
            with self.core.lock:
                task = self.core.task(tid)
                require(task["reason"] == "INTERACTIVE_HANDOFF", "WRONG_STATE", "No active handoff")
                # The exported brief already contains the frozen scope, changes, checks and next step.
                brief = Path(self.core.handoff_info(task)["instructions"])
                return {"text": brief.read_text(encoding="utf8")}
        if cmd == "task/diff":
            return studio_tasks.review_diff(self.core, tid)
        if cmd == "task/reopen":
            return self.task_detail(tid, open_client=True)
        request = a.get("requestId")
        require(
            isinstance(request, str) and 0 < len(request) <= 80,
            "BAD_REQUEST_ID",
            "Invalid operation ID",
        )
        args = {"task": tid, "requestId": request}
        if cmd == "task/export":
            exported = self.core.handle("export", args)
            return self.task_detail(tid, initial_handoff=exported["handoffId"])
        if cmd == "task/preview":
            return self.core.handle("preview", dict(task=tid, handoff=a["handoff"]))
        if cmd == "task/import":
            action = a["action"]
            self.core.handle(
                "import", dict(args, handoff=a["handoff"], action=action, confirm=a["digest"])
            )
            if action == "resume":
                self.core.handle(
                    "resume",
                    dict(args, requestId="resume-" + request, profile="codex-local", authorize=True),
                )
        elif cmd == "task/resume":
            self.core.handle("resume", dict(args, profile="codex-local", authorize=True))
        elif cmd == "task/review":
            self.core.handle(
                "review",
                dict(
                    args,
                    candidate=a["candidate"],
                    decision=a["decision"],
                    reason="Reviewed in Linkgent",
                ),
            )
        elif cmd == "task/decision":
            with self.core.lock:
                require(
                    self.core.s.one("SELECT id FROM decisions WHERE task=? AND id=?", tid, a["item"]),
                    "STALE_DECISION",
                    "Decision belongs to another task",
                )
                self.core.handle(
                    "decide", dict(args, item=a["item"], version=a["version"], decision=a["decision"])
                )
        elif cmd == "task/reconcile":
            self.core.handle("reconcile", args)
        elif cmd == "task/cancel":
            self.core.handle("cancel", args)
        else:
            raise Problem("UNKNOWN_COMMAND", "Unknown workbench action")
        return self.task_detail(tid)

    def task_detail(self, tid, open_client=False, initial_handoff=None):
        result = studio_tasks.detail(self.core, tid)
        handoff = result.get("handoff")
        if open_client or (initial_handoff and handoff and initial_handoff == handoff["handoffId"]):
            require(handoff, "WRONG_STATE", "No active interactive handoff")
            try:
                self.accounts.ag("open", folder=handoff["directory"], once=bool(initial_handoff))
            except (Problem, OSError) as exc:
                result["launchError"] = getattr(exc, "code", "CLIENT_OPEN_FAILED")
        return result


class Handler(BaseHTTPRequestHandler):
    server_version = "Linkgent"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, *args):
        pass

    def reply(self, status, data, kind="application/json; charset=utf-8"):
        self.send_response(status)
        headers = {
            "Content-Type": kind,
            "Content-Length": str(len(data)),
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        }
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(data)

    def host_ok(self):
        if self.headers.get("Host") != self.server.studio.host:
            self.reply(HTTPStatus.FORBIDDEN, b'{"error":"WRONG_HOST"}')
            return False
        return True

    def do_GET(self):
        if not self.host_ok():
            return
        asset = ASSETS.get(self.path)
        if not asset:
            self.reply(404, b'{"error":"NOT_FOUND"}')
            return
        name, mime = asset
        body = (Path(__file__).parent / "web" / name).read_bytes() if name else b""
        self.reply(200, body, mime)

    def do_POST(self):
        if not self.host_ok():
            return
        s = self.server.studio
        supplied = self.headers.get("X-Linkgent-Session", "")
        if self.headers.get("Origin") != s.origin or not secrets.compare_digest(
            supplied.encode(), s.token.encode()
        ):
            self.reply(403, b'{"error":"SESSION_REQUIRED"}')
            return
        if not self.path.startswith("/api/"):
            self.reply(404, b'{"error":"NOT_FOUND"}')
            return
        try:
            length = int(self.headers.get("Content-Length", -1))
            require(
                self.headers.get_content_type() == "application/json" and 0 <= length <= 128_000,
                "INVALID_REQUEST",
                "Expected a bounded JSON request",
            )
            args = json.loads(self.rfile.read(length))
            require(isinstance(args, dict), "INVALID_REQUEST", "Expected JSON object")
            result = s.action(self.path[len("/api/") :], args)
            self.reply(200, encoded({"result": result}))
        except Problem as e:
            self.reply(409, encoded({"error": e.code, "detail": str(e)[:240]}))
        except (KeyError, ValueError, TypeError, AttributeError):
            self.reply(400, b'{"error":"INVALID_REQUEST"}')
        except Exception:
            self.reply(500, b'{"error":"LOCAL_ERROR"}')
