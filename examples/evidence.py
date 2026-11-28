"""Join durable evidence for a specific subscription handoff and execution direction."""


def confirmed_receipt(human, receipts):
    if not human or not human.get("personalSubscription") or not human.get("clientVersion"):
        return None
    return next(
        (
            e
            for e in receipts
            if all(
                e["data"].get(key) == human.get(key) and human.get(key)
                for key in ("handoffId", "digest", "snapshotSha")
            )
        ),
        None,
    )


def proven_direction(direction, events, receipt, witnessed_runs, edits):
    if not receipt or any(e["data"].get("profile") == "simulated" for e in events):
        return False
    received = receipt["data"]
    exports = [
        e
        for e in events
        if e["kind"] == "handoff_exported"
        and e["data"]["handoffId"] == received["handoffId"]
        and e["seq"] < receipt["seq"]
    ]
    if not exports:
        return False
    if direction == "codex-first":
        source = exports[-1]["data"].get("sourceRunId")
        return (
            received.get("action") == "verify"
            and source in witnessed_runs
            and any(e["data"]["runId"] == source and e["seq"] < exports[-1]["seq"] for e in edits)
        )
    resumed = {
        e["data"]["runId"]
        for e in events
        if e["kind"] == "native_session"
        and e["seq"] > receipt["seq"]
        and e["data"].get("startingSnapshotSha") == received["snapshotSha"]
    }
    return received.get("action") == "resume" and any(
        e["data"]["runId"] in resumed & witnessed_runs and e["seq"] > receipt["seq"] for e in edits
    )
