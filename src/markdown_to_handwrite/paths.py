"""Shared filesystem locations for source checkouts and PyInstaller bundles."""
from __future__ import annotations

import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else PACKAGE_ROOT.parents[1]
