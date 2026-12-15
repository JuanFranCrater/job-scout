#!/usr/bin/env python3
"""Module 2: multi-source job discovery driven by profile.json.

Sources:
  - LinkedIn Jobs public search (Boolean OR queries + configured location/work-model filters)
  - Direct ATS public APIs via ats_watchlist.json (Greenhouse, Ashby, Lever, Workable)
  - Public JSON/RSS remote feeds (Remotive, RemoteOK, Jobicy, WeWorkRemotely, RealWorkFromAnywhere, WorkingNomads)
  - European tech feeds when remote_regions covers Europe/EU/EMEA (Arbeitnow, Landing.jobs, GermanTechJobs, SwissDevJobs)
  - Local company boards via local_companies.json (Teamtailor RSS, SmartRecruiters)
  - Optional Spain-specific boards (Manfred, Tecnoempleo, Ticjob) when enabled in profile.json
"""

from __future__ import annotations

import concurrent.futures
import datetime
import email.utils
import random
import re
import time
import urllib.parse
from typing import TYPE_CHECKING, Dict, List

import requests
from bs4 import BeautifulSoup
from defusedxml import ElementTree as ET

from config import (
    ROOT,
    _BARE_REMOTE_RE,
    build_remote_region_regex,
    get_linkedin_locations,
    get_max_age_days,
    is_spain_profile,
    is_valid_location,
    load_profile,
    location_matches_city,
    strip_region_qualifiers,
    title_targets_foreign_country,
)
from taxonomy import is_tech_profile
from utils import age_days as _age_days
from utils import (
    any_word_in,
    load_json_safe,
    parse_workday_posted_on,
    parse_workday_spec,
    role_matches,
    teamtailor_locations,
    ticjob_company,
)

if TYPE_CHECKING:  # Playwright is only needed for the optional Spain browser boards
    from playwright.sync_api import Page

_LINKEDIN_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,es;q=0.8",
}
_LINKEDIN_MAX_STRIKES = 4  # cumulative; a successful request only decays the counter by one
_LINKEDIN_STRIKES = 0
_LINKEDIN_STOPPED = False
_LINKEDIN_STOPPED_AT = 0.0
_TECNO_BLOCKED = False

PRODUCT_KEYWORDS = ["product owner", "product manager", "ai product"]
PRODUCT_TOO_SENIOR = ["senior", "sr.", "sr ", "staff", "principal", "lead", "head", "director", "global", "vp ", "chief", "group "]
PRODUCT_EXEC_TITLES = ["director", "vp", "vice president", "head of", "chief", "cpo"]
_US_ONLY_DESC_RE = re.compile(
    r"\b(?:us\s+only|u\.s\.\s+only|united\s+states\s+only|us\s+residents?\s+only|"
    r"us\s+citizens?\s+only|must\s+(?:be\s+(?:located|based|authorized\s+to\s+work)|reside)\s+in\s+the\s+(?:us|u\.s\.|united\s+states))\b",
    re.IGNORECASE,
)


class _SkipSource(Exception):
    """Raised to skip a source that does not apply to the current profile."""


def _job(title, company, location, url, source, lang) -> Dict:
    return {
        "title": (title or "").strip(),
        "company": (company or "").strip(),
        "location": (location or "").strip(),
        "url": url,
        "source": source,
        "language": lang,
    }


_JUNIOR_TITLE_TERMS = (
    "junior", "jr", "trainee", "graduate", "entry level", "entry-level", "werkstudent", "working student",
    "intern", "internship", "beca", "becario", "becaria", "prácticas", "practicas", "practicante",
    "estagiário", "estagiaria", "estágio", "estagio", "estagiario", "apprentice", "praktikant",
)


def _wants_eu_feeds(profile: Dict) -> bool:
    loc = profile.get("location") or {}
    text = " ".join(
        [str(loc.get("country") or "")] + [str(r) for r in (loc.get("remote_regions") or [])]
    ).lower()
    eu_hints = (
        "europe", "europa", "eu", "emea", "spain", "españa", "germany", "france",
        "netherlands", "portugal", "italy", "poland", "ireland", "sweden", "switzerland",
        "austria", "belgium", "uk", "united kingdom", "worldwide", "anywhere", "global",
    )
    return any_word_in(eu_hints, text)


def is_relevant_title(title: str) -> bool:
    """Checks if a posting title matches the user's targeting rules.
    Only falls back to all IT taxonomy tags when `targeting.include_all_tech_fields` is true."""
    profile = load_profile()
    targ = profile.get("targeting") or {}
    t = (title or "").lower()

    reject_kws = [str(k).lower() for k in (targ.get("reject_title_keywords") or []) if str(k).strip()]
    if any_word_in(reject_kws, t):
        return False
    if title_targets_foreign_country(title, profile):
        return False
    if not targ.get("allow_junior", False) and any_word_in(_JUNIOR_TITLE_TERMS, t):
        return False

    # 1. Direct hit against user's primary category keywords or extra title keywords
    primary_kws = [k.lower() for k in (targ.get("primary_category_keywords") or []) if k]
    extra_kws = [k.lower() for k in (targ.get("extra_title_keywords") or []) if k]
    if any_word_in(primary_kws + extra_kws, t):
        return True

    # 2. Direct or multi-word hit against user's configured target roles (tier1 / tier2 / tier3)
    roles = targ.get("target_roles") or {}
    for tier_list in (roles.get("tier1") or [], roles.get("tier2") or [], roles.get("tier3") or []):
        for role in tier_list:
            if role_matches(str(role), t):
                return True

    # 3. Optional career-pivot tech taxonomy fallback (opt-in via include_all_tech_fields or allowed_taxonomy_tags)
    include_all_tech = bool(targ.get("include_all_tech_fields", False))
    allowed_tags = set(targ.get("allowed_taxonomy_tags") or [])
    if not include_all_tech and not allowed_tags:
        return False

    from taxonomy import classify_tags
    tags = classify_tags(title, tech=True)
    if not tags:
        return False
    if allowed_tags and not any(tag in allowed_tags for tag in tags):
        return False

    if targ.get("exclude_senior_generic_product", False):
        if any_word_in(PRODUCT_KEYWORDS, t) and any_word_in(PRODUCT_EXEC_TITLES, t):
            return False
        if tags == ["Product"] and any_word_in(PRODUCT_KEYWORDS, t):
            if not any_word_in(("technical", "técnico", "tecnico", "ai", "ia"), t):
                return not any_word_in([k.strip() for k in PRODUCT_TOO_SENIOR], t)
    return True


def _is_linkedin_blocked(resp: requests.Response) -> bool:
    if resp.status_code in (429, 999):
        return True
    final_url = (resp.url or "").lower()
    return any(k in final_url for k in ("authwall", "/login", "/uas/login", "/checkpoint"))


def _fetch_linkedin_html(session: requests.Session, url: str) -> str:
    """Fetches LinkedIn public job search HTML over HTTP with rate-limit backoff and circuit breaker."""
    global _LINKEDIN_STRIKES, _LINKEDIN_STOPPED, _LINKEDIN_STOPPED_AT
    if _LINKEDIN_STOPPED:
        return ""
    for attempt in range(2):
        time.sleep(random.uniform(3.0, 5.5))
        r = session.get(url, headers=_LINKEDIN_HEADERS, timeout=(10, 20), allow_redirects=True)
        if not _is_linkedin_blocked(r):
            _LINKEDIN_STRIKES = max(0, _LINKEDIN_STRIKES - 1)
            return r.text if r.status_code == 200 else ""
        _LINKEDIN_STRIKES += 1
        reason = f"HTTP {r.status_code}" if r.status_code in (429, 999) else "login/authwall"
        if _LINKEDIN_STRIKES >= _LINKEDIN_MAX_STRIKES:
            _LINKEDIN_STOPPED = True
            _LINKEDIN_STOPPED_AT = time.time()
            print(f"[LinkedIn] persistent rate limiting ({reason}, strike {_LINKEDIN_STRIKES}/{_LINKEDIN_MAX_STRIKES}); stopping LinkedIn for this run (partial results kept)")
            return ""
        if attempt == 0:
            backoff_s = 30 if _LINKEDIN_STRIKES <= 1 else 45
            print(f"[LinkedIn] rate-limited ({reason}, strike {_LINKEDIN_STRIKES}/{_LINKEDIN_MAX_STRIKES}); backing off {backoff_s}s")
            time.sleep(backoff_s)
        else:
            print(f"[LinkedIn] still rate-limited ({reason}, strike {_LINKEDIN_STRIKES}/{_LINKEDIN_MAX_STRIKES}); skipping this location")
            raise RuntimeError(f"rate limit persists ({reason}); skipping this location")
    return ""


