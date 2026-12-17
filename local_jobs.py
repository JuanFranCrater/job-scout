#!/usr/bin/env python3
"""Local City flow: casts a wide net over tech roles located in the user's configured city
(separate dashboard tab).

Driven entirely by `profile.json` (`location.city`, `location.country`, `location.city_aliases`,
`location.blocked_nearby_towns`) and `local_companies.json` (Greenhouse / Lever / Ashby /
SmartRecruiters / Workable / Teamtailor RSS).

Usage:
    python local_jobs.py   # stand-alone: refresh only the Local City tab inside data.js
    (also called automatically by job_scout.py when features.local_city_tab is true)
"""

import concurrent.futures
import datetime
import email.utils
import json
import random
import re
import sys
import time
import urllib.parse
from typing import Dict, List, Optional

import requests
from bs4 import BeautifulSoup
from defusedxml import ElementTree as ET

from config import (
    ROOT,
    get_blocked_towns,
    get_city_terms,
    get_min_match_score,
    get_target_cities,
    is_spain_profile,
    load_profile,
    location_matches_city,
)
import search_jobs
from search_jobs import is_relevant_title
from utils import age_days as utils_age_days
from utils import (
    atomic_write_text,
    dedup_company_title,
    guess_language,
    load_json_safe,
    normalize_url,
    teamtailor_locations,
    ticjob_company,
)

COMPANIES_FILE = ROOT / "local_companies.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept-Language": "en-US,en;q=0.9,es;q=0.8"}

LINKEDIN_QUERIES = [
    '"software engineer" OR "software developer" OR "desarrollador" OR "programador"',
    '"android" OR "kotlin" OR "mobile" OR "ios" OR "flutter" OR "react native"',
    '"java" OR "python" OR ".net" OR "backend" OR "full stack"',
    '"javascript" OR "typescript" OR "react" OR "angular" OR "node" OR "frontend"',
    '"devops" OR "cloud" OR "sre" OR "qa" OR "tester" OR "cybersecurity"',
    '"data engineer" OR "data scientist" OR "machine learning" OR "AI engineer"',
    '"tech lead" OR "architect" OR "product owner" OR "product manager" OR "scrum master"',
]
MAX_PAGES_PER_QUERY = 2
MAX_AGE_LINKEDIN = "r604800"  # last 7 days
MAX_AGE_DAYS_ATS = 14

IT_TITLE_RE = re.compile(
    r"develop|engineer|desarroll|ingenier|programad|software|android|kotlin|mobile|m[oó]vil|ios\b|swift|flutter|"
    r"devops|\bsre\b|cloud|\bqa\b|tester|\bsdet\b|automation|data\b|datos|machine learning|\bml\b|\bai\b|\bia\b|"
    r"llm|inteligencia artificial|tech lead|t[eé]cnico|arquitect|architect|product owner|product manager|"
    r"scrum|delivery|project manager|analista|ciberseguridad|cybersecurity|security|"
    r"\bsap\b|salesforce|java|python|\.net|react|angular|node|php|backend|frontend|full[- ]?stack|"
    r"sysadmin|unity|gameplay|embedded|firmware|\bit\b",
    re.IGNORECASE,
)
TITLE_REJECT_RE = re.compile(
    r"\b(intern|internship|pr[aá]cticas|becari[oa]|beca|practicum)\b|business\s+develop|sales\s+develop|"
    r"marketing manager|sales manager|ventas|comercial|recepcionista|camarero|dependiente|conductor|rater\b",
    re.IGNORECASE,
)


_FOREIGN_COUNTRIES = (
    "greece", "grecia", "portugal", "germany", "alemania", "france", "francia",
    "italy", "italia", "ireland", "irlanda", "poland", "polonia", "netherlands",
    "holanda", "switzerland", "suiza", "austria", "belgium", "sweden", "norway",
    "denmark", "finland", "bulgaria", "romania", "malta", "cyprus", "united kingdom",
    "united states", "canada", "mexico", "dubai", "uae",
)
_MAJOR_OTHER_CITIES = (
    "barcelona", "madrid", "valencia", "sevilla", "seville", "bilbao", "zaragoza",
    "granada", "córdoba", "cordoba", "vitoria", "san sebastián", "san sebastian",
    "alicante", "murcia", "cartagena", "valladolid", "vigo", "coruña", "oviedo",
    "gijón", "santander", "pamplona", "palma", "mallorca", "ibiza", "tenerife",
    "las palmas", "lanzarote", "fuerteventura", "cádiz", "cadiz", "huelva", "almería",
    "almeria", "jaén", "jaen", "salamanca", "toledo", "tarragona", "girona", "lleida",
    "málaga", "malaga", "marbella", "fuengirola", "estepona", "benalmádena", "torremolinos",
)


