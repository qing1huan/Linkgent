import argparse
import json
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import webbrowser
from pathlib import Path

from . import ipc, mcp, native, provider, sandbox
from .common import Problem, data_path, require


def doctor(simulated=False, exe="codex"):
    with tempfile.TemporaryDirectory() as d:
        work = Path(d) / "profile-probe"
        work.mkdir()
        codex = (
            {"status": "simulated", "auth": "simulated", "eligible": False, "handshake": False}
            if simulated
            else provider.probe(exe)
        )
        codex_sandbox = None if simulated or not codex["executable"] else sandbox.codex_probe(exe, work)
    return dict(
        platform=platform.platform(),
        python=platform.python_version(),
        sqlite=sqlite3.sqlite_version,
        git=subprocess.check_output(["git", "--version"], text=True).strip()
        if shutil.which("git")
        else None,
        profile="simulated" if simulated else "codex-local",
        codex=codex,
        codexSandbox=codex_sandbox,
        externalGateSandbox=sandbox.probe(),
        queryGate="sqlite-authorizer",
        antigravity={
            "clientDetected": bool(native.antigravity_path() or shutil.which("agy")),
            "mode": "user-operated",
            "subscription": "unverified",
        },
    )


def parser():
    p = argparse.ArgumentParser(prog="linkgent")
    p.add_argument("--data", type=Path, default=data_path(), help="Private daemon data directory")
    top = p.add_subparsers(dest="group", required=True)

    def cmd(group, name, action=None, task=False):
        sub = group.add_parser(name)
        sub.set_defaults(command=action or name)
        if task:
            sub.add_argument("task")
        return sub

    ui = cmd(top, "studio")
    ui.add_argument("--stop", action="store_true", help="Stop the local workbench and its active jobs")
    ui.add_argument(
        "--no-open", action="store_true", help="Print the private launch URL without opening a browser"
    )
    sub = cmd(top, "doctor")
    sub.add_argument("--simulated", action="store_true")
    sub.add_argument("--codex", default="codex")
    init = cmd(top, "init")
    init.add_argument("--repo", default=".")
    init.add_argument("--base", default="HEAD")

    def children(name):
        return top.add_parser(name).add_subparsers(dest="subcommand", required=True)

    task = children("task")
    new = cmd(task, "create")
    new.add_argument("--repo", default=".")
    for name in ("spec", "contract", "gate"):
        new.add_argument("--" + name, required=True)
    new.add_argument("--owned", required=True, action="append")
    for name in ("lock", "status", "cancel", "checkpoint", "reconcile"):
        cmd(task, name, task=True)
    event = cmd(task, "events", task=True)
    event.add_argument("--after", type=int, default=0)
    for name in ("start", "resume"):
        sub = cmd(task, name, task=True)
        sub.add_argument(
            "--profile", choices=("codex-local", "simulated", "antigravity-interactive"), required=True
        )
        sub.add_argument(
            "--handoff-after-edit",
            dest="handoffAfterEdit",
            action="store_true",
            help="Have Codex leave a partial edit for an interactive handoff",
        )
        sub.add_argument(
            "--authorize", action="store_true", help="Authorize the managed Codex turn on this task"
        )
    sub = cmd(task, "simulate", task=True)
    sub.add_argument(
        "--event", choices=("RATE_LIMIT", "PROCESS_EXIT", "PERMISSION_DENIED"), required=True
    )
    sub.add_argument("--reset-at", dest="resetsAt", type=float)
    hand = children("handoff")
    cmd(hand, "export", task=True).add_argument(
        "--to", default="antigravity-interactive", choices=["antigravity-interactive"]
    )
    for name in ("import", "preview"):
        sub = cmd(hand, name, task=True)
        sub.add_argument("--handoff", required=True)
        if name == "import":
            sub.add_argument("--action", choices=["verify", "resume"], required=True)
            sub.add_argument("--confirm", help="Digest printed by handoff preview")
    rev = cmd(children("review"), "decide", "review", True)
    rev.add_argument("--candidate", required=True)
    rev.add_argument("--decision", choices=["approve", "request-changes"], required=True)
    rev.add_argument("--reason", default="")
    inbox = children("inbox")
    cmd(inbox, "list", "inbox").add_argument("--repo", default=".")
    decide = cmd(inbox, "decide")
    decide.add_argument("item")
    decide.add_argument("--decision", choices=["approve", "reject"], required=True)
    decide.add_argument("--expected-version", dest="version", type=int, required=True)
    for name in ("_serve", "_mcp", "_shutdown"):
        cmd(top, name)
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["studio"]
    machine = "--json" in argv
    request = None
    if "--request-id" in argv:
        index = argv.index("--request-id")
        if index + 1 >= len(argv):
            parser().error("--request-id needs a value")
        request = argv[index + 1]
        del argv[index : index + 2]
    args = vars(parser().parse_args([arg for arg in argv if arg != "--json"]))
    if request:
        args["requestId"] = request
    root, cmd = args.pop("data").resolve(), args.pop("command")
    try:
        if cmd == "_mcp":
            mcp.main()
            return 0
        if cmd == "_serve":
            ipc.serve(root)
            return 0
        if cmd == "studio" and args["stop"]:
            result = ipc.stop_daemon(root)
        elif cmd == "studio":
            restart_hint = (
                "Finish any active work, run Stop-Linkgent.cmd, then reopen Linkgent.cmd."
                if sys.platform == "win32"
                else "Finish any active work, run ./Linkgent.command --stop, then reopen Linkgent."
            )
            try:
                result = ipc.control(root, "studio-open", {})
            except Problem as exc:
                if exc.code in ("INVALID_REQUEST", "UNKNOWN_COMMAND"):
                    raise Problem(
                        "OLD_DAEMON",
                        restart_hint,
                    ) from None
                raise
            require(
                result.pop("studioProtocol", None) == ipc.STUDIO_PROTOCOL, "OLD_DAEMON", restart_hint
            )
            if not args["no_open"] and webbrowser.open_new_tab(result["url"]):
                result = {"opened": True}
            elif not machine:
                print("Open this private URL in the browser on this computer:")
                print(result["url"])
                if not args["no_open"] and sys.stdin.isatty():
                    input("Press Enter after opening the link.")
                return 0
        elif cmd == "doctor":
            exe = (
                (native.codex_executable(root) or args["codex"])
                if args["codex"] == "codex"
                else args["codex"]
            )
            if not args["simulated"]:
                native.enable_managed_tools(root, exe)
            result = doctor(args["simulated"], exe)
        else:
            args.pop("group", None)
            args.pop("subcommand", None)
            if "repo" in args:
                args["repo"] = str(Path(args["repo"]).resolve())
            if cmd == "import" and not args.get("confirm"):
                preview = ipc.control(root, "preview", args)
                print(json.dumps(preview, ensure_ascii=False, indent=2), file=sys.stderr)
                require(
                    sys.stdin.isatty(),
                    "CONFIRM_REQUIRED",
                    "Repeat with --confirm and the displayed digest",
                )
                require(
                    input("Confirm this import [y/N]? ").strip().lower() == "y",
                    "CANCELLED",
                    "Import cancelled",
                )
                args["confirm"] = preview["digest"]
            result = ipc.control(root, cmd, args)
        print(
            json.dumps(
                {"schemaVersion": 1, "result": result},
                ensure_ascii=False,
                indent=None if machine else 2,
            )
        )
        return 0
    except (Problem, OSError, subprocess.SubprocessError) as e:
        code = getattr(e, "code", "SYSTEM_ERROR")
        print(
            json.dumps(
                {"schemaVersion": 1, "error": {"code": code, "message": str(e)}}, ensure_ascii=False
            ),
            file=sys.stderr,
        )
        return 2
