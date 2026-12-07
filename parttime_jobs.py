#!/usr/bin/env python3
"""Optional Part-Time / Bridge local job scanner (disabled by default in profile.example.json).

Scans LinkedIn guest search API for part-time / half-time local roles in your configured city.
Enable in `profile.json` by setting `features.parttime_tab: true`.

Usage:
    python parttime_jobs.py   # stand-alone: refresh only the Part-Time tab inside data.js
"""

import datetime
import json
import random
import re
import sys
import time
from typing import Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

from config import get_blocked_towns, get_city_terms, load_profile
from utils import atomic_write_text, load_json_safe

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9,es;q=0.8",
}

MAX_AGE_DAYS = 14
LINKEDIN_MAX_PAGES = 3
LINKEDIN_TPR = "r1209600"  # last 14 days

LINKEDIN_QUERIES = [
    '"part time" OR "part-time" OR "20 hours" OR "25 hours" OR "weekend"',
    '"media jornada" OR "tiempo parcial" OR "jornada parcial"',
]

PART_TIME_RE = re.compile(
    r"part[- ]?time|media jornada|tiempo parcial|jornada parcial|\bparcial\b|"
    r"\b(1[0-9]|2[0-9]|30)\s*(h\b|hrs\b|hours\b|horas\b|h/wk|h/sem)|weekends?|fines? de semana",
    re.IGNORECASE,
)

HOURS_EXTRACT_RE = re.compile(
    r"\b(\d{1,2}(?:[.,]\d)?\s*[-–a]\s*\d{1,2}(?:[.,]\d)?\s*(?:h|hrs|hours|horas)(?:/(?:wk|week|sem))?|"
    r"\d{1,2}(?:[.,]\d)?\s*(?:h|hrs|hours|horas)\s*(?:per week|weekly|semanales|/wk|/sem)?)\b",
    re.IGNORECASE,
)

COMMISSION_RE = re.compile(
    r"commission[- ]only|100%\s*commission|door[- ]to[- ]door|captador(?:a|es)?\s+de\s+socios|"
    r"puerta\s+fr[ií]a|100%\s*comisi[oó]n|s[oó]lo\s+comisi[oó]n",
    re.IGNORECASE,
)

SECTOR_RULES: List[Tuple[str, re.Pattern]] = [
    ("Teaching / Tutoring", re.compile(r"tutor|teacher|instructor|profesor|docente|formador", re.IGNORECASE)),
    ("Customer Support / Admin", re.compile(r"customer\s+(?:service|support|care)|helpdesk|receptionist|admin|atenci[oó]n\s+al\s+cliente|recepcionista|administrativ", re.IGNORECASE)),
    ("Retail / Sales", re.compile(r"retail|sales\s+associate|sales\s+advisor|cashier|store|dependient|vendedor|cajer[oa]|tienda", re.IGNORECASE)),
    ("Hospitality / Tourism", re.compile(r"barista|waiter|server|hotel|restaurant|hospitality|camarer|cocin|hosteler|turismo", re.IGNORECASE)),
    ("Logistics / Delivery", re.compile(r"warehouse|delivery|driver|logistics|repartidor|almac[eé]n|log[ií]stic", re.IGNORECASE)),
]


def _in_city(location: str, title: str, profile: Dict) -> bool:
    combined = f"{location or ''} {title or ''}".lower()
    blocked = get_blocked_towns(profile)
    if blocked and any(b in combined for b in blocked):
        return False
    terms = get_city_terms(profile)
    return bool(terms and any(t in combined for t in terms))


def _age_days(iso: str) -> Optional[int]:
    if not iso:
        return None
    try:
        d = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone.utc)
        return (datetime.datetime.now(datetime.timezone.utc) - d.astimezone(datetime.timezone.utc)).days
    except Exception:
        return None


def _classify_sector(title: str, desc: str = "") -> str:
    for sector, rx in SECTOR_RULES:
        if rx.search(title or ""):
            return sector
    for sector, rx in SECTOR_RULES:
        if rx.search((desc or "")[:500]):
            return sector
    return "Other"


def _extract_hours_hint(title: str, desc: str = "") -> str:
    m = HOURS_EXTRACT_RE.search(f"{title}\n{desc[:1200]}")
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    return "Part-time"


def _linkedin_details(url: str) -> Dict:
    m = re.search(r"-(\d+)$|/view/(\d+)", url.rstrip("/"))
    jid = (m.group(1) or m.group(2)) if m else None
    if not jid:
        return {}
    try:
        r = requests.get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jid}", headers=HEADERS, timeout=15)
        if r.status_code != 200:
            return {}
        s = BeautifulSoup(r.text, "html.parser")
        desc = s.select_one(".show-more-less-html__markup")
        org = s.select_one(".topcard__org-name-link, .topcard__flavor a")
        criteria = " ".join(el.get_text(" ", strip=True) for el in s.select(".description__job-criteria-text"))
        return {
            "description": desc.get_text("\n", strip=True)[:3500] if desc else "",
            "company": org.get_text(strip=True) if org else "",
            "criteria": criteria,
        }
    except Exception:
        return {}