def _in_local_city(location: str, profile: Dict, title: str = "") -> bool:
    city_terms = get_city_terms(profile)
    if not city_terms:
        return False
    if not location_matches_city(location, profile):
        return False

    # Reject postings whose title explicitly relocates to another country or a non-target city
    # (e.g. LinkedIn geo-tagging a "Greece" or "Vitoria" role under the recruiter's city).
    if title:
        tl = title.lower()
        blocked = get_blocked_towns(profile)
        if blocked and any(re.search(rf"(?<!\w){re.escape(b)}(?!\w)", tl) for b in blocked):
            return False
        my_country = ((profile.get("location") or {}).get("country") or "").strip().lower()
        for fc in _FOREIGN_COUNTRIES:
            if fc == my_country or any(fc in t for t in city_terms):
                continue
            if re.search(rf"(?:^|[\s\|\(\-/,]){re.escape(fc)}(?:$|[\s\|\)\-/,!])", tl):
                return False
        for oc in _MAJOR_OTHER_CITIES:
            if any(oc in t or t in oc for t in city_terms):
                continue
            if re.search(rf"(?:^|[\s\|\(\-/,]){re.escape(oc)}(?:$|[\s\|\)\-/,!])", tl):
                return False
    return True


def _is_local_relevant_title(title: str, profile: Dict) -> bool:
    """Uses broad IT net if targeting.include_all_tech_fields is true; otherwise matches profile's own target roles."""
    if (profile.get("targeting") or {}).get("include_all_tech_fields", False):
        return bool(IT_TITLE_RE.search(title or "")) and not TITLE_REJECT_RE.search(title or "")
    return is_relevant_title(title)


def _get_local_linkedin_queries(profile: Dict) -> List[str]:
    targ = profile.get("targeting") or {}
    if targ.get("include_all_tech_fields", False):
        return LINKEDIN_QUERIES
    li_map = targ.get("linkedin_queries") or {}
    flat = [q for qs in li_map.values() for q in (qs or []) if str(q).strip()]
    if flat:
        return flat
    roles = ((targ.get("target_roles") or {}).get("tier1") or [])[:6]
    if roles:
        return [" OR ".join(f'"{r}"' for r in roles)]
    return LINKEDIN_QUERIES


def _age_days(iso: str) -> Optional[int]:
    return utils_age_days(iso)


def _clean_html(raw: str) -> str:
    if not raw:
        return ""
    first = BeautifulSoup(str(raw), "html.parser").get_text(separator="\n", strip=True)
    return BeautifulSoup(first, "html.parser").get_text(separator="\n", strip=True)[:4000]


def _job(title, company, location, url, source, lang="EN", date_hint="", description="") -> Dict:
    j = {
        "title": (title or "").strip(),
        "company": (company or "").strip(),
        "location": (location or "").strip(),
        "url": url,
        "source": source,
        "language": lang,
        "date_hint": (date_hint or "")[:10],
    }
    if description:
        j["description"] = description
    return j


MAX_LINKEDIN_429S = 4  # cumulative per run; a lucky success does not reset it


