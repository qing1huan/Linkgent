"""Translate the local workbench's repository form into the existing task contract."""

import json
import os
import re
import shlex
from pathlib import Path

from . import git
from .common import Problem, encoded, require, uid

GATE_ID = re.compile(r"[A-Za-z0-9_-]+")


def inspect_repo(value):
    require(isinstance(value, str) and value.strip(), "INVALID_REPO", "Choose a local Git repository")
    path = Path(value).expanduser().resolve()
    require(path.is_dir(), "INVALID_REPO", "The selected directory does not exist")
    try:
        path = Path(git.git(path, "rev-parse", "--show-toplevel").decode().strip()).resolve()
        head = git.sha(path, "HEAD")
    except (Problem, OSError):
        raise Problem(
            "INVALID_REPO", "Choose a Git working directory with at least one commit"
        ) from None
    integration = git.ref_head(path)
    base = integration or head
    files = git.entries(path, base)
    gates = [
        Path(p).stem
        for p in files
        if str(Path(p).parent.as_posix()) == ".nexus/gates"
        and p.endswith(".json")
        and GATE_ID.fullmatch(Path(p).stem)
    ]
    return dict(
        path=str(path),
        name=path.name,
        baseSha=base,
        baseRef=git.REF if integration else "HEAD",
        gates=sorted(gates),
    )


def argv_for(text):
    require(
        isinstance(text, str) and 0 < len(text.strip()) <= 4096,
        "INVALID_GATE",
        "Enter a verification command",
    )
    try:
        if text.lstrip().startswith("["):
            argv = json.loads(text)
        elif os.name == "nt":
            import ctypes
            from ctypes import wintypes

            count = ctypes.c_int()
            parse = ctypes.windll.shell32.CommandLineToArgvW
            parse.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
            parse.restype = ctypes.POINTER(wintypes.LPWSTR)
            pointer = parse(text.strip(), ctypes.byref(count))
            require(pointer, "INVALID_GATE", "Invalid verification command")
            try:
                argv = [pointer[i] for i in range(count.value)]
            finally:
                free = ctypes.windll.kernel32.LocalFree
                free.argtypes = [ctypes.c_void_p]
                free.restype = ctypes.c_void_p
                free(pointer)
        else:
            argv = shlex.split(text)
    except (ValueError, TypeError):
        raise Problem("INVALID_GATE", "Check the verification command's quotes or JSON array") from None
    require(
        isinstance(argv, list)
        and argv
        and len(argv) <= 128
        and all(isinstance(x, str) and "\0" not in x for x in argv)
        and argv[0],
        "INVALID_GATE",
        "Expected a nonempty argument array",
    )
    return argv


def create_task(core, a):
    repo = inspect_repo(a["repo"])
    require(
        repo["baseSha"] == a["baseSha"],
        "BASE_MOVED",
        "Reopen this repository to review its current baseline",
    )
    prompt = a["prompt"].strip()
    require(0 < len(prompt) <= 32000, "INVALID_PROMPT", "Enter a task description")
    core.register({"repo": repo["path"], "base": repo["baseSha"]})
    key = uid()
    spec = f".nexus/tasks/{key}/SPEC.md"
    contract = f".nexus/tasks/{key}/CONTRACT.md"
    gate = a.get("gate") or "task-" + key
    if a.get("gate"):
        require(gate in repo["gates"], "INVALID_GATE", "Choose a gate from this baseline")
        criterion = f"通过已锁定的验收 {gate}。"
    else:
        argv = argv_for(a.get("command", ""))
        criterion = "通过已锁定的命令 " + json.dumps(argv, ensure_ascii=False) + "。"
    paths = a.get("owned") or ["**"]
    t = core.create(dict(repo=repo["path"], spec=spec, contract=contract, gate=gate, owned=paths))
    inputs = {spec: prompt.encode(), contract: (prompt + "\n\n" + criterion).encode()}
    if not a.get("gate"):
        inputs[t["gatePath"]] = encoded({"kind": "command", "argv": argv, "timeout": 60})
    t["ledger"] = {p: ["100644", git.save_blob(core.vault(t), raw)] for p, raw in inputs.items()}
    t["title"] = prompt.splitlines()[0][:44]
    if a.get("model"):
        t["model"] = a["model"]
    core.save(t)
    return core.lock_task(t)


def summaries(core):
    with core.lock:
        rows = core.s.rows(
            "SELECT t.id,t.state,t.reason,r.path,json_extract(t.data,'$.title') AS title,"
            "(SELECT at FROM events WHERE task=t.id ORDER BY seq DESC LIMIT 1) AS updated "
            "FROM tasks t JOIN repos r ON r.id=t.repo "
            "ORDER BY updated DESC LIMIT 80"
        )
    return [dict(r, kind="task", title=r["title"] or Path(r["path"]).name) for r in rows]


def detail(core, ident):
    with core.lock:
        t = core.task(ident)
        repo = core.repo(t["repo"])
        status = core.status(t)
        events = core.s.rows(
            "SELECT seq,at,kind,data FROM events WHERE task=? ORDER BY seq DESC LIMIT 30", ident
        )
        tasks = core.s.rows(
            "SELECT id,kind,version,data FROM decisions WHERE task=? AND status='pending' ORDER BY rowid",
            ident,
        )
        hand = (
            core.handoff_info(t)
            if t.get("handoffId") and t.get("reason") == "INTERACTIVE_HANDOFF"
            else None
        )
        spec = ""
        if t.get("baseTreeSha"):
            files = core.base(t)
            if t.get("specPath") in files:
                spec = git.blob(core.vault(t), files[t["specPath"]][1]).decode(errors="replace")[:32000]
        return dict(
            id=ident,
            title=t.get("title") or Path(repo["path"]).name,
            repoPath=repo["path"],
            state=t["state"],
            reason=t["reason"],
            profile=t.get("profile"),
            model=t.get("model"),
            candidateSha=t.get("candidateSha"),
            baseSha=t["baseSha"],
            owned=t["owned"],
            prompt=spec,
            gate=status["gate"],
            handoff=hand,
            events=[dict(e, data=json.loads(e["data"])) for e in reversed(events)],
            decisions=[dict(d, data=json.loads(d["data"])) for d in tasks],
        )


def review_diff(core, ident):
    with core.lock:
        t = core.task(ident)
        require(t["reason"] == "REVIEW_REQUIRED", "STALE_REVIEW", "No current candidate to review")
        repo = Path(core.repo(t["repo"])["path"])
        raw = git.git(
            repo, "diff", "--no-ext-diff", "--no-textconv", t["expectedHead"], t["candidateSha"], "--"
        )
        return {
            "candidate": t["candidateSha"],
            "text": raw[:64000].decode("utf8", "replace"),
            "truncated": len(raw) > 64000,
        }