def search_linkedin_parttime(profile: Dict, log=print) -> List[Dict]:
    loc_cfg = profile.get("location") or {}
    city = (loc_cfg.get("city") or "").strip()
    country = (loc_cfg.get("country") or "").strip()
    li_loc = ", ".join(filter(None, [city, country]))
    if not li_loc:
        return []

    out: Dict[str, Dict] = {}
    strikes = 0
    for qi, query in enumerate(LINKEDIN_QUERIES, 1):
        added = 0
        for page in range(LINKEDIN_MAX_PAGES):
            params = dict(keywords=query, location=li_loc, f_TPR=LINKEDIN_TPR, start=page * 10)
            r = None
            for _ in range(2):
                try:
                    r = requests.get(
                        "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search",
                        headers=HEADERS,
                        params=params,
                        timeout=18,
                    )
                except requests.RequestException:
                    r = None
                    break
                if r.status_code != 429:
                    strikes = 0
                    break
                strikes += 1
                if strikes >= 3:
                    return list(out.values())
                time.sleep(25)
            if r is None or r.status_code != 200:
                break
            cards = BeautifulSoup(r.text, "html.parser").select("li")
            if not cards:
                break
            for c in cards:
                a = c.select_one("a.base-card__full-link")
                t = c.select_one(".base-search-card__title")
                if not a or not t:
                    continue
                url = a.get("href", "").split("?")[0]
                if url in out:
                    continue
                title = t.get_text(strip=True)
                comp = c.select_one(".base-search-card__subtitle")
                loc = c.select_one(".job-search-card__location")
                tm = c.select_one("time")
                location = loc.get_text(strip=True) if loc else ""
                if not _in_city(location, title, profile):
                    continue
                date_str = (tm.get("datetime") if tm else "") or ""
                age = _age_days(date_str)
                if age is not None and age > MAX_AGE_DAYS:
                    continue
                out[url] = {
                    "title": title,
                    "company": comp.get_text(strip=True) if comp else "",
                    "location": location or city,
                    "url": url,
                    "final_url": url,
                    "source": "LinkedIn",
                    "language": "EN",
                    "date_posted": date_str[:10] or "Unverified",
                    "salary": "Not listed",
                    "description": "",
                }
                added += 1
            if len(cards) < 10:
                break
            time.sleep(random.uniform(2.5, 4.0))
        log(f"[PartTime][LinkedIn] q{qi}/{len(LINKEDIN_QUERIES)}: +{added} (total {len(out)})")

    verified: List[Dict] = []
    for job in out.values():
        det = _linkedin_details(job["url"])
        desc = det.get("description", "")
        crit = det.get("criteria", "")
        if det.get("company") and not job["company"]:
            job["company"] = det["company"]
        job["description"] = desc
        if not PART_TIME_RE.search(f"{job['title']} {crit} {desc}"):
            continue
        job["sector"] = _classify_sector(job["title"], desc)
        job["hours_hint"] = _extract_hours_hint(job["title"], desc)
        job["commission_heavy"] = bool(COMMISSION_RE.search(f"{job['title']} {desc}"))
        job["match_score"] = 2.0 if job["commission_heavy"] else 6.8
        job["fit_summary"] = f"{job['sector']} · {job['hours_hint']}"
        verified.append(job)
        time.sleep(0.5)
    return verified


def run_parttime(tracker: Optional[Dict[str, Dict]] = None, log=print) -> List[Dict]:
    from verify_jobs import already_in_tracker

    profile = load_profile()
    tracker = tracker or {}
    raw = search_linkedin_parttime(profile, log=log)
    out = [j for j in raw if not (j.get("company") and already_in_tracker(j["company"], tracker))]
    out.sort(key=lambda j: (j.get("match_score", 0), j.get("date_posted", "")), reverse=True)
    log(f"[PartTime] {len(out)} verified local part-time offers")
    return out


if __name__ == "__main__":
    from job_scout import DATA_JS_FILE, TRACKER_FILE

    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    data = {"generated_at": None, "tracker": [], "jobs": []}
    if DATA_JS_FILE.exists():
        m = re.match(r"window\.JOB_SCOUT_DATA = (.*);\s*$", DATA_JS_FILE.read_text(encoding="utf-8-sig"), re.S)
        if m:
            try:
                data = json.loads(m.group(1))
            except json.JSONDecodeError:
                print("[PartTime] data.js is unreadable; run job_scout.py first. Nothing written.")
                sys.exit(1)
    tracker = load_json_safe(TRACKER_FILE, {})
    if not isinstance(tracker, dict):
        tracker = {}
    jobs = run_parttime(tracker)
    data["parttime_jobs"] = jobs
    data["parttime_generated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    atomic_write_text(DATA_JS_FILE, "window.JOB_SCOUT_DATA = " + json.dumps(data, indent=2, ensure_ascii=False) + ";\n")
    print(f"[PartTime] Done: {len(jobs)} offers written to data.js")