def _search_linkedin(session: requests.Session, query: str, lang: str, profile: Dict) -> List[Dict]:
    """LinkedIn guest search API (last 3 days: f_TPR=r259200) across profile's locations & work models."""
    jobs = []
    region_re = build_remote_region_regex(profile)
    for location, extra in get_linkedin_locations(profile):
        if _LINKEDIN_STOPPED:
            break
        url = (
            "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords="
            + urllib.parse.quote(query)
            + "&location=" + urllib.parse.quote(location)
            + "&f_TPR=r259200" + extra + "&start=0"
        )
        try:
            html = _fetch_linkedin_html(session, url)
            if not html:
                continue
            soup = BeautifulSoup(html, "html.parser")
            cards = soup.select("ul.jobs-search__results-list li") or soup.select("li")
            for card in cards:
                a = card.select_one("a.base-card__full-link")
                if not a or not a.get("href"):
                    continue
                t = card.select_one(".base-search-card__title")
                c = card.select_one(".base-search-card__subtitle")
                l = card.select_one(".job-search-card__location")
                tm = card.select_one("time")
                loc_raw = l.get_text(" ", strip=True) if l else ""
                # Only treat a LinkedIn f_WT=2 card as already-confirmed remote when the card itself
                # says remote OR is country/region-wide (no city comma, and not a metro area like
                # 'Greater Madrid Metropolitan Area'). LinkedIn mixes on-site city jobs into f_WT=2
                # when matches are sparse, so specific-city/metro cards are deferred to verify_jobs.py.
                loc_stripped = strip_region_qualifiers(loc_raw)
                is_region_wide = bool(loc_stripped and "," not in loc_raw and region_re.search(loc_stripped))
                card_says_remote = bool(re.search(r"\b(remote|remoto|teletrabajo)\b", loc_raw, re.I))
                if extra == "&f_WT=2" and (card_says_remote or is_region_wide):
                    loc = loc_raw if card_says_remote else f"{loc_raw} remote"
                else:
                    loc = loc_raw
                job = _job(
                    t.get_text(" ", strip=True) if t else "",
                    c.get_text(" ", strip=True) if c else "",
                    loc,
                    a.get("href", "").split("?")[0],
                    "LinkedIn",
                    lang,
                )
                if extra == "&f_WT=2" and not (card_says_remote or is_region_wide) and region_re.search(loc_raw):
                    job["linkedin_wt_remote"] = True
                if tm and tm.get("datetime"):
                    job["date_hint"] = (tm.get("datetime") or "")[:10]
                jobs.append(job)
        except Exception as e:
            print(f"[LinkedIn] '{query}' @ {location}: {type(e).__name__}")
    return jobs


def _search_tecnoempleo(page: Page, query: str, lang: str) -> List[Dict]:
    jobs = []
    global _TECNO_BLOCKED
    if _TECNO_BLOCKED:
        return jobs
    url = "https://www.tecnoempleo.com/ofertas-trabajo/?te=" + urllib.parse.quote_plus(query) + "&pr=,1"
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=20000)
        page_title = page.title()
        if "Un momento" in page_title or "Just a moment" in page_title:
            if not _TECNO_BLOCKED:
                print("[Tecnoempleo] blocked by bot protection (Cloudflare); skipping this source")
            _TECNO_BLOCKED = True
            return jobs
        for a in page.query_selector_all("a[href*='/oferta-trabajo/'], a[href*='-rf-']"):
            title = a.inner_text().strip()
            if title:
                row = a.evaluate_handle("e => e.closest('.p-3, .row, li, div')").as_element()
                jobs.append(_job(title, "", row.inner_text() if row else "", a.get_attribute("href"), "Tecnoempleo", lang))
    except Exception as e:
        print(f"[Tecnoempleo] '{query}': {e}")
    return jobs


def _parse_manfred_card(a, slug: str) -> tuple[str, str, str]:
    """Extracts clean (title, company, location) from a Manfred active-offer card."""
    raw_text = re.sub(r"^\s*ver\s+oferta\s+", "", a.get_text(" ", strip=True), flags=re.I).strip()
    heading = a.select_one("h1, h2, h3, h4")
    if heading and heading.get_text(" ", strip=True):
        title = heading.get_text(" ", strip=True)
    else:
        m_title = re.split(r"\b(?:Salario|Ubicaci[oó]n|remoto\s+100%|100%\s*remoto)\b", raw_text, maxsplit=1, flags=re.I)
        title = (m_title[0] or "").strip(" ·-|") if m_title else ""
    if not title or len(title) > 120:
        title = slug.replace("-", " ")

    company = ""
    img_candidates = list(a.select("img[alt]"))
    if a.parent and len(a.parent.select("a[href*='/ofertas-empleo/']")) == 1:
        img_candidates.extend(a.parent.select("img[alt]"))
    for img in img_candidates:
        alt = (img.get("alt") or "").strip()
        if alt and alt.lower() not in ("logo", "company", "empresa", "manfred"):
            company = re.sub(r"\s*logo\s*$", "", alt, flags=re.I).strip()
            if company:
                break

    low = raw_text.lower()
    m_city = re.search(
        r"ubicaci[oó]n\s+([^\W\d_][\w\s\-/\.]{1,48}?)(?:\s+y\s+teletrabajo|\s+remoto|\s+salario|\s*[🕐☄️📈💥💪🤓💶]|$)",
        raw_text,
        re.I,
    )
    city_part = m_city.group(1).strip(" ,.-") if m_city else ""
    if re.search(r"remoto\s*100\s*%|100\s*%\s*remoto|100\s*%\s*remote|full(?:y)?\s+remote", low):
        loc = f"{city_part}, Spain (100% remote)" if city_part else "Spain (100% remote)"
    elif city_part:
        m_tele = re.search(r"teletrabajo\s+(\d+\s*%)", raw_text, re.I)
        suffix = f" (hybrid {m_tele.group(1)})" if m_tele else ""
        loc = f"{city_part}, Spain{suffix}"
    else:
        loc = f"{raw_text[:140]} (Spain)" if raw_text else "Spain"
    return title, company, loc


def _search_manfred(page: Page, lang: str = "ES") -> List[Dict]:
    jobs = []
    url = "https://www.getmanfred.com/ofertas-empleo?onlyActive=true"
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_selector("a[href*='/ofertas-empleo/']", timeout=10000)
        except Exception:
            pass
        soup = BeautifulSoup(page.content(), "html.parser")
        for a in soup.select("a[href*='/ofertas-empleo/']"):
            text = a.get_text(" ", strip=True)
            href = urllib.parse.urljoin("https://www.getmanfred.com", a.get("href") or "")
            slug = href.rstrip("/").split("/")[-1]
            if text and slug and not slug.isdigit():
                title, company, loc = _parse_manfred_card(a, slug)
                jobs.append(_job(title, company, loc, href, "Manfred", lang))
    except Exception as e:
        print(f"[Manfred]: {e}")
    return jobs


