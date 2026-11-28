"""Git plumbing. The authoritative checkout is only touched via object writes and one CAS ref."""

import contextlib
import errno
import fnmatch
import hashlib
import os
import re
import stat
import subprocess
import tempfile
import unicodedata
from collections import Counter
from pathlib import Path, PurePosixPath

from .common import Problem, digest, private_dir, require

REF = "refs/heads/linkgent/integration"
MAX_FILE = 8 << 20
MAX_TOTAL = 64 << 20
MAX_PATHS = 8192
GIT = [
    "git",
    "--no-replace-objects",
    "-c",
    "core.hooksPath=" + os.devnull,
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.untrackedCache=false",
    "-c",
    "core.autocrlf=false",
    "-c",
    "gc.auto=0",
    "-c",
    "maintenance.auto=false",
    "-c",
    "protocol.allow=never",
]
MODES = {"100644", "100755", "120000"}
SECRET = {
    ".env",
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".ssh",
    ".aws",
    ".codex",
    "credentials.json",
    "auth.json",
    "id_rsa",
    "id_ed25519",
}
RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(\.|$)", re.I)


def git_env(extra=None):
    env = {
        k: os.environ[k]
        for k in ("PATH", "SystemRoot", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")
        if k in os.environ
    }
    return dict(
        env,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_LITERAL_PATHSPECS="1",
        LC_ALL="C",
        GIT_AUTHOR_NAME="Linkgent",
        GIT_COMMITTER_NAME="Linkgent",
        GIT_AUTHOR_EMAIL="local@linkgent.invalid",
        GIT_COMMITTER_EMAIL="local@linkgent.invalid",
        **(extra or {}),
    )


def run(repo, *args, data=None, extra=None, check=True):
    proc = subprocess.run(
        [*GIT, "-C", str(repo), *args], input=data, capture_output=True, env=git_env(extra), timeout=40
    )
    if check and proc.returncode:
        raise Problem("GIT_ERROR", f"git {args[0]} failed ({proc.returncode})")
    return proc


def git(repo, *args, **kwargs):
    return run(repo, *args, **kwargs).stdout


def sha(repo, ref):
    return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def safe_parts(path):
    parts = path.split("/")
    for part in parts:
        normal = unicodedata.normalize("NFKC", part).casefold()
        require(
            part not in ("", ".", "..")
            and not part.endswith((" ", "."))
            and not any(ord(c) < 32 or c in '<>:"\\|?*' for c in part)
            and "/" not in normal
            and "\\" not in normal
            and normal not in (".git", ".", "..")
            and not re.fullmatch(r"\.?git~\d+", normal)
            and not RESERVED.match(normal),
            "UNSAFE_PATH",
            "Path is not portable or addresses Git metadata",
        )
    return parts


def secret(path):
    return any(
        p in SECRET or p.startswith(".env.") or p.endswith((".pem", ".key", ".p12", ".pfx"))
        for p in path.casefold().split("/")
    )


def portable(paths):
    seen = {}
    require(len(paths) <= MAX_PATHS, "TOO_LARGE", "Path count exceeds capture limit")
    for name in paths:
        parts = safe_parts(name)
        require(
            parts[-1].casefold() != ".gitmodules", "SUBMODULE", "Submodules require manual resolution"
        )
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            key = unicodedata.normalize("NFKC", prefix).casefold()
            require(
                seen.setdefault(key, prefix) == prefix,
                "PATH_ALIAS",
                "Paths alias on another filesystem",
            )
            require(
                i == len(parts) or prefix not in paths,
                "UNSAFE_PATH",
                "Non-directory path used as parent",
            )


def owned(path, patterns):
    parts = safe_parts(path)
    if parts[0].casefold() == ".nexus" or secret(path):
        return False

    def match(names, globs):
        if not globs:
            return not names
        if globs[0] == "**":
            return any(match(names[i:], globs[1:]) for i in range(len(names) + 1))
        return bool(names and fnmatch.fnmatchcase(names[0], globs[0]) and match(names[1:], globs[1:]))

    return any(match(parts, pattern.split("/")) for pattern in patterns)


def changes(before, after):
    return {
        p: ("A" if p not in before else "D" if p not in after else "M")
        for p in sorted(before.keys() | after.keys())
        if before.get(p) != after.get(p)
    }


def check_diff(before, after, patterns):
    for path in changes(before, after):
        require(owned(path, patterns), "OUTSIDE_OWNED_PATHS", path)


def entries(repo, tree):
    result = {}
    for line in git(repo, "ls-tree", "-rz", "--full-tree", tree).split(b"\0"):
        if line:
            meta, path = line.split(b"\t", 1)
            mode, kind, oid = meta.decode().split(" ")
            require(kind == "blob" and mode in MODES, "SUBMODULE", "Unsupported Git entry")
            result[path.decode("utf8")] = [mode, oid]
    portable(result)
    return result


def blob(repo, oid):
    require(
        int(git(repo, "cat-file", "-s", oid)) <= MAX_FILE,
        "TOO_LARGE",
        "Tracked blob exceeds capture limit",
    )
    raw = git(repo, "cat-file", "blob", oid)
    h = hashlib.new("sha256" if len(oid) == 64 else "sha1")
    h.update(f"blob {len(raw)}\0".encode() + raw)
    require(h.hexdigest() == oid, "CORRUPT_OBJECT", oid)
    return raw


def save_blob(repo, raw):
    return git(repo, "hash-object", "-w", "--stdin", data=raw).decode().strip()


def validate_link(path, raw, files):
    target = raw.decode("utf8")
    require(
        target and not target.startswith(("/", "\\")) and "\\" not in target and ":" not in target,
        "UNSAFE_LINK",
        path,
    )
    parts = list(PurePosixPath(path).parent.parts)
    for part in target.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            require(parts, "UNSAFE_LINK", path)
            parts.pop()
        else:
            safe_parts(part)
            parts.append(part)
            component = "/".join(parts)
            require(files.get(component, [None])[0] != "120000", "UNSAFE_LINK", "Chained link: " + path)
    require(
        parts and parts[0].casefold() != ".nexus" and not secret("/".join(parts)), "UNSAFE_LINK", path
    )


def validate_tree(repo, files, dest=None):
    portable(files)
    total = 0
    done = set()
    for path, (mode, oid) in files.items():
        require(
            not secret(path),
            "SENSITIVE_TRACKED",
            "Tracked credential-like file requires user resolution",
        )
        if oid in done and mode != "120000":
            continue
        raw = blob(repo, oid)
        total += len(raw)
        require(total <= MAX_TOTAL, "TOO_LARGE", "Tree exceeds capture limit")
        if mode == "120000":
            validate_link(path, raw, files)
        if dest is not None and dest != repo:
            require(save_blob(dest, raw) == oid, "OBJECT_FORMAT", "Blob transfer mismatch")
        done.add(oid)


def tree(repo, files):
    portable(files)
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        raw = b"".join(f"{mode} {oid}\t{p}\0".encode() for p, (mode, oid) in sorted(files.items()))
        git(repo, "update-index", "-z", "--index-info", data=raw, extra=env)
        return git(repo, "write-tree", extra=env).decode().strip()


def commit(repo, tree_id, message, parent=None):
    parents = ["-p", parent] if parent else []
    return git(repo, "commit-tree", tree_id, *parents, data=message.encode()).decode().strip()


def init_store(path, fmt, bare=False):
    private_dir(path)
    git(
        path,
        "init",
        "-q",
        "--template=",
        "--initial-branch=linkgent-work",
        "--object-format=" + fmt,
        *(["--bare"] if bare else []),
    )


def ref_head(repo):
    require(run(repo, "symbolic-ref", "-q", REF, check=False).returncode == 1, "SYMBOLIC_REF", REF)
    proc = run(repo, "show-ref", "--verify", "--hash", REF, check=False)
    return proc.stdout.decode().strip() if proc.returncode == 0 else None


def cas(repo, new, old):
    worktrees = git(repo, "worktree", "list", "--porcelain", "-z").split(b"\0")
    require(("branch " + REF).encode() not in worktrees, "REF_CHECKED_OUT", REF)
    ref_head(repo)
    require(
        run(
            repo,
            "update-ref",
            "--no-deref",
            "-m",
            "Linkgent approved candidate",
            REF,
            new,
            old,
            check=False,
        ).returncode
        == 0,
        "BASE_MOVED",
        "Integration head changed",
    )


def reparse(st):
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)


