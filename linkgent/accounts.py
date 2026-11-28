"""User-initiated native login. OAuth callbacks and tokens belong to Codex."""

import contextlib
import json
import tarfile
import threading
import time
import webbrowser
from urllib.parse import urlsplit

from . import native, provider
from .common import Problem, encoded, publish, require


def official_login(url):
    if not isinstance(url, str):
        return False
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname
        in {"auth.openai.com", "auth.chatgpt.com", "chatgpt.com", "platform.openai.com"}
        and parsed.port in (None, 443)
        and not parsed.username
        and not parsed.password
    )


class Accounts:
    def __init__(self, root, opener=None):
        self.root = root
        self.opener = opener or webbrowser.open_new_tab
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.thread = None
        self.info = {"status": "checking", "auth": "unknown", "eligible": False}
        self.job = ""
        self.error = None
        self.url = None
        self.percent = None
        self.preferences = root / "studio-accounts.json"
        self.saved = (
            json.loads(self.preferences.read_text("utf8")) if self.preferences.is_file() else {}
        )

    def status(self):
        with self.lock:
            try:
                ag = native.antigravity_path(self.saved.get("path"))
            except Problem:
                ag = None
            return {
                "codex": dict(
                    self.info,
                    job=self.job,
                    error=self.error,
                    url=self.url,
                    percent=self.percent,
                    installed=bool(self.info.get("executable")),
                    stopping=self.job in ("login", "install") and self.cancel.is_set(),
                ),
                "antigravity": {
                    "installed": bool(ag),
                    "confirmed": bool(ag and self.saved.get("confirmed") == ag),
                    "opened": bool(ag and self.saved.get("opened") == ag),
                },
            }

    def begin(self, kind):
        with self.lock:
            if self.job == kind:
                return
            require(not self.job, "ACCOUNT_BUSY", "Another account operation is in progress")
            self.job, self.error, self.url, self.percent = kind, None, None, None
            self.cancel.clear()
            self.thread = threading.Thread(target=self._work, args=(kind,), daemon=True)
            self.thread.start()

    def check_model(self, model):
        if model is None:
            return
        with self.lock:
            require(not self.job, "ACCOUNT_BUSY", "Account connection is being updated")
            require(
                isinstance(model, str)
                and self.info.get("auth") == "chatgpt"
                and any(m["model"] == model for m in self.info.get("models", [])),
                "MODEL_UNAVAILABLE",
                "Choose a model from the current account",
            )

    def _work(self, kind):
        wire = None
        try:
            if kind in ("install", "refresh"):
                native.windows_package_roots.cache_clear()
            exe = native.codex_executable(self.root)
            if kind == "install":
                # Recheck before downloading; the desktop app may have been opened since the last scan.
                if exe:
                    info = provider.probe(exe, include_models=True)
                    if info["handshake"]:
                        with self.lock:
                            require(not self.cancel.is_set(), "INSTALL_CANCELLED", "Download stopped")
                            self.info = info
                            self.job = "refresh"
                        native.enable_managed_tools(self.root, exe)
                        return
                require(not self.cancel.is_set(), "INSTALL_CANCELLED", "Download stopped")
                with native.prepared_codex(self.root, self._progress, self.cancel) as (stage, dest):
                    # Stop and publish are serialized: an accepted stop can never install the package.
                    with self.lock:
                        require(not self.cancel.is_set(), "INSTALL_CANCELLED", "Download stopped")
                        if stage is not None:
                            stage.rename(dest)
                        self.job, self.percent = "refresh", 100
                exe = native.codex_executable(self.root)
            if not exe:
                with self.lock:
                    self.info = {"status": "missing_cli", "auth": "unknown", "eligible": False}
                require(kind == "refresh", "MISSING_CODEX", "Install Codex first")
                return
            if kind == "login":
                wire = provider.Wire(
                    [exe, "app-server", "--listen", "stdio://", "-c", 'forced_login_method="chatgpt"']
                )
                wire.initialize()
                early = []
                flow = wire.call("account/login/start", {"type": "chatgpt"}, early.append)
                require(
                    flow.get("type") == "chatgpt"
                    and official_login(flow.get("authUrl", ""))
                    and flow.get("loginId"),
                    "LOGIN_URL",
                    "Codex did not return its official authorization page",
                )
                with self.lock:
                    self.url = flow["authUrl"]
                self.opener(flow["authUrl"])
                deadline = time.monotonic() + 300
                while time.monotonic() < deadline:
                    if self.cancel.is_set():
                        with contextlib.suppress(Problem):
                            wire.call("account/login/cancel", {"loginId": flow["loginId"]}, timeout=2)
                        raise Problem("LOGIN_CANCELLED", "Login cancelled")
                    try:
                        msg = (
                            early.pop(0) if early else wire.next(min(deadline, time.monotonic() + 0.5))
                        )
                    except Problem as exc:
                        if exc.code == "PROVIDER_TIMEOUT":
                            continue
                        raise
                    p = msg.get("params") or {}
                    if (
                        msg.get("method") == "account/login/completed"
                        and p.get("loginId") == flow["loginId"]
                    ):
                        require(p.get("success"), "LOGIN_FAILED", "Official login was not completed")
                        break
                else:
                    raise Problem("LOGIN_TIMEOUT", "Login timed out")
            info = provider.probe(exe, include_models=True)
            if info["handshake"]:
                native.enable_managed_tools(self.root, exe)
            with self.lock:
                self.info = info
        except (Problem, OSError, EOFError, ValueError, RuntimeError, tarfile.TarError) as exc:
            with self.lock:
                fallback = {
                    "install": "INSTALL_FAILED",
                    "login": "LOGIN_FAILED",
                    "refresh": "PROBE_FAILED",
                }
                self.error = (
                    "INSTALL_CANCELLED"
                    if self.job == "install" and self.cancel.is_set()
                    else getattr(exc, "code", fallback[kind])
                )
        finally:
            if wire:
                with contextlib.suppress(OSError, Problem):
                    wire.close()
            with self.lock:
                self.job, self.url = "", None

    def stop(self, kind):
        with self.lock:
            require(self.job == kind, "WRONG_STATE", "This operation has already ended")
            self.cancel.set()

    def close(self):
        with self.lock:
            self.cancel.set()
            installing = self.thread if self.job == "install" else None
        if installing:
            installing.join(timeout=8)

    def _progress(self, value):
        with self.lock:
            self.percent = value

    def ag(self, action, path=None, folder=None, once=False):
        with self.lock:
            if action == "locate":
                self.saved = {"path": native.antigravity_path(path)}
            else:
                exe = native.antigravity_path(self.saved.get("path"))
                require(exe, "NO_ANTIGRAVITY", "Locate or install Antigravity first")
                if action == "open":
                    if (
                        once
                        and folder
                        and self.saved.get("opened") == exe
                        and self.saved.get("folder") == folder
                    ):
                        return self.status()["antigravity"]
                    native.open_antigravity(exe, folder)
                    self.saved["opened"] = exe
                    if folder:
                        self.saved["folder"] = str(folder)
                elif action == "confirm":
                    require(
                        self.saved.get("opened") == exe, "OPEN_CLIENT", "Open the official client first"
                    )
                    self.saved["confirmed"] = exe
                else:
                    raise Problem("INVALID_ACTION", "Unknown account action")
            publish(self.preferences, encoded(self.saved))
            return self.status()["antigravity"]
