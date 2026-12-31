#!/usr/bin/env python3
"""CLI: pull Lead picklists from Salesforce, write the next schema version, alert on drift.

Usage:  .venv/bin/python scripts/sync_picklists.py
Cron:   0 * * * * cd <repo> && .venv/bin/python scripts/sync_picklists.py >> logs/sync.log 2>&1
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.picklist_sync import run_sync  # noqa: E402
from app.salesforce_client import SalesforceClient  # noqa: E402


def main() -> int:
    settings = Settings.from_env()
    client = SalesforceClient(settings)
    result = run_sync(client, settings)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
