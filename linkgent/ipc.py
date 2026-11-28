"""User-local JSON IPC. Admin and per-run tool requests have distinct endpoints."""

import contextlib
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from multiprocessing.connection import Client, Listener
from pathlib import Path

from .common import Problem, encoded, private_dir, publish, require, uid
from .core import Core
from . import native

MAX_MESSAGE = 2 << 20
STUDIO_PROTOCOL = 2


def addresses(root):
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
    if os.name == "nt":
        prefix = r"\\.\pipe\linkgent-" + key
        return prefix + "-admin", prefix + "-tools"
    folder = private_dir(Path(tempfile.gettempdir()) / f"linkgent-{os.getuid()}-{key}")
    st = folder.lstat()
    require(
        not folder.is_symlink() and st.st_uid == os.getuid() and st.st_mode & 0o077 == 0,
        "UNSAFE_IPC",
        "Expected a private socket directory",
    )
    return str(folder / "admin"), str(folder / "tools")


@contextlib.contextmanager
def singleton(root):
    f = (root / "daemon.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise Problem("DAEMON_ACTIVE", "Another daemon owns this state directory") from None
    try:
        yield
    finally:
        f.close()


def exchange(endpoint, payload, key=None):
    with Client(endpoint, authkey=key) as conn:
        conn.send_bytes(encoded(payload))
        require(conn.poll(150), "DAEMON_TIMEOUT", "Local command timed out")
        res = json.loads(conn.recv_bytes(MAX_MESSAGE))
    if "error" in res:
        raise Problem(res["error"]["code"], res["error"]["message"])
    return res["result"]


def control(root, cmd, args):
    if not args.get("requestId") and cmd in (
        "init",
        "create",
        "lock",
        "start",
        "resume",
        "export",
        "import",
        "review",
        "decide",
        "cancel",
        "simulate",
        "checkpoint",
    ):
        args = dict(args, requestId=uid())
    root = private_dir(root.resolve())
    admin, _ = addresses(root)

    def connect():
        return exchange(admin, {"command": cmd, "args": args}, (root / "control.key").read_bytes())

    try:
        return connect()
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError, EOFError):
        pass
    require(cmd != "_shutdown", "DAEMON_OFFLINE", "Daemon is already offline")
    flags = (
        {"start_new_session": True}
        if os.name != "nt"
        else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    )
    subprocess.Popen(
        [
            sys.executable,
            "-I",
            str(Path(__file__).with_name("entry.py")),
            "--data",
            str(root),
            "_serve",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **flags,
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            return connect()
        except (
            FileNotFoundError,
            ConnectionRefusedError,
            ConnectionResetError,
            BrokenPipeError,
            EOFError,
        ):
            time.sleep(0.05)
    raise Problem("DAEMON_UNAVAILABLE", "Could not start the local daemon")


def stop_daemon(root):
    """Stop this data directory through its authenticated IPC endpoint, including legacy daemons."""
    if not (root / "control.key").is_file():
        return {"stopped": True}
    try:
        control(root, "_shutdown", {})
    except Problem as exc:
        if exc.code != "DAEMON_OFFLINE":
            raise
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            with singleton(root):
                return {"stopped": True}
        except Problem as exc:
            if exc.code != "DAEMON_ACTIVE":
                raise
            time.sleep(0.1)
    raise Problem("DAEMON_TIMEOUT", "The local workbench is still shutting down")


def serve(root):
    root = private_dir(root.resolve())
    os.umask(0o077)
    with singleton(root):
        admin, tools = addresses(root)
        if os.name != "nt":
            for p in (admin, tools):
                Path(p).unlink(missing_ok=True)
        keyfile = root / "control.key"
        if not keyfile.exists():
            publish(keyfile, secrets.token_bytes(32))
        native.enable_managed_tools(root)
        core = Core(root, tools)
        core.recover()
        studio = None
        stop = threading.Event()

        def listen(listener, is_tool):
            nonlocal studio
            while not stop.is_set():
                try:
                    conn = listener.accept()
                    with conn:
                        if not conn.poll(5):
                            continue
                        try:
                            msg = json.loads(conn.recv_bytes(MAX_MESSAGE))
                            cmd, args = msg["command"], msg["args"]
                            if cmd == "studio-open" and not is_tool:
                                if studio is None:
                                    from .studio import Studio

                                    studio = Studio(core)
                                response = {"url": studio.launch_url(), "studioProtocol": STUDIO_PROTOCOL}
                            elif cmd == "_shutdown" and not is_tool:
                                response = {"stopping": True}
                                stop.set()
                            else:
                                response = core.handle(cmd, args, msg.get("token"), is_tool)
                            out = {"result": response}
                        except Problem as e:
                            out = {"error": {"code": e.code, "message": str(e)}}
                        except (KeyError, ValueError, TypeError, UnicodeError):
                            out = {
                                "error": {
                                    "code": "INVALID_REQUEST",
                                    "message": "Invalid request fields or encoding",
                                }
                            }
                        except Exception:
                            out = {
                                "error": {"code": "INFRA_ERROR", "message": "Local operation failed"}
                            }
                        conn.send_bytes(encoded(out))
                except (EOFError, OSError, ValueError):
                    continue
                except __import__("multiprocessing").AuthenticationError:
                    continue

        with (
            Listener(admin, backlog=16, authkey=keyfile.read_bytes()) as cli,
            Listener(tools, backlog=16) as mcp,
        ):
            for listener, is_tool in ((cli, False), (mcp, True)):
                threading.Thread(target=listen, args=(listener, is_tool), daemon=True).start()
            while not stop.wait(0.1):
                core.pump()
            if studio:
                studio.close()
            with core.lock:
                for run in list(core.managed.values()):
                    run.stop()
                core.s.db.close()
