"""Smoke-test a checkout's native launcher and packaged UI using an isolated data directory."""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def smoke(private_python=False):
    with tempfile.TemporaryDirectory(prefix="Linkgent 本地 smoke ") as temp:
        env = dict(os.environ, LINKGENT_DATA=str(Path(temp) / "private data"))
        if private_python:
            if os.name != "nt":
                raise ValueError("The private-Python smoke option exercises Windows bootstrap")
            system = Path(os.environ["SystemRoot"]) / "System32"
            env.update(
                PATH=os.pathsep.join(map(str, [system, system / "WindowsPowerShell" / "v1.0"])),
                LOCALAPPDATA=str(Path(temp) / "local app data"),
            )
        launcher = (
            ["cmd.exe", "/d", "/c", "Linkgent.cmd"]
            if os.name == "nt"
            else [str(ROOT / "Linkgent.command")]
        )

        def launch():
            result = subprocess.run(
                [*launcher, "--no-open", "--json"],
                env=env,
                cwd=ROOT,
                capture_output=True,
                timeout=180,
            )
            if result.returncode:
                raise RuntimeError("Launcher failed: " + result.stderr.decode(errors="replace")[-1500:])
            return json.loads(result.stdout)["result"]["url"]

        url = launch()
        try:
            if private_python:
                runtime = Path(env["LOCALAPPDATA"]) / "Linkgent/runtime/python"
                assert any(runtime.rglob("python.exe")), "Private Python was not installed"
            assert launch() == url, "Reopening should reuse the same local workspace"
            target = urllib.parse.urlsplit(url)
            assert target.hostname == "127.0.0.1"
            origin = target.scheme + "://" + target.netloc
            token = urllib.parse.parse_qs(target.fragment)["session"][0]
            for path, expected in [
                ("/", "开始新的工作".encode()),
                ("/app.js", b"chat/send"),
                ("/app.css", b".composer"),
            ]:
                with urllib.request.urlopen(origin + path, timeout=8) as reply:
                    assert expected in reply.read(), path
            request = urllib.request.Request(
                origin + "/api/state",
                data=b"{}",
                headers={
                    "Origin": origin,
                    "Content-Type": "application/json",
                    "X-Linkgent-Session": token,
                },
            )
            with urllib.request.urlopen(request, timeout=8) as reply:
                state = json.load(reply)["result"]
            assert state["version"] == "0.2.1" and state["recent"] == []
        finally:
            stopper = (
                ["cmd.exe", "/d", "/c", "Stop-Linkgent.cmd"]
                if os.name == "nt"
                else [str(ROOT / "Linkgent.command"), "--stop"]
            )
            for _ in range(2):
                stopped = subprocess.run(
                    [*stopper, "--json"], env=env, cwd=ROOT, check=True, capture_output=True, timeout=35
                )
                assert json.loads(stopped.stdout)["result"]["stopped"]
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                try:
                    with socket.create_connection(
                        ("127.0.0.1", urllib.parse.urlsplit(url).port), timeout=0.2
                    ):
                        time.sleep(0.1)
                except OSError:
                    break
        print(
            "Launcher opened and reused a local workspace. HTML, CSS, JavaScript and authenticated state passed."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--private-python", action="store_true", help="Exercise the Windows runtime bootstrap"
    )
    smoke(parser.parse_args().private_python)
