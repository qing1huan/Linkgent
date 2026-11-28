"""Create an independent disposable Git repository from Linkgent's own test inputs."""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from linkgent import git  # noqa: E402 (also runs from an unpacked checkout)
from linkgent.common import require  # noqa: E402

SPEC = ".nexus/SPEC.md"
CONTRACT = ".nexus/CONTRACTS/events.md"
SOURCE = "src/events.sql"


def create_fixture(path):
    require(not path.exists(), "COPY_EXISTS", "Choose a new fixture directory")
    shutil.copytree(ROOT / "fixtures/handoff-smoke", path)
    git.git(path, "init", "--template=", "--initial-branch=main", "--object-format=sha1", "-q")
    git.git(path, "add", "--all")
    stamp = "2000-01-01T00:00:00Z"
    git.git(
        path,
        "commit",
        "-qm",
        "Linkgent event-cursor fixture",
        extra={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp},
    )
    return git.sha(path, "HEAD")


def task_args(repo):
    return dict(repo=str(repo), spec=SPEC, contract=CONTRACT, owned=["src/**"], gate="events")
