"""Download the pinned official Codex client and exercise OAuth startup on a signed-out host."""

import tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from linkgent import native, provider
from linkgent.accounts import official_login


def smoke():
    with tempfile.TemporaryDirectory(prefix="Linkgent native ") as tmp:
        root = Path(tmp).resolve()
        native.install_codex(root, lambda _progress: None)
        exe = native.codex_executable(root)
        assert exe and Path(exe).is_relative_to(root)
        wire = provider.Wire(
            [exe, "app-server", "--listen", "stdio://", "-c", 'forced_login_method="chatgpt"']
        )
        try:
            status = wire.handshake()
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