def _load_watchlist() -> Dict[str, List[str]]:
    data = load_json_safe(ROOT / "ats_watchlist.json", {}, use_backup=False)
    return data if isinstance(data, dict) else {}


def _fix_mojibake(text: str) -> str:
    """Repairs UTF-8-decoded-as-Latin-1/cp1252 mojibake (e.g. 'â\x80\x99', 'â€™', 'Â\xa0') seen in feeds like RemoteOK."""
    if not text or not any(tok in text for tok in ("â\x80", "â€", "Ã", "Â\xa0", "Â ", "\nÂ\n")):
        return text
    for enc in ("latin-1", "cp1252"):
        try:
            return text.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    # Fallback when text mixes mojibake with already-valid Unicode or stripped NBSPs (lone '\nÂ\n')
    repls = (
        ("â\x80\x99", "'"), ("â\x80\x98", "'"), ("â\x80\x9c", '"'), ("â\x80\x9d", '"'),
        ("â\x80\x94", "—"), ("â\x80\x93", "–"), ("â\x80\xa2", "•"),
        ("â€™", "'"), ("â€˜", "'"), ("â€œ", '"'), ("â€\x9d", '"'),
        ("â€”", "—"), ("â€“", "–"), ("â€¢", "•"), ("Â\xa0", " "),
    )
    out = text
    for bad, good in repls:
        out = out.replace(bad, good)
    return re.sub(r"(?:^|\n)Â[ \t]*(?=\n|$)", "\n", out)


def _clean_html_desc(raw_desc: str) -> str:
    if not raw_desc:
        return ""
    repaired = _fix_mojibake(str(raw_desc))
    first = BeautifulSoup(repaired, "html.parser").get_text(separator="\n", strip=True)
    cleaned = BeautifulSoup(first, "html.parser").get_text(separator="\n", strip=True)
    return _fix_mojibake(cleaned)[:6000]


_ATS_DISPLAY_NAMES = {
    "feverup": "Fever",
    "realtimeboardglobal": "Miro",
    "elevenlabs": "ElevenLabs",
    "infisical": "Infisical",
    "grafanalabs": "Grafana Labs",
    "scaleai": "Scale AI",
    "stabilityai": "Stability AI",
    "shieldai": "Shield AI",
    "epicgames": "Epic Games",
    "riotgames": "Riot Games",
    "cockroachlabs": "Cockroach Labs",
    "revenuecat": "RevenueCat",
    "openrouter": "OpenRouter",
    "posthog": "PostHog",
    "motherduck": "MotherDuck",
    "triggerdev": "Trigger.dev",
    "wundergraph": "WunderGraph",
    "launchdarkly": "LaunchDarkly",
    "newrelic": "New Relic",
    "pagerduty": "PagerDuty",
    "planetscale": "PlanetScale",
    "smartsheet": "Smartsheet",
    "squarespace": "Squarespace",
    "thoughtworks": "Thoughtworks",
    "tripadvisor": "Tripadvisor",
    "typeform": "Typeform",
    "workos": "WorkOS",
    "1password": "1Password",
    "clickhouse": "ClickHouse",
    "litellm": "LiteLLM",
    "quicknode": "QuickNode",
    "relevanceai": "Relevance AI",
    "runpod": "RunPod",
    "blablacar": "BlaBlaCar",
    "jobandtalent": "Jobandtalent",
    "tripledotstudios": "Tripledot Studios",
    "voodoo": "Voodoo",
    "supercell": "Supercell",
    "rindus": "rindus",
    "bunq": "bunq",
    "channable": "Channable",
    "channelengine": "ChannelEngine",
    "holded": "Holded",
    "personio": "Personio",
    "vivid": "Vivid",
}


def _ats_company_name(slug: str, api_name: str = "") -> str:
    mapped = _ATS_DISPLAY_NAMES.get((slug or "").strip().lower())
    if mapped:
        return mapped
    if api_name and api_name.strip():
        return api_name.strip()
    return (slug or "").replace("-", " ").title()


def _parse_personio_desc(pos) -> str:
    parts = []
    for jd in pos.findall(".//jobDescription"):
        head = (jd.findtext("name") or "").strip()
        val = _clean_html_desc(jd.findtext("value") or "")
        if head and val:
            parts.append(f"{head}\n{val}")
        elif val:
            parts.append(val)
    emp = (pos.findtext("employmentType") or "").strip()
    if emp and any(k in emp.lower() for k in ("freelance", "contract", "intern")):
        parts.insert(0, f"Employment type: {emp}")
    return "\n\n".join(parts)[:6000]


def _fetch_workday_board(
    entry,
    profile: Dict,
    max_age_days: int,
    search_text: str,
    local_city_only: bool = False,
    title_filter=None,
) -> List[Dict]:
    """Queries a public Workday CXS board and enriches matching fresh postings via their detail JSON."""
    spec = parse_workday_spec(entry)
    if not spec:
        return []
    check_title = title_filter or is_relevant_title
    tenant, wd, site, display_name = spec["tenant"], spec["wd"], spec["site"], spec["name"]
    base_api = f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}"
    headers = {**_LINKEDIN_HEADERS, "Accept": "application/json", "Content-Type": "application/json"}
    out: List[Dict] = []
    try:
        r = requests.post(
            f"{base_api}/jobs",
            headers=headers,
            json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": search_text},
            timeout=12,
        )
        if r.status_code != 200:
            return out
        postings = r.json().get("jobPostings") or []
        detail_calls = 0
        for jp in postings:
            title = (jp.get("title") or "").strip()
            if not title or not check_title(title):
                continue
            age, date_iso = parse_workday_posted_on(jp.get("postedOn"))
            if age is None or age > max_age_days:
                continue
            ext_path = (jp.get("externalPath") or "").strip()
            if not ext_path or detail_calls >= 10:
                continue
            detail_calls += 1
            info = {}
            try:
                rd = requests.get(f"{base_api}{ext_path}", headers=headers, timeout=10)
                if rd.status_code == 200:
                    info = rd.json().get("jobPostingInfo") or {}
            except Exception:
                info = {}
            start_date = str(info.get("startDate") or date_iso)[:10]
            if start_date:
                sd_age = _age_days(start_date)
                if sd_age is not None and sd_age > max_age_days:
                    continue
            loc_candidates = []
            primary_loc = (info.get("location") or jp.get("locationsText") or "").strip()
            if primary_loc:
                loc_candidates.append(primary_loc)
            add_locs = info.get("additionalLocations")
            if isinstance(add_locs, list):
                for al in add_locs:
                    if isinstance(al, str) and al.strip():
                        loc_candidates.append(al.strip())
            rem_type = (info.get("remoteType") or "").strip()
            is_true_remote = bool(re.search(r"\bremote\b", rem_type, re.I)) and not bool(
                re.search(r"\b(?:hybrid|office|on-?site|flexible)\b", rem_type, re.I)
            )
            desc_clean = _clean_html_desc(info.get("jobDescription") or "")
            matched_loc = ""
            for cand in loc_candidates or [""]:
                cand_loc = f"{cand} (100% remote)" if (is_true_remote and "remote" not in cand.lower()) else cand
                if local_city_only:
                    if location_matches_city(cand_loc, profile):
                        matched_loc = cand_loc
                        break
                elif is_valid_location(cand_loc, desc_clean, profile):
                    matched_loc = cand_loc
                    break
            if not matched_loc:
                continue
            job_url = (info.get("externalUrl") or "").strip() or f"https://{tenant}.{wd}.myworkdayjobs.com/{site}{ext_path}"
            job = _job(title, display_name, matched_loc, job_url, "Workday", "EN")
            job["date_hint"] = start_date or date_iso
            if desc_clean:
                job["description"] = desc_clean
            out.append(job)
    except Exception as e:
        print(f"[workday] {display_name}: {type(e).__name__}")
    return out


