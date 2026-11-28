"""Locate official clients and install the verified Codex distribution for this user."""

import contextlib
import functools
import hashlib
import multiprocessing
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path, PurePosixPath

from .common import Problem, data_path, private_dir, require

CODEX_VERSION = "0.172.0"
# Digests of the complete official distributions (including the native sandbox helpers).
PACKAGES = {
    "x86_64-pc-windows-msvc": "b723674d7caf26a3f55121a02d6cad8f3ac8ddf5860747a6edde1c904cf593af",
    "aarch64-pc-windows-msvc": "6aa686d9ac16cc171b8207273ac20eb9321bf3963f2801722045e906c00ea804",
    "x86_64-apple-darwin": "b5e94828f45171f13d81de2b96cae05c0b7e6a7f2f7d3c9d4e748be3d3906c02",
    "aarch64-apple-darwin": "0970016d48209a09c4039139629ed79b4a31c5e3d864e792c043419d98fa6466",
    "x86_64-unknown-linux-musl": "63e3b00065ed7f62166d0522e17f663cb866a31d80d03e63365482ed34a1d991",
    "aarch64-unknown-linux-musl": "faf17b8071927f33346a805dc8cb45de4e08c0d75cf0e5e68cecddca28b8861e",
}


def target():
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    os_target = {
        "Windows": "pc-windows-msvc",
        "Darwin": "apple-darwin",
        "Linux": "unknown-linux-musl",
    }.get(platform.system(), "")
    return f"{arch}-{os_target}"


@functools.lru_cache(maxsize=1)
def windows_package_roots():
    # The current user's registered packages also cover Microsoft Store installs on other drives.
    system_root = os.environ.get("SystemRoot")
    if not system_root:
        return ()
    shell = Path(system_root) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    query = (
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
        "$families=@('OpenAI.Codex_2p2nqsd0c76g0','OpenAI.CodexPrimaryRuntime_2p2nqsd0c76g0',"
        "'OpenAI.ChatGPT-Desktop_2p2nqsd0c76g0','OpenAI.ChatGPT_2p2nqsd0c76g0'); "
        "Get-AppxPackage -Name 'OpenAI.*' -ErrorAction SilentlyContinue | "
        "Where-Object { $families -contains $_.PackageFamilyName } | "
        "ForEach-Object { $_.InstallLocation }"
    )
    try:
        result = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", query],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 0:
            return tuple(
                Path(path)
                for path in result.stdout.decode("utf-8-sig").splitlines()
                if path and Path(path).is_absolute()
            )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        pass
    return ()


def windows_desktop_binaries():
    local = os.environ.get("LOCALAPPDATA")
    if local:
        cache = Path(local) / "OpenAI/Codex/bin"
        yield cache / "codex.exe"
        # Desktop updates can keep more than one completed runtime; staging folders are incomplete.
        builds = []
        for exe in cache.glob("*/codex.exe"):
            if not exe.parent.name.startswith("."):
                with contextlib.suppress(OSError):
                    builds.append((exe.parent.stat().st_mtime_ns, exe))
        for _, exe in sorted(builds, reverse=True):
            yield exe
        for app in ("ChatGPT", "Codex"):
            yield Path(local) / "Programs" / app / "resources/codex.exe"
    for package in windows_package_roots():
        for relative in ("app/resources/codex.exe", "resources/codex.exe", "bin/codex.exe"):
            yield package / relative


def codex_executable(root=None):
    system = platform.system()
    binary = "codex.exe" if system == "Windows" else "codex"
    managed = (root or data_path()) / "tools" / CODEX_VERSION / "bin" / binary

    def candidates():
        yield managed
        if system == "Windows":
            yield from windows_desktop_binaries()
        cli = shutil.which(binary)
        if cli:
            yield Path(cli)
        yield Path.home() / ".local/bin" / binary
        if system == "Darwin":
            for apps in (Path.home() / "Applications", Path("/Applications")):
                for name in ("ChatGPT.app", "Codex.app"):
                    yield apps / name / "Contents/Resources/codex"
            yield Path("/opt/homebrew/bin/codex")
            yield Path("/usr/local/bin/codex")

    for binary_path in candidates():
        with contextlib.suppress(OSError):
            if binary_path.is_file() and os.access(binary_path, os.X_OK):
                return str(binary_path)
    return None


