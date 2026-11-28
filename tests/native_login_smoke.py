"""Download the pinned official Codex client and exercise OAuth startup on a signed-out host."""

import os
import tempfile
from unittest.mock import patch
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from linkgent import native, provider
from linkgent.accounts import Accounts, official_login


def smoke():
    with tempfile.TemporaryDirectory(prefix="Linkgent native ") as tmp:
        root = Path(tmp).resolve()
        managed = (
            root
            / "tools"
            / native.CODEX_VERSION
            / "bin"
            / ("codex.exe" if os.name == "nt" else "codex")
        )
        # Keep this disposable install separate from any existing Codex on the CI host.
        with patch.object(
            native,
            "codex_executable",
            side_effect=lambda _: str(managed) if managed.is_file() else None,
        ):
            accounts = Accounts(root)
            try:
                accounts.begin("install")
                accounts.thread.join(timeout=240)
                result = accounts.status()["codex"]
                assert not result["job"] and not result["error"] and result["handshake"], result.get(
                    "error"
                )
            finally:
                accounts.close()
        exe = native.codex_executable(root)
        assert exe and Path(exe).is_relative_to(root)
        if os.name == "nt":
            # Exercise discovery with the real official executable in a disposable desktop cache layout.
            local = root / "本机 AppData"
            bundled = local / "OpenAI/Codex/bin/fixture-build"
            bundled.parent.mkdir(parents=True)
            Path(exe).parent.rename(bundled)
            with patch.dict(os.environ, {"LOCALAPPDATA": str(local)}):
                exe = native.codex_executable(root / "fresh")
            assert exe == str(bundled / "codex.exe"), "Did not discover the existing desktop runtime"
        wire = provider.Wire(
            [exe, "app-server", "--listen", "stdio://", "-c", 'forced_login_method="chatgpt"']
        )
        try:
            status = wire.handshake()
            models = provider.model_list(wire)
            print(f"Official model/list responded with {len(models)} visible selections.")
            if status["auth"] != "signed_out":
                print(
                    "Official Codex installation and account handshake passed with an existing account."
                )
                return
            flow = wire.call("account/login/start", {"type": "chatgpt"})
            assert flow["type"] == "chatgpt" and official_login(flow["authUrl"])
            result = wire.call("account/login/cancel", {"loginId": flow["loginId"]})
            assert result.get("status") == "canceled", (
                "Native authorization cancellation was not confirmed"
            )
        finally:
            wire.close()
        print("Official Codex installation, account read, official OAuth page and cancellation passed.")


if __name__ == "__main__":
    smoke()
