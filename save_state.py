#!/usr/bin/env python3
"""Merge automation state with origin/main and push without rebase conflicts.

Usage:
    python save_state.py --push state/quota_ledger.json state/daily_uploads.json

Without --push it prints the merged result and changes nothing.

Why this exists: the old save step did `git pull --rebase` after committing.
When another workflow pushed a state file in the meantime, git stopped on a
JSON merge conflict, the job failed even though the upload had succeeded, and
the local counter was lost. That made the quota ledger drift and let the same
Short upload twice.

Merge rules (local = this run, remote = origin/main):
    quota_ledger.json   later quota day wins; per bucket max units/uploads/last
    daily_uploads.json  later day wins; max count/last
    shorts_daily.json   later day wins; max count
    shorts_state.json   union done + library, max next, max daily count
    shorts.json         union done, max next_id/count
    episodes*.json      union done, max next_id
    milestones.json     union rewarded
    anything else       local wins
"""
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def git(*args, check=True):
    return subprocess.run(["git", *args], cwd=str(ROOT), check=check,
                          capture_output=True, text=True)


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None


def remote_json(rel):
    p = git("show", f"origin/main:{rel}", check=False)
    if p.returncode != 0:
        return None
    try:
        return json.loads(p.stdout)
    except Exception:
        return None


def _later_day(a, b):
    da = (a or {}).get("date") or ""
    db = (b or {}).get("date") or ""
    return a if da >= db else b


def merge_quota(a, b):
    if not isinstance(a, dict):
        return b
    if not isinstance(b, dict):
        return a
    if a.get("date") != b.get("date"):
        return _later_day(a, b)
    out = {"date": a["date"], "buckets": {}}
    for name in set(a.get("buckets") or {}) | set(b.get("buckets") or {}):
        x = (a.get("buckets") or {}).get(name) or {}
        y = (b.get("buckets") or {}).get(name) or {}
        out["buckets"][name] = {
            "units": max(int(x.get("units") or 0), int(y.get("units") or 0)),
            "uploads": max(int(x.get("uploads") or 0), int(y.get("uploads") or 0)),
            "last": max(x.get("last") or "", y.get("last") or ""),
        }
    return out


def merge_daily(a, b):
    if not isinstance(a, dict):
        return b
    if not isinstance(b, dict):
        return a
    if a.get("date") != b.get("date"):
        return _later_day(a, b)
    return {
        "date": a["date"],
        "count": max(int(a.get("count") or 0), int(b.get("count") or 0)),
        "last": max(a.get("last") or "", b.get("last") or ""),
    }


def merge_shorts_state(a, b):
    if not isinstance(a, dict):
        return b
    if not isinstance(b, dict):
        return a
    out = dict(a)
    out["done"] = sorted(set(a.get("done") or []) | set(b.get("done") or []))
    out["next"] = max(int(a.get("next") or 0), int(b.get("next") or 0), len(out["done"]))
    da, db = a.get("daily") or {}, b.get("daily") or {}
    if da.get("date") == db.get("date"):
        out["daily"] = {
            "date": da.get("date"),
            "count": max(int(da.get("count") or 0), int(db.get("count") or 0)),
        }
    else:
        out["daily"] = da if (da.get("date") or "") >= (db.get("date") or "") else db
    library = {}
    for short in (a.get("library") or []) + (b.get("library") or []):
        if isinstance(short, dict) and short.get("id"):
            library[short["id"]] = short
    out["library"] = list(library.values())
    return out


def merge_universe_shorts(a, b):
    if not isinstance(a, dict):
        return b
    if not isinstance(b, dict):
        return a
    out = dict(a)
    out["done"] = sorted(set(a.get("done") or []) | set(b.get("done") or []))
    out["next_id"] = max(str(a.get("next_id") or ""), str(b.get("next_id") or ""))
    out["count"] = max(int(a.get("count") or 0), int(b.get("count") or 0), len(out["done"]))
    return out


def merge_episodes(a, b):
    if not isinstance(a, dict):
        return b
    if not isinstance(b, dict):
        return a
    out = dict(a)
    out["done"] = sorted(set(a.get("done") or []) | set(b.get("done") or []))
    out["next_id"] = max(str(a.get("next_id") or ""), str(b.get("next_id") or ""))
    return out


def merge_milestones(a, b):
    if not isinstance(a, dict):
        return b
    if not isinstance(b, dict):
        return a
    out = dict(a)
    out["rewarded"] = sorted(set(a.get("rewarded") or []) | set(b.get("rewarded") or []))
    return out


RULES = {
    "quota_ledger.json": merge_quota,
    "daily_uploads.json": merge_daily,
    "shorts_daily.json": merge_daily,
    "shorts_state.json": merge_shorts_state,
    "shorts.json": merge_universe_shorts,
    "milestones.json": merge_milestones,
}


def rule_for(rel):
    name = Path(rel).name
    if name.startswith("episodes") and name.endswith(".json"):
        return merge_episodes
    return RULES.get(name)


def main():
    args = sys.argv[1:]
    push = "--push" in args
    rels = [a for a in args if not a.startswith("--")]
    if not rels:
        sys.exit("usage: save_state.py [--push] <state file> [...]")

    local = {rel: read_json(ROOT / rel) for rel in rels}

    for attempt in range(6):
        git("fetch", "origin", "main")
        merged = {}
        for rel in rels:
            remote = remote_json(rel)
            rule = rule_for(rel)
            if rule:
                value = rule(local.get(rel), remote)
            else:
                value = local.get(rel) if local.get(rel) is not None else remote
            if value is not None:
                merged[rel] = value

        if not push:
            print(json.dumps(merged, indent=2, ensure_ascii=False))
            return

        for rel, value in merged.items():
            path = ROOT / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(value, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8")

        # Move HEAD to the latest remote but keep our merged files in the
        # working tree, then commit only the state files we own.
        git("reset", "--mixed", "origin/main")
        git("add", *merged.keys())
        if git("diff", "--cached", "--quiet", check=False).returncode == 0:
            print("state already in sync")
            return
        git("commit", "-m", "chore: merge automation state")
        result = git("push", "origin", "HEAD:main", check=False)
        if result.returncode == 0:
            print("state pushed:", ", ".join(merged))
            return
        print(f"push rejected (attempt {attempt + 1}); re-fetching")
        time.sleep(3)

    sys.exit("could not push state after 6 attempts")


if __name__ == "__main__":
    main()
