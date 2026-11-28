"""Absolute-path entry point for isolated child interpreters."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from linkgent.cli import main

    sys.exit(main())
