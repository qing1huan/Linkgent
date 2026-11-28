"""CLI client shared by the example runners."""

import json
import subprocess
import sys
import time

from fixture import ROOT, CONTRACT, SPEC


class Client:
    def __init__(self, data):
        self.data = data

    def cli(self, *args):
        p = subprocess.run(
            [
                sys.executable,
                "-I",
                str(ROOT / "linkgent/entry.py"),
                "--data",
                str(self.data),
                *map(str, args),
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=150,
        )
        if p.returncode:
            raise RuntimeError(p.stderr.strip())
        return json.loads(p.stdout)["result"]

    def setup(self, repo):
        self.cli("init", "--repo", repo, "--base", "HEAD")
        task = self.cli(
            "task",
            "create",
            "--repo",
            repo,
            "--spec",
            SPEC,
            "--contract",
            CONTRACT,
            "--owned",
            "src/**",
            "--gate",
            "events",
        )["id"]
        self.cli("task", "lock", task)
        return task

    def wait(self, task, *states):
        end = time.monotonic() + 25
        while time.monotonic() < end:
            result = self.cli("task", "status", task)
            if result["state"] in states:
                return result
            time.sleep(0.1)
        raise RuntimeError("Task did not reach " + ", ".join(states))

    def returned(self, task, hand, action):
        args = [task, "--handoff", hand["handoffId"]]
        pre = self.cli("handoff", "preview", *args)
        return self.cli("handoff", "import", *args, "--action", action, "--confirm", pre["digest"])
