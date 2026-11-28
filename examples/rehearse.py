"""Reproduce both handoff directions without a provider account, over the public CLI and MCP."""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from client import Client
from fixture import ROOT, SOURCE, create_fixture
from linkgent import git, ipc
from linkgent.common import publish

FIX = "SELECT seq FROM events WHERE seq > ?1 ORDER BY seq;\n"
PART = "SELECT seq FROM events WHERE seq > ?1;\n"


class Rehearsal(Client):
    def tool(self, run, name, **args):
        env = dict(
            os.environ,
            LINKGENT_TOOLS_ENDPOINT=ipc.addresses(self.data)[1],
            LINKGENT_RUN_TOKEN=run["runToken"],
        )
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "nexus_" + name, "arguments": dict(taskId=run["id"], **args)},
            },
        ]
        p = subprocess.run(
            [sys.executable, "-I", str(ROOT / "linkgent/entry.py"), "_mcp"],
            env=env,
            input="".join(json.dumps(m) + "\n" for m in messages),
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        replies = [json.loads(line) for line in p.stdout.splitlines()]
        assert len(replies[1]["result"]["tools"]) == 6
        result = replies[-1]["result"]
        assert not result.get("isError"), result
        return json.loads(result["content"][0]["text"])


def direction(out, cli, forward):
    started = time.monotonic()
    repo = out / ("codex-to-human" if forward else "human-to-codex")
    base = create_fixture(repo)
    task = cli.setup(repo)
    hand = None
    if forward:
        run = cli.cli("task", "start", task, "--profile", "simulated")
        cli.tool(run, "read_context")
        (Path(run["directory"]) / SOURCE).write_text(PART)
        cli.tool(run, "submit_task", requestId="partial-submit", commitMessage="part of the contract")
        failed = cli.wait(task, "READY")
        assert failed["gate"]["status"] == "failed"
        run = cli.cli("task", "resume", task, "--profile", "simulated")
        cli.tool(run, "read_context")
        (Path(run["directory"]) / "src/progress.txt").write_text(
            "Cursor boundary corrected. Ordering still fails.\n"
        )
        cli.cli("task", "simulate", task, "--event", "RATE_LIMIT")
        hand = cli.cli("handoff", "export", task)
        page = Path(hand["instructions"]).read_text()
        assert (
            "src/progress.txt" in page
            and "ordered_replay = False" in page
            and failed["candidateSha"] in page
        )
        (Path(hand["directory"]) / SOURCE).write_text(FIX)
        receipt = cli.returned(task, hand, "verify")
    else:
        hand = cli.cli("task", "start", task, "--profile", "antigravity-interactive")
        work = Path(hand["directory"])
        (work / SOURCE).write_text(PART)
        git.git(work, "add", "--", SOURCE)
        git.git(work, "commit", "-qm", "simulated user partial edit")
        (work / "src/progress.txt").write_text("Continue with ordering.\n")
        receipt = cli.returned(task, hand, "resume")
        run = cli.cli("task", "resume", task, "--profile", "simulated")
        cli.tool(run, "read_context")
        assert (Path(run["directory"]) / "src/progress.txt").is_file()
        (Path(run["directory"]) / SOURCE).write_text(FIX)
        cli.tool(run, "submit_task", requestId="finish", commitMessage="order the resumed event query")
    review = cli.wait(task, "WAITING_USER")
    assert review["reason"] == "REVIEW_REQUIRED" and review["gate"]["status"] == "passed"
    cli.cli(
        "review",
        "decide",
        task,
        "--candidate",
        review["candidateSha"],
        "--decision",
        "approve",
        "--reason",
        "simulated reviewer verified fixture evidence",
    )
    done = cli.wait(task, "DONE")
    events = cli.cli("task", "events", task)
    gates = [e for e in events if e["kind"] == "gate_result"]
    waits = [e["data"]["waitingSeconds"] for e in events if e["kind"] == "handoff_imported"]
    assert done["candidateSha"] == git.ref_head(repo) and base == git.sha(repo, "HEAD")
    return dict(
        classification="simulation",
        direction="codex-to-antigravity" if forward else "antigravity-to-codex",
        taskId=task,
        repo=str(repo),
        baseSha=base,
        runIds=list(dict.fromkeys(e["data"]["runId"] for e in events if e["data"].get("runId"))),
        handoffId=hand["handoffId"],
        handoffPage=hand["instructions"],
        snapshotSha=receipt["snapshotSha"],
        candidateSha=done["candidateSha"],
        integrationHead=git.ref_head(repo),
        targetRef=git.REF,
        gate=done["gate"],
        gateHistory=[e["data"] for e in gates],
        state=done["state"],
        injectedRateLimits=int(forward),
        realRateLimits=0,
        confirmingActor="simulation driver",
        scriptedHandoffSeconds=sum(waits),
        elapsedSeconds=round(time.monotonic() - started, 3),
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    cli = Rehearsal(out / "data")
    try:
        runs = [direction(out, cli, True), direction(out, cli, False)]
        assert runs[0]["baseSha"] == runs[1]["baseSha"]
        report = dict(
            schemaVersion=1,
            classification="simulation",
            doctor=cli.cli("doctor", "--simulated"),
            runs=runs,
        )
        publish(out / "simulation.json", json.dumps(report, ensure_ascii=False, indent=2).encode())
        print(out / "simulation.json")
    finally:
        cli.cli("_shutdown")


if __name__ == "__main__":
    main()
