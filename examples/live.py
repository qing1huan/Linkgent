"""Prepare, operate and inspect two real subscription runs. Every human action is explicit."""

import argparse
import json
import time
from pathlib import Path

from client import Client
from evidence import confirmed_receipt, proven_direction
from fixture import create_fixture
from linkgent import git
from linkgent.common import publish

DIRECTIONS = ("codex-first", "antigravity-first")


def save(path, data):
    publish(path, json.dumps(data, ensure_ascii=False, indent=2).encode())


def prepare(out, cli):
    out.mkdir(parents=True, exist_ok=False)
    runs = {}
    for name in DIRECTIONS:
        repo = out / name
        base = create_fixture(repo)
        runs[name] = {"repo": str(repo), "task": cli.setup(repo), "baseSha": base}
    assert len({r["baseSha"] for r in runs.values()}) == 1
    save(out / "tasks.json", runs)
    # The reverse direction starts with a real human-operated checkout.
    reverse = runs["antigravity-first"]
    hand = cli.cli("task", "start", reverse["task"], "--profile", "antigravity-interactive")
    save(out / "official-handoff.json", hand)
    return hand


def report(out, cli, runs):
    result = {"schemaVersion": 1, "classification": "live", "directions": {}}
    for name, config in runs.items():
        task = config["task"]
        state = cli.cli("task", "status", task)
        events = cli.cli("task", "events", task)
        native = {
            e["data"]["runId"]
            for e in events
            if e["kind"] == "native_session" and e["data"]["eligible"]
        }
        reads = {
            e["data"]["runId"]
            for e in events
            if e["kind"] == "context_read" and e["data"]["profile"] == "codex-local"
        }
        observed = {
            e["data"]["runId"]
            for e in events
            if e["kind"] == "provider_activity" and e["data"].get("tool") == "nexus_read_context"
        }
        receipts = [e for e in events if e["kind"] == "handoff_imported"]
        attestations = out / (name + "-confirmation.json")
        human = json.loads(attestations.read_text()) if attestations.exists() else None
        receipt = confirmed_receipt(human, receipts)
        confirmed = bool(receipt)
        native_snapshots = [
            e for e in events if e["kind"] == "checkpoint" and e["data"].get("runId") in native
        ]
        progression = [
            e
            for e in events
            if e["kind"] == "checkpoint"
            and e["data"].get("runId") in native
            and e["data"].get("changedSincePrevious")
        ]
        gate = state["gate"]
        head = git.ref_head(Path(config["repo"]))
        passed = bool(
            state["state"] == "DONE"
            and gate
            and gate["status"] == "passed"
            and gate["candidateSha"] == head
            and proven_direction(name, events, receipt, native & reads & observed, progression)
        )
        handoff_at = [
            e["at"]
            for e in events
            if e["kind"] == ("handoff_imported" if name == "antigravity-first" else "handoff_exported")
        ]
        progress_at = (
            [e["at"] for e in progression]
            if name == "antigravity-first"
            else [e["at"] for e in receipts if human and human.get("returnedChanges")]
        )
        first_after = [e - handoff_at[-1] for e in progress_at if handoff_at and e >= handoff_at[-1]]
        result["directions"][name] = dict(
            verdict="passed" if passed else "pending",
            taskId=task,
            baseSha=config["baseSha"],
            state=state["state"],
            reason=state["reason"],
            provider=state.get("providerStatus"),
            verifiedNativeRunIds=sorted(native),
            modelReadContext=bool(native & reads & observed),
            nativeEditObserved=bool(progression),
            nativeSnapshotShas=[e["data"]["snapshotSha"] for e in native_snapshots],
            userConfirmation=human,
            receivedHandoffs=[e["data"] for e in receipts],
            confirmedInOfficialClient=confirmed,
            candidateSha=state.get("candidateSha"),
            integrationHead=head,
            gate=gate,
            humanWaitSeconds=sum(e["data"]["waitingSeconds"] for e in receipts) if receipts else None,
            firstObservedProgressSeconds=min(first_after) if first_after else None,
            extraContextRequests=human.get("extraContextRequests") if human else None,
            gateAttempts=sum(e["kind"] == "gate_result" for e in events),
            realRateLimits=sum(
                e["kind"] == "provider_fault"
                and e["data"].get("reason") == "RATE_LIMIT"
                and e["data"]["profile"] == "codex-local"
                for e in events
            ),
        )
    result["doctor"] = cli.cli("doctor")
    save(out / "live.json", result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action",
        choices=["prepare", "start", "export", "preview", "return", "resume", "approve", "report"],
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--direction", choices=DIRECTIONS, default="codex-first")
    p.add_argument("--confirm", help="Exact preview digest personally confirmed in the official client")
    p.add_argument("--candidate", help="Exact reviewed candidate SHA")
    p.add_argument("--extra-context-requests", type=int)
    p.add_argument("--antigravity-version", help="Version shown by the official client")
    p.add_argument(
        "--confirm-personal-subscription",
        action="store_true",
        help="Attest to the personal subscription used for this handoff",
    )
    a = p.parse_args()
    out = a.out.resolve()
    cli = Client(out / "data")
    if a.action == "prepare":
        print(json.dumps(prepare(out, cli), ensure_ascii=False, indent=2))
        return
    runs = json.loads((out / "tasks.json").read_text())
    task = runs[a.direction]["task"]
    state = cli.cli("task", "status", task)
    if a.action == "report":
        result = report(out, cli, runs)
    elif a.action in ("start", "resume"):
        if a.action == "start" and a.direction == "antigravity-first":
            result = cli.cli("handoff", "export", task)
        else:
            options = ["--handoff-after-edit"] if a.direction == "codex-first" else []
            cmd = "resume" if state["state"] == "WAITING_USER" or a.action == "resume" else "start"
            result = cli.cli("task", cmd, task, "--profile", "codex-local", "--authorize", *options)
    elif a.action == "export":
        events = cli.cli("task", "events", task)
        if a.direction == "codex-first" and not any(
            e["kind"] == "checkpoint" and e["data"].get("changedSincePrevious") for e in events
        ):
            p.error("Wait for a stable native edit before recording this direction")
        result = cli.cli("handoff", "export", task)
    elif a.action == "approve":
        if not a.candidate:
            p.error("Supply the candidate SHA you reviewed")
        result = cli.cli(
            "review",
            "decide",
            task,
            "--candidate",
            a.candidate,
            "--decision",
            "approve",
            "--reason",
            "Reviewed by local user",
        )
    else:
        hid = state.get("handoffId")
        if not hid:
            p.error("No exported handoff")
        result = cli.cli("handoff", "preview", task, "--handoff", hid)
        if a.action == "return":
            if not a.antigravity_version or not a.confirm_personal_subscription:
                p.error("Record the official client version and confirm the personal subscription used")
            if not a.confirm:
                p.error(
                    "Read the preview, stop edits in the official client and provide --confirm DIGEST"
                )
            if not result["returnedChanges"]:
                p.error("The real acceptance exercise needs an observable returned edit")
            action = "verify" if a.direction == "codex-first" else "resume"
            result = cli.cli(
                "handoff", "import", task, "--handoff", hid, "--action", action, "--confirm", a.confirm
            )
            save(
                out / (a.direction + "-confirmation.json"),
                dict(
                    handoffId=hid,
                    digest=a.confirm,
                    snapshotSha=result["snapshotSha"],
                    clientVersion=a.antigravity_version,
                    personalSubscription=a.confirm_personal_subscription,
                    source="local-user-attestation",
                    client="official Antigravity",
                    at=time.time(),
                    returnedChanges=result["returnedChanges"],
                    extraContextRequests=a.extra_context_requests,
                ),
            )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
