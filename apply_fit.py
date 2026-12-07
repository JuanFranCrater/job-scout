#!/usr/bin/env python3
"""Merges optional fit_ratings.json (fit_score + fit_note, keyed by tracker key) into tracker.json and data.js.

Create or edit fit_ratings.json to add manual ratings/notes to tracked applications.
Safe to run repeatedly; companies without a rating are left untouched.
"""
import json
import re
from pathlib import Path

from utils import atomic_write_json, atomic_write_text, load_json_safe

ROOT = Path(__file__).resolve().parent
RATINGS = ROOT / "fit_ratings.json"
TRACKER = ROOT / "tracker.json"
DATA_JS = ROOT / "data.js"


def main():
    if not RATINGS.exists() or not TRACKER.exists():
        print("[Fit] fit_ratings.json or tracker.json missing, skipping.")
        return
    ratings = load_json_safe(RATINGS, {})
    tracker = load_json_safe(TRACKER, {})
    if not isinstance(ratings, dict) or not isinstance(tracker, dict) or not tracker:
        print("[Fit] fit_ratings.json or tracker.json unreadable/empty, skipping (nothing overwritten).")
        return

    n = 0
    for key, rating in ratings.items():
        if key in tracker:
            tracker[key].update(rating)
            n += 1
    atomic_write_json(TRACKER, tracker, backup=True, indent=2, ensure_ascii=False)

    if DATA_JS.exists():
        m = re.match(r"window\.JOB_SCOUT_DATA = (.*);\s*$", DATA_JS.read_text(encoding="utf-8-sig"), re.S)
        if m:
            data = json.loads(m.group(1))
            data["tracker"] = list(tracker.values())
            atomic_write_text(DATA_JS, "window.JOB_SCOUT_DATA = " + json.dumps(data, indent=2, ensure_ascii=False) + ";\n")
    print(f"[Fit] Applied {n} fit ratings.")


if __name__ == "__main__":
    main()
