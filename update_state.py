#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Atomically advance state files on the remote branch without losing data.

Lesson learned the hard way (2026-12-12): the old retry loop committed the
quota/daily files, got its push rejected because another commit landed first,
then "re-fetched" without moving the branch. On the next attempt it saw
"nothing to commit" and exited, so the upload was never recorded. The gate
then believed the slot was still free.

This version snapshots every local state file up front, and on each attempt
rebases the branch onto origin/main (`git reset --hard`) before re-applying a
safe merge of remote + local values. A rejected push can no longer lose an
upload: quota and daily counts merge with max(), topic/quality histories merge
with union-by-id.
"""
import csv
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CSV_NAME = os.environ.get("EPISODES_CSV", "episodes.csv")
CSVF = ROOT / CSV_NAME

STATE_FILES = (
    "state/episodes.json",
    "state/quota_ledger.json",
    "state/daily_uploads.json",
    "state/quality.json",
    "state/topic_history.json",
)


def run(cmd, check=True):
    return subprocess.run(cmd, cwd=str(ROOT), check=check,
                          capture_output=True, text=True)


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def load_ids():
    return [r["id"] for r in csv.DictReader(open(CSVF, encoding="utf-8"))]


def _imax(a, b):
    try:
        return max(int(a or 0), int(b or 0))
    except Exception:
        return 0


def merge_quota(remote, local):
    """Keep the later quota day; on a tie take the larger usage per bucket."""
    if not remote:
        return local
    if not local:
        return remote
    rd, ld = remote.get("date", ""), local.get("date", "")
    if rd > ld:
        return remote
    if ld > rd:
        return local
    out = {"date": ld, "buckets": dict(remote.get("buckets") or {})}
    for name, lb in (local.get("buckets") or {}).items():
        rb = out["buckets"].get(name) or {}
        out["buckets"][name] = {
            "units": _imax(rb.get("units"), lb.get("units")),
            "uploads": _imax(rb.get("uploads"), lb.get("uploads")),
            "last": max(rb.get("last", ""), lb.get("last", "")),
        }
    return out


def merge_daily(remote, local):
    if not remote:
        return local
    if not local:
        return remote
    rd, ld = remote.get("date", ""), local.get("date", "")
    if rd > ld:
        return remote
    if ld > rd:
        return local
    return {
        "date": ld,
        "count": _imax(remote.get("count"), local.get("count")),
        "last": max(remote.get("last", ""), local.get("last", "")),
    }


def merge_topics(remote, local):
    out, seen = [], set()
    for t in list((remote or {}).get("topics", [])) + list((local or {}).get("topics", [])):
        key = t.get("video") or t.get("topic")
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(t)
    return {"topics": out}


def merge_quality(remote, local):
    base = dict(remote or {})
    for k, v in (local or {}).items():
        base.setdefault(k, v)  # keep best/lessons and any future keys
    out, seen = [], set()
    for h in list((remote or {}).get("history", [])) + list((local or {}).get("history", [])):
        key = h.get("id") or h.get("at")
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(h)
    base["history"] = out
    return base


MERGE = {
    "state/quota_ledger.json": merge_quota,
    "state/daily_uploads.json": merge_daily,
    "state/topic_history.json": merge_topics,
    "state/quality.json": merge_quality,
}

ids = load_ids()
local_state = {rel: load_json(ROOT / rel, None) for rel in STATE_FILES}
local_done = set((local_state.get("state/episodes.json") or {}).get("done", []))

if not local_done:
    print("local state has no completed ids; recording quota state only")

pushed = False
for attempt in range(5):
    run(["git", "fetch", "origin", "main"], check=True)
    # Move the branch to the remote tip so the next commit is a fast-forward.
    run(["git", "reset", "--hard", "origin/main"], check=True)
    remote_state = {rel: load_json(ROOT / rel, None) for rel in STATE_FILES}

    remote_done = set((remote_state.get("state/episodes.json") or {}).get("done", []))
    done = [i for i in ids if i in remote_done or i in local_done]
    if done != list((remote_state.get("state/episodes.json") or {}).get("done", [])):
        pending = [i for i in done if i not in remote_done]
        cur_idx = max(ids.index(i) for i in pending)
        (ROOT / "state/episodes.json").write_text(
            json.dumps({"next_id": ids[(cur_idx + 1) % len(ids)], "done": done},
                       indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        print("recording done ids:", ", ".join(pending))
    else:
        print("no new done ids to record; committing quota/quality state only")

    for rel, fn in MERGE.items():
        merged = fn(remote_state.get(rel), local_state.get(rel))
        if merged is not None:
            (ROOT / rel).write_text(
                json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8")

    run(["git", "add", *STATE_FILES])
    p = run(["git", "commit", "-m", "chore: advance episode state + quality history"], check=False)
    if p.returncode != 0:
        print("nothing to commit; state already in sync")
        pushed = True
        break
    try:
        run(["git", "push", "origin", "HEAD:main"])
        print("state pushed")
        pushed = True
        break
    except subprocess.CalledProcessError as e:
        print(f"push rejected (attempt {attempt + 1}); re-fetching and retrying")
        if e.stderr:
            print(e.stderr.strip()[-300:])
        time.sleep(3)

if not pushed:
    sys.exit("could not push state after 5 attempts")
