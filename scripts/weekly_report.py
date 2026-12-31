#!/usr/bin/env python3
"""CLI: write the weekly hold-queue summary JSON to data/reports/."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.reports import write_weekly_report  # noqa: E402


def main() -> int:
    settings = Settings.from_env()
    path = write_weekly_report(settings)
    print(json.dumps({"written": str(path), "report": json.loads(Path(path).read_text())}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
