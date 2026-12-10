"""daily_gate.py - exactly N long-video uploads per quota day, spaced apart.

GitHub's scheduled workflows are often delayed or dropped, so the workflow
runs every hour and this gate decides whether a slot is actually due.

Quota reality: the Google project allows 10,000 units/day and one upload
costs 1,600 units. Long videos, Shorts and series all share the project, so
this gate also checks state/quota_ledger.json before spending an upload.

State: state/daily_uploads.json -> {"date": "YYYY-MM-DD", "count": N, "last": ISO}
Quota day = (UTC now - 8h).date() (resets at midnight Pacific).

Usage:
    python daily_gate.py check    # writes run=true/false to $GITHUB_OUTPUT
    python daily_gate.py record   # call after a successful upload
    python daily_gate.py status   # print the current quota ledger
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import quota_ledger

STATE = Path(__file__).parent / "state" / "daily_uploads.json"
LIMIT = int(os.environ.get("DAILY_UPLOAD_LIMIT", "5"))
GAP_MIN = int(os.environ.get("UPLOAD_GAP_MINUTES", "165"))
SAFETY_UNITS = int(os.environ.get("QUOTA_SAFETY_UNITS", "100"))
FORCE = os.environ.get("DAILY_UPLOAD_FORCE", "false").lower() == "true"

# 5-long rollout: before FIVE_LONG_START (a quota day, YYYY-MM-DD) the gate
# keeps the old single-long behaviour so the day's Shorts batch still fits in
# the shared 10,000-unit project quota.
PRE_START_LIMIT = int(os.environ.get("PRE_START_LIMIT", "1"))
FIVE_LONG_START = os.environ.get("FIVE_LONG_START", "").strip()

# When set, record only if the renderer actually uploaded (marker file).
UPLOAD_MARKER = os.environ.get("UPLOAD_MARKER", "").strip()


def now():
    return datetime.now(timezone.utc)


def effective_limit(today):
    if FIVE_LONG_START and today < FIVE_LONG_START:
        return min(LIMIT, PRE_START_LIMIT)
    return LIMIT


def load():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "check"
    today = quota_ledger.quota_day()
    state = load()
    if state.get("date") != today:
        state = {"date": today, "count": 0, "last": ""}

    if mode == "status":
        print("quota ledger:", quota_ledger.summary())
        print("long uploads:", json.dumps(state))
        return

    if mode == "record":
        if UPLOAD_MARKER and not Path(UPLOAD_MARKER).exists():
            print(f"no upload marker ({UPLOAD_MARKER}) - not recording a long upload")
            return
        state["count"] = int(state.get("count", 0)) + 1
        state["last"] = now().isoformat(timespec="seconds")
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state, indent=2), encoding="utf-8")
        print(f"recorded daily long upload {state['count']}/{effective_limit(today)}")
        return

    limit = effective_limit(today)
    run = True
    reason = "slot due"
    used = quota_ledger.used_units(bucket="main")
    if FORCE:
        reason = "forced by workflow_dispatch"
    elif int(state.get("count", 0)) >= limit:
        run, reason = False, f"daily long limit reached ({state['count']}/{limit})"
    elif state.get("last"):
        try:
            last = datetime.fromisoformat(state["last"])
            gap = (now() - last).total_seconds() / 60
            if gap < GAP_MIN:
                run, reason = False, f"last long upload {gap:.0f} min ago (< {GAP_MIN})"
        except Exception:
            pass
    if run and used + quota_ledger.UPLOAD_UNITS + SAFETY_UNITS > quota_ledger.DAILY_UNITS:
        run = False
        reason = (f"YouTube quota: {used}/{quota_ledger.DAILY_UNITS} units used "
                  f"(one upload needs {quota_ledger.UPLOAD_UNITS})")

    print(f"gate: run={str(run).lower()} - {reason}")
    print(f"gate: quota ledger {quota_ledger.summary()}")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"run={'true' if run else 'false'}\n")
            f.write(f"reason={reason}\n")


if __name__ == "__main__":
    main()
