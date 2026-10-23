"""PyInstaller entry point for the AppImage build."""

import sys

from verus_wallet.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
