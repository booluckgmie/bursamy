"""Exit 1 when the collector has not succeeded for LIMIT_HOURS, else 0.

A single blocked or failed run is normal (Bursa's bot protection, network) and the next run recovers,
so this is what decides whether the scheduled run turns red.   python -m scraper.check_freshness
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

LIMIT_HOURS = 36
HEALTH = Path(__file__).resolve().parent.parent / "data" / "health.json"


def hours_since_success(health: dict, now=None):
    ts = health.get("last_success_at")
    if not ts:
        return None
    now = now or datetime.now(timezone.utc)
    return (now - datetime.fromisoformat(ts)).total_seconds() / 3600


def main(path=HEALTH, now=None) -> int:
    try:
        health = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("health.json is missing or unreadable")
        return 1
    hrs = hours_since_success(health, now)
    if hrs is None or hrs > LIMIT_HOURS:
        why = "; ".join(health.get("problems") or []) or "no recorded success"
        print(f"No successful collection for {'ever' if hrs is None else f'{hrs:.0f} hours'} (limit {LIMIT_HOURS}): {why}")
        return 1
    state = "blocked right now" if health.get("blocked") else "ok"
    print(f"Last success {hrs:.1f} hours ago ({state}); within the {LIMIT_HOURS}-hour limit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