def enable_managed_tools(root, executable=None):
    """Expose the selected Windows CLI to local gate processes without changing the user's PATH."""
    if os.name != "nt":
        return
    binary = Path(executable) if executable else root / "tools" / CODEX_VERSION / "bin/codex.exe"
    if not binary.is_absolute() or binary.name.lower() != "codex.exe" or not binary.is_file():
        return
    current = shutil.which("codex.exe")
    if current and os.path.normcase(current) == os.path.normcase(str(binary)):
        return
    folder = str(binary.parent)
    remaining = [p for p in os.get_exec_path() if os.path.normcase(p) != os.path.normcase(folder)]
    os.environ["PATH"] = os.pathsep.join([folder, *remaining])
    from . import sandbox

    sandbox.probe.cache_clear()


def unpack(archive, directory):
    with tarfile.open(archive, "r:gz") as tar:
        size = 0
        for member in tar:
            parts = PurePosixPath(member.name).parts
            require(
                not member.name.startswith("/")
                and ".." not in parts
                and "\\" not in member.name
                and ":" not in member.name,
                "INSTALL_FAILED",
                "Unexpected package path",
            )
            dest = directory.joinpath(*parts)
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            require(member.isfile(), "INSTALL_FAILED", "Unexpected package entry")
            size += member.size
            require(size <= 1_500_000_000, "INSTALL_FAILED", "Package exceeds extraction limit")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
            dest.chmod(0o755 if member.mode & 0o111 else 0o644)


def _prepare_codex(tmp, progress):
    triple = target()
    require(
        triple in PACKAGES,
        "UNSUPPORTED_PLATFORM",
        "Use the official Codex installation for this platform",
    )
    name = "codex.exe" if os.name == "nt" else "codex"
    url = f"https://github.com/openai/codex/releases/download/rust-v{CODEX_VERSION}/codex-package-{triple}.tar.gz"
    archive = tmp / "package.tgz"
    hashed = hashlib.sha256()
    with (
        urllib.request.urlopen(
            urllib.request.Request(url, headers={"User-Agent": "Linkgent"}), timeout=45
        ) as response,
        archive.open("xb") as f,
    ):
        length = int(response.headers.get("Content-Length") or 0)
        size = 0
        while block := response.read(1 << 20):
            size += len(block)
            require(size <= 300_000_000, "INSTALL_FAILED", "Download exceeds size limit")
            f.write(block)
            hashed.update(block)
            progress(min(95, round(95 * size / length)) if length else None)
    require(hashed.hexdigest() == PACKAGES[triple], "BAD_DOWNLOAD", "Codex download checksum mismatch")
    stage = private_dir(tmp / "package")
    unpack(archive, stage)
    require((stage / "bin" / name).is_file(), "INSTALL_FAILED", "Incomplete Codex package")


def _download_worker(folder, sender):
    try:
        _prepare_codex(folder, lambda value: sender.send(("progress", value)))
        sender.send(("ready", None))
    except Exception as exc:
        sender.send(("error", getattr(exc, "code", "INSTALL_FAILED")))
    finally:
        sender.close()


