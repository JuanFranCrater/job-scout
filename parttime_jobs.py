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

from config import get_blocked_towns, is_spain_profile, load_profile, location_matches_city
from taxonomy import is_tech_profile
from utils import atomic_write_text, dedup_company_title, guess_language, load_json_safe, word_in

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,es;q=0.8",
}

MAX_AGE_DAYS = 14
LINKEDIN_MAX_PAGES = 3
LINKEDIN_TPR = "r1209600"  # last 14 days

LINKEDIN_QUERIES_EN = [
    '"part time" OR "part-time" OR "20 hours" OR "25 hours" OR "weekend"',
]
LINKEDIN_QUERIES_ES = [
    '"media jornada" OR "tiempo parcial" OR "jornada parcial"',
]

INTERNSHIP_RE = re.compile(
    r"\b(?:pr[aá]cticas|becari[oa]s?|practicante|interns?(?:hip)?|beca|werkstudent|working\s+student|est[aá]gio)\b",
    re.IGNORECASE,
)

SPECIALIZED_LICENSED_RE = re.compile(
    r"\b(?:psic[oó]log[oa]|veterinari[oa]|enfermer[oa]|m[eé]dic[oa]|fisioterapeut[ao]|odont[oó]log[oa]|"
    r"farmac[eé]utic[oa]|abogad[oa]|arquitect[oa]|nurse|physician|doctor|dentist|pharmacist|veterinarian|psychologist)\b",
    re.IGNORECASE,
)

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
    ("IT / Tech Support", re.compile(r"inform[aá]tic|soporte\s+t[eé]cnico|helpdesk|it\s+support|programador|desarrollador|software|developer|web\s+dev", re.IGNORECASE)),
    ("Teaching / Tutoring", re.compile(r"tutor|teacher|instructor|profesor|docente|maestr[oa]|formador", re.IGNORECASE)),
    ("Customer Support / Admin", re.compile(r"customer\s+(?:service|support|care)|receptionist|admin|atenci[oó]n\s+al\s+cliente|recepcionista|administrativ", re.IGNORECASE)),
    ("Retail / Sales", re.compile(r"retail|sales\s+(?:associate|advisor|assistant)|cashier|store|dependient|vendedor|asesor(?:/a)?\s+de\s+ventas|promotor(?:/a)?|cajer[oa]|tienda|shift\s+leader", re.IGNORECASE)),
    ("Hospitality / Tourism", re.compile(r"barista|waiter|server|hotel|restaurant|hospitality|camarer|cocin|hosteler|turismo", re.IGNORECASE)),
    ("Logistics / Delivery", re.compile(r"warehouse|delivery|driver|logistics|repartidor|almac[eé]n|log[ií]stic|agentes?\s+de\s+rampa", re.IGNORECASE)),
]


_DESC_LOCATION_CLAUSE_RE = re.compile(
    r"(?:location\s*[:\-]|based\s+(?:in|at)|located\s+in|office\s+in|airport\s+(?:in|of)|work\s+in|"
    r"ubicaci[oó]n\s*[:\-]|(?:nuestra\s+)?sede\s+(?:de|en)|situad[oa]\s+en|ubicad[oa]\s+en|"
    r"centro\s+de\s+trabajo\s+(?:en|de)|(?:por\s+la\s+)?zona\s+de|para\s+trabajar\s+en|"
    r"incorporar(?:se|te)?\s+en(?:\s+el|\s+la)?|aeropuerto\s+de|oficinas?\s+(?:de|en)|"
    r"puesto\s+(?:de\s+trabajo\s+)?en|tienda\s+(?:de|en))\s+([^.\n;]{2,60})",
    re.IGNORECASE,
)


def _in_city(location: str, title: str, profile: Dict, desc: str = "") -> bool:
    blocked = get_blocked_towns(profile)
    if blocked and any(word_in(b, f"{location or ''} {title or ''}") for b in blocked):
        return False
    if blocked and desc:
        for m in _DESC_LOCATION_CLAUSE_RE.finditer(desc[:1500]):
            clause = m.group(1)
            if any(word_in(b, clause) for b in blocked):
                return False
    return location_matches_city(location, profile) or (not (location or "").strip() and location_matches_city(title, profile))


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


_ARCADE_SLOT_RE = re.compile(
    r"m[aá]quinas?\s+recreativas?|tragaperras|sal[oó]n\s+de\s+juego|slot\s+machines?|arcade\s+machines?",
    re.IGNORECASE,
)


def _classify_sector(title: str, desc: str = "") -> str:
    if _ARCADE_SLOT_RE.search(f"{title or ''} {(desc or '')[:500]}"):
        return "Other"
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


def _parttime_queries(profile: Dict) -> List[str]:
    langs = " ".join(str(l).lower() for l in ((profile.get("candidate") or {}).get("languages") or []))
    wants_es = is_spain_profile(profile) or any(w in langs for w in ("spanish", "español", "espanol", "castellano"))
    return (LINKEDIN_QUERIES_EN + LINKEDIN_QUERIES_ES) if wants_es else list(LINKEDIN_QUERIES_EN)