def search_ats_boards(max_age_days: int | None = None) -> List[Dict]:
    """Queries public job-board APIs (Greenhouse / Ashby / Lever / Workable / Personio / Recruitee / Workday) in parallel."""
    profile = load_profile()
    if max_age_days is None:
        max_age_days = get_max_age_days(profile)
    region_re = build_remote_region_regex(profile)
    country_search = ((profile.get("location") or {}).get("country") or "").strip()
    out: List[Dict] = []
    wl = _load_watchlist()
    endpoints = {
        "greenhouse": lambda c: f"https://boards-api.greenhouse.io/v1/boards/{c}/jobs?content=true",
        "ashby": lambda c: f"https://api.ashbyhq.com/posting-api/job-board/{c}",
        "lever": lambda c: f"https://api.lever.co/v0/postings/{c}?mode=json",
        "workable": lambda c: f"https://apply.workable.com/api/v1/widget/accounts/{c}",
        "personio": lambda c: f"https://{c if '.' in c else c + '.jobs.personio.de'}/xml",
        "recruitee": lambda c: f"https://{c}.recruitee.com/api/offers/",
    }

    def _fetch_company(ats: str, c) -> List[Dict]:
        found_company: List[Dict] = []
        if ats == "workday":
            return _fetch_workday_board(c, profile, max_age_days=max_age_days, search_text=country_search)
        if ats not in endpoints:
            return found_company
        try:
            r = None
            for attempt in range(3):
                try:
                    r = requests.get(endpoints[ats](c), headers={"User-Agent": _LINKEDIN_HEADERS["User-Agent"]}, timeout=15)
                    break
                except (requests.Timeout, requests.ConnectionError):
                    if attempt == 2:
                        raise
                    time.sleep(1.5 * (attempt + 1))
            if r.status_code != 200:
                return found_company
            if ats == "personio":
                if "<position>" not in r.text[:2000]:
                    return found_company
                host = c if "." in c else f"{c}.jobs.personio.de"
                comp_display = _ats_company_name(host.split(".")[0])
                root = ET.fromstring(r.content)
                for pos in root.findall(".//position"):
                    title = (pos.findtext("name") or "").strip()
                    posted = (pos.findtext("createdAt") or "").strip()
                    age = _age_days(posted) if posted else None
                    if age is None or age > max_age_days or not is_relevant_title(title):
                        continue
                    offices = [el.text.strip() for el in pos.findall("office") if el.text and el.text.strip()]
                    offices.extend(
                        el.text.strip()
                        for el in pos.findall(".//additionalOffices/office")
                        if el.text and el.text.strip() and el.text.strip() not in offices
                    )
                    desc_clean = _parse_personio_desc(pos)
                    matched_loc = ""
                    for off in offices or [""]:
                        if is_valid_location(off, desc_clean, profile):
                            matched_loc = off
                            break
                    if not matched_loc:
                        continue
                    url = (pos.findtext("applyUrl") or "").strip() or f"https://{host}/job/{(pos.findtext('id') or '').strip()}"
                    job = _job(title, comp_display, matched_loc, url, "Personio", "EN")
                    job["date_hint"] = posted[:10]
                    if desc_clean:
                        job["description"] = desc_clean
                    found_company.append(job)
                return found_company
            data = r.json()
            api_comp_name = ""
            if ats == "recruitee":
                for o in data.get("offers", []):
                    title = (o.get("title") or "").strip()
                    posted = (o.get("published_at") or o.get("created_at") or "").strip()
                    age = _age_days(posted) if posted else None
                    if age is None or age > max_age_days or not is_relevant_title(title):
                        continue
                    loc_raw = (o.get("location") or f"{o.get('city') or ''}, {o.get('country') or ''}".strip(", ")).strip()
                    if o.get("remote"):
                        if loc_raw.lower() in ("", "remote", "remote job"):
                            country_r = (o.get("country") or "").strip()
                            loc = f"{country_r} (100% remote)" if country_r else "Worldwide (100% remote)"
                        elif "remote" not in loc_raw.lower():
                            loc = f"{loc_raw} (100% remote)"
                        else:
                            loc = loc_raw
                    else:
                        loc = loc_raw
                    desc_clean = _clean_html_desc("\n".join(filter(None, [o.get("description"), o.get("requirements")])))
                    if not is_valid_location(loc, desc_clean, profile):
                        continue
                    url = (o.get("careers_url") or o.get("careers_apply_url") or "").strip()
                    comp_display = _ats_company_name(c, (o.get("company_name") or "").strip())
                    job = _job(title, comp_display, loc, url, "Recruitee", "EN")
                    job["date_hint"] = posted[:10]
                    if desc_clean:
                        job["description"] = desc_clean
                    found_company.append(job)
                return found_company
            if ats == "greenhouse":
                items = [
                    (j["title"], j.get("location", {}).get("name", ""), j["absolute_url"],
                     j.get("updated_at") or j.get("first_published", ""), j.get("content", ""))
                    for j in data.get("jobs", [])
                ]
                if data.get("jobs"):
                    api_comp_name = (data["jobs"][0].get("company_name") or "").strip()
            elif ats == "ashby":
                items = [
                    (
                        j["title"],
                        (
                            (j.get("location") or "").strip()
                            if (not j.get("isRemote") or _BARE_REMOTE_RE.match((j.get("location") or "").strip()))
                            else f'{(j.get("location") or "").strip()} 100% remote'.strip()
                        ),
                        j["jobUrl"],
                        j.get("publishedAt", ""),
                        j.get("descriptionPlain") or j.get("descriptionHtml", ""),
                    )
                    for j in data.get("jobs", [])
                ]
            elif ats == "workable":
                api_comp_name = (data.get("name") or "").strip()
                items = [
                    (j["title"], f'{j.get("city", "")}, {j.get("country", "")} {"100% remote" if j.get("telecommuting") else ""}'.strip(", "),
                     j["url"], j.get("published_on", ""), j.get("description", ""))
                    for j in data.get("jobs", [])
                ]
            else:
                items = [
                    (j["text"], (j.get("categories", {}).get("location", "") + " " + j.get("workplaceType", "")).strip(),
                     j["hostedUrl"],
                     datetime.datetime.fromtimestamp(j["createdAt"] / 1000, datetime.timezone.utc).isoformat(),
                     j.get("descriptionPlain") or j.get("description", ""))
                    for j in data
                ]
            comp_display = _ats_company_name(c, api_comp_name)
            allows_us = bool(region_re.search("United States"))
            for title, loc, url, posted, raw_desc in items:
                age = _age_days(posted) if posted else None
                if age is None or age > max_age_days or not is_relevant_title(title):
                    continue
                is_bare_rem = bool(loc and _BARE_REMOTE_RE.match(loc))
                if not region_re.search(loc) and not is_bare_rem:
                    continue
                desc_clean = _clean_html_desc(raw_desc)
                if is_bare_rem and not allows_us and _US_ONLY_DESC_RE.search(desc_clean):
                    continue
                if is_valid_location(loc, desc_clean, profile):
                    loc_out = f"{loc} (100% remote)" if (is_bare_rem and "100%" not in loc.lower()) else loc
                    job = _job(title, comp_display, loc_out, url, ats.title(), "EN")
                    job["date_hint"] = posted[:10]
                    if desc_clean:
                        job["description"] = desc_clean
                    found_company.append(job)
        except Exception as e:
            print(f"[{ats}] {c}: {type(e).__name__}")
        return found_company

    tasks = [(ats, c) for ats, companies in wl.items() if not ats.startswith("_") for c in companies]
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        for res in pool.map(lambda args: _fetch_company(*args), tasks):
            out.extend(res)
    return out


