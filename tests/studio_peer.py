"""Offline Codex App Server peer for the workbench tests. No network or credential access."""

import json
import sys
from pathlib import Path


def send(**message):
    print(json.dumps(message), flush=True)


def reply(result):
    send(id=packet["id"], result=result)


def event(method, **params):
    send(method=method, params=params)


root = Path(sys.argv[1])
for line in sys.stdin:
    packet = json.loads(line)
    method, params = packet.get("method"), packet.get("params", {})
    if method:
        with (root / "calls").open("a", encoding="utf8") as log:
            log.write(method + "\n")
    if method == "initialize":
        reply({"userAgent": "workbench-fixture"})
    elif method == "account/read":
        account = {"type": "chatgpt", "planType": "plus"} if (root / "signed-in").exists() else None
        reply({"account": account, "requiresOpenaiAuth": True})
    elif method == "account/login/start":
        assert params["type"] == "chatgpt"
        # The native protocol can interleave notifications and call responses.
        event("account/login/completed", loginId="old", success=False)
        reply({"type": "chatgpt", "authUrl": "https://auth.openai.com/fixture", "loginId": "current"})
        if not (root / "pending-login").exists():
            (root / "signed-in").touch()
            event("account/login/completed", loginId="current", success=True)
    elif method == "account/login/cancel":
        assert params["loginId"] == "current"
        reply({})
    elif method == "model/list":
        assert params["modelProvider"] == "openai" and not params["includeHidden"]
        if (root / "no-catalog").exists():
            send(id=packet["id"], error={"code": -32601, "message": "Unavailable"})
            continue
        first = {
            "id": "catalog-primary",
            "model": "fixture-primary",
            "displayName": "Fixture Core",
            "isDefault": True,
        }
        if "cursor" not in params:
            reply({"data": [first, {"model": "private-model", "hidden": True}], "nextCursor": "next"})
        else:
            assert params["cursor"] == "next"
            reply(
                {
                    "data": [first, {"model": "fixture-fast", "displayName": "Fixture Swift"}],
                    "nextCursor": None,
                }
            )
    elif method in ("thread/start", "thread/resume"):
        assert params["modelProvider"] == "openai" and params["sandbox"] == "read-only"
        assert params["approvalPolicy"] == "never"
        if method == "thread/start":
            assert params["environments"] == [] and params["allowProviderModelFallback"] is False
        else:
            assert params["threadId"] == "conversation"
        model = params.get("model")
        assert model in (None, "fixture-primary", "fixture-fast")
        reply({"thread": {"id": "conversation"}, "model": model or "fixture-primary"})
    elif method == "turn/start":
        assert params["environments"] == [] and params["threadId"] == "conversation"
        assert params.get("model") == model
        with (root / "turn-models").open("a", encoding="utf8") as log:
            log.write((model or "default") + "\n")
        prompt = params["input"][0]["text"]
        target = {"threadId": "conversation", "turnId": "turn"}
        event("item/agentMessage/delta", **target, itemId="a", delta="收到")
        reply({"turn": {"id": "turn"}})
        if prompt != "暂停测试":
            event(
                "item/completed",
                **target,
                item={"type": "agentMessage", "id": "a", "text": "收到：" + prompt},
            )
            event(
                "turn/completed",
                threadId="conversation",
                turn={"id": "turn", "status": "completed", "items": []},
            )
    elif method == "turn/steer":
        assert params["expectedTurnId"] == "turn" and params["threadId"] == "conversation"
        brief = params["input"][0]["text"]
        if brief == "拒绝补充":
            send(id=packet["id"], error={"code": -32000, "message": "Not accepted"})
            continue
        reply({"turnId": "turn"})
        event(
            "item/completed",
            threadId="conversation",
            turnId="turn",
            item={"type": "agentMessage", "id": "a", "text": "已补充：" + brief},
        )
        event(
            "turn/completed",
            threadId="conversation",
            turn={"id": "turn", "status": "completed", "items": []},
        )
    elif method == "turn/interrupt":
        assert params == {"threadId": "conversation", "turnId": "turn"}
        reply({})
