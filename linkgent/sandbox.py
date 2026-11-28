"""External gates use OS isolation; the fixture separately uses SQLite's statement authorizer."""

import functools
import json
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import Problem


def command(work, argv):
    if platform.system() == "Linux" and shutil.which("bwrap"):
        cmd = [
            "bwrap",
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--ro-bind",
            "/usr",
            "/usr",
        ]
        for directory in ("/bin", "/sbin", "/lib", "/lib64"):
            path = Path(directory)
            if path.is_symlink():
                cmd.extend(["--symlink", os.readlink(path), directory])
            elif path.is_dir():
                cmd.extend(["--ro-bind", directory, directory])
        return [
            *cmd,
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--bind",
            str(work),
            "/work",
            "--chdir",
            "/work",
            "--clearenv",
            "--setenv",
            "PATH",
            "/usr/bin:/bin",
            "--setenv",
            "HOME",
            "/tmp",
            "--",
            *argv,
        ]
    if platform.system() == "Darwin" and shutil.which("sandbox-exec"):
        profile = """(version 1)(deny default)(allow process-fork)(allow process-exec)
(allow sysctl-read)(allow mach-lookup)(allow file-read-metadata)
(allow file-read* (subpath "/usr") (subpath "/bin") (subpath "/System") (subpath "/Library/Apple"))
(allow file-read* file-write* (subpath (param "WORK")))
(allow file-read* file-write* (literal "/dev/null"))"""
        return ["sandbox-exec", "-D", "WORK=" + str(work.resolve()), "-p", profile, *argv]
    if os.name == "nt" and shutil.which("codex"):
        return [
            "codex",
            "sandbox",
            *codex_profile(work),
            "-P",
            "linkgent",
            "-C",
            str(work),
            "--",
            *argv,
        ]
    raise Problem("ISOLATION_UNAVAILABLE", "No supported external-command sandbox on this host")


@functools.lru_cache(maxsize=1)
def probe():
    try:
        with tempfile.TemporaryDirectory() as d:
            parent = Path(d).resolve()
            work = parent / "work"
            work.mkdir()
            (work / "visible").write_text("yes")
            sentinel = parent / "private"
            sentinel.write_text("private")
            # Check both boundaries, not just whether the executable exists.
            script = 'test -r visible && echo ok > output && ! cat "$1" >/dev/null 2>&1 && ! (echo no > "$1")'
            test = ["/bin/sh", "-c", script, "probe", str(sentinel)]
            env = {"PATH": "/usr/bin:/bin"}
            if os.name == "nt":
                test = [
                    "cmd.exe",
                    "/d",
                    "/c",
                    r"type visible > output && (type ..\private >nul 2>nul && exit /b 1) & (echo no >..\private 2>nul && exit /b 1) & exit /b 0",
                ]
                env = {
                    k: os.environ[k]
                    for k in ("PATH", "SystemRoot", "LOCALAPPDATA", "USERPROFILE")
                    if k in os.environ
                }
            args = command(work, test)
            p = subprocess.run(args, cwd=work, capture_output=True, timeout=8, env=env)
            ok = p.returncode == 0 and (work / "output").is_file() and sentinel.read_text() == "private"
            return {
                "available": ok,
                "engine": args[0],
                "status": "passed" if ok else "preflight_failed",
            }
    except (OSError, subprocess.TimeoutExpired, Problem):
        return {"available": False, "engine": None, "status": "unavailable"}


def codex_profile(work):
    # The native profile grants read access to runtime dependencies and write access to this one copy.
    # The same named profile is probed with the CLI and selected by thread/start.
    return [
        "-c",
        'permissions.linkgent.filesystem={ ":minimal"="read", '
        + json.dumps(str(work.resolve()))
        + '="write" }',
        "-c",
        "permissions.linkgent.network.enabled=false",
    ]


def codex_probe(exe, work):
    if os.name == "nt":
        args = [
            "cmd.exe",
            "/d",
            "/c",
            r"type nul > .linkgent-probe && (type ..\private >nul 2>nul && exit /b 1) & (echo no >..\private 2>nul && exit /b 1) & exit /b 0",
        ]
    else:
        args = [
            "/bin/sh",
            "-c",
            "echo ok > .linkgent-probe && ! cat ../private >/dev/null 2>&1 && ! (echo no > ../private)",
        ]
    try:
        with tempfile.TemporaryDirectory(dir=work.parent) as tmp:
            root = Path(tmp)
            directory = root / "run"
            directory.mkdir()
            (root / "private").write_text("private")
            p = subprocess.run(
                [
                    exe,
                    "sandbox",
                    *codex_profile(directory),
                    "-P",
                    "linkgent",
                    "-C",
                    str(directory),
                    "--",
                    *args,
                ],
                cwd=directory,
                capture_output=True,
                timeout=12,
            )
            return (
                p.returncode == 0
                and (directory / ".linkgent-probe").exists()
                and (root / "private").read_text() == "private"
            )
    except (OSError, subprocess.TimeoutExpired):
        return False
