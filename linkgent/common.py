import contextlib
import hashlib
import json
import os
import platform
import re
import tempfile
import time
import uuid
from pathlib import Path


class Problem(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(condition, code, message):
    if not condition:
        raise Problem(code, message)


def uid():
    return uuid.uuid4().hex


def now():
    return time.time()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def data_path():
    if os.environ.get("LINKGENT_DATA"):
        return Path(os.environ["LINKGENT_DATA"]).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "Linkgent"
    if platform.system() == "Darwin":
        return Path.home() / "Library/Application Support/Linkgent"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "linkgent"


def publish(path, content):
    private_dir(path.parent)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        if os.name != "nt":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)


def artifact(root, value):
    data = encoded(value)
    key = digest(data)
    path = root / "artifacts" / key
    if path.exists():
        require(digest(path.read_bytes()) == key, "CORRUPT_ARTIFACT", key)
    else:
        publish(path, data)
    return key


def read_artifact(root, key):
    require(
        isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key),
        "BAD_ARTIFACT",
        "Invalid artifact ID",
    )
    try:
        data = (root / "artifacts" / key).read_bytes()
    except FileNotFoundError:
        raise Problem("MISSING_ARTIFACT", key) from None
    require(digest(data) == key, "CORRUPT_ARTIFACT", key)
    return json.loads(data)