def read_work(root, name):
    parts = safe_parts(name)
    if os.name != "nt":
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with contextlib.ExitStack() as handles:
            parent_fd = os.open(root, flags)
            handles.callback(os.close, parent_fd)
            for part in parts[:-1]:
                try:
                    child_fd = os.open(part, flags, dir_fd=parent_fd)
                except FileNotFoundError:
                    return None
                except OSError as e:
                    if e.errno not in (errno.ENOTDIR, errno.ELOOP):
                        raise
                    st = os.stat(part, dir_fd=parent_fd, follow_symlinks=False)
                    require(not stat.S_ISLNK(st.st_mode), "UNSAFE_PATH", "Linked parent: " + name)
                    return None
                handles.callback(os.close, child_fd)
                parent_fd = child_fd
            return read_at(parts[-1], name, parent_fd)
    parent = root
    for part in parts[:-1]:
        parent = parent / part
        try:
            info = parent.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        if not stat.S_ISDIR(info.st_mode) or reparse(info):
            raise Problem("UNSAFE_PATH", "Linked or non-directory parent: " + name)
    return read_at(parent / parts[-1], name, root=root)


def read_at(path, name, parent_fd=None, root=None):
    try:
        info = os.stat(path, dir_fd=parent_fd, follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(info.st_mode):
        return "120000", os.readlink(path, dir_fd=parent_fd).encode()
    require(not reparse(info), "UNSAFE_PATH", "Reparse point: " + name)
    if stat.S_ISDIR(info.st_mode):
        return None
    require(stat.S_ISREG(info.st_mode), "UNSAFE_PATH", "Non-regular file: " + name)
    require(info.st_size <= MAX_FILE, "TOO_LARGE", "File exceeds capture limit")
    fd = os.open(
        path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), dir_fd=parent_fd
    )
    with os.fdopen(fd, "rb") as f:
        a = os.fstat(f.fileno())
        require(
            stat.S_ISREG(a.st_mode) and (a.st_dev, a.st_ino) == (info.st_dev, info.st_ino),
            "SOURCE_CHANGED",
            "File changed while opening",
        )
        if os.name == "nt":
            import ctypes
            import msvcrt
            from ctypes import wintypes

            resolve = ctypes.windll.kernel32.GetFinalPathNameByHandleW
            resolve.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
            buf = ctypes.create_unicode_buffer(32768)
            length = resolve(msvcrt.get_osfhandle(fd), buf, len(buf), 0)
            require(0 < length < len(buf), "UNSAFE_PATH", "Cannot verify opened file")
            canonical = os.path.realpath(path)
            require(
                os.path.samefile(canonical, buf.value) and Path(canonical).is_relative_to(root),
                "UNSAFE_PATH",
                "Opened file outside the registered copy",
            )
        content = f.read(MAX_FILE + 1)
        b = os.fstat(f.fileno())
    require(
        len(content) == a.st_size == b.st_size and a.st_mtime_ns == b.st_mtime_ns,
        "SOURCE_CHANGED",
        "File changed while reading",
    )
    return "100755" if info.st_mode & 0o111 else "100644", content