def search_linkedin_local(profile: Dict, log=print) -> List[Dict]:
    loc_cfg = profile.get("location") or {}
    country = (loc_cfg.get("country") or "").strip()
    cities = get_target_cities(profile)
    if not cities:
        return []

    queries = _get_local_linkedin_queries(profile)
    out: Dict[str, Dict] = {}
    main_was_limited = bool(getattr(search_jobs, "_LINKEDIN_STOPPED", False))
    main_429_count = int(getattr(search_jobs, "_LINKEDIN_429_COUNT", 0) or 0)
    last_429_ts = max(
        float(getattr(search_jobs, "_LINKEDIN_STOPPED_AT", 0.0) or 0.0),
        float(getattr(search_jobs, "_LINKEDIN_LAST_429_AT", 0.0) or 0.0),
    )
    max_429s = MAX_LINKEDIN_429S
    max_pages = MAX_PAGES_PER_QUERY
    if main_was_limited or main_429_count >= 4:
        elapsed = time.time() - last_429_ts if last_429_ts else 999.0
        cooldown_target = 60.0
        if elapsed < cooldown_target:
            wait_s = int(cooldown_target - elapsed) + 1
            log(f"[Local][LinkedIn] cooling down {wait_s}s after main-flow rate limits ({main_429_count} hits) before probing local jobs...")
            time.sleep(wait_s)
        elif main_was_limited:
            log("[Local][LinkedIn] main flow was rate-limited earlier; probing local jobs conservatively (1 page/query, 2 strikes max)")
        else:
            log(f"[Local][LinkedIn] main flow saw {main_429_count} rate limits; probing local jobs conservatively (1 page/query, 3 strikes max)")
        max_429s = 2 if main_was_limited else 3
        max_pages = 1
    total_429s = 0
    with requests.Session() as session:
        for city in cities:
            li_loc = ", ".join(filter(None, [city, country]))
            for qi, query in enumerate(queries, 1):
                if qi > 1:
                    time.sleep(random.uniform(3.0, 5.0) if (main_429_count >= 4 or total_429s > 0) else random.uniform(1.5, 2.5))
                added = 0
                retried_empty = False
                for page in range(max_pages):
                    params = dict(keywords=query, location=li_loc, f_TPR=MAX_AGE_LINKEDIN, start=page * 10)
                    r = None
                    for _ in range(2):
                        try:
                            r = session.get(
                                "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search",
                                headers=HEADERS,
                                params=params,
                                timeout=(10, 20),
                            )
                        except requests.RequestException as e:
                            log(f"[Local][LinkedIn] {city} q{qi} p{page}: {type(e).__name__}")
                            r = None
                            break
                        if r.status_code != 429:
                            break
                        total_429s += 1
                        if total_429s >= max_429s:
                            log(f"[Local][LinkedIn] rate limited (429) on {city} q{qi} p{page} (strike {total_429s}/{max_429s}); persistent rate limiting, stopping LinkedIn (partial results kept)")
                            search_jobs._LINKEDIN_STOPPED = True
                            search_jobs._LINKEDIN_STOPPED_AT = time.time()
                            search_jobs._LINKEDIN_LAST_429_AT = search_jobs._LINKEDIN_STOPPED_AT
                            return list(out.values())
                        log(f"[Local][LinkedIn] rate limited (429) on {city} q{qi} p{page}; backing off 25s (strike {total_429s}/{max_429s})")
                        time.sleep(25)
                    if r is None or r.status_code != 200:
                        break
                    cards = BeautifulSoup(r.text, "html.parser").select("li")
                    if not cards and page == 0 and not retried_empty:
                        retried_empty = True
                        time.sleep(20)
                        try:
                            r = session.get(
                                "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search",
                                headers=HEADERS,
                                params=params,
                                timeout=(10, 20),
                            )
                            cards = BeautifulSoup(r.text, "html.parser").select("li") if r.status_code == 200 else []
                        except requests.RequestException:
                            cards = []
                    if not cards:
                        break
                    for c in cards:
                        a = c.select_one("a.base-card__full-link")
                        t = c.select_one(".base-search-card__title")
                        if not a or not t:
                            continue
                        url = a.get("href", "").split("?")[0]
                        title = t.get_text(strip=True)
                        comp = c.select_one(".base-search-card__subtitle")
                        loc = c.select_one(".job-search-card__location")
                        tm = c.select_one("time")
                        location = loc.get_text(strip=True) if loc else ""
                        if url in out or not _in_local_city(location, profile, title) or not _is_local_relevant_title(title, profile):
                            continue
                        out[url] = _job(
                            title,
                            comp.get_text(strip=True) if comp else "",
                            location,
                            url,
                            "LinkedIn",
                            date_hint=(tm.get("datetime") if tm else "") or "",
                        )
                        added += 1
                    if len(cards) < 10:
                        break
                    time.sleep(random.uniform(2.5, 4.5))
                log(f"[Local][LinkedIn] {city} {qi}/{len(queries)}: +{added} (total {len(out)})")
                time.sleep(random.uniform(2.5, 4.5))
    return list(out.values())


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
        return {
            "description": desc.get_text("\n", strip=True)[:4000] if desc else "",
            "company": org.get_text(strip=True) if org else "",
        }
    except Exception:
        return {}


