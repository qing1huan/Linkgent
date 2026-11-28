import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from . import git, sandbox
from .common import Problem, digest, encoded, require
from .process import Tree

SQL_GATE = Path(__file__).with_name("sqlgate.py")


def config_digest(cfg, trusted_inputs):
    runner = SQL_GATE if cfg["kind"] == "sqlite-query" else Path(sandbox.__file__)
    return digest(encoded([cfg, trusted_inputs]) + Path(__file__).read_bytes() + runner.read_bytes())


def invoke(argv, work, stdin, timeout):
    env = {k: os.environ[k] for k in ("SystemRoot", "SYSTEMROOT", "PATH") if k in os.environ}
    hashed = hashlib.sha256()
    prefix = bytearray()
    with tempfile.TemporaryFile() as input_file:
        input_file.write(stdin)
        input_file.seek(0)
        proc = subprocess.Popen(
            argv,
            cwd=work,
            env=env,
            stdin=input_file,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
        )
        group = Tree(proc)

        def drain():
            with proc.stdout:
                while block := proc.stdout.read(65536):
                    hashed.update(block)
                    prefix.extend(block[: max(0, 8192 - len(prefix))])

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        expired = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            expired = True
        finally:
            stopped = group.stop()
        reader.join(2)
        require(
            stopped and not reader.is_alive(), "GATE_WRITER_UNCONFIRMED", "Gate subprocess did not stop"
        )
    return proc.returncode, expired, hashed.hexdigest(), bytes(prefix)


def run(root, repo, candidate, contract, cfg, trusted_inputs):
    info = dict(
        candidateSha=candidate,
        contractSha=contract,
        gateConfigDigest=config_digest(cfg, trusted_inputs),
        environment=platform.platform(),
        checks=[],
        timedOut=False,
        exitCode=None,
        source="daemon",
    )
    status = "infra_error"
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        work = Path(tmp).resolve()
        try:
            files = git.entries(repo, candidate)
            require(
                {p: v for p, v in files.items() if p.startswith(".nexus/gates/")} == trusted_inputs,
                "GATE_CHANGED",
                "Trusted gate inputs changed",
            )
            kind = cfg["kind"]
            if kind == "sqlite-query":
                argv = [sys.executable, "-I", str(SQL_GATE)]
                info.update(
                    command=["linkgent:sqlite-query", cfg["source"]], isolation="sqlite-authorizer"
                )
                item = files.get(cfg["source"])
                if not item or item[0] == "120000":
                    info.update(checks=[{"name": "source_exists", "passed": False}], exitCode=1)
                    return "failed", info
                raw = git.blob(repo, item[1])
                try:
                    statement = raw.decode("utf8")
                except UnicodeError:
                    info.update(checks=[{"name": "utf8_query", "passed": False}], exitCode=1)
                    return "failed", info
                stdin = encoded({"config": cfg, "statement": statement})
            else:
                info.update(command=cfg["argv"], isolation=sandbox.probe()["engine"])
                require(
                    sandbox.probe()["available"],
                    "ISOLATION_UNAVAILABLE",
                    "Command sandbox preflight failed",
                )
                git.materialize(repo, files, work)
                argv = sandbox.command(work, cfg["argv"])
                stdin = b""
            code, expired, output_hash, summary = invoke(argv, work, stdin, cfg.get("timeout", 20))
            info.update(timedOut=expired, exitCode=code, outputDigest=output_hash)
            if not expired:
                if kind == "sqlite-query":
                    info["checks"] = json.loads(summary)
                else:
                    info["checks"] = [{"name": "command_exit_zero", "passed": code == 0}]
                status = "passed" if code == 0 else "failed"
        except (OSError, ValueError, subprocess.SubprocessError, Problem) as exc:
            info["error"] = getattr(exc, "code", "GATE_INFRA_ERROR")
    return status, info