def inspect_copy(root):
    require(
        root.is_dir() and root.resolve() == root and not root.is_symlink(),
        "UNSAFE_COPY",
        "Copy moved or linked",
    )
    meta = root / ".git"
    require(
        meta.is_dir()
        and meta.resolve() == meta
        and not (meta / "commondir").exists()
        and not (meta / "objects/info/alternates").exists()
        and not (meta / "info/grafts").exists(),
        "UNSAFE_COPY",
        "Expected the registered independent Git directory",
    )
    # Reject nested repositories and reparse directories even when Git treats them as opaque.
    count = 0
    for folder, dirs, _ in os.walk(root, followlinks=False):
        here = Path(folder)
        if here == root:
            dirs[:] = [d for d in dirs if d != ".git"]
        else:
            require(not os.path.lexists(here / ".git"), "NESTED_REPO", str(here.relative_to(root)))
        for d in dirs:
            st = (here / d).lstat()
            require(not reparse(st) or stat.S_ISLNK(st.st_mode), "UNSAFE_PATH", "Directory junction")
        count += len(dirs)
        require(count <= MAX_PATHS, "TOO_LARGE", "Too many directories")


def sample(root, vault, base, patterns):
    inspect_copy(root)
    head = sha(root, "HEAD")
    h = entries(root, head)
    check_diff(base, h, patterns)
    index = {}
    for line in git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if line:
            meta, raw = line.split(b"\t", 1)
            mode, oid, stage = meta.decode().split()
            require(
                stage == "0" and mode in MODES, "UNMERGED_INDEX", "Resolve index or submodule first"
            )
            index[raw.decode()] = [mode, oid]
    portable(index)
    check_diff(base, index, patterns)
    validate_tree(root, h, vault)
    validate_tree(root, index, vault)
    untracked = {
        p.decode()
        for p in git(root, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0")
        if p
    }
    ignored = git(
        root, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"
    ).count(b"\0")
    omitted = Counter({"ignored": ignored}) if ignored else Counter()
    work = {}
    total = 0
    for name in sorted(set(index) | set(h) | untracked):
        require(not name.endswith("/"), "NESTED_REPO", "Nested repository")
        if name in untracked and name not in index and secret(name):
            omitted["credential"] += 1
            continue
        if name not in base and name not in index and name not in h:
            require(owned(name, patterns), "OUTSIDE_OWNED_PATHS", name)
        try:
            item = read_work(root, name)
        except Problem as e:
            if e.code == "TOO_LARGE" and name in untracked and name not in base:
                omitted["size"] += 1
                continue
            raise
        if item is None:
            continue
        mode, raw = item
        if os.name == "nt" and mode != "120000":
            mode = index.get(name, h.get(name, [mode]))[0]
        total += len(raw)
        require(total <= MAX_TOTAL, "TOO_LARGE", "Working tree exceeds capture limit")
        if not owned(name, patterns):
            prior = base.get(name)
            require(
                prior and mode == prior[0] and blob(vault, prior[1]) == raw, "OUTSIDE_OWNED_PATHS", name
            )
            work[name] = prior
        else:
            work[name] = [mode, save_blob(vault, raw)]
    check_diff(base, work, patterns)
    validate_tree(vault, work)
    return dict(
        headSha=head,
        indexDigest=digest((root / ".git/index").read_bytes()),
        head=h,
        index=index,
        work=work,
        omitted=dict(omitted),
    )


def freeze(root, vault, base, patterns):
    first = sample(root, vault, base, patterns)
    second = sample(root, vault, base, patterns)
    require(first == second, "SOURCE_CHANGED", "Stop writes and retry capture")
    return second


def make_trees(vault, sampled):
    return {
        name: tree(vault, sampled[key])
        for name, key in [
            ("headTreeSha", "head"),
            ("indexTreeSha", "index"),
            ("worktreeTreeSha", "work"),
        ]
    }


def materialize(vault, files, target):
    private_dir(target)
    validate_tree(vault, files)
    for name, (mode, oid) in sorted(files.items()):
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        raw = blob(vault, oid)
        if mode == "120000":
            dest.symlink_to(raw.decode())
        else:
            dest.write_bytes(raw)
            dest.chmod(0o755 if mode == "100755" else 0o644)


def independent(vault, fmt, snap, dest):
    require(not dest.exists(), "COPY_EXISTS", "Fresh copy required")
    init_store(dest, fmt)
    for field in ("headTreeSha", "indexTreeSha"):
        files = entries(vault, snap[field])
        validate_tree(vault, files, dest)
        require(tree(dest, files) == snap[field], "CORRUPT_OBJECT", field)
    flat = commit(dest, snap["headTreeSha"], "Linkgent handoff baseline")
    git(dest, "update-ref", "HEAD", flat, "0" * len(flat))
    git(dest, "read-tree", snap["indexTreeSha"])
    materialize(vault, entries(vault, snap["worktreeTreeSha"]), dest)
    return flat
