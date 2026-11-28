import hmac
import json
import os
import queue
import re
import secrets
import shlex
import sqlite3
import subprocess
import threading
from pathlib import Path

from . import gates, git, native, provider, studio_tasks
from .common import Problem, artifact, digest, encoded, now, publish, read_artifact, require, uid
from .store import Store

FINAL = {"DONE", "FAILED", "CANCELLED"}
PROFILES = {"simulated", "codex-local", "antigravity-interactive"}
MCP = {
    "nexus_" + name
    for name in (
        "read_context",
        "check_lease",
        "propose_contract_change",
        "record_decision",
        "write_handoff",
        "submit_task",
    )
}


def read_dag(files, repo):
    path = ".nexus/TASK_DAG.json"
    if path not in files:
        return
    tasks = json.loads(git.blob(repo, files[path][1]))["tasks"]
    deps = {row["id"]: set(row.get("dependsOn", [])) for row in tasks}
    require(len(deps) == len(tasks), "INVALID_DAG", "Duplicate task ID")
    done = set()
    while deps:
        ready = {key for key, needed in deps.items() if needed <= done}
        require(ready, "INVALID_DAG", "Missing or cyclic dependency")
        for key in ready:
            del deps[key]
        done.update(ready)


class Core:
    def __init__(self, root, tools_endpoint="", fault=None):
        self.s = Store(root)
        self.root = root
        key = root / "control.key"
        if not key.exists():
            publish(key, secrets.token_bytes(32))
        self.replay_key = key.read_bytes()
        self.tools_endpoint = tools_endpoint
        self.lock = threading.RLock()
        self.managed = {}
        self.notices = queue.Queue()
        self.fault = fault or (lambda point: None)

    def repo(self, ident):
        row = self.s.one("SELECT * FROM repos WHERE id=?", ident)
        require(row, "UNKNOWN_REPO", "Register this Git checkout first")
        return row

    def vault(self, t):
        return self.root / "objects" / t["repo"]

    def task(self, ident):
        row = self.s.one("SELECT * FROM tasks WHERE id=?", ident)
        require(row, "UNKNOWN_TASK", "Unknown task ID")
        return dict(
            json.loads(row["data"]),
            id=ident,
            repo=row["repo"],
            state=row["state"],
            reason=row["reason"],
        )

    def save(self, t, state=None, reason=None, **event):
        if state:
            old = t["state"]
            t.update(state=state, reason=reason)
            self.s.event(t["id"], "state", previous=old, state=state, reason=reason, **event)
        data = {k: v for k, v in t.items() if k not in ("id", "repo", "state", "reason")}
        self.s.put(
            "UPDATE tasks SET state=?,reason=?,data=? WHERE id=?",
            t["state"],
            t["reason"],
            json.dumps(data),
            t["id"],
        )

    def base(self, t):
        return dict(git.entries(self.vault(t), t["baseTreeSha"]), **t.get("ledger", {}))

    def gate_evidence(self, ident):
        row = self.s.one("SELECT * FROM gate_results WHERE id=?", ident)
        if not row:
            return None
        return dict(
            read_artifact(self.root, row["artifact"]),
            id=ident,
            status=row["status"],
            logArtifactId=row["artifact"],
        )

    def snapshot(self, t, ident=None):
        row = self.s.one(
            "SELECT * FROM checkpoints WHERE id=? AND task=?", ident or t.get("snapshotId"), t["id"]
        )
        require(row, "NO_CHECKPOINT", "No stable checkpoint")
        handoff = read_artifact(self.root, row["handoff"])
        manifest = read_artifact(self.root, row["manifest"])
        require(
            handoff["manifestDigest"] == row["manifest"]
            and handoff["snapshotId"] == row["id"]
            and handoff["contractSha"] == t["contractSha"],
            "CONTRACT_CHANGED",
            "Stale checkpoint or manifest",
        )
        vault = self.vault(t)
        for field, key in (
            ("headTreeSha", "head"),
            ("indexTreeSha", "index"),
            ("worktreeTreeSha", "work"),
        ):
            files = git.entries(vault, handoff[field])
            require(files == manifest[key], "CORRUPT_OBJECT", field)
            git.validate_tree(vault, files)
        require(
            git.entries(vault, handoff["snapshotSha"]) == manifest["work"],
            "CORRUPT_OBJECT",
            "Snapshot commit",
        )
        return handoff, manifest

    def checkpoint(self, t, sample, reason, run=None):
        vault = self.vault(t)
        trees = git.make_trees(vault, sample)
        snap = uid()
        snapshot_sha = git.commit(vault, trees["worktreeTreeSha"], "Linkgent checkpoint " + snap)
        for name, oid in dict(trees, snapshotSha=snapshot_sha).items():
            git.git(vault, "update-ref", f"refs/linkgent/checkpoints/{snap}/{name}", oid)
        manifest = dict(sample, changed=git.changes(self.base(t), sample["work"]))
        mkey = artifact(self.root, manifest)
        gate = self.gate_evidence(t.get("lastGate"))
        summary = t.get("note", {})
        handoff = dict(
            schemaVersion=1,
            snapshotId=snap,
            repoId=t["repo"],
            taskId=t["id"],
            runId=run,
            baseSha=t["baseSha"],
            contractSha=t["contractSha"],
            headSha=sample["headSha"],
            snapshotSha=snapshot_sha,
            manifestDigest=mkey,
            reason=reason,
            acceptanceRefs=[t["gatePath"]],
            checks=[gate] if gate else [],
            blockingIssues=summary.get("blockers", []),
            nextStep=summary.get("nextStep")
            or (
                "Resolve failed checks and rerun the locked gate."
                if gate and gate["status"] == "failed"
                else "Continue from the locked specification and verify the candidate."
            ),
            executorNote=summary or None,
            noteSource="executor" if summary else "unknown",
            observedAt=now(),
            omitted=sample["omitted"],
            **trees,
        )
        key = artifact(self.root, handoff)
        self.s.put("INSERT INTO checkpoints VALUES(?,?,?,?,?,?)", snap, t["id"], run, mkey, key, now())
        previous = t.get("lastWorktree")
        t["lastWorktree"] = trees["worktreeTreeSha"]
        t["snapshotId"] = snap
        self.s.event(
            t["id"],
            "checkpoint",
            snapshotId=snap,
            manifestDigest=mkey,
            snapshotSha=snapshot_sha,
            runId=run,
            changedSincePrevious=previous is not None and previous != t["lastWorktree"],
        )
        self.save(t)
        return handoff

    def register(self, a):
        path = Path(a["repo"]).expanduser().resolve()
        root = Path(git.git(path, "rev-parse", "--show-toplevel").decode().strip()).resolve()
        require(
            not self.root.is_relative_to(root) and not root.is_relative_to(self.root),
            "UNSAFE_LAYOUT",
            "Keep app data and the authoritative repository separate",
        )
        base = git.sha(root, a.get("base", "HEAD"))
        existing = self.s.one("SELECT * FROM repos WHERE path=?", str(root))
        if existing and existing["base"] == base:
            return existing
        if existing:
            require(
                not self.s.one(
                    "SELECT id FROM tasks WHERE repo=? AND state NOT IN ('DONE','FAILED','CANCELLED')",
                    existing["id"],
                ),
                "ACTIVE_TASK",
                "Finish the active task before changing the registered baseline",
            )
        fmt = git.git(root, "rev-parse", "--show-object-format").decode().strip()
        rid = existing["id"] if existing else uid()
        vault = self.root / "objects" / rid
        if not existing:
            git.init_store(vault, fmt, bare=True)
        files = git.entries(root, base)
        git.validate_tree(root, files, vault)
        base_tree = git.tree(vault, files)
        git.git(vault, "update-ref", "refs/linkgent/baseline", base_tree)
        if git.ref_head(root) is None:
            git.cas(root, base, "0" * len(base))
        self.s.put(
            "INSERT INTO repos VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET base=excluded.base",
            rid,
            str(root),
            base,
            fmt,
        )
        return self.repo(rid)

    def create(self, a):
        repo = self.s.one("SELECT * FROM repos WHERE path=?", str(Path(a["repo"]).resolve()))
        require(repo, "UNKNOWN_REPO", "Run init for this checkout")
        ident = uid()
        try:
            self.s.put("INSERT INTO tasks VALUES(?,?, 'DRAFT',NULL,'{}')", ident, repo["id"])
        except sqlite3.IntegrityError:
            raise Problem("ACTIVE_TASK", "This checkout already has an active task") from None
        t = self.task(ident)

        def relative(value):
            p = Path(value)
            if p.is_absolute():
                require(
                    p.is_relative_to(repo["path"]),
                    "UNSAFE_PATH",
                    "Select a committed file in the repository",
                )
                p = p.relative_to(repo["path"])
            name = p.as_posix()
            git.safe_parts(name)
            return name

        require(re.fullmatch(r"[A-Za-z0-9_-]+", a["gate"]), "INVALID_GATE", "Invalid gate ID")
        patterns = a["owned"]
        require(
            isinstance(patterns, list) and 0 < len(patterns) <= 64,
            "INVALID_SCOPE",
            "Specify owned paths",
        )
        for pattern in patterns:
            git.safe_parts(pattern.replace("*", "x").replace("?", "x"))
        t.update(
            specPath=relative(a["spec"]),
            contractPath=relative(a["contract"]),
            owned=patterns,
            gatePath=".nexus/gates/" + a["gate"] + ".json",
            epoch=0,
            failures=0,
            infraErrors=0,
            baseSha=repo["base"],
            rateLimits=0,
            createdAt=now(),
        )
        self.s.event(ident, "created", baseSha=t["baseSha"])
        self.save(t)
        return t

    def lock_task(self, t):
        self.state(t, "DRAFT")
        vault = self.vault(t)
        t["baseTreeSha"] = git.git(vault, "rev-parse", "refs/linkgent/baseline").decode().strip()
        files = self.base(t)
        for key in ("specPath", "contractPath", "gatePath"):
            require(
                files.get(t[key], [None])[0] in ("100644", "100755")
                and not git.owned(t[key], t["owned"]),
                "INVALID_CONTRACT",
                "Specs, contracts and gates must be committed and outside owned paths",
            )
        read_dag(files, vault)
        t["contractSha"] = files[t["contractPath"]][1]
        cfg = json.loads(git.blob(vault, files[t["gatePath"]][1]))
        require(
            cfg.get("kind") in ("command", "sqlite-query") and 0 < cfg.get("timeout", 20) <= 120,
            "INVALID_GATE",
            "Unsupported gate or timeout",
        )
        if cfg["kind"] == "command":
            require(
                isinstance(cfg.get("argv"), list)
                and cfg["argv"]
                and all(isinstance(s, str) for s in cfg["argv"]),
                "INVALID_GATE",
                "Command gate needs an argv array",
            )
        else:
            git.safe_parts(cfg["source"])
            require(
                isinstance(cfg.get("setup"), list) and cfg.get("cases"),
                "INVALID_GATE",
                "Missing trusted test cases",
            )
        t["gateInputs"] = {p: v for p, v in files.items() if p.startswith(".nexus/gates/")}
        t.update(gateConfig=cfg, gateConfigDigest=gates.config_digest(cfg, t["gateInputs"]))
        self.checkpoint(
            t, dict(headSha=t["baseSha"], head=files, index=files, work=files, omitted={}), "BASELINE"
        )
        self.save(t, "READY")
        return t

    def state(self, t, *states):
        require(t["state"] in states, "WRONG_STATE", f"Task is {t['state']}")

    def inbox(self, t, kind, **data):
        item = uid()
        self.s.put(
            "INSERT INTO decisions(id,task,kind,data) VALUES(?,?,?,?)",
            item,
            t["id"],
            kind,
            json.dumps(data),
        )
        return item

    def revoke(self, t):
        self.s.put("DELETE FROM leases WHERE task=?", t["id"])

    def simulation_token(self, rid):
        return hmac.digest(self.replay_key, ("simulated:" + rid).encode(), "sha256").hex()

    def allocate(self, t, profile, directory, token=None, rid=None):
        rid = rid or uid()
        t["epoch"] += 1
        self.s.put(
            "INSERT INTO runs VALUES(?,?,?,?,?,?,?,NULL)",
            rid,
            t["id"],
            t["epoch"],
            profile,
            str(directory),
            digest(token.encode()) if token else None,
            now(),
        )
        t.update(runId=rid, profile=profile)
        return rid

    def start(self, t, a):
        self.state(t, "READY")
        profile = a["profile"]
        require(profile in PROFILES, "INVALID_PROFILE", "Unknown execution profile")
        if profile == "antigravity-interactive":
            return self.export(t)
        if profile == "codex-local":
            require(a.get("authorize"), "CONSENT_REQUIRED", "Authorize this task's managed Codex run")
            exe = native.codex_executable(self.root) or "codex"
            auth = provider.probe(exe)
            self.s.event(t["id"], "codex_probe", **auth)
            if not auth["eligible"] or not auth["handshake"]:
                t["providerStatus"] = auth
                self.save(t, "WAITING_USER", "AUTH_REQUIRED")
                return self.status(t)
            native.enable_managed_tools(self.root, exe)
        handoff, _ = self.snapshot(t)
        work = self.root / "runs" / uid()
        git.independent(self.vault(t), self.repo(t["repo"])["format"], handoff, work)
        rid = uid()
        token = self.simulation_token(rid) if profile == "simulated" else secrets.token_urlsafe(32)
        self.allocate(t, profile, work, token, rid)
        t.pop("note", None)
        t.pop("recoveryWarning", None)
        if profile == "codex-local":
            session = provider.ManagedRun(
                work,
                token,
                self.tools_endpoint,
                t["id"],
                lambda k, d: self.notices.put((t["id"], rid, k, d)),
                exe=exe,
                handoff_after_edit=a.get("handoffAfterEdit", False),
                model=t.get("model"),
            )
            try:
                session_info = session.start()
            except (Problem, OSError) as exc:
                session.stop()
                self.s.put("UPDATE runs SET stopped=? WHERE id=?", now(), rid)
                t["providerStatus"] = {"status": getattr(exc, "code", "PROVIDER_ERROR")}
                self.save(t, "WAITING_USER", t["providerStatus"]["status"])
                return self.status(t)
            self.s.event(
                t["id"],
                "native_session",
                runId=rid,
                startingSnapshotSha=handoff["snapshotSha"],
                **session_info,
            )
            self.managed[rid] = session
        self.s.put("INSERT INTO leases VALUES(?,?,?,?)", t["id"], rid, t["epoch"], now() + 300)
        self.save(t, "RUNNING", runId=rid, leaseEpoch=t["epoch"], profile=profile)
        if profile == "codex-local":
            threading.Thread(target=self.managed[rid].run, daemon=True).start()
        result = self.status(t)
        if profile == "simulated":
            result.update(runToken=token, directory=str(work))
        return result

    def status(self, t):
        out = {k: v for k, v in t.items() if k not in ("gateConfig", "gateInputs", "ledger")}
        out["gate"] = self.gate_evidence(t.get("lastGate"))
        return out

    def capture_run(self, t, rid, reason):
        run = self.s.one("SELECT * FROM runs WHERE id=? AND task=?", rid, t["id"])
        require(run, "UNKNOWN_RUN", "Invalid run")
        data = git.freeze(Path(run["path"]), self.vault(t), self.base(t), t["owned"])
        return self.checkpoint(t, data, reason, rid)

    def stop_run(self, t, capture, reason):
        rid = t.get("runId")
        self.revoke(t)
        if not rid:
            return
        run = self.s.one("SELECT * FROM runs WHERE id=?", rid)
        if run["stopped"] is not None:
            return
        managed = self.managed.pop(rid, None)
        confirmed = managed.stop() if managed else run["profile"] == "simulated"
        self.s.put("UPDATE runs SET stopped=? WHERE id=?", now(), rid)
        if capture and confirmed:
            try:
                self.capture_run(t, rid, reason)
            except (Problem, OSError, ValueError) as exc:
                failure = Problem(getattr(exc, "code", "CAPTURE_ERROR"), str(exc))
                failure.closed_task = t["id"]
                raise failure from exc
        elif capture:
            self.snapshot(t)
            self.s.event(
                t["id"], "quarantined", runId=rid, lastStable=t["snapshotId"], changesSince="unknown"
            )
            t["recoveryWarning"] = "Old writer unconfirmed; using the last stable checkpoint."

    def export(self, t):
        if t["state"] == "WAITING_USER" and t["reason"] == "INTERACTIVE_HANDOFF":
            return self.handoff_info(t)
        self.state(t, "READY", "RUNNING", "WAITING_USER", "COOLDOWN_WAIT")
        require(
            t.get("reason")
            not in ("CONTRACT_CHANGE", "DECISION_REQUIRED", "REVIEW_REQUIRED", "MERGE_DIVERGED"),
            "WRONG_STATE",
            "Resolve the pending decision first",
        )
        if t["state"] == "RUNNING":
            self.stop_run(t, True, "USER_HANDOFF")
        old, manifest = self.snapshot(t)
        # Refresh evidence if a failed gate was recorded after this snapshot was taken.
        if t.get("lastGate") and (not old["checks"] or old["checks"][-1]["id"] != t["lastGate"]):
            old = self.checkpoint(t, manifest, "HANDOFF_WITH_EVIDENCE", old["runId"])
        hid = uid()
        directory = self.root / "handoffs" / hid / "repo"
        flat = git.independent(self.vault(t), self.repo(t["repo"])["format"], old, directory)
        self.s.put(
            "INSERT INTO handoffs VALUES(?,?,?,?,?,NULL,NULL,NULL)",
            hid,
            t["id"],
            t["snapshotId"],
            str(directory),
            now(),
        )
        t.update(handoffId=hid, profile="antigravity-interactive")
        self.save(t, "WAITING_USER", "INTERACTIVE_HANDOFF")
        packet = dict(old, handoffId=hid, exportHeadSha=flat)
        publish(directory.parent / "HANDOFF.json", encoded(packet))
        lines = [
            "# Linkgent 人工交接",
            "",
            f"打开目录 {directory}",
            f"副本 HEAD {flat}",
            f"冻结提交 {old['snapshotSha']}",
            f"任务 {t['id']} · 交接 {hid}",
            "",
            "## 已锁定的需求和契约",
            "",
        ]
        baseline = self.base(t)
        for key in ("specPath", "contractPath"):
            lines.extend([git.blob(self.vault(t), baseline[t[key]][1]).decode(), ""])
        lines.extend(["## 冻结的改动", "", *[f"- {v} {k}" for k, v in manifest["changed"].items()]])
        lines += ["", "## 独立验收", ""]
        if not old["checks"]:
            lines.append("尚无验收记录。")
        for g in old["checks"]:
            lines.extend(
                [
                    f"- {g['status']} · {g['candidateSha']} · {g['command']} · exit {g['exitCode']}",
                    f"- 证据 {g['logArtifactId']}",
                ]
            )
            lines.extend(f"- {c['name']} = {c['passed']}" for c in g["checks"])
        args = [
            "python",
            "-m",
            "linkgent",
            "--data",
            str(self.root),
            "handoff",
            "import",
            t["id"],
            "--handoff",
            hid,
            "--action",
            "resume",
        ]
        return_command = subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
        lines += [
            "",
            "执行端说明（自述）",
            json.dumps(old["executorNote"], ensure_ascii=False) if old["executorNote"] else "未知",
            "",
            "下一步",
            old["nextStep"],
            "省略项 " + json.dumps(old["omitted"]),
            "",
            "请在官方 Antigravity 自行打开上述目录并发起工作。保存并停止写入后，预览改动并确认交回。",
            return_command,
        ]
        publish(directory.parent / "HANDOFF.md", "\n".join(lines).encode())
        self.s.event(
            t["id"],
            "handoff_exported",
            handoffId=hid,
            sourceRunId=old["runId"],
            snapshotSha=old["snapshotSha"],
        )
        return self.handoff_info(t)

    def handoff_info(self, t):
        row = self.s.one("SELECT * FROM handoffs WHERE id=?", t["handoffId"])
        folder = Path(row["path"]).parent
        return dict(
            taskId=t["id"],
            state=t["state"],
            handoffId=row["id"],
            directory=row["path"],
            instructions=str(folder / "HANDOFF.md"),
            manifest=str(folder / "HANDOFF.json"),
        )

    def import_copy(self, t, a, preview=False):
        row = self.s.one("SELECT * FROM handoffs WHERE task=? AND id=?", t["id"], a["handoff"])
        require(
            row and row["id"] == t.get("handoffId"), "STALE_HANDOFF", "Unknown or superseded handoff"
        )
        require(
            row["returned"] or t["reason"] == "INTERACTIVE_HANDOFF", "WRONG_STATE", "Handoff is closed"
        )
        source, original = self.snapshot(t, row["checkpoint"])
        sample = git.freeze(Path(row["path"]), self.vault(t), self.base(t), t["owned"])
        trees = git.make_trees(self.vault(t), sample)
        key = digest(
            encoded([row["id"], t["contractSha"], sample["headSha"], trees, sample["omitted"]])
        )
        summary = dict(
            handoffId=row["id"],
            digest=key,
            returnedChanges=git.changes(original["work"], sample["work"]),
            totalChanges=git.changes(self.base(t), sample["work"]),
            omitted=sample["omitted"],
            **trees,
        )
        if preview:
            return summary
        require(a["action"] in ("verify", "resume"), "INVALID_ACTION", "Choose verify or resume")
        if row["returned"]:
            prior = json.loads(row["result"])
            require(
                a["action"] == row["action"] and key == prior["digest"] == a.get("confirm"),
                "HANDOFF_CONFLICT",
                "Completed handoff has different content or action",
            )
            return prior
        require(
            a.get("confirm") == key,
            "SOURCE_CHANGED",
            "Preview the current changes and confirm their digest",
        )
        rid = self.allocate(t, "antigravity-interactive", Path(row["path"]))
        self.s.put("UPDATE runs SET stopped=? WHERE id=?", now(), rid)
        snap = self.checkpoint(t, sample, "USER_CONFIRMED_IMPORT", rid)
        summary.update(
            taskId=t["id"],
            snapshotId=snap["snapshotId"],
            snapshotSha=snap["snapshotSha"],
            action=a["action"],
        )
        self.s.put(
            "UPDATE handoffs SET returned=?,action=?,result=? WHERE id=?",
            now(),
            a["action"],
            json.dumps(summary),
            row["id"],
        )
        self.s.event(
            t["id"],
            "handoff_imported",
            handoffId=row["id"],
            confirmedBy="local-user",
            action=a["action"],
            digest=key,
            waitingSeconds=round(now() - row["opened"], 3),
            runId=rid,
            snapshotSha=snap["snapshotSha"],
        )
        self.reset_candidate(t)
        self.save(t, "READY" if a["action"] == "resume" else "VERIFYING")
        return summary

    def reset_candidate(self, t):
        for k in (
            "candidateSha",
            "candidateArtifact",
            "expectedHead",
            "approval",
            "pendingCapture",
            "operationId",
        ):
            t.pop(k, None)
        self.s.put(
            "UPDATE decisions SET status='superseded',version=version+1 WHERE task=? AND kind='REVIEW_REQUIRED' AND status='pending'",
            t["id"],
        )

    def candidate(self, t):
        vault = self.vault(t)
        repo = Path(self.repo(t["repo"])["path"])
        snap, manifest = self.snapshot(t)
        old = git.ref_head(repo)
        require(old, "MISSING_REF", git.REF)
        original = git.entries(vault, t["baseTreeSha"])
        latest = git.entries(repo, old)
        wanted = manifest["work"]
        baseline = self.base(t)
        git.check_diff(baseline, wanted, t["owned"])
        for path in (t["specPath"], t["contractPath"], t["gatePath"]):
            require(
                latest.get(path) in (original.get(path), baseline.get(path)),
                "CONTRACT_CHANGED",
                "Locked input changed on integration branch",
            )
        changed = git.changes(original, wanted)
        for path in changed:
            prior, desired = original.get(path), wanted.get(path)
            require(latest.get(path) in (prior, desired), "MERGE_CONFLICT", path)
            if desired is None:
                latest.pop(path, None)
            else:
                mode, oid = desired
                require(git.save_blob(repo, git.blob(vault, oid)) == oid, "CORRUPT_OBJECT", path)
                latest[path] = [mode, oid]
        git.validate_tree(repo, latest)
        candidate = git.commit(repo, git.tree(repo, latest), "Linkgent task " + t["id"], old)
        git.validate_tree(repo, latest, vault)
        fixed_tree = git.tree(vault, latest)
        git.git(vault, "update-ref", "refs/linkgent/candidates/" + candidate, fixed_tree)
        material = dict(
            tree=fixed_tree,
            commit=git.git(repo, "cat-file", "commit", candidate).decode(),
            candidateSha=candidate,
        )
        t.update(
            candidateSha=candidate, expectedHead=old, candidateArtifact=artifact(self.root, material)
        )
        self.s.event(
            t["id"],
            "candidate_created",
            candidateSha=candidate,
            expectedHead=old,
            snapshotSha=snap["snapshotSha"],
        )
        self.save(t)

    def restore_candidate(self, t, repo):
        pinned = read_artifact(self.root, t["candidateArtifact"])
        require(
            pinned["candidateSha"] == t["candidateSha"],
            "CORRUPT_ARTIFACT",
            "Candidate binding mismatch",
        )
        vault = self.vault(t)
        files = git.entries(vault, pinned["tree"])
        git.validate_tree(vault, files, repo)
        require(git.tree(repo, files) == pinned["tree"], "CORRUPT_OBJECT", "Candidate tree mismatch")
        raw = pinned["commit"].encode()
        oid = git.git(repo, "hash-object", "-w", "-t", "commit", "--stdin", data=raw).decode().strip()
        require(oid == t["candidateSha"], "CORRUPT_OBJECT", "Candidate commit mismatch")

    def verify(self, t):
        if t.get("pendingCapture"):
            with self.s.tx():
                self.stop_run(t, True, "SUBMIT")
                t.pop("pendingCapture", None)
                if t.get("recoveryWarning"):
                    self.save(t, "WAITING_USER", "WRITER_UNCONFIRMED")
                    return
                self.save(t)
        if not t.get("candidateSha"):
            with self.s.tx():
                self.candidate(t)
        require(
            gates.config_digest(t["gateConfig"], t["gateInputs"]) == t["gateConfigDigest"],
            "GATE_CHANGED",
            "Relock gate implementation",
        )
        status, evidence = gates.run(
            self.root,
            Path(self.repo(t["repo"])["path"]),
            t["candidateSha"],
            t["contractSha"],
            t["gateConfig"],
            t["gateInputs"],
        )
        key = artifact(self.root, evidence)
        with self.s.tx():
            ident = uid()
            self.s.put(
                "INSERT INTO gate_results VALUES(?,?,?,?,?,?,?)",
                ident,
                t["id"],
                t["candidateSha"],
                t["contractSha"],
                t["gateConfigDigest"],
                status,
                key,
            )
            t["lastGate"] = ident
            self.s.event(
                t["id"], "gate_result", status=status, evidence=key, candidateSha=t["candidateSha"]
            )
            if git.ref_head(Path(self.repo(t["repo"])["path"])) != t["expectedHead"]:
                self.reset_candidate(t)
                self.save(t, "VERIFYING", "BASE_MOVED")
            elif status == "passed":
                self.save(t, "REVIEWING")
                self.inbox(
                    t,
                    "REVIEW_REQUIRED",
                    candidateSha=t["candidateSha"],
                    contractSha=t["contractSha"],
                    gate=ident,
                )
                self.save(t, "WAITING_USER", "REVIEW_REQUIRED")
            elif status == "failed":
                t["failures"] += 1
                if t["failures"] >= 3:
                    self.inbox(t, "REPAIR_BUDGET", candidateSha=t["candidateSha"])
                    self.save(t, "WAITING_USER", "REPAIR_BUDGET")
                else:
                    self.save(t, "READY", "REPAIR_REQUIRED")
            else:
                t["infraErrors"] += 1
                self.save(t, "WAITING_USER", evidence.get("error", "GATE_INFRA_ERROR"))

    def review(self, t, a):
        require(
            t["reason"] == "REVIEW_REQUIRED" and a["candidate"] == t.get("candidateSha"),
            "STALE_REVIEW",
            "Review must name the current gated candidate",
        )
        require(
            a["decision"] in ("approve", "request-changes"), "INVALID_DECISION", "Unknown review choice"
        )
        row = self.s.one(
            "SELECT * FROM decisions WHERE task=? AND kind='REVIEW_REQUIRED' AND status='pending'",
            t["id"],
        )
        require(row, "STALE_REVIEW", "Review item has expired")
        covered = json.loads(row["data"])
        require(
            covered["contractSha"] == t["contractSha"] and covered["gate"] == t["lastGate"],
            "STALE_REVIEW",
            "Review coverage changed",
        )
        self.s.put(
            "UPDATE decisions SET status=?,version=version+1 WHERE id=?", a["decision"], row["id"]
        )
        if a["decision"] == "approve":
            t["approval"] = dict(
                covered, by="local-user", reason=a.get("reason", ""), decisionId=row["id"]
            )
            self.save(t, "REVIEWING")
        else:
            self.reset_candidate(t)
            self.save(t, "READY", "CHANGES_REQUESTED")
        return self.status(t)

    def rebase(self, t):
        self.s.put(
            "UPDATE integration_ops SET status='superseded' WHERE task=? AND status='intent'", t["id"]
        )
        self.reset_candidate(t)
        self.save(t, "VERIFYING", "BASE_MOVED")

    def covered(self, t):
        a = t.get("approval") or {}
        g = self.gate_evidence(t.get("lastGate")) or {}
        return (
            a.get("candidateSha") == t["candidateSha"] == g.get("candidateSha")
            and a.get("contractSha") == t["contractSha"] == g.get("contractSha")
            and a.get("gate") == g.get("id")
            and g.get("status") == "passed"
            and g.get("gateConfigDigest")
            == t["gateConfigDigest"]
            == gates.config_digest(t["gateConfig"], t["gateInputs"])
        )

    def intent(self, t):
        require(self.covered(t), "STALE_REVIEW", "Candidate, contract or gate changed")
        self.fault("before_intent")
        with self.s.tx():
            if git.ref_head(Path(self.repo(t["repo"])["path"])) != t["expectedHead"]:
                self.rebase(t)
                return
            oid = uid()
            self.s.put(
                "INSERT INTO integration_ops VALUES(?,?,?,?,?,?,'intent')",
                oid,
                t["id"],
                t["expectedHead"],
                t["candidateSha"],
                t["contractSha"],
                t["lastGate"],
            )
            self.save(t, "MERGING", operationId=oid)
        self.fault("after_intent")

    def merge(self, t):
        op = self.s.one("SELECT * FROM integration_ops WHERE task=? AND status='intent'", t["id"])
        self.snapshot(t)
        require(
            op and self.covered(t) and op["candidate"] == t["candidateSha"],
            "STALE_REVIEW",
            "Missing merge evidence",
        )
        repo = Path(self.repo(t["repo"])["path"])
        self.restore_candidate(t, repo)
        head = git.ref_head(repo)
        if head == op["old"]:
            try:
                git.cas(repo, op["candidate"], op["old"])
            except Problem as exc:
                if exc.code != "BASE_MOVED":
                    raise
                with self.s.tx():
                    self.rebase(t)
                return
            self.fault("after_ref")
        elif head != op["candidate"]:
            with self.s.tx():
                self.save(t, "WAITING_USER", "MERGE_DIVERGED", operationId=op["id"], observedHead=head)
            return
        with self.s.tx():
            self.s.put(
                "UPDATE integration_ops SET status='done' WHERE id=? AND status='intent'", op["id"]
            )
            self.s.event(t["id"], "integrated", operationId=op["id"], candidateSha=op["candidate"])
            self.revoke(t)
            self.save(t, "DONE")

    def decide(self, t, a):
        row = self.s.one("SELECT * FROM decisions WHERE id=? AND task=?", a["item"], t["id"])
        require(
            row and row["status"] == "pending" and row["version"] == a["version"],
            "STALE_DECISION",
            "Item changed",
        )
        self.state(t, "WAITING_USER")
        kind = row["kind"]
        require(t["reason"] == kind, "STALE_DECISION", "Decision no longer applies")
        require(a["decision"] in ("approve", "reject"), "INVALID_DECISION", "Choose approve or reject")
        data = json.loads(row["data"])
        if kind == "REVIEW_REQUIRED":
            return self.review(
                t,
                dict(
                    candidate=data["candidateSha"],
                    decision="approve" if a["decision"] == "approve" else "request-changes",
                ),
            )
        approved = a["decision"] == "approve"
        if approved and kind in ("CONTRACT_CHANGE", "DECISION_REQUIRED"):
            snap, manifest = self.snapshot(t)
            vault = self.vault(t)
            if kind == "CONTRACT_CHANGE":
                path = t["contractPath"]
                new = data["proposal"].encode()
            else:
                path = ".nexus/DECISIONS.md"
                before = self.base(t).get(path)
                new = (git.blob(vault, before[1]) if before else b"") + (
                    "\n- " + data["decision"] + "\n"
                ).encode()
            oid = git.save_blob(vault, new)
            t.setdefault("ledger", {})[path] = ["100644", oid]
            if kind == "CONTRACT_CHANGE":
                t["contractSha"] = oid
            for field in ("head", "index", "work"):
                manifest[field][path] = ["100644", oid]
            self.reset_candidate(t)
            t.pop("lastGate", None)
            self.checkpoint(t, manifest, "LEDGER_APPROVED", snap["runId"])
        if kind == "REPAIR_BUDGET" and approved:
            t["failures"] = 0
        self.s.put(
            "UPDATE decisions SET status=?,version=version+1 WHERE id=?", a["decision"], row["id"]
        )
        self.save(t, "CANCELLED" if kind == "REPAIR_BUDGET" and not approved else "READY")
        return self.status(t)

    def mcp(self, token, name, a):
        require(name in MCP and isinstance(token, str), "UNAUTHORIZED", "Invalid tool session")
        run = self.s.one("SELECT * FROM runs WHERE token_hash=?", digest(token.encode()))
        require(run and run["task"] == a.get("taskId"), "UNAUTHORIZED", "Task binding mismatch")
        t = self.task(run["task"])
        read = name in ("nexus_read_context", "nexus_check_lease")
        request = a.get("requestId")
        fp = digest(encoded([run["id"], run["epoch"], name, a]))
        if not read:
            require(
                isinstance(request, str) and 0 < len(request) <= 128,
                "REQUEST_ID_REQUIRED",
                "Supply a unique requestId",
            )
            saved = self.s.one("SELECT * FROM requests WHERE task=? AND request=?", t["id"], request)
            if saved:
                require(
                    saved["fingerprint"] == fp,
                    "REQUEST_CONFLICT",
                    "requestId was used for different input",
                )
                return json.loads(saved["result"])
        lease = self.s.one(
            "SELECT * FROM leases WHERE task=? AND run=? AND epoch=?", t["id"], run["id"], run["epoch"]
        )
        require(
            lease and lease["expires"] >= now() and t["state"] == "RUNNING",
            "STALE_LEASE",
            "Run is no longer active",
        )
        self.s.put("UPDATE leases SET expires=? WHERE task=?", now() + 300, t["id"])
        if name == "nexus_read_context":
            snap, _ = self.snapshot(t)
            files, vault = self.base(t), self.vault(t)
            self.s.event(t["id"], "context_read", profile=run["profile"], runId=run["id"])
            return dict(
                spec=git.blob(vault, files[t["specPath"]][1]).decode(),
                contract=git.blob(vault, files[t["contractPath"]][1]).decode(),
                owned=t["owned"],
                decisions=git.blob(vault, files[".nexus/DECISIONS.md"][1]).decode()
                if ".nexus/DECISIONS.md" in files
                else "",
                checkpoint=snap,
                latestGate=self.gate_evidence(t.get("lastGate")),
                observedAt=now(),
            )
        if name == "nexus_check_lease":
            paths = a["targetPaths"]
            require(
                isinstance(paths, list) and len(paths) <= 256, "INVALID_PATHS", "Expected a path list"
            )
            return dict(leaseEpoch=run["epoch"], paths={p: git.owned(p, t["owned"]) for p in paths})
        if name == "nexus_submit_task" and run["profile"] == "codex-local":
            require(
                self.s.one(
                    "SELECT seq FROM events WHERE task=? AND kind='context_read' AND json_extract(data,'$.runId')=?",
                    t["id"],
                    run["id"],
                ),
                "CONTEXT_REQUIRED",
                "Read this run's locked context first",
            )
        if name == "nexus_write_handoff":
            t["note"] = {k: a[k] for k in ("summary", "nextStep", "blockers")}
            result = {"noteId": uid()}
            self.save(t)
        elif name == "nexus_submit_task":
            self.reset_candidate(t)
            t.update(operationId=uid(), pendingCapture=run["id"])
            self.revoke(t)
            self.save(t, "VERIFYING", operationId=t["operationId"])
            result = {"operationId": t["operationId"]}
        else:
            if name == "nexus_propose_contract_change":
                require(
                    a["contractFile"] == t["contractPath"] and a["proposal"].strip(),
                    "INVALID_CONTRACT",
                    "Select the locked contract and supply its proposed text",
                )
                kind = "CONTRACT_CHANGE"
                data = {k: a[k] for k in ("contractFile", "proposal", "reason")}
            else:
                kind = "DECISION_REQUIRED"
                data = {k: a[k] for k in ("decision", "alternatives", "evidenceRefs")}
            self.stop_run(t, True, kind)
            item = self.inbox(t, kind, sourceRun=run["id"], **data)
            self.save(t, "WAITING_USER", kind)
            result = {"itemId": item, "version": 1}
        self.s.put("INSERT INTO requests VALUES(?,?,?,?)", t["id"], request, fp, json.dumps(result))
        return result

    def provider_event(self, t, rid, event, data):
        if t.get("runId") != rid or t["state"] != "RUNNING":
            return
        self.s.put("UPDATE leases SET expires=? WHERE task=? AND run=?", now() + 300, t["id"], rid)
        self.s.event(t["id"], "provider_" + event, runId=rid, profile=t["profile"], **data)
        if event == "activity":
            if data["kind"] in ("fileChange", "commandExecution"):
                try:
                    self.capture_run(t, rid, "TOOL_COMPLETED")
                except Problem as e:
                    self.s.event(t["id"], "capture_deferred", reason=e.code)
        elif event == "fault" or event == "permission":
            reason = data["reason"]
            self.stop_run(t, True, reason)
            if reason == "RATE_LIMIT":
                t["rateLimits"] += 1
                reset = data.get("resetsAt")
                t["retryAt"] = (
                    reset
                    if isinstance(reset, (int, float)) and reset > now()
                    else now() + min(300, 5 * 2 ** min(t["rateLimits"], 6))
                )
                self.save(t, "COOLDOWN_WAIT", reason)
            else:
                self.save(t, "WAITING_USER", reason)

    def recover(self):
        with self.lock, self.s.tx():
            for row in self.s.rows(
                "SELECT id FROM tasks WHERE state NOT IN ('DONE','FAILED','CANCELLED','DRAFT')"
            ):
                t = self.task(row["id"])
                try:
                    self.snapshot(t)
                    if t["state"] == "RUNNING" or t.get("pendingCapture"):
                        rid = t.get("runId")
                        self.revoke(t)
                        self.s.put("UPDATE runs SET stopped=COALESCE(stopped,?) WHERE id=?", now(), rid)
                        t.pop("pendingCapture", None)
                        t["recoveryWarning"] = (
                            "Old writer unconfirmed; changes after the stable checkpoint are unknown."
                        )
                        self.s.event(t["id"], "quarantined", runId=rid, lastStable=t["snapshotId"])
                        self.save(t, "WAITING_USER", "RECOVERED_CHECKPOINT")
                except Problem as exc:
                    self.revoke(t)
                    self.save(t, "WAITING_USER", exc.code)
        self.pump()

    def pump(self):
        with self.lock:
            while not self.notices.empty():
                tid, rid, kind, data = self.notices.get_nowait()
                try:
                    with self.s.tx():
                        self.provider_event(self.task(tid), rid, kind, data)
                except Problem as exc:
                    self.pause(tid, exc)
            rows = self.s.rows(
                "SELECT id FROM tasks WHERE state IN ('VERIFYING','REVIEWING','MERGING','RUNNING','COOLDOWN_WAIT')"
            )
            for row in rows:
                t = self.task(row["id"])
                try:
                    if t["state"] == "VERIFYING":
                        self.verify(t)
                    elif t["state"] == "REVIEWING":
                        self.intent(t)
                    elif t["state"] == "MERGING":
                        self.merge(t)
                    elif t["state"] == "COOLDOWN_WAIT" and now() >= t["retryAt"]:
                        with self.s.tx():
                            self.save(t, "READY", "COOLDOWN_ELAPSED")
                    elif t["state"] == "RUNNING":
                        lease = self.s.one("SELECT expires FROM leases WHERE task=?", t["id"])
                        if not lease or lease["expires"] < now():
                            with self.s.tx():
                                self.stop_run(t, True, "LEASE_EXPIRED")
                                self.save(t, "WAITING_USER", "LEASE_EXPIRED")
                except (Problem, OSError, ValueError) as exc:
                    self.pause(t["id"], exc)

    def pause(self, tid, exc):
        with self.s.tx():
            t = self.task(tid)
            self.stop_run(t, False, "FAULT")
            t.pop("pendingCapture", None)
            self.s.event(tid, "fault", code=getattr(exc, "code", "INFRA_ERROR"))
            self.save(t, "WAITING_USER", getattr(exc, "code", "INFRA_ERROR"))

    def handle(self, cmd, a, token=None, tools_only=False):
        with self.lock:
            if not tools_only and cmd == "reconcile":
                t = self.task(a["task"])
                require(
                    t["reason"] in ("REF_CHECKED_OUT", "MERGE_DIVERGED", "BASE_MOVED")
                    and self.s.one(
                        "SELECT id FROM integration_ops WHERE task=? AND status='intent'", t["id"]
                    ),
                    "WRONG_STATE",
                    "No paused merge intent",
                )
                with self.s.tx():
                    self.save(t, "MERGING")
                self.pump()
                return self.status(self.task(t["id"]))
            try:
                with self.s.tx():
                    return self.command(cmd, a, token, tools_only)
            except Problem as exc:
                if hasattr(exc, "closed_task"):
                    self.pause(exc.closed_task, exc)
                raise

    def command(self, cmd, a, token, tools_only):
        if tools_only or not a.get("requestId"):
            return self.dispatch(cmd, a, token, tools_only)
        request = a["requestId"]
        require(
            isinstance(request, str) and len(request) <= 128, "BAD_REQUEST_ID", "Invalid request ID"
        )
        scope = a.get("task") or a.get("repo") or a.get("item")
        require(scope, "INVALID_REQUEST", "Missing command scope")
        fp = digest(encoded([cmd, a]))
        previous = self.s.one(
            "SELECT fingerprint,result FROM control_requests WHERE scope=? AND request=?",
            scope,
            request,
        )
        if previous:
            require(
                previous["fingerprint"] == fp,
                "REQUEST_CONFLICT",
                "Request ID already used with different input",
            )
            result = json.loads(previous["result"])
            if (
                cmd in ("start", "resume")
                and result.get("profile") == "simulated"
                and "directory" in result
            ):
                result["runToken"] = self.simulation_token(result["runId"])
            return result
        result = self.dispatch(cmd, a, token, tools_only)
        cached = (
            {k: v for k, v in result.items() if k != "runToken"} if isinstance(result, dict) else result
        )
        self.s.put(
            "INSERT INTO control_requests VALUES(?,?,?,?)", scope, request, fp, json.dumps(cached)
        )
        return result

    def dispatch(self, cmd, a, token, tools_only):
        if tools_only:
            return self.mcp(token, cmd, a)
        if cmd == "studio-create":
            return studio_tasks.create_task(self, a)
        if cmd == "init":
            return self.register(a)
        if cmd == "create":
            return self.create(a)
        if cmd == "inbox":
            path = str(Path(a["repo"]).resolve())
            rows = self.s.rows(
                "SELECT d.* FROM decisions d JOIN tasks t ON d.task=t.id JOIN repos r ON t.repo=r.id WHERE r.path=? AND d.status='pending'",
                path,
            )
            return [{**r, "data": json.loads(r["data"])} for r in rows]
        if cmd == "decide":
            row = self.s.one("SELECT task FROM decisions WHERE id=?", a["item"])
            require(row, "UNKNOWN_ITEM", "Unknown inbox item")
            return self.decide(self.task(row["task"]), a)
        t = self.task(a["task"])
        if cmd == "lock":
            return self.lock_task(t)
        if cmd == "status":
            return self.status(t)
        if cmd == "events":
            return [
                {**r, "data": json.loads(r["data"])}
                for r in self.s.rows(
                    "SELECT * FROM events WHERE task=? AND seq>? ORDER BY seq LIMIT 1000",
                    t["id"],
                    a.get("after", 0),
                )
            ]
        if cmd in ("start", "resume"):
            if cmd == "resume" and t["state"] == "WAITING_USER":
                require(
                    t["reason"]
                    in (
                        "AUTH_REQUIRED",
                        "ISOLATION_UNAVAILABLE",
                        "TURN_ENDED_WITHOUT_SUBMIT",
                        "PROVIDER_TIMEOUT",
                        "PROVIDER_ERROR",
                        "MCP_UNAVAILABLE",
                        "PROTOCOL_ERROR",
                        "APP_SERVER_EXIT",
                        "PROCESS_EXIT",
                        "LEASE_EXPIRED",
                        "RECOVERED_CHECKPOINT",
                        "PERMISSION_DENIED",
                        "GATE_INFRA_ERROR",
                        "WRITER_UNCONFIRMED",
                    ),
                    "WRONG_STATE",
                    "Resolve the pending handoff or decision first",
                )
                t.pop("recoveryWarning", None)
                self.save(t, "READY")
            return self.start(t, a)
        if cmd == "export":
            return self.export(t)
        if cmd in ("import", "preview"):
            return self.import_copy(t, a, cmd == "preview")
        if cmd == "review":
            return self.review(t, a)
        if cmd == "cancel":
            require(
                t["state"] not in FINAL | {"MERGING"}
                and not self.s.one(
                    "SELECT id FROM integration_ops WHERE task=? AND status='intent'", t["id"]
                ),
                "WRONG_STATE",
                "Reconcile the merge intent before cancellation",
            )
            self.stop_run(t, False, "CANCELLED")
            self.s.put(
                "UPDATE decisions SET status='cancelled',version=version+1 WHERE task=? AND status='pending'",
                t["id"],
            )
            self.save(t, "CANCELLED")
            return self.status(t)
        if cmd in ("simulate", "checkpoint"):
            self.state(t, "RUNNING")
            require(
                t["profile"] == "simulated",
                "WRONG_PROFILE",
                "Only the simulated driver accepts injected events",
            )
            if cmd == "checkpoint":
                return self.capture_run(t, t["runId"], "SIMULATED_TOOL_COMPLETED")
            require(
                a["event"] in ("RATE_LIMIT", "PROCESS_EXIT", "PERMISSION_DENIED"),
                "INVALID_EVENT",
                "Unknown fault",
            )
            self.provider_event(
                t, t["runId"], "fault", {"reason": a["event"], "resetsAt": a.get("resetsAt")}
            )
            return self.status(t)
        raise Problem("UNKNOWN_COMMAND", "Unknown command")
