"""Codex App Server over stdio. Only allowlisted metadata leaves this module."""

import contextlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import __version__, sandbox
from .process import Tree
from .common import Problem, require

PLANS = {"go", "plus", "pro", "prolite", "promax"}
LAUNCHER = Path(__file__).with_name("entry.py").resolve()


def account_info(result):
    account = result.get("account")
    if account is None:
        return {"auth": "signed_out", "plan": None, "eligible": False}
    kind = account.get("type", "unknown")
    plan = account.get("planType")
    return {
        "auth": kind if kind in ("chatgpt", "apiKey") else "unknown",
        "plan": plan,
        "eligible": kind == "chatgpt" and plan in PLANS,
    }


def fault_kind(error):
    info = error.get("codexErrorInfo")
    label = info if isinstance(info, str) else next(iter(info or {}), "")
    detail = info.get(label, {}) if isinstance(info, dict) else {}
    if label in ("usageLimitExceeded", "rateLimitExceeded") or (
        isinstance(detail, dict) and detail.get("httpStatusCode") == 429
    ):
        return "RATE_LIMIT"
    if label in ("unauthorized", "authenticationError"):
        return "AUTH_REQUIRED"
    if label in ("sandboxError", "permissionDenied"):
        return "PERMISSION_DENIED"
    return "PROVIDER_ERROR"