_REMOTIVE_SLUGS = {
    "finance", "marketing", "sales", "product", "design", "operations", "human-resources", "customer-service",
    "legal", "compliance", "strategy", "account-management", "communications", "writing", "research",
    "project-management", "supply-chain", "education", "medical",
}


def _extract_wwr_hq(desc: str) -> str:
    """Extracts the 'Headquarters:' location value from a WeWorkRemotely RSS description."""
    lines = [ln.strip() for ln in (desc or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    m = re.match(r"^headquarters:\s*(.*)$", lines[0], re.IGNORECASE)
    if not m:
        return ""
    val = m.group(1).strip()
    if not val and len(lines) > 1:
        val = lines[1].strip()
    return "" if val.lower().startswith("url:") else val


def _wwr_feeds(profile: Dict) -> List[str]:
    targ = profile.get("targeting") or {}
    slugs = targ.get("weworkremotely_feeds")
    if not slugs:
        if is_tech_profile(profile):
            slugs = ["remote-programming-jobs", "remote-product-jobs", "remote-devops-sysadmin-jobs"]
        elif (targ.get("primary_category") or "").lower() in ("finance", "accounting", "legal", "compliance", "operations"):
            slugs = ["remote-management-and-finance-jobs"]
        else:
            slugs = ["remote-management-and-finance-jobs", "remote-sales-and-marketing-jobs", "remote-customer-support-jobs"]
    return [f"https://weworkremotely.com/categories/{slug}.rss" for slug in slugs]


def search_remote_feeds(max_age_days: int | None = None) -> List[Dict]:
    """Queries public JSON/RSS remote job boards (Remotive, RemoteOK, Jobicy, WeWorkRemotely,
    RealWorkFromAnywhere, WorkingNomads, and EU boards when relevant)."""
    profile = load_profile()
    if max_age_days is None:
        max_age_days = get_max_age_days(profile)
    if not (profile.get("work_model") or {}).get("remote", True):
        return []

    region_re = build_remote_region_regex(profile)
    out: List[Dict] = []
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

    # 1. Remotive JSON API (adapts categories to tech vs non-tech profiles)
    targ = profile.get("targeting") or {}
    remotive_cats = targ.get("remotive_categories")
    if not remotive_cats:
        prim = (targ.get("primary_category") or "").lower()
        if is_tech_profile(profile):
            remotive_cats = ("software-development", "product", "data", "devops", "qa")
        else:
            remotive_cats = tuple(dict.fromkeys(
                ([prim] if prim in _REMOTIVE_SLUGS else []) + ["business-development", "operations", "all-others"]
            ))
    for cat in remotive_cats:
        try:
            r = requests.get(f"https://remotive.com/api/remote-jobs?category={cat}&limit=100", headers=headers, timeout=12)
            if r.status_code == 200:
                for j in r.json().get("jobs", []):
                    title = j.get("title", "")
                    loc_raw = j.get("candidate_required_location") or "Worldwide"
                    posted = j.get("publication_date", "")
                    age = _age_days(posted) if posted else None
                    if age is None or age > max_age_days or not is_relevant_title(title):
                        continue
                    if not region_re.search(loc_raw):
                        continue
                    loc = f"{loc_raw} (100% remote)"
                    desc = _clean_html_desc(j.get("description", ""))
                    job = _job(title, j.get("company_name", ""), loc, j.get("url", ""), "Remotive", "EN")
                    job["date_hint"] = posted[:10]
                    job["description"] = desc
                    out.append(job)
        except Exception as e:
            print(f"[Remotive] {cat}: {type(e).__name__}")

    # 2. RemoteOK JSON API
    try:
        r = requests.get("https://remoteok.com/api", headers=headers, timeout=12)
        if r.status_code == 200:
            for j in r.json():
                if not isinstance(j, dict) or "position" not in j:
                    continue
                title = j.get("position", "")
                loc_raw = j.get("location") or "Worldwide"
                posted = j.get("date", "")
                age = _age_days(posted) if posted else None
                if age is None or age > max_age_days or not is_relevant_title(title):
                    continue
                if not region_re.search(loc_raw):
                    continue
                loc = f"{loc_raw} (100% remote)"
                desc = _clean_html_desc(j.get("description", ""))
                job = _job(title, j.get("company", ""), loc, j.get("url", ""), "RemoteOK", "EN")
                job["date_hint"] = posted[:10]
                job["description"] = desc
                out.append(job)
    except Exception as e:
        print(f"[RemoteOK]: {e}")

    # 3. Jobicy JSON API
    country_slug = ((profile.get("location") or {}).get("country") or "").strip().lower().replace(" ", "-")
    jobicy_geos = ["emea"] if _wants_eu_feeds(profile) else ["usa"]
    if country_slug in ("spain", "uk", "germany", "france", "canada", "usa"):
        jobicy_geos.append(country_slug)
    for geo in dict.fromkeys(jobicy_geos):
        try:
            r = requests.get(f"https://jobicy.com/api/v2/remote-jobs?count=50&geo={geo}", headers=headers, timeout=12)
            if r.status_code == 200:
                for j in r.json().get("jobs", []):
                    title = j.get("jobTitle", "")
                    loc_raw = j.get("jobGeo") or geo.upper()
                    posted = j.get("pubDate", "")
                    age = _age_days(posted) if posted else None
                    if age is None or age > max_age_days or not is_relevant_title(title):
                        continue
                    if not region_re.search(loc_raw):
                        continue
                    loc = f"{loc_raw} (100% remote)"
                    desc = _clean_html_desc(j.get("jobDescription") or j.get("jobExcerpt", ""))
                    job = _job(title, j.get("companyName", ""), loc, j.get("url", ""), "Jobicy", "EN")
                    job["date_hint"] = posted[:10]
                    job["description"] = desc
                    out.append(job)
        except Exception as e:
            print(f"[Jobicy] {geo}: {e}")

    # 4. WeWorkRemotely RSS Feeds
    for feed in _wwr_feeds(profile):
        try:
            r = requests.get(feed, headers=headers, timeout=12)
            if r.status_code == 200:
                root = ET.fromstring(r.content)
                for item in root.findall(".//item"):
                    raw_title = (item.findtext("title") or "").strip()
                    company, title = raw_title.split(": ", 1) if ": " in raw_title else ("", raw_title)
                    region = (item.findtext("region") or "Worldwide").strip()
                    pub_raw = (item.findtext("pubDate") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    try:
                        posted = email.utils.parsedate_to_datetime(pub_raw).isoformat()
                    except Exception:
                        posted = ""
                    age = _age_days(posted) if posted else None
                    if age is None or age > max_age_days or not is_relevant_title(title):
                        continue
                    if not region_re.search(region):
                        continue
                    desc = _clean_html_desc(item.findtext("description") or "")
                    hq = _extract_wwr_hq(desc)
                    loc = f"{region} (100% remote)"
                    if hq:
                        hq_low = hq.lower()
                        hq_has_remote = bool(re.search(r"\bremote\b", hq_low))
                        hq_bare_remote = bool(re.fullmatch(r"(?:100%\s*)?(?:fully?\s+)?remote(?:-friendly)?", hq_low))
                        if (hq_has_remote and not hq_bare_remote) or ("only" in region.lower()):
                            if not (region_re.search(hq) or location_matches_city(hq, profile)):
                                continue
                            loc = hq if hq_has_remote else f"{hq} (100% remote)"
                    job = _job(title, company, loc, link, "WeWorkRemotely", "EN")
                    job["date_hint"] = posted[:10]
                    job["description"] = desc
                    out.append(job)
        except Exception as e:
            print(f"[WeWorkRemotely]: {e}")

    # 5. WorkingNomads API
    try:
        r = requests.get("https://www.workingnomads.com/api/exposed_jobs/", headers=headers, timeout=12)
        if r.status_code == 200:
            for j in r.json():
                title = j.get("title", "")
                loc_raw = j.get("location") or "Worldwide"
                posted = j.get("pub_date", "")
                age = _age_days(posted) if posted else None
                if age is None or age > max_age_days or not is_relevant_title(title):
                    continue
                if not region_re.search(loc_raw):
                    continue
                loc = f"{loc_raw} (100% remote)"
                desc = _clean_html_desc(j.get("description", ""))
                job = _job(title, j.get("company_name", ""), loc, j.get("url", ""), "WorkingNomads", "EN")
                job["date_hint"] = posted[:10]
                job["description"] = desc
                out.append(job)
    except Exception as e:
        print(f"[WorkingNomads]: {e}")

    # 6. RealWorkFromAnywhere RSS Feed
    try:
        import warnings
        from bs4 import XMLParsedAsHTMLWarning
        warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
        r = requests.get("https://www.realworkfromanywhere.com/rss.xml", headers=headers, timeout=12)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, "html.parser")
            for item in soup.find_all("item"):
                raw_title = (item.find("title").get_text(strip=True) if item.find("title") else "")
                title, company = raw_title.rsplit(" at ", 1) if " at " in raw_title else (raw_title, "")
                pub_raw = (item.find("pubdate").get_text(strip=True) if item.find("pubdate") else "")
                link_el = item.find("guid") or item.find("link")
                link = link_el.get_text(strip=True) if link_el else ""
                try:
                    posted = email.utils.parsedate_to_datetime(pub_raw).isoformat()
                except Exception:
                    posted = ""
                age = _age_days(posted) if posted else None
                if age is None or age > max_age_days or not is_relevant_title(title):
                    continue
                desc_el = item.find("description")
                desc = _clean_html_desc(desc_el.get_text() if desc_el else "")
                job = _job(title, company, "Worldwide (100% remote)", link, "RealWorkFromAnywhere", "EN")
                job["date_hint"] = posted[:10]
                job["description"] = desc
                out.append(job)
    except Exception as e:
        print(f"[RealWorkFromAnywhere]: {e}")

    # 7. Himalayas Public JSON API (20 per page, up to 5 newest pages)
    try:
        for offset in range(0, 100, 20):
            r = requests.get(f"https://himalayas.app/jobs/api?limit=20&offset={offset}", headers=headers, timeout=12)
            if r.status_code != 200:
                break
            h_jobs = r.json().get("jobs", [])
            if not h_jobs:
                break
            hit_old = False
            for j in h_jobs:
                pub = j.get("pubDate")
                try:
                    posted = datetime.datetime.fromtimestamp(int(pub), tz=datetime.timezone.utc).isoformat() if pub else ""
                except (ValueError, TypeError, OSError):
                    posted = ""
                age = _age_days(posted) if posted else None
                if age is None:
                    continue
                if age > max_age_days:
                    hit_old = True
                    continue
                title = (j.get("title") or "").strip()
                if not is_relevant_title(title):
                    continue
                loc_list = [str(x).strip() for x in (j.get("locationRestrictions") or []) if str(x).strip()]
                loc_raw = ", ".join(loc_list) if loc_list else "Worldwide"
                if not region_re.search(loc_raw):
                    continue
                if len(loc_list) > 5:
                    pref_country = ((profile.get("location") or {}).get("country") or "").strip().lower()
                    preferred = [c for c in loc_list if c.lower() == pref_country]
                    others = [c for c in loc_list if c.lower() != pref_country and region_re.search(c)]
                    rest = [c for c in loc_list if c not in preferred and c not in others]
                    head = (preferred + others + rest)[:3]
                    loc_disp = f"{', '.join(head)} (+{len(loc_list) - len(head)} countries)"
                else:
                    loc_disp = loc_raw
                loc = f"{loc_disp} (100% remote)"
                desc_parts = []
                min_s, max_s, curr = j.get("minSalary"), j.get("maxSalary"), (j.get("currency") or "").strip()
                if min_s or max_s:
                    desc_parts.append(f"Salary: {curr} {min_s or ''} - {max_s or ''}".strip())
                emp_t = (j.get("employmentType") or "").strip()
                if emp_t:
                    desc_parts.append(f"Employment type: {emp_t}")
                raw_body = _clean_html_desc(j.get("description") or j.get("excerpt") or "")
                if raw_body:
                    desc_parts.append(raw_body)
                url = (j.get("guid") or (j.get("applicationLink") or "").split("?")[0]).strip()
                if not url:
                    continue
                job = _job(title, j.get("companyName", ""), loc, url, "Himalayas", "EN")
                job["date_hint"] = posted[:10]
                job["description"] = "\n".join(desc_parts)[:6000]
                out.append(job)
            if hit_old:
                break
    except Exception as e:
        print(f"[Himalayas]: {type(e).__name__}")

    # 8. Hacker News "Who is hiring?" monthly thread via public Algolia API (tech profiles only)
    if is_tech_profile(profile):
        try:
            rs = requests.get(
                "https://hn.algolia.com/api/v1/search_by_date",
                params={"query": "Ask HN: Who is hiring?", "tags": "story,author_whoishiring", "hitsPerPage": 1},
                headers=headers,
                timeout=12,
            )
            hits = rs.json().get("hits", []) if rs.status_code == 200 else []
            if hits:
                sid = hits[0].get("objectID")
                ri = requests.get(f"https://hn.algolia.com/api/v1/items/{sid}", headers=headers, timeout=15)
                if ri.status_code == 200:
                    _hn_loc_re = re.compile(
                        r"\b(?:remote|onsite|on-?site|hybrid|worldwide|global|europe|eu|emea|spain|uk|us|usa|canada|cet|utc|est|pst)\b",
                        re.I,
                    )
                    _us_only_re = re.compile(
                        r"\b(?:us\s+only|u\.s\.\s+only|united\s+states\s+only|us\s+residents?\s+only|"
                        r"us\s+citizens?\s+only|must\s+be\s+(?:located|based)\s+in\s+the\s+us)\b",
                        re.I,
                    )
                    allows_us = bool(region_re.search("United States"))
                    for c in ri.json().get("children") or []:
                        raw_html = c.get("text") or ""
                        if not raw_html:
                            continue
                        posted = c.get("created_at") or ""
                        age = _age_days(posted) if posted else None
                        if age is None or age > max_age_days:
                            continue
                        # First line before <p> holds the standard "Company | Role | Location | ..." header
                        head_html = re.split(r"<p>", raw_html, maxsplit=1, flags=re.I)[0]
                        header = BeautifulSoup(head_html, "html.parser").get_text(" ", strip=True)
                        if "|" not in header:
                            continue
                        parts = [p.strip() for p in header.split("|") if p.strip()]
                        if len(parts) < 2:
                            continue
                        company = parts[0][:80]
                        loc_parts = [p for p in parts[1:] if _hn_loc_re.search(p)]
                        role_parts = [p for p in parts[1:] if p not in loc_parts]
                        title = next((p for p in role_parts if is_relevant_title(p)), "")
                        if not title:
                            title = next((p for p in parts[1:] if is_relevant_title(p)), "")
                        if not title:
                            continue
                        loc_raw = ", ".join(loc_parts) if loc_parts else ""
                        if not loc_raw and not location_matches_city(header, profile):
                            continue
                        if title_targets_foreign_country(loc_raw or header, profile):
                            continue
                        desc = _clean_html_desc(raw_html)
                        if not allows_us and _us_only_re.search(desc):
                            continue
                        loc_str = loc_raw or header[:80]
                        if re.search(r"\bremote\b", loc_str, re.I) and "(100% remote)" not in loc_str.lower():
                            if not region_re.search(loc_str):
                                # Bare "REMOTE" with no region: treat as remote only if description doesn't restrict to a foreign country
                                if re.fullmatch(r"[\s,/\-()]*remote[\s,/\-()]*", loc_str, re.I):
                                    loc_str = "Worldwide (100% remote)"
                                else:
                                    continue
                            else:
                                loc_str = f"{loc_str} (100% remote)"
                        if not is_valid_location(loc_str, desc, profile):
                            continue
                        cid = c.get("id")
                        if not cid:
                            continue
                        job = _job(title[:120], company, loc_str[:120], f"https://news.ycombinator.com/item?id={cid}", "Hacker News", "EN")
                        job["date_hint"] = posted[:10]
                        job["description"] = desc
                        out.append(job)
        except Exception as e:
            print(f"[Hacker News]: {type(e).__name__}")

    # 9. European remote platforms (when profile includes Europe/EU/EMEA/Worldwide)
    if _wants_eu_feeds(profile):
        # Arbeitnow
        try:
            r = requests.get("https://www.arbeitnow.com/api/job-board-api", headers=headers, timeout=12)
            if r.status_code == 200:
                for j in r.json().get("data", []):
                    if not j.get("remote"):
                        continue
                    title = j.get("title", "")
                    created = j.get("created_at")
                    posted = datetime.datetime.fromtimestamp(int(created), datetime.timezone.utc).isoformat() if created else ""
                    age = _age_days(posted) if posted else None
                    if age is None or age > max_age_days or not is_relevant_title(title):
                        continue
                    loc_raw = (j.get("location") or "").strip()
                    if not loc_raw or not region_re.search(loc_raw):
                        continue
                    loc = f"{loc_raw} (100% remote)"
                    desc = _clean_html_desc(j.get("description", ""))
                    job = _job(title, j.get("company_name", ""), loc, j.get("url", ""), "Arbeitnow", "EN")
                    job["date_hint"] = posted[:10]
                    job["description"] = desc
                    out.append(job)
        except Exception as e:
            print(f"[Arbeitnow]: {e}")

        # Landing.jobs (IT-only board)
        try:
            if not is_tech_profile(profile):
                raise _SkipSource()
            r = requests.get("https://landing.jobs/api/v1/jobs?limit=50", headers=headers, timeout=12)
            if r.status_code == 200:
                for j in r.json():
                    if not j.get("remote"):
                        continue
                    title = j.get("title", "")
                    posted = j.get("updated_at") or j.get("published_at", "")
                    age = _age_days(posted) if posted else None
                    if age is None or age > max_age_days or not is_relevant_title(title):
                        continue
                    url = j.get("url", "")
                    m_comp = re.search(r"landing\.jobs/at/([^/]+)/", url)
                    company = m_comp.group(1).replace("-", " ").title() if m_comp else "Landing.jobs Partner"
                    locs = j.get("locations") or []
                    loc_str = ", ".join(filter(None, [l.get("city") or l.get("country_code") for l in locs if isinstance(l, dict)])) or "Europe"
                    if not region_re.search(loc_str):
                        continue
                    loc = f"{loc_str} (100% remote)"
                    raw_desc = "\n".join(filter(None, [j.get("role_description"), j.get("main_requirements"), j.get("nice_to_have")]))
                    desc = _clean_html_desc(raw_desc)
                    low, high = j.get("gross_salary_low"), j.get("gross_salary_high")
                    if low or high:
                        desc = f"Salary: €{low or ''} - €{high or ''}\n{desc}"
                    job = _job(title, company, loc, url, "Landing.jobs", "EN")
                    job["date_hint"] = posted[:10]
                    job["description"] = desc
                    out.append(job)
        except _SkipSource:
            pass
        except Exception as e:
            print(f"[Landing.jobs]: {type(e).__name__}")

        # GermanTechJobs & SwissDevJobs
        for platform_name, domain, curr, country_label in (
            ("GermanTechJobs", "germantechjobs.de", "EUR", "Germany"),
            ("SwissDevJobs", "swissdevjobs.ch", "CHF", "Switzerland"),
        ):
            if not is_tech_profile(profile):
                break
            if not region_re.search(country_label):
                continue
            try:
                r = requests.get(f"https://{domain}/api/jobsLight", headers=headers, timeout=12)
                if r.status_code != 200:
                    continue
                for j in r.json():
                    if j.get("workplace") != "remote" and not j.get("isFullRemote"):
                        continue
                    title = j.get("name", "")
                    posted = j.get("activeFrom", "")
                    age = _age_days(posted) if posted else None
                    if age is None or age > max_age_days or not is_relevant_title(title):
                        continue
                    slug = j.get("jobUrl", "")
                    url = j.get("redirectJobUrl") or (f"https://{domain}/jobs/{slug}" if slug else "")
                    if not url:
                        continue
                    sal_low, sal_high = j.get("annualSalaryFrom"), j.get("annualSalaryTo")
                    techs = ", ".join(j.get("technologies") or [])
                    desc_parts = []
                    if sal_low or sal_high:
                        desc_parts.append(f"Salary: {sal_low or ''} - {sal_high or ''} {curr}")
                    if techs:
                        desc_parts.append(f"Stack: {techs}")
                    job = _job(title, j.get("company", ""), f"{country_label} (100% remote)", url, platform_name, "DE" if domain.endswith(".de") else "EN")
                    job["date_hint"] = posted[:10]
                    if desc_parts:
                        job["description"] = "\n".join(desc_parts)
                    out.append(job)
            except Exception as e:
                print(f"[{platform_name}]: {type(e).__name__}")

    return out


def search_local_company_feeds(max_age_days: int | None = None) -> List[Dict]:
    """Queries Teamtailor RSS & SmartRecruiters APIs listed in local_companies.json (+ Ticjob if Spain)."""
    profile = load_profile()
    if max_age_days is None:
        max_age_days = get_max_age_days(profile)
    out: List[Dict] = []
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    local_file = ROOT / "local_companies.json"
    local_cfg = load_json_safe(local_file, {}, use_backup=False)
    if not isinstance(local_cfg, dict):
        local_cfg = {}
    loc_cfg = profile.get("location") or {}
    country = (loc_cfg.get("country") or "").strip()
    country_code = (loc_cfg.get("country_code") or "").strip().lower()
    city = (loc_cfg.get("city") or "").strip()

    # 1. Teamtailor RSS
    for slug in local_cfg.get("teamtailor") or []:
        host = slug if "." in slug else f"{slug}.teamtailor.com"
        comp_name = (slug.split(".")[-2] if "." in slug else slug).title()
        try:
            r = requests.get(f"https://{host}/jobs.rss", headers=headers, timeout=10)
            if r.status_code != 200 or "<rss" not in r.text[:400]:
                continue
            root = ET.fromstring(r.content)
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_raw = (item.findtext("pubDate") or "").strip()
                desc_raw = item.findtext("description") or ""
                try:
                    posted = email.utils.parsedate_to_datetime(pub_raw).isoformat()
                except Exception:
                    posted = ""
                age = _age_days(posted) if posted else None
                if age is None or age > max_age_days or not is_relevant_title(title):
                    continue
                desc = _clean_html_desc(desc_raw)
                loc_str = teamtailor_locations(item) or city or country or "Local"
                remote_nodes = [el.text for el in item.iter() if el.tag.endswith("remoteStatus") and el.text]
                if any("fully" in (rn or "").lower() for rn in remote_nodes) and not re.search(r"\b(?:hybrid|h[íi]brid[oa]|presencial|on-?site)\b", title, re.I):
                    loc_str = f"{loc_str} (100% remote)"
                if not is_valid_location(loc_str, desc, profile):
                    continue
                job = _job(title, comp_name, loc_str, link, "Teamtailor", "EN")
                job["date_hint"] = posted[:10]
                job["description"] = desc
                out.append(job)
        except Exception as e:
            print(f"[Teamtailor] {slug}: {type(e).__name__}")

    # 2. SmartRecruiters (filter by profile country_code so multinational boards don't bury local postings)
    for comp in local_cfg.get("smartrecruiters") or []:
        try:
            sr_url = f"https://api.smartrecruiters.com/v1/companies/{comp}/postings?limit=100"
            if country_code:
                sr_url += f"&country={urllib.parse.quote(country_code)}"
            r = requests.get(sr_url, headers=headers, timeout=10)
            if r.status_code != 200:
                continue
            for j in r.json().get("content", []):
                title = j.get("name", "")
                posted = j.get("releasedDate", "")
                age = _age_days(posted) if posted else None
                if age is None or age > max_age_days or not is_relevant_title(title):
                    continue
                loc_obj = j.get("location") or {}
                c_city = (loc_obj.get("city") or "").strip()
                c_country = (loc_obj.get("country") or "").strip()
                if country and country_code and c_country.lower() == country_code:
                    c_country = country
                is_rem = loc_obj.get("remote", False)
                loc_str = f"{c_city}, {c_country}".strip(", ") + (" (100% remote)" if is_rem else "")
                if not is_valid_location(loc_str, "", profile):
                    continue
                ref_id = j.get("id", "")
                url = f"https://jobs.smartrecruiters.com/{comp}/{ref_id}"
                job = _job(title, j.get("company", {}).get("name") or comp, loc_str, url, "SmartRecruiters", "EN")
                job["date_hint"] = posted[:10]
                out.append(job)
        except Exception as e:
            print(f"[SmartRecruiters] {comp}: {type(e).__name__}")

    # 3. Optional Ticjob Spain board
    if is_spain_profile(profile):
        targ = profile.get("targeting") or {}
        ticjob_kws = list(dict.fromkeys((targ.get("primary_category_keywords") or [])[:4] + [targ.get("primary_category", "Software")]))
        ticjob_seen = set()
        for kw in ticjob_kws:
            try:
                r = requests.get(f"https://ticjob.es/esp/busqueda?keywords={urllib.parse.quote_plus(str(kw))}", headers=headers, timeout=12)
                if r.status_code != 200:
                    continue
                soup = BeautifulSoup(r.text, "html.parser")
                for card in soup.select(".job-card, article"):
                    a = card.select_one('a[href*="/esp/busqueda/trabajo/"]')
                    if not a:
                        continue
                    url = a.get("href", "").split("?")[0]
                    if not url or url in ticjob_seen:
                        continue
                    ticjob_seen.add(url)
                    title = re.sub(
                        r"\s*(?:100%\s*remoto|h[íi]brido|presencial|remoto)\s*$",
                        "",
                        a.get_text(" ", strip=True),
                        flags=re.I,
                    ).strip()
                    if not is_relevant_title(title):
                        continue
                    text = " ".join(card.get_text(" ", strip=True).split())
                    m_date = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", text)
                    date_hint = f"{m_date.group(3)}-{m_date.group(2)}-{m_date.group(1)}" if m_date else ""
                    date_age = _age_days(date_hint)
                    if date_age is None or date_age > max_age_days:
                        continue
                    text_low = text.lower()
                    if "100% remoto" in text_low or "full remote" in text_low or "teletrabajo (100%)" in text_low or "remoto" in text_low:
                        loc_str = "Spain (100% remote)"
                    elif city and location_matches_city(text, profile):
                        loc_str = f"{city}, Spain"
                    else:
                        continue
                    if not is_valid_location(loc_str, text, profile):
                        continue
                    company = ticjob_company(card) or "Ticjob Employer"
                    job = _job(title, company, loc_str, url, "Ticjob", "ES")
                    job["date_hint"] = date_hint
                    job["description"] = text[:2000]
                    out.append(job)
            except Exception as e:
                print(f"[Ticjob] {kw}: {type(e).__name__}")

    return out


def search_jobs() -> List[Dict]:
    """Runs all configured queries across sources, applies title/location filters and URL dedup."""
    global _LINKEDIN_STRIKES, _LINKEDIN_STOPPED, _LINKEDIN_STOPPED_AT, _TECNO_BLOCKED
    _LINKEDIN_STRIKES = 0
    _LINKEDIN_STOPPED = False
    _LINKEDIN_STOPPED_AT = 0.0
    _TECNO_BLOCKED = False

    profile = load_profile()
    targ = profile.get("targeting") or {}
    li_queries_by_lang = targ.get("linkedin_queries") or {"EN": ['"Software Engineer"']}

    found: Dict[str, Dict] = {}
    seen_pairs = set()

    # 1. LinkedIn public search
    with requests.Session() as li_session:
        for lang, l_queries in li_queries_by_lang.items():
            if _LINKEDIN_STOPPED:
                break
            for qi, q in enumerate(l_queries, 1):
                if _LINKEDIN_STOPPED:
                    break
                print(f"[Search] LinkedIn {lang} query {qi}/{len(l_queries)}: {q[:70]}...  (found so far: {len(found)})")
                for job in _search_linkedin(li_session, q, lang, profile):
                    pair = (job["company"].lower(), job["title"].lower())
                    if not job["url"] or job["url"] in found or (job["company"] and pair in seen_pairs):
                        continue
                    if not is_relevant_title(job["title"]):
                        continue
                    if not job.get("linkedin_wt_remote") and not is_valid_location(job["location"], "", profile):
                        continue
                    seen_pairs.add(pair)
                    found[job["url"]] = job

    # 2. Optional Spain browser boards (Manfred & Tecnoempleo)
    if is_spain_profile(profile):
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    page = browser.new_page(locale="es-ES")
                    page.set_default_timeout(15000)
                    page.set_default_navigation_timeout(25000)
                    print(f"[Search] Manfred active jobs...  (found so far: {len(found)})")
                    for job in _search_manfred(page, "ES"):
                        pair = (job["company"].lower(), job["title"].lower())
                        if not job["url"] or job["url"] in found or (job["company"] and pair in seen_pairs):
                            continue
                        if not is_relevant_title(job["title"]) or not is_valid_location(job["location"], "", profile):
                            continue
                        seen_pairs.add(pair)
                        found[job["url"]] = job
                    for q in (targ.get("primary_category_keywords") or [targ.get("primary_category", "Software")])[:5]:
                        if _TECNO_BLOCKED:
                            break
                        for job in _search_tecnoempleo(page, str(q), "ES"):
                            pair = (job["company"].lower(), job["title"].lower())
                            if not job["url"] or job["url"] in found or (job["company"] and pair in seen_pairs):
                                continue
                            if not is_relevant_title(job["title"]) or not is_valid_location(job["location"], "", profile):
                                continue
                            seen_pairs.add(pair)
                            found[job["url"]] = job
                finally:
                    browser.close()
        except Exception as e:
            print(f"[Search] Browser sources error (continuing): {type(e).__name__}")

    # 3. Direct ATS boards, remote JSON/RSS feeds, and local company boards
    for name, fn in (
        ("ATS boards (Greenhouse/Ashby/Lever/Workable/Personio/Recruitee/Workday)", search_ats_boards),
        ("Remote feeds (Remotive/RemoteOK/Jobicy/WWR/Himalayas/HN/...)", search_remote_feeds),
        ("Local company feeds (Teamtailor/SmartRecruiters)", search_local_company_feeds),
    ):
        print(f"[Search] Querying {name}...")
        added = 0
        for job in fn():
            if job["url"] and job["url"] not in found:
                found[job["url"]] = job
                added += 1
        print(f"[Search]   {name}: +{added} new postings (total {len(found)})")

    print(f"[Search Complete] {len(found)} candidate postings after location filter")
    return list(found.values())


if __name__ == "__main__":
    for j in search_jobs():
        print(f"{j['company']} | {j['title']} | {j['location']} | {j['url']}")
