#!/usr/bin/env python3
"""Command-line entry for the private course review workspace."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from course_system.cli import main


if __name__ == "__main__":
    raise SystemExit(main())

