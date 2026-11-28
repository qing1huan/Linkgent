"""Private, user-visible ChatGPT conversations backed by native Codex threads."""

import contextlib
import copy
import json
import subprocess
import threading
import time

from . import native, provider
from .common import Problem, encoded, now, private_dir, publish, require, uid


class Conversations:
    def __init__(self, root):
        self.root = root
        self.folder = private_dir(root / "studio" / "conversations")
        self.cwd = private_dir(root / "studio" / "chat-work")
        self.lock = threading.RLock()
        self.chats = {}
        self.active = {}
        for path in self.folder.glob("*.json"):
            row = json.loads(path.read_text("utf8"))
            if row["status"] == "running":
                row.update(status="interrupted", error="CHAT_INTERRUPTED")
                publish(path, encoded(row))
            self.chats[row["id"]] = row

    def save(self, row):
        publish(self.folder / (row["id"] + ".json"), encoded(row))

    def summaries(self):
        with self.lock:
            return [
                self.public(c, False)
                for c in sorted(self.chats.values(), key=lambda c: c["updated"], reverse=True)[:80]
            ]

    def public(self, row, full=True):
        keys = ("id", "title", "status", "updated", "error") + (("messages",) if full else ())
        return {k: copy.deepcopy(row[k]) for k in keys}

    def get(self, ident):
        with self.lock:
            require(ident in self.chats, "UNKNOWN_CHAT", "Conversation not found")
            return self.public(self.chats[ident])

    def send(self, ident, prompt, request):
        require(
            isinstance(prompt, str) and 0 < len(prompt.strip()) <= 32000,
            "INVALID_PROMPT",
            "Enter a message up to 32000 characters",
        )
        require(
            isinstance(request, str) and 0 < len(request) <= 80, "BAD_REQUEST_ID", "Invalid message ID"
        )
        exe = native.codex_executable(self.root)
        require(exe, "MISSING_CODEX", "Install the official Codex client")
        with self.lock:
            for row in self.chats.values():
                for m in row["messages"]:
                    if m.get("request") == request:
                        require(
                            m["text"] == prompt and (not ident or ident == row["id"]),
                            "REQUEST_CONFLICT",
                            "Message ID already used",
                        )
                        return self.public(row)
            if ident:
                require(ident in self.chats, "UNKNOWN_CHAT", "Conversation not found")
                row = self.chats[ident]
            else:
                ident = uid()
                row = {
                    "id": ident,
                    "title": prompt.strip().splitlines()[0][:44],
                    "messages": [],
                    "thread": None,
                }
                self.chats[ident] = row
            require(ident not in self.active, "CHAT_BUSY", "Wait for the current response")
            row["messages"].extend(
                [
                    {"role": "user", "text": prompt, "request": request},
                    {"role": "assistant", "text": ""},
                ]
            )
            row.update(updated=now(), status="running", error=None)
            self.save(row)
            stop = threading.Event()
            self.active[ident] = stop
            threading.Thread(target=self._run, args=(row, exe, prompt, stop), daemon=True).start()
            return self.public(row)

    def interrupt(self, ident):
        with self.lock:
            if ident in self.active:
                self.active[ident].set()
            return self.get(ident)

    def close(self):
        with self.lock:
            for stop in self.active.values():
                stop.set()

    def _run(self, row, exe, prompt, stop):
        wire = None
        status, error = "complete", None
        try:
            wire = provider.Wire(
                [
                    exe,
                    "app-server",
                    "--listen",
                    "stdio://",
                    "-c",
                    'forced_login_method="chatgpt"',
                    "-c",
                    'model_provider="openai"',
                    "-c",
                    "mcp_servers={}",
                    "-c",
                    "features.apps=false",
                    "-c",
                    "features.shell_tool=false",
                    "-c",
                    'web_search="disabled"',
                ],
                cwd=self.cwd,
            )
            require(
                wire.handshake()["auth"] == "chatgpt", "AUTH_REQUIRED", "Sign in with ChatGPT first"
            )
            shared = {
                "cwd": str(self.cwd),
                "modelProvider": "openai",
                "approvalPolicy": "never",
                "sandbox": "read-only",
            }
            if row["thread"]:
                thread = wire.call("thread/resume", dict(shared, threadId=row["thread"]), timeout=35)
            else:
                thread = wire.call(
                    "thread/start",
                    dict(
                        shared,
                        environments=[],
                        selectedCapabilityRoots=[],
                        allowProviderModelFallback=False,
                        developerInstructions="You are the chat assistant in Linkgent. Respond directly to the user. Use this mode for conversation; repository edits take place in Linkgent repository tasks.",
                    ),
                    timeout=35,
                )
            thread_id = thread["thread"]["id"]
            with self.lock:
                row["thread"] = thread_id
                self.save(row)
            require(not stop.is_set(), "CHAT_CANCELLED", "Turn cancelled")
            early = []
            answer = wire.call(
                "turn/start",
                {
                    "threadId": thread_id,
                    "environments": [],
                    "input": [{"type": "text", "text": prompt, "text_elements": []}],
                },
                early.append,
                timeout=35,
            )
            turn_id = answer["turn"]["id"]
            items = {}
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                if stop.is_set():
                    with contextlib.suppress(Problem):
                        wire.send(
                            {
                                "id": "linkgent-stop",
                                "method": "turn/interrupt",
                                "params": {"threadId": thread_id, "turnId": turn_id},
                            }
                        )
                        wire.interrupt_ack.wait(2)
                    raise Problem("CHAT_CANCELLED", "Turn cancelled")
                try:
                    msg = early.pop(0) if early else wire.next(min(deadline, time.monotonic() + 0.4))
                except Problem as exc:
                    if exc.code == "PROVIDER_TIMEOUT":
                        continue
                    raise
                method = msg.get("method")
                p = msg.get("params") or {}
                if "id" in msg and method:
                    if method in (
                        "item/fileChange/requestApproval",
                        "item/commandExecution/requestApproval",
                    ):
                        wire.send({"id": msg["id"], "result": {"decision": "decline"}})
                    elif method == "item/permissions/requestApproval":
                        wire.send({"id": msg["id"], "result": {"permissions": {}, "scope": "turn"}})
                    else:
                        wire.send(
                            {
                                "id": msg["id"],
                                "error": {"code": -32601, "message": "Unavailable in chat"},
                            }
                        )
                    continue
                if p.get("threadId") != thread_id or p.get("turnId", turn_id) != turn_id:
                    continue
                if method == "item/agentMessage/delta":
                    key = p["itemId"]
                    items[key] = items.get(key, "") + p.get("delta", "")
                elif method == "item/completed" and p.get("item", {}).get("type") == "agentMessage":
                    item = p["item"]
                    items[item["id"]] = item.get("text") or items.get(item["id"], "")
                elif method == "error" and not p.get("willRetry"):
                    raise Problem(provider.fault_kind(p.get("error") or {}), "Native turn failed")
                elif method == "turn/completed" and p.get("turn", {}).get("id") == turn_id:
                    turn = p["turn"]
                    require(
                        turn.get("status") == "completed",
                        provider.fault_kind(turn.get("error") or {}),
                        "Native turn did not complete",
                    )
                    for item in turn.get("items", []):
                        if item.get("type") == "agentMessage" and item.get("text"):
                            items[item["id"]] = item["text"]
                    require(any(items.values()), "EMPTY_REPLY", "Codex returned no assistant message")
                    final = "\n\n".join(items.values())
                    require(
                        len(final) <= 250000,
                        "RESPONSE_LIMIT",
                        "Response exceeded the local display limit",
                    )
                    with self.lock:
                        row["messages"][-1]["text"] = final
                    break
                else:
                    continue
                text = "\n\n".join(items.values())
                require(
                    len(text) <= 250000, "RESPONSE_LIMIT", "Response exceeded the local display limit"
                )
                with self.lock:
                    row["messages"][-1]["text"] = text
            else:
                raise Problem("PROVIDER_TIMEOUT", "Chat turn timed out")
        except (Problem, OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            error = getattr(exc, "code", "PROVIDER_ERROR")
            status = "interrupted" if error == "CHAT_CANCELLED" else "failed"
        finally:
            if wire:
                with contextlib.suppress(OSError, Problem, subprocess.SubprocessError):
                    wire.close()
            with self.lock:
                self.active.pop(row["id"], None)
                row.update(status=status, error=error, updated=now())
                self.save(row)
