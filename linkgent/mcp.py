"""Line-delimited JSON-RPC MCP stdio bridge, scoped to a single issued run token."""

import json
import os
import sys

from .common import Problem
from .ipc import exchange

FIELDS = {
    "read_context": {},
    "check_lease": {"targetPaths": "array"},
    "propose_contract_change": {"contractFile": "string", "proposal": "string", "reason": "string"},
    "record_decision": {"decision": "string", "alternatives": "array", "evidenceRefs": "array"},
    "write_handoff": {"summary": "string", "nextStep": "string", "blockers": "array"},
    "submit_task": {"commitMessage": "string"},
}


def tools():
    result = []
    for name, fields in FIELDS.items():
        fields = dict(taskId="string", **fields)
        if name not in ("read_context", "check_lease"):
            fields["requestId"] = "string"
        props = {
            k: ({"type": v, "items": {"type": "string"}} if v == "array" else {"type": v})
            for k, v in fields.items()
        }
        result.append(
            dict(
                name="nexus_" + name,
                description=name.replace("_", " "),
                inputSchema={
                    "type": "object",
                    "properties": props,
                    "required": list(props),
                    "additionalProperties": False,
                },
            )
        )
    return result


def main():
    endpoint = os.environ["LINKGENT_TOOLS_ENDPOINT"]
    token = os.environ["LINKGENT_RUN_TOKEN"]
    ready = False
    for line in sys.stdin.buffer:
        msg = None
        try:
            msg = json.loads(line)
            if "id" not in msg:
                continue
            method = msg["method"]
            if method == "initialize":
                offered = msg.get("params", {}).get("protocolVersion")
                version = (
                    offered
                    if offered in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
                    else "2025-11-25"
                )
                result = {
                    "protocolVersion": version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "linkgent", "version": "0.1.0"},
                }
                ready = True
            elif method == "ping":
                result = {}
            elif method == "tools/list" and ready:
                result = {"tools": tools()}
            elif method == "tools/call" and ready:
                params = msg["params"]
                try:
                    value = exchange(
                        endpoint,
                        {"command": params["name"], "args": params["arguments"], "token": token},
                    )
                    result = {
                        "content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]
                    }
                except Problem as e:
                    result = {
                        "isError": True,
                        "content": [{"type": "text", "text": e.code + " " + str(e)}],
                    }
            else:
                raise KeyError(method)
            response = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        except (KeyError, ValueError, TypeError, OSError):
            response = {
                "jsonrpc": "2.0",
                "id": msg.get("id") if isinstance(msg, dict) else None,
                "error": {"code": -32602, "message": "Invalid MCP request or unavailable endpoint"},
            }
        print(json.dumps(response), flush=True)