def _score_parttime(job: Dict, tech_candidate: bool) -> Tuple[float, str]:
    sector = job.get("sector", "Other")
    hours = job.get("hours_hint", "Part-time")
    if job.get("commission_heavy"):
        return 2.0, f"⚠️ Commission-only · {sector} · {hours}"
    score = 6.0
    notes = [sector, hours]
    if sector == "IT / Tech Support":
        score += 1.8 if tech_candidate else 0.8
    elif sector in ("Customer Support / Admin", "Teaching / Tutoring"):
        score += 1.0
    elif sector == "Retail / Sales":
        score += 0.6
    elif sector in ("Hospitality / Tourism", "Logistics / Delivery"):
        score += 0.3
    if SPECIALIZED_LICENSED_RE.search(job.get("title", "")):
        score -= 1.8
        notes.append("Requires licensed profession/degree")
    age = _age_days(job.get("date_posted", ""))
    if age is not None and age <= 3:
        score += 0.4
    return round(max(1.0, min(9.5, score)), 1), " · ".join(notes)


def search_linkedin_parttime(profile: Dict, log=print) -> List[Dict]:
    loc_cfg = profile.get("location") or {}
    city = (loc_cfg.get("city") or "").strip()
    country = (loc_cfg.get("country") or "").strip()
    li_loc = ", ".join(filter(None, [city, country]))
    if not li_loc:
        return []

    allow_junior = bool((profile.get("targeting") or {}).get("allow_junior", False))
    tech_candidate = is_tech_profile(profile)
    queries = _parttime_queries(profile)
    out: Dict[str, Dict] = {}
    max_pages = LINKEDIN_MAX_PAGES
    max_strikes = 3
    try:
        import search_jobs
        if getattr(search_jobs, "_LINKEDIN_STOPPED", False):
            stopped_at = float(getattr(search_jobs, "_LINKEDIN_STOPPED_AT", 0.0) or 0.0)
            elapsed = time.time() - stopped_at if stopped_at else 999.0
            if elapsed < 120.0:
                log("[PartTime][LinkedIn] skipped (LinkedIn already rate-limited earlier in this run)")
                return []
            log("[PartTime][LinkedIn] main/local flow was rate-limited earlier; probing conservatively (1 page, 1 strike max)")
            max_pages = 1
            max_strikes = 1
    except Exception:
        pass
    strikes = 0
    rate_limited = False

    with requests.Session() as session:
        for qi, query in enumerate(queries, 1):
            if rate_limited:
                break
            added = 0
            for page in range(max_pages):
                params = dict(keywords=query, location=li_loc, f_TPR=LINKEDIN_TPR, start=page * 10)
                r = None
                for _ in range(2):
                    try:
                        r = session.get(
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
                    log(f"[PartTime][LinkedIn] rate limited (429) on q{qi} p{page} (strike {strikes}/{max_strikes})")
                    if strikes >= max_strikes:
                        rate_limited = True
                        break
                    time.sleep(25)
                if rate_limited or r is None or r.status_code != 200:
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
                    if not allow_junior and INTERNSHIP_RE.search(title):
                        continue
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
                        "language": guess_language(title, ""),
                        "date_posted": date_str[:10] or "Unverified",
                        "salary": "Not listed",
                        "description": "",
                    }
                    added += 1
                if len(cards) < 10:
                    break
                time.sleep(random.uniform(2.5, 4.0))
            log(f"[PartTime][LinkedIn] q{qi}/{len(queries)}: +{added} (total {len(out)})")

    verified: List[Dict] = []
    for job in out.values():
        det = _linkedin_details(job["url"])
        desc = det.get("description", "")
        crit = det.get("criteria", "")
        if det.get("company") and not job["company"]:
            job["company"] = det["company"]
        job["description"] = desc
        if not _in_city(job["location"], job["title"], profile, desc):
            continue
        if not PART_TIME_RE.search(f"{job['title']} {crit} {desc}"):
            continue
        job["language"] = guess_language(job["title"], desc)
        job["sector"] = _classify_sector(job["title"], desc)
        job["hours_hint"] = _extract_hours_hint(job["title"], desc)
        job["commission_heavy"] = bool(COMMISSION_RE.search(f"{job['title']} {desc}"))
        score, summary = _score_parttime(job, tech_candidate)
        job["match_score"] = score
        job["fit_summary"] = summary
        verified.append(job)
        time.sleep(0.7)
    return verified


def run_parttime(tracker: Optional[Dict[str, Dict]] = None, log=print) -> List[Dict]:
    from verify_jobs import already_in_tracker

    profile = load_profile()
    tracker = tracker or {}
    raw = search_linkedin_parttime(profile, log=log)
    out = [j for j in raw if not (j.get("company") and already_in_tracker(j["company"], tracker, role=j.get("title", "")))]
    out.sort(key=lambda j: (not j.get("commission_heavy", False), j.get("match_score", 0), j.get("date_posted", "")), reverse=True)
    out = dedup_company_title(out)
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
