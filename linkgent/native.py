"""Locate official clients and install the verified Codex distribution for this user."""

import hashlib
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path, PurePosixPath

from .common import data_path, private_dir, require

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


def codex_executable(root=None):
    binary = "codex.exe" if os.name == "nt" else "codex"
    local = (root or data_path()) / "tools" / CODEX_VERSION / "bin" / binary
    options = [local, shutil.which(binary), Path.home() / ".local/bin" / binary]
    if platform.system() == "Darwin":
        options += [
            Path("/opt/homebrew/bin/codex"),
            Path("/usr/local/bin/codex"),
            Path("/Applications/Codex.app/Contents/Resources/codex"),
        ]
    return next((str(p) for p in options if p and Path(p).is_file() and os.access(p, os.X_OK)), None)


def enable_managed_tools(root):
    """Expose the verified Windows sandbox helpers to children of this process only."""
    if os.name != "nt":
        return
    folder = root / "tools" / CODEX_VERSION / "bin"
    if (folder / "codex.exe").is_file() and str(folder) not in os.get_exec_path():
        os.environ["PATH"] = os.pathsep.join([str(folder), *os.get_exec_path()])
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


def install_codex(root, progress):
    triple = target()
    require(
        triple in PACKAGES,
        "UNSUPPORTED_PLATFORM",
        "Use the official Codex installation for this platform",
    )
    folder = private_dir(root / "tools")
    dest = folder / CODEX_VERSION
    name = "codex.exe" if os.name == "nt" else "codex"
    if (dest / "bin" / name).is_file():
        return
    url = f"https://github.com/openai/codex/releases/download/rust-v{CODEX_VERSION}/codex-package-{triple}.tar.gz"
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        tmp = Path(tmp)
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
        require(
            hashed.hexdigest() == PACKAGES[triple], "BAD_DOWNLOAD", "Codex download checksum mismatch"
        )
        stage = private_dir(tmp / "package")
        unpack(archive, stage)
        require((stage / "bin" / name).is_file(), "INSTALL_FAILED", "Incomplete Codex package")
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