def _cancellable_download(folder, progress, cancel):
    # Blocking DNS, socket reads and archive extraction all belong to this disposable child.
    # The parent owns the temporary directory and is the only process that can publish the package.
    ctx = multiprocessing.get_context("spawn")
    receiver, sender = ctx.Pipe(duplex=False)
    worker = ctx.Process(target=_download_worker, args=(folder, sender), daemon=True)
    try:
        worker.start()
        sender.close()
        while not cancel.is_set():
            if receiver.poll(0.1):
                try:
                    event, value = receiver.recv()
                except EOFError:
                    break
                if event == "ready":
                    worker.join(timeout=0.5)
                    return
                require(event == "progress", value or "INSTALL_FAILED", "Could not prepare Codex")
                progress(value)
            elif not worker.is_alive():
                break
        require(not cancel.is_set(), "INSTALL_CANCELLED", "Download stopped")
        raise Problem("INSTALL_FAILED", "Download worker exited")
    finally:
        sender.close()
        receiver.close()
        if worker.pid is not None:
            if worker.is_alive():
                worker.terminate()
            worker.join()
        worker.close()


@contextlib.contextmanager
def prepared_codex(root, progress, cancel=None):
    tools = private_dir(root / "tools")
    dest = tools / CODEX_VERSION
    if (dest / "bin" / ("codex.exe" if os.name == "nt" else "codex")).is_file():
        yield None, dest
        return
    with tempfile.TemporaryDirectory(prefix=".codex-download-", dir=tools) as tmp:
        folder = Path(tmp)
        if cancel is None:
            _prepare_codex(folder, progress)
        else:
            _cancellable_download(folder, progress, cancel)
        yield folder / "package", dest


def install_codex(root, progress):
    with prepared_codex(root, progress) as (stage, dest):
        if stage is not None:
            stage.rename(dest)
        progress(100)


def antigravity_path(custom=None):
    system = platform.system()
    if custom:
        p = Path(custom).expanduser()
        valid = (
            system == "Darwin"
            and p.is_dir()
            and p.name.casefold() in ("antigravity.app", "antigravity ide.app")
        ) or (
            p.is_file()
            and os.access(p, os.X_OK)
            and p.name.casefold()
            in ("antigravity", "antigravity-ide", "antigravity.exe", "antigravity ide.exe")
        )
        require(
            p.is_absolute() and valid,
            "INVALID_CLIENT",
            "Choose the installed official Antigravity application",
        )
        return str(p.resolve())
    if system == "Darwin":
        paths = [
            base / name
            for base in (Path("/Applications"), Path.home() / "Applications")
            for name in ("Antigravity.app", "Antigravity IDE.app")
        ]
    elif system == "Windows":
        paths = [
            base / app / (app + ".exe")
            for base in (
                Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
                Path(os.environ.get("ProgramFiles", "")),
            )
            for app in ("Antigravity", "Antigravity IDE")
        ]
    else:
        paths = [Path(p) for name in ("antigravity", "antigravity-ide") if (p := shutil.which(name))]
    return next((str(p.resolve()) for p in paths if p.exists()), None)


def open_antigravity(exe, folder=None):
    require(exe, "NO_ANTIGRAVITY", "Install or locate the official Antigravity client")
    cmd = ["/usr/bin/open", "-a", exe] if platform.system() == "Darwin" else [exe]
    if folder:
        cmd.append(str(folder))
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt",
    )


def choose_folder():
    if platform.system() == "Darwin":
        cmd = ["/usr/bin/osascript", "-e", 'POSIX path of (choose folder with prompt "Linkgent")']
    elif os.name == "nt":
        script = "Add-Type -AssemblyName System.Windows.Forms; $d=New-Object System.Windows.Forms.FolderBrowserDialog; if($d.ShowDialog() -eq 'OK'){[Console]::OutputEncoding=[Text.Encoding]::UTF8; [Console]::Write($d.SelectedPath)}"
        cmd = ["powershell.exe", "-NoProfile", "-STA", "-Command", script]
    elif shutil.which("zenity"):
        cmd = ["zenity", "--file-selection", "--directory", "--title=Linkgent"]
    else:
        import sys

        cmd = [
            sys.executable,
            "-I",
            "-c",
            "import tkinter as t; from tkinter import filedialog; w=t.Tk(); w.withdraw(); print(filedialog.askdirectory())",
        ]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=120)
        return r.stdout.decode("utf8").strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return ""