def search_ticjob_local(profile: Dict, log=print) -> List[Dict]:
    if not is_spain_profile(profile):
        return []
    city = ((profile.get("location") or {}).get("city") or "").strip()
    if not city:
        return []
    out: List[Dict] = []
    try:
        r = requests.get(f"https://ticjob.es/esp/busqueda?keywords={urllib.parse.quote_plus(city)}", headers=HEADERS, timeout=15)
        if r.status_code != 200:
            return out
        s = BeautifulSoup(r.text, "html.parser")
        seen = set()
        for c in s.select(".job-card, article"):
            a = c.select_one('a[href*="/esp/busqueda/trabajo/"]')
            if not a:
                continue
            url = a.get("href", "").split("?")[0]
            if not url or url in seen:
                continue
            seen.add(url)
            text = " ".join(c.get_text(" ", strip=True).split())
            if not _in_local_city(text, profile):
                continue
            title = re.sub(
                r"\s*(?:100%\s*remoto|h[íi]brido|presencial|remoto)\s*$",
                "",
                a.get_text(" ", strip=True),
                flags=re.I,
            ).strip()
            if not _is_local_relevant_title(title, profile):
                continue
            company = ticjob_company(c)
            m_date = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", text)
            date_hint = f"{m_date.group(3)}-{m_date.group(2)}-{m_date.group(1)}" if m_date else ""
            if date_hint and (_age_days(date_hint) or 0) > MAX_AGE_DAYS_ATS:
                continue
            out.append(_job(title, company, city, url, "Ticjob", "ES", date_hint=date_hint))
    except Exception as e:
        log(f"[Local][Ticjob] error: {e}")
    log(f"[Local][Ticjob] {len(out)} local IT postings")
    return out


def _load_companies() -> Dict[str, List[str]]:
    if not COMPANIES_FILE.exists():
        return {}
    data = load_json_safe(COMPANIES_FILE, {}, use_backup=False)
    return data if isinstance(data, dict) else {}


