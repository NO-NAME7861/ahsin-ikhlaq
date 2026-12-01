"""quota_ledger.py - shared YouTube Data API quota accounting.

The default Google Cloud project quota is 10,000 units/day and one video
upload (videos.insert) costs 1,600 units, so a single project can only do
6 uploads per day. Long videos, Shorts and series all share that project,
so every pipeline records here and the daily gate reads it.

Quota day = (UTC now - 8h).date() because YouTube's quota resets at
midnight Pacific Time (08:00 UTC in winter).

Bucket: QUOTA_BUCKET env var, default "main". Shorts switch to the
"shorts" bucket automatically once a second OAuth project token exists
(SHORTS_TOKEN_JSON), which doubles the available quota.

State: state/quota_ledger.json
"""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE = Path(__file__).parent / "state" / "quota_ledger.json"
UPLOAD_UNITS = int(os.environ.get("YOUTUBE_UPLOAD_UNITS", "1600"))
DAILY_UNITS = int(os.environ.get("YOUTUBE_DAILY_UNITS", "10000"))


def quota_day(dt=None):
    dt = dt or datetime.now(timezone.utc)
    return (dt - timedelta(hours=8)).date().isoformat()


def _bucket():
    return (os.environ.get("QUOTA_BUCKET", "main") or "main").strip().lower()


def _load():
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    today = quota_day()
    if data.get("date") != today or not isinstance(data.get("buckets"), dict):
        data = {"date": today, "buckets": {}}
    return data


def usage(bucket=None):
    """Return {'units': int, 'uploads': int, 'last': str} for a bucket."""
    data = _load()
    b = data["buckets"].get(bucket or _bucket()) or {}
    return {
        "units": int(b.get("units", 0)),
        "uploads": int(b.get("uploads", 0)),
        "last": b.get("last", ""),
    }


def used_units(bucket=None):
    return usage(bucket)["units"]


def can_upload(n=1, bucket=None):
    return used_units(bucket) + n * UPLOAD_UNITS <= DAILY_UNITS


def record_upload(units=UPLOAD_UNITS, bucket=None):
    data = _load()
    name = bucket or _bucket()
    b = data["buckets"].setdefault(name, {"units": 0, "uploads": 0})
    b["units"] = int(b.get("units", 0)) + int(units)
    b["uploads"] = int(b.get("uploads", 0)) + 1
    b["last"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def summary():
    data = _load()
    parts = []
    for name, b in sorted(data["buckets"].items()):
        parts.append(f"{name}: {b.get('uploads', 0)} uploads / {b.get('units', 0)} units")
    return f"{data['date']} - " + (", ".join(parts) if parts else "no uploads yet")


if __name__ == "__main__":
    print(summary())
