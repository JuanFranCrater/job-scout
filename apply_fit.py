#!/usr/bin/env python3
"""Merges optional fit_ratings.json (fit_score + fit_note, keyed by tracker key) into tracker.json and data.js.

Create or edit fit_ratings.json to add manual ratings/notes to tracked applications.
Safe to run repeatedly; companies without a rating are left untouched.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RATINGS = ROOT / "fit_ratings.json"
TRACKER = ROOT / "tracker.json"
DATA_JS = ROOT / "data.js"


def main():
    if not RATINGS.exists() or not TRACKER.exists():
        print("[Fit] fit_ratings.json or tracker.json missing, skipping.")
        return
    ratings = json.loads(RATINGS.read_text(encoding="utf-8"))
    tracker = json.loads(TRACKER.read_text(encoding="utf-8"))

    n = 0
    for key, rating in ratings.items():
        if key in tracker:
            tracker[key].update(rating)
            n += 1
    TRACKER.write_text(json.dumps(tracker, indent=2, ensure_ascii=False), encoding="utf-8")

    if DATA_JS.exists():
        m = re.match(r"window\.JOB_SCOUT_DATA = (.*);\s*$", DATA_JS.read_text(encoding="utf-8"), re.S)
        if m:
            data = json.loads(m.group(1))
            data["tracker"] = list(tracker.values())
            DATA_JS.write_text(
                "window.JOB_SCOUT_DATA = " + json.dumps(data, indent=2, ensure_ascii=False) + ";\n",
                encoding="utf-8",
            )
    print(f"[Fit] Applied {n} fit ratings.")


if __name__ == "__main__":
    main()