def _fetch_company(ats: str, slug: str, profile: Dict) -> List[Dict]:
    city = ((profile.get("location") or {}).get("city") or "").strip()
    found: List[Dict] = []
    try:
        if ats == "greenhouse":
            r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", timeout=20)
            if r.status_code != 200:
                return found
            for j in r.json().get("jobs", []):
                loc = (j.get("location") or {}).get("name", "")
                if _in_local_city(loc, profile, j["title"]) and _is_local_relevant_title(j["title"], profile) and (_age_days(j.get("updated_at", "")) or 0) <= MAX_AGE_DAYS_ATS:
                    found.append(_job(j["title"], slug.title(), loc, j["absolute_url"], "Greenhouse", "EN",
                                      j.get("updated_at", ""), _clean_html(j.get("content", ""))))
        elif ats == "lever":
            r = requests.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=20)
            if r.status_code != 200:
                return found
            for j in r.json():
                cats = j.get("categories", {}) or {}
                loc = " ".join([cats.get("location") or ""] + (cats.get("allLocations") or []))
                posted = datetime.datetime.fromtimestamp(j["createdAt"] / 1000, datetime.timezone.utc).isoformat()
                if _in_local_city(loc, profile, j["text"]) and _is_local_relevant_title(j["text"], profile) and (_age_days(posted) or 0) <= MAX_AGE_DAYS_ATS:
                    found.append(_job(j["text"], slug.title(), cats.get("location") or city, j["hostedUrl"], "Lever",
                                      "EN", posted, j.get("descriptionPlain", "")[:4000]))
        elif ats == "ashby":
            r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=20)
            if r.status_code != 200:
                return found
            for j in r.json().get("jobs", []):
                primary_loc = j.get("location") or ""
                if _in_local_city(primary_loc, profile, j["title"]) and _is_local_relevant_title(j["title"], profile) and (_age_days(j.get("publishedAt", "")) or 0) <= MAX_AGE_DAYS_ATS:
                    found.append(_job(j["title"], slug.title(), primary_loc, j["jobUrl"], "Ashby", "EN",
                                      j.get("publishedAt", ""), (j.get("descriptionPlain") or "")[:4000]))
        elif ats == "smartrecruiters":
            import unicodedata
            cc = ((profile.get("location") or {}).get("country_code") or "").strip().lower()
            seen_sr_ids = set()
            city_queries = []
            for target_city in get_target_cities(profile) or [city]:
                city_queries.append(target_city)
                ascii_city = "".join(
                    ch for ch in unicodedata.normalize("NFKD", target_city) if not unicodedata.combining(ch)
                )
                if ascii_city and ascii_city not in city_queries:
                    city_queries.append(ascii_city)
            for target_city in city_queries:
                r = requests.get(
                    f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&city={urllib.parse.quote(target_city)}",
                    timeout=20,
                )
                if r.status_code != 200:
                    continue
                for j in r.json().get("content", []):
                    jid = j.get("id")
                    if jid in seen_sr_ids:
                        continue
                    seen_sr_ids.add(jid)
                    lo = j.get("location") or {}
                    lo_country = (lo.get("country") or "").strip().lower()
                    if cc and lo_country and lo_country != cc:
                        continue
                    loc = f"{lo.get('city', '')}, {lo.get('country', '')}"
                    if _in_local_city(loc, profile, j.get("name", "")) and _is_local_relevant_title(j.get("name", ""), profile) and (_age_days(j.get("releasedDate", "")) or 0) <= MAX_AGE_DAYS_ATS:
                        comp = (j.get("company") or {}).get("name") or slug
                        found.append(_job(j["name"], comp, loc, f"https://jobs.smartrecruiters.com/{slug}/{j['id']}", "SmartRecruiters",
                                          "EN", j.get("releasedDate", "")))
        elif ats == "workable":
            r = requests.get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}", timeout=20)
            if r.status_code != 200:
                return found
            data = r.json()
            for j in data.get("jobs", []):
                loc = f"{j.get('city', '')}, {j.get('country', '')}"
                if _in_local_city(loc, profile, j["title"]) and _is_local_relevant_title(j["title"], profile) and (_age_days(j.get("published_on", "")) or 0) <= MAX_AGE_DAYS_ATS:
                    found.append(_job(j["title"], data.get("name") or slug, loc, j["url"], "Workable", "EN",
                                      j.get("published_on", ""), _clean_html(j.get("description", ""))))
        elif ats == "teamtailor":
            host = slug if "." in slug else f"{slug}.teamtailor.com"
            r = requests.get(f"https://{host}/jobs.rss", headers=HEADERS, timeout=20)
            if r.status_code != 200 or "<rss" not in r.text[:400]:
                return found
            for item in ET.fromstring(r.content).findall(".//item"):
                title = (item.findtext("title") or "").strip()
                locs = teamtailor_locations(item)
                try:
                    posted = email.utils.parsedate_to_datetime(item.findtext("pubDate") or "").isoformat()
                except Exception:
                    posted = ""
                text = f"{locs} {item.findtext('description') or ''}"
                if (_in_local_city(locs, profile, title) or (not locs and _in_local_city(text, profile, title))) and _is_local_relevant_title(title, profile) \
                        and (_age_days(posted) or 0 if posted else 0) <= MAX_AGE_DAYS_ATS:
                    comp_name = (slug.split(".")[-2] if "." in slug else slug).title()
                    found.append(_job(title, comp_name, locs or city, (item.findtext("link") or "").strip(),
                                      "Teamtailor", "EN", posted, _clean_html(item.findtext("description") or "")))
        elif ats == "personio":
            host = slug if "." in slug else f"{slug}.jobs.personio.de"
            r = requests.get(f"https://{host}/xml", headers=HEADERS, timeout=20)
            if r.status_code != 200 or "<position>" not in r.text[:2000]:
                return found
            comp_name = host.split(".")[0].replace("-", " ").title()
            for pos in ET.fromstring(r.content).findall(".//position"):
                title = (pos.findtext("name") or "").strip()
                posted = (pos.findtext("createdAt") or "").strip()
                offices = [el.text.strip() for el in pos.findall("office") if el.text and el.text.strip()]
                offices.extend(
                    el.text.strip()
                    for el in pos.findall(".//additionalOffices/office")
                    if el.text and el.text.strip() and el.text.strip() not in offices
                )
                matched_off = next((off for off in offices if _in_local_city(off, profile, title)), "")
                if matched_off and _is_local_relevant_title(title, profile) and (_age_days(posted) or 0) <= MAX_AGE_DAYS_ATS:
                    url = (pos.findtext("applyUrl") or "").strip() or f"https://{host}/job/{(pos.findtext('id') or '').strip()}"
                    desc_parts = [_clean_html(jd.findtext("value") or "") for jd in pos.findall(".//jobDescription")]
                    found.append(_job(title, comp_name, matched_off, url, "Personio", "EN", posted, "\n\n".join(filter(None, desc_parts))[:4000]))
        elif ats == "recruitee":
            r = requests.get(f"https://{slug}.recruitee.com/api/offers/", headers=HEADERS, timeout=20)
            if r.status_code != 200:
                return found
            for o in r.json().get("offers", []):
                title = (o.get("title") or "").strip()
                posted = (o.get("published_at") or o.get("created_at") or "").strip()
                loc = (o.get("location") or f"{o.get('city') or ''}, {o.get('country') or ''}".strip(", ")).strip()
                if _in_local_city(loc, profile, title) and _is_local_relevant_title(title, profile) and (_age_days(posted) or 0) <= MAX_AGE_DAYS_ATS:
                    comp_name = (o.get("company_name") or slug).strip()
                    url = (o.get("careers_url") or o.get("careers_apply_url") or "").strip()
                    desc = _clean_html("\n".join(filter(None, [o.get("description"), o.get("requirements")])))
                    found.append(_job(title, comp_name, loc, url, "Recruitee", "EN", posted, desc))
        elif ats == "workday":
            from search_jobs import _fetch_workday_board
            for target_city in get_target_cities(profile) or [city]:
                if not target_city:
                    continue
                for j in _fetch_workday_board(
                    slug,
                    profile,
                    max_age_days=MAX_AGE_DAYS_ATS,
                    search_text=target_city,
                    local_city_only=True,
                    title_filter=lambda t: _is_local_relevant_title(t, profile),
                ):
                    if _in_local_city(j["location"], profile, j["title"]):
                        found.append(j)
    except Exception as e:
        print(f"[Local][{ats}] {slug}: {e}")
    return found