class Wire:
    def __init__(self, argv, cwd=None):
        env = os.environ.copy()
        for k in ("OPENAI_API_KEY", "CODEX_API_KEY"):
            env.pop(k, None)
        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=env,
            start_new_session=os.name != "nt",
        )
        self.tree = Tree(self.proc)
        self.incoming = queue.Queue(maxsize=1024)
        self.seq = 0
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.interrupt_ack = threading.Event()
        self.diagnostic = "APP_SERVER_EXIT"
        for target in (self._read, self._errors):
            threading.Thread(target=target, daemon=True).start()

    def _read(self):
        try:
            for line in self.proc.stdout:
                if len(line) > 8 << 20:
                    break
                packet = json.loads(line)
                if packet.get("id") == "linkgent-stop" and "method" not in packet:
                    self.interrupt_ack.set()
                    continue
                while not self.closed.is_set():
                    try:
                        self.incoming.put(packet, timeout=0.2)
                        break
                    except queue.Full:
                        continue
        except (ValueError, OSError):
            pass
        finally:
            with contextlib.suppress(queue.Full):
                self.incoming.put_nowait(None)

    def _errors(self):
        for line in self.proc.stderr:
            if b"Read-only file system" in line or b"failed to open state DB" in line:
                self.diagnostic = "NATIVE_STATE_READ_ONLY"

    def send(self, message):
        with self.lock:
            try:
                self.proc.stdin.write(json.dumps(message).encode() + b"\n")
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                raise Problem(self.diagnostic, "App Server disconnected") from None

    def next(self, deadline):
        try:
            message = self.incoming.get(timeout=max(0.001, deadline - time.monotonic()))
        except queue.Empty:
            raise Problem("PROVIDER_TIMEOUT", "App Server timed out") from None
        require(message is not None, self.diagnostic, "App Server exited")
        return message

    def call(self, method, params, notify=None, timeout=12):
        self.seq += 1
        ident = self.seq
        self.send({"id": ident, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = self.next(deadline)
            if msg.get("id") == ident and "method" not in msg:
                require("result" in msg, "PROTOCOL_ERROR", method)
                return msg["result"]
            if notify:
                notify(msg)
        raise Problem("PROVIDER_TIMEOUT", method)

    def initialize(self):
        self.call(
            "initialize",
            {
                "clientInfo": {"name": "linkgent", "version": __version__},
                "capabilities": {"experimentalApi": True},
            },
        )
        self.send({"method": "initialized"})

    def handshake(self):
        self.initialize()
        info = account_info(self.call("account/read", {"refreshToken": False}))
        if info["auth"] == "chatgpt" and info["plan"] in (None, "unknown"):
            try:
                limits = self.call("account/rateLimits/read", {}, timeout=8).get("rateLimits") or {}
                plan = limits.get("planType")
                if plan in PLANS:
                    info.update(plan=plan, eligible=True, planSource="account/rateLimits/read")
            except Problem:
                pass
        return info

    def close(self):
        self.closed.set()
        with contextlib.suppress(OSError, ValueError):
            self.proc.stdin.close()
        confirmed = self.tree.stop()
        for stream in (self.proc.stdout, self.proc.stderr):
            with contextlib.suppress(OSError, ValueError):
                stream.close()
        return confirmed


def model_list(wire):
    models = {}
    cursors = set()
    params = {"modelProvider": "openai", "includeHidden": False, "limit": 100}
    while True:
        page = wire.call("model/list", params)
        require(
            isinstance(page, dict) and isinstance(page.get("data"), list),
            "PROTOCOL_ERROR",
            "Invalid model catalog",
        )
        for item in page["data"]:
            if not isinstance(item, dict) or item.get("hidden"):
                continue
            slug = item.get("model") or item.get("id")
            if isinstance(slug, str) and 0 < len(slug) <= 200:
                label = item.get("displayName")
                models.setdefault(
                    slug,
                    {
                        "model": slug,
                        "label": label if isinstance(label, str) and label else slug,
                        "isDefault": item.get("isDefault") is True,
                    },
                )
        cursor = page.get("nextCursor")
        if not cursor:
            return list(models.values())
        require(
            isinstance(cursor, str) and cursor not in cursors, "PROTOCOL_ERROR", "Invalid model cursor"
        )
        cursors.add(cursor)
        params["cursor"] = cursor


def probe(exe="codex", *, include_models=False):
    executable = shutil.which(exe)
    result = {
        "executable": bool(executable),
        "version": None,
        "handshake": False,
        "auth": "unknown",
        "eligible": False,
        "plan": None,
        "status": "missing_cli",
    }
    if not executable:
        return result
    wire = None
    try:
        ver = subprocess.run([executable, "--version"], capture_output=True, timeout=5, text=True)
        result["version"] = ver.stdout.strip()[:120]
        wire = Wire([executable, "app-server", "--listen", "stdio://"])
        auth = wire.handshake()
        result.update(
            auth,
            handshake=True,
            status="ready"
            if auth["eligible"]
            else "signed_out"
            if auth["auth"] == "signed_out"
            else "subscription_unverified",
        )
        if include_models and auth["auth"] == "chatgpt":
            try:
                result["models"] = model_list(wire)
            except (Problem, OSError, subprocess.SubprocessError):
                result["modelsError"] = "MODEL_LIST_UNAVAILABLE"
    except (OSError, Problem, subprocess.SubprocessError) as e:
        result["status"] = getattr(e, "code", "PROBE_FAILED")
    finally:
        if wire:
            wire.close()
    return result


class ManagedRun:
    def __init__(
        self, work, token, endpoint, task, emit, exe="codex", handoff_after_edit=False, model=None
    ):
        self.work, self.task, self.emit = work, task, emit
        self.thread_id = self.turn_id = None
        self.wire = None
        self.stopping = threading.Event()
        self.stop_lock = threading.Lock()
        self.stopped = None
        self.exe = exe
        self.model = model
        self.handoff_after_edit = handoff_after_edit
        self.mcp = {
            "command": sys.executable,
            "args": ["-I", str(LAUNCHER), "_mcp"],
            "env": {"LINKGENT_RUN_TOKEN": token, "LINKGENT_TOOLS_ENDPOINT": endpoint},
            "required": True,
        }
        self.last_reset = None

    def start(self):
        require(
            sandbox.codex_probe(self.exe, self.work),
            "ISOLATION_UNAVAILABLE",
            "Native Codex profile preflight failed",
        )
        argv = [
            self.exe,
            "app-server",
            "--listen",
            "stdio://",
            *sandbox.codex_profile(self.work),
            "-c",
            'forced_login_method="chatgpt"',
            "-c",
            'model_provider="openai"',
        ]
        self.wire = Wire(argv, self.work)
        info = self.wire.handshake()
        require(
            info["eligible"], "AUTH_REQUIRED", "A verified personal ChatGPT subscription is required"
        )
        return info

    def run(self):
        try:
            cfg = {"mcp_servers": {"linkgent": self.mcp}, "shell_environment_policy.inherit": "none"}
            thread = self.wire.call(
                "thread/start",
                {
                    "cwd": str(self.work),
                    "ephemeral": True,
                    "permissions": "linkgent",
                    "approvalPolicy": "never",
                    "modelProvider": "openai",
                    **({"model": self.model} if self.model else {}),
                    "allowProviderModelFallback": False,
                    "config": cfg,
                },
                self.message,
                timeout=40,
            )
            self.thread_id = thread["thread"]["id"]
            inventory = self.wire.call(
                "mcpServerStatus/list",
                {"threadId": self.thread_id, "serverName": "linkgent"},
                self.message,
                timeout=20,
            )
            visible = {
                name
                for row in inventory.get("data", [])
                if row.get("name") == "linkgent"
                for name in row.get("tools", {})
            }
            expected = {
                "nexus_" + n
                for n in (
                    "read_context",
                    "check_lease",
                    "write_handoff",
                    "submit_task",
                    "propose_contract_change",
                    "record_decision",
                )
            }
            require(expected <= visible, "MCP_UNAVAILABLE", "The scoped Linkgent tools are unavailable")
            prompt = (
                "Work on this authorized Linkgent task in the current copy. First call nexus_read_context "
                f"with taskId {self.task}. Follow its locked contract, edit only owned paths, then call "
                "nexus_submit_task with a fresh requestId. If blocked, write a handoff."
            )
            if self.handoff_after_edit:
                prompt = (
                    f"Call nexus_read_context for taskId {self.task}. Make one meaningful partial edit "
                    "within the allowed paths. Leave a remaining contract check for the user in Antigravity. "
                    "Call nexus_write_handoff with the next step and blockers, then stop."
                )
            turn = self.wire.call(
                "turn/start",
                {
                    "threadId": self.thread_id,
                    **({"model": self.model} if self.model else {}),
                    "input": [{"type": "text", "text": prompt, "text_elements": []}],
                },
                self.message,
                timeout=40,
            )
            self.turn_id = turn["turn"]["id"]
            deadline = time.monotonic() + 240
            while not self.stopping.is_set():
                if self.message(self.wire.next(deadline)) == "complete":
                    break
                require(time.monotonic() < deadline, "PROVIDER_TIMEOUT", "Turn exceeded deadline")
        except (Problem, OSError, KeyError, TypeError) as e:
            if not self.stopping.is_set():
                self.emit("fault", {"reason": getattr(e, "code", "PROTOCOL_ERROR")})

    def message(self, packet):
        method, p = packet.get("method"), packet.get("params", {})
        if "id" in packet and method:
            if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
                self.wire.send({"id": packet["id"], "result": {"decision": "decline"}})
            elif method == "item/permissions/requestApproval":
                self.wire.send({"id": packet["id"], "result": {"permissions": {}, "scope": "turn"}})
            else:
                self.wire.send(
                    {
                        "id": packet["id"],
                        "error": {"code": -32601, "message": "Unsupported server request"},
                    }
                )
            self.emit("permission", {"reason": "PERMISSION_DENIED"})
        elif method == "account/rateLimits/updated":
            value = p.get("rateLimits") or {}
            exhausted = [
                v
                for k in ("primary", "secondary")
                if (v := value.get(k)) and v.get("usedPercent", 0) >= 100
            ]
            self.last_reset = max((v.get("resetsAt") or 0 for v in exhausted), default=0) or None
            self.emit("rate_window", {"exhausted": bool(exhausted), "resetsAt": self.last_reset})
        elif p.get("threadId") and self.thread_id and p["threadId"] != self.thread_id:
            return
        elif method == "item/completed":
            item = p.get("item", {})
            kind = item.get("type")
            if kind in ("fileChange", "commandExecution", "mcpToolCall"):
                data = {"kind": kind}
                if kind == "mcpToolCall" and item.get("server") == "linkgent":
                    data["tool"] = item.get("tool")
                self.emit("activity", data)
        elif method == "thread/tokenUsage/updated":
            self.emit("usage", {})
        elif method == "error" and not p.get("willRetry"):
            self.emit(
                "fault", {"reason": fault_kind(p.get("error") or {}), "resetsAt": self.last_reset}
            )
        elif method == "turn/completed":
            turn = p.get("turn") or {}
            error = turn.get("error")
            self.emit(
                "fault",
                {
                    "reason": fault_kind(error) if error else "TURN_ENDED_WITHOUT_SUBMIT",
                    "resetsAt": self.last_reset,
                },
            )
            return "complete"

    def stop(self):
        with self.stop_lock:
            if self.stopped is not None:
                return self.stopped
            self.stopping.set()
            if self.thread_id and self.turn_id and self.wire:
                with contextlib.suppress(Problem):
                    self.wire.send(
                        {
                            "id": "linkgent-stop",
                            "method": "turn/interrupt",
                            "params": {"threadId": self.thread_id, "turnId": self.turn_id},
                        }
                    )
                    self.wire.interrupt_ack.wait(2)
            self.stopped = self.wire.close() if self.wire else True
            return self.stopped
