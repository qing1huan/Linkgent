"""Deterministic protocol peer used exclusively in tests."""

import json
import sys


def send(**fields):
    print(json.dumps(fields), flush=True)


for line in sys.stdin:
    m = json.loads(line)
    method, ident = m.get("method"), m.get("id")
    if method == "initialize":
        send(id=ident, result={"userAgent": "fixture"})
    elif method == "account/read":
        mode = sys.argv[1]
        account = {"type": "chatgpt", "planType": mode}
        if mode == "signed_out":
            account = None
        elif mode == "apiKey":
            account = {"type": "apiKey"}
        send(id=ident, result={"account": account, "requiresOpenaiAuth": True})
    elif method == "account/rateLimits/read":
        send(id=ident, result={"rateLimits": {"planType": "unknown"}})
    elif method == "thread/start":
        cfg = m["params"]
        assert cfg["permissions"] == "linkgent" and cfg["approvalPolicy"] == "never"
        assert cfg["allowProviderModelFallback"] is False and cfg["modelProvider"] == "openai"
        assert cfg["model"] == "fixture-fast"
        assert cfg["config"]["mcp_servers"]["linkgent"]["required"]
        send(id=ident, result={"thread": {"id": "t"}})
    elif method == "mcpServerStatus/list":
        tools = {
            ("nexus_" + n): {}
            for n in (
                "read_context",
                "check_lease",
                "write_handoff",
                "submit_task",
                "propose_contract_change",
                "record_decision",
            )
        }
        send(id=ident, result={"data": [{"name": "linkgent", "tools": tools}]})
    elif method == "turn/start":
        assert m["params"]["model"] == "fixture-fast"
        send(id=ident, result={"turn": {"id": "u"}})
        send(id=100, method="item/commandExecution/requestApproval", params={"threadId": "t"})
    elif ident == 100:
        assert m["result"]["decision"] == "decline"
        send(method="item/completed", params={"threadId": "t", "item": {"type": "fileChange"}})
        send(
            method="account/rateLimits/updated",
            params={"rateLimits": {"primary": {"usedPercent": 100, "resetsAt": 123}}},
        )
        send(
            method="turn/completed",
            params={
                "threadId": "t",
                "turn": {
                    "id": "u",
                    "status": "failed",
                    "error": {"codexErrorInfo": "usageLimitExceeded", "message": "fixture limit"},
                },
            },
        )
    elif method == "turn/interrupt":
        if len(sys.argv) > 2:
            with open(sys.argv[2], "w") as log:
                json.dump({"method": method, "params": m["params"]}, log)
        send(id=ident, result={})