def search_company_boards(profile: Dict, log=print) -> List[Dict]:
    tasks = [(ats, slug) for ats, slugs in _load_companies().items() if not ats.startswith("_") for slug in slugs]
    if not tasks:
        return []
    out: List[Dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        for res in pool.map(lambda a: _fetch_company(a[0], a[1], profile), tasks):
            out.extend(res)
    log(f"[Local][Companies] {len(tasks)} local company boards checked: {len(out)} local postings")
    return out


def search_local(log=print) -> List[Dict]:
    profile = load_profile()
    found: Dict[str, Dict] = {}
    for name, fn in (
        ("Company career boards", search_company_boards),
        ("Ticjob", search_ticjob_local),
        ("LinkedIn", search_linkedin_local),
    ):
        log(f"[Local] Searching {name}...")
        try:
            for j in fn(profile, log):
                if j["url"] and j["url"] not in found:
                    found[j["url"]] = j
        except Exception as e:
            log(f"[Local] {name} FAILED: {type(e).__name__}")
    log(f"[Local] {len(found)} candidates")
    return list(found.values())


def verify_local(jobs: List[Dict], tracker: Dict[str, Dict], gmail_service, log=print) -> List[Dict]:
    from job_scout import fetch_linkedin_job_meta, live_gmail_company_check
    from taxonomy import annotate, is_tech_profile
    from verify_jobs import (
        _load_seen_urls,
        _salary,
        already_in_tracker,
        classify_job_category,
        detect_countries,
        is_freelance_offer,
        is_staffing_agency,
        score_job,
    )

    profile = load_profile()
    allow_freelance = bool((profile.get("work_model") or {}).get("allow_freelance", False))
    min_score = get_min_match_score(profile)
    seen_cache = _load_seen_urls()
    seen_by_nurl = {normalize_url(u): v for u, v in seen_cache.items() if isinstance(v, dict)}
    verified: List[Dict] = []
    seen_pairs = set()
    stats = {"dup": 0, "tracker": 0, "gmail": 0, "ok": 0}
    gmail_cache: Dict[str, bool] = {}

    for job in jobs:
        if not job.get("description"):
            cached = seen_cache.get(job["url"]) or seen_by_nurl.get(normalize_url(job["url"]))
            if cached and cached.get("description"):
                job["description"] = cached["description"]
        if not job.get("description") and job["source"] == "LinkedIn":
            m_li = re.search(r"-(\d+)$|/view/(?:[^/?]*-)?(\d+)", job["url"].rstrip("/"))
            jid = (m_li.group(1) or m_li.group(2)) if m_li else None
            det = (fetch_linkedin_job_meta(jid) if jid else None) or _linkedin_details(job["url"])
            if det.get("description"):
                job["description"] = det["description"]
            if det.get("company") and not job["company"]:
                job["company"] = det["company"]
        company = job["company"]
        pair = (company.lower(), job["title"].lower())
        if pair in seen_pairs:
            stats["dup"] += 1
            continue
        seen_pairs.add(pair)
        if company and already_in_tracker(company, tracker, role=job.get("title", "")):
            stats["tracker"] += 1
            continue
        if company and gmail_service is not None and not is_staffing_agency(company):
            if company not in gmail_cache:
                try:
                    gmail_cache[company] = live_gmail_company_check(gmail_service, company)
                except Exception as e:
                    log(f"[Local][Gmail] check failed for {company}: {e}")
                    gmail_cache[company] = False
            if gmail_cache[company]:
                stats["gmail"] += 1
                continue
        job["date_posted"] = job.get("date_hint") or "Unverified"
        job["final_url"] = job["url"]
        job["salary"] = _salary(f"{job['location']} {job.get('description', '')}")
        annotate(job, tech=is_tech_profile(profile))
        job["language"] = guess_language(job.get("title", ""), job.get("description", ""))
        job["category"] = classify_job_category(job, profile)
        job["countries"] = detect_countries(job)
        job["is_freelance"] = is_freelance_offer(job)
        score, summary = score_job(job, profile)
        if job.get("language_blocked"):
            stats["lang"] = stats.get("lang", 0) + 1
            continue
        if score < min_score:
            stats["low"] = stats.get("low", 0) + 1
            continue
        job["match_score"] = score
        job["score_display"] = f"{score:.1f}*" if (((not allow_freelance) and job["is_freelance"]) or job.get("needs_check")) else f"{score:.1f}"
        job["fit_summary"] = summary
        verified.append(job)
        stats["ok"] += 1

    verified.sort(key=lambda j: (allow_freelance or not j.get("is_freelance", False), j.get("match_score", 0), j.get("date_posted", "")), reverse=True)
    verified = dedup_company_title(verified)
    if (profile.get("features") or {}).get("ai_review", True):
        try:
            from ai_review import review_jobs_with_ai
            review_jobs_with_ai(verified, max_batches=2)
        except Exception as e:
            log(f"[Local][AI Review] skipped: {type(e).__name__}")
    before_prune = len(verified)
    verified = [
        j for j in verified
        if j.get("ai_ineligible")
        or ((allow_freelance or not j.get("is_freelance", False)) and float(j.get("match_score", 0)) >= min_score)
    ]
    pruned = before_prune - len(verified)
    if pruned:
        stats["low"] = stats.get("low", 0) + pruned
        stats["ok"] = max(0, stats["ok"] - pruned)
    log(f"[Local] Verify summary: {stats}")
    return verified


def run_local(tracker: Dict[str, Dict], gmail_service, log=print) -> List[Dict]:
    return verify_local(search_local(log), tracker, gmail_service, log)


if __name__ == "__main__":
    from job_scout import DATA_JS_FILE, TRACKER_FILE, get_gmail_service

    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    m = re.match(r"window\.JOB_SCOUT_DATA = (.*);\s*$", DATA_JS_FILE.read_text(encoding="utf-8-sig"), re.S) if DATA_JS_FILE.exists() else None
    data = json.loads(m.group(1)) if m else {"generated_at": None, "tracker": [], "jobs": []}
    tracker = load_json_safe(TRACKER_FILE, {})
    jobs = run_local(tracker, get_gmail_service(required=False))
    data["local_jobs"] = jobs
    data["local_generated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    atomic_write_text(DATA_JS_FILE, "window.JOB_SCOUT_DATA = " + json.dumps(data, indent=2, ensure_ascii=False) + ";\n")
    print(f"[Local] Done: {len(jobs)} offers written to data.js")
