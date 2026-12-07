#!/usr/bin/env python3
"""Module 3: tracker cross-check, Gmail double-check, date verification, and profile-based scoring."""

import datetime
import difflib
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

from config import (
    ROOT,
    get_blocked_towns,
    get_city_terms,
    load_profile,
    normalize_company_key,
)
from job_scout import (
    LOOKBACK_DAYS,
    fetch_linkedin_job_meta,
    live_gmail_company_check,
    verify_job_posting_with_playwright,
)
from taxonomy import annotate

FUZZY_THRESHOLD = 0.85
SEEN_URLS_FILE = ROOT / "seen_urls.json"

FREELANCE_PATTERNS = re.compile(
    r"\b(?:freelance|freelancer|autónomo|autonomo|b2b\s+contract|contractor\s+role|"
    r"independent\s+contractor|contrato\s+mercantil|por\s+cuenta\s+propia|c2c|1099|commission-based)\b",
    re.IGNORECASE,
)
FREELANCE_SOURCES = {"freelancermap", "toptal", "malt"}
FREELANCE_COMPANIES = {"lemon.io", "toptal", "freelancermap b2b", "turing", "gun.io"}

COUNTRY_RULES = [
    ("ES", "Spain", "🇪🇸", r"\b(?:spain|españa|málaga|malaga|madrid|barcelona|valencia|sevilla|seville|bilbao|zaragoza|granada|andalusia|andalucía|catalonia|cataluña)\b"),
    ("NL", "Netherlands", "🇳🇱", r"\b(?:netherlands|holanda|amsterdam|utrecht|rotterdam|eindhoven|den haag|hague)\b|arbeitnow\.nl"),
    ("DE", "Germany", "🇩🇪", r"\b(?:germany|alemania|berlin|munich|münchen|hamburg|frankfurt|cologne|köln)\b"),
    ("GB", "UK", "🇬🇧", r"\b(?:united kingdom|uk|reino unido|england|london|manchester|edinburgh|bristol)\b"),
    ("FR", "France", "🇫🇷", r"\b(?:france|francia|paris|lyon|toulouse)\b"),
    ("PT", "Portugal", "🇵🇹", r"\b(?:portugal|lisbon|lisboa|porto)\b"),
    ("PL", "Poland", "🇵🇱", r"\b(?:poland|polonia|warsaw|krakow|wroclaw|pol\s*\(remote\))\b"),
    ("IE", "Ireland", "🇮🇪", r"\b(?:ireland|irlanda|dublin)\b"),
    ("IT", "Italy", "🇮🇹", r"\b(?:italy|italia|milan|milano|rome|roma)\b"),
    ("SE", "Sweden", "🇸🇪", r"\b(?:sweden|suecia|stockholm|gothenburg)\b"),
    ("FI", "Finland", "🇫🇮", r"\b(?:finland|helsinki|espoo)\b"),
    ("AT", "Austria", "🇦🇹", r"\b(?:austria|vienna|wien)\b"),
    ("CH", "Switzerland", "🇨🇭", r"\b(?:switzerland|suiza|zurich|geneva)\b"),
    ("BE", "Belgium", "🇧🇪", r"\b(?:belgium|brussels|antwerp)\b"),
    ("DK", "Denmark", "🇩🇰", r"\b(?:denmark|copenhagen)\b"),
    ("NO", "Norway", "🇳🇴", r"\b(?:norway|oslo)\b"),
    ("US", "USA", "🇺🇸", r"\b(?:united states|usa|san francisco|new york|seattle|boston|austin|chicago|los angeles)\b"),
    ("CA", "Canada", "🇨🇦", r"\b(?:canada|toronto|vancouver|montreal)\b"),
    ("AU", "Australia", "🇦🇺", r"\b(?:australia|sydney|melbourne)\b"),
]

# Language-blocker patterns keyed by language name (skipped if the user speaks that language)
LANGUAGE_BLOCKER_PATTERNS = {
    "german": r"\b(?:fluent(?:\s+in)?\s+german|native\s+german|german\s+(?:required|mandatory|fluent|c1|c2|native|speaking|speaker)|german-speaking|deutsch(?:kenntnisse|sprachig)|sehr gute deutsch|flie[ßs]end(?:es)? deutsch|con alem[áa]n|hablante de alem[áa]n|alem[áa]n\s+(?:alto|nativo|imprescindible))\b",
    "french": r"\b(?:fluent(?:\s+in)?\s+french|native\s+french|french\s+(?:required|mandatory|fluent|c1|c2|native|speaking|speaker)|french-speaking|fran[çc]ais\s+(?:courant|natif|obligatoire)|ma[îi]trise du fran[çc]ais|con franc[ée]s|hablante de franc[ée]s|franc[ée]s\s+(?:alto|nativo|imprescindible))\b",
    "dutch": r"\b(?:fluent(?:\s+in)?\s+dutch|native\s+dutch|dutch\s+(?:required|mandatory|fluent|c1|c2|native|speaking|speaker)|dutch-speaking|nederlands\s+(?:vereist|vloeiend)|con holand[ée]s|con neerland[ée]s)\b",
    "italian": r"\b(?:fluent(?:\s+in)?\s+italian|native\s+italian|italian\s+(?:required|mandatory|fluent|c1|c2|native|speaking|speaker)|italian-speaking|con italiano|italiano\s+(?:alto|nativo|imprescindible))\b",
    "polish": r"\b(?:fluent(?:\s+in)?\s+polish|native\s+polish|polish\s+(?:required|mandatory|fluent|c1|c2|native|speaking|speaker)|polish-speaking)\b",
    "spanish": r"\b(?:fluent(?:\s+in)?\s+spanish|native\s+spanish|spanish\s+(?:required|mandatory|fluent|c1|c2|native|speaking|speaker)|spanish-speaking|espa[ñn]ol\s+(?:nativo|imprescindible))\b",
    "portuguese": r"\b(?:fluent(?:\s+in)?\s+portuguese|native\s+portuguese|portuguese\s+(?:required|mandatory|fluent|c1|c2|native|speaking|speaker)|portuguese-speaking)\b",
    "swedish": r"\b(?:fluent(?:\s+in)?\s+swedish|native\s+swedish|swedish\s+(?:required|mandatory|fluent|c1|c2|native|speaking|speaker)|swedish-speaking)\b",
    "japanese": r"\b(?:fluent(?:\s+in)?\s+japanese|native\s+japanese|japanese\s+(?:required|mandatory|fluent|native|speaking|speaker)|japanese-speaking)\b",
    "chinese": r"\b(?:fluent(?:\s+in)?\s+(?:chinese|mandarin)|native\s+(?:chinese|mandarin)|(?:chinese|mandarin)\s+(?:required|mandatory|fluent|native|speaking|speaker)|(?:chinese|mandarin)-speaking)\b",
    "korean": r"\b(?:fluent(?:\s+in)?\s+korean|native\s+korean|korean\s+(?:required|mandatory|fluent|native|speaking|speaker)|korean-speaking)\b",
    "arabic": r"\b(?:fluent(?:\s+in)?\s+arabic|native\s+arabic|arabic\s+(?:required|mandatory|fluent|native|speaking|speaker)|arabic-speaking)\b",
    "russian": r"\b(?:fluent(?:\s+in)?\s+russian|native\s+russian|russian\s+(?:required|mandatory|fluent|native|speaking|speaker)|russian-speaking)\b",
    "danish": r"\b(?:fluent(?:\s+in)?\s+danish|native\s+danish|danish\s+(?:required|mandatory|fluent|native|speaking|speaker)|danish-speaking)\b",
    "norwegian": r"\b(?:fluent(?:\s+in)?\s+norwegian|native\s+norwegian|norwegian\s+(?:required|mandatory|fluent|native|speaking|speaker)|norwegian-speaking)\b",
    "finnish": r"\b(?:fluent(?:\s+in)?\s+finnish|native\s+finnish|finnish\s+(?:required|mandatory|fluent|native|speaking|speaker)|finnish-speaking)\b",
    "greek": r"\b(?:fluent(?:\s+in)?\s+greek|native\s+greek|greek\s+(?:required|mandatory|fluent|native|speaking|speaker)|greek-speaking)\b",
}


def is_freelance_offer(job: Dict) -> bool:
    """Detects freelance / B2B contractor / autónomo offers."""
    if job.get("is_freelance") is True:
        return True
    source = (job.get("source") or "").strip().lower()
    company = (job.get("company") or "").strip().lower()
    if source in FREELANCE_SOURCES or company in FREELANCE_COMPANIES:
        return True
    combined = f"{job.get('title', '')} {job.get('location', '')} {job.get('description', '')}"
    return bool(FREELANCE_PATTERNS.search(combined))


def already_in_tracker(company: str, tracker: Dict[str, Dict]) -> bool:
    """Fuzzy-matches the company; True if applied within LOOKBACK_DAYS or marked Skip."""
    key = normalize_company_key(company)
    if not key:
        return False
    cutoff = (datetime.date.today() - datetime.timedelta(days=LOOKBACK_DAYS)).isoformat()
    for tkey, entry in tracker.items():
        names = {tkey, normalize_company_key(entry.get("company_name", ""))}
        match = any(
            n and (key == n or key in n or n in key
                   or difflib.SequenceMatcher(None, key, n).ratio() >= FUZZY_THRESHOLD)
            for n in names
        )
        if not match:
            continue
        if entry.get("status", "").startswith("Skip"):
            return True
        if entry.get("last_update_date", entry.get("date_applied", "")) >= cutoff:
            return True
    return False


def classify_job_category(job: Dict, profile: Optional[Dict] = None) -> str:
    """Classifies a job posting into the user's `primary_category` or 'Other'."""
    p = profile or load_profile()
    targ = p.get("targeting") or {}
    primary = targ.get("primary_category") or "Primary"
    kws = [k.lower() for k in (targ.get("primary_category_keywords") or [primary.lower()]) if k]
    title = (job.get("title") or "").lower()

    if any(k in title for k in kws):
        return primary
    if primary in (job.get("tags") or []):
        return primary
    return "Other"


def detect_countries(job: Dict) -> List[Dict[str, str]]:
    """Detects the country/countries of the offer or company/team."""
    found: List[Dict[str, str]] = []
    seen_codes = set()

    def _add(code: str, name: str, flag: str):
        if code not in seen_codes:
            seen_codes.add(code)
            found.append({"code": code, "name": name, "flag": flag})

    desc_full = (job.get("description") or "").lower()
    for m in re.finditer(
        r"(?:headquartered|headquarters|based|hq|offices?|sede|ubicad[oa]s?|con sede)\s+(?:is\s+)?(?:in|en)\s+([^.\n;]{0,50})",
        desc_full,
    ):
        for code, name, flag, pat in COUNTRY_RULES:
            if re.search(pat, m.group(1), re.IGNORECASE):
                _add(code, name, flag)

    primary_text = f"{job.get('title', '')} {job.get('location', '')} {job.get('url', '')} {job.get('final_url', '')}".lower()
    for code, name, flag, pat in COUNTRY_RULES:
        if re.search(pat, primary_text, re.IGNORECASE):
            _add(code, name, flag)

    if not found:
        for code, name, flag, pat in COUNTRY_RULES:
            if re.search(pat, desc_full, re.IGNORECASE):
                _add(code, name, flag)
                if len(found) >= 3:
                    break

    return found[:4] if found else [{"code": "?", "name": "Unknown", "flag": "🏳️?"}]


def _matches_role_list(title_low: str, roles: List[str]) -> bool:
    for r in roles:
        rl = str(r).strip().lower()
        if not rl:
            continue
        if rl in title_low:
            return True
        words = [w for w in re.findall(r"[a-z0-9\+\#]+", rl) if len(w) > 2]
        if len(words) >= 2 and all(w in title_low for w in words):
            return True
    return False


def score_job(job: Dict, profile: Optional[Dict] = None) -> Tuple[float, str]:
    """Scores a job 0.0-10.0 dynamically against profile.json (roles, skills, work model, languages, salary)."""
    p = profile or load_profile()
    targ = p.get("targeting") or {}
    wm = p.get("work_model") or {}
    cand = p.get("candidate") or {}

    title = (job.get("title") or "").lower()
    desc = (job.get("description") or "").lower()
    loc = (job.get("location") or "").lower()
    combined = f"{title} {loc} {desc}"

    primary = targ.get("primary_category") or "Primary"
    category = classify_job_category(job, p)
    job["needs_check"] = False

    reasons_pos: List[str] = []
    reasons_neg: List[str] = []

    roles = targ.get("target_roles") or {}
    t1 = roles.get("tier1") or []
    t2 = roles.get("tier2") or []
    t3 = roles.get("tier3") or []

    # 1. Base score by role tier / primary category
    if category == primary or _matches_role_list(title, t1):
        score = 7.5
        reasons_pos.append(f"Tier 1 {primary} match")
    elif _matches_role_list(title, t2):
        score = 6.5
        reasons_pos.append("Tier 2 target role match")
    elif _matches_role_list(title, t3):
        score = 5.8
        reasons_pos.append("Tier 3 adjacent/stretch role match")
    else:
        score = 5.0
        reasons_pos.append("General technical alignment")

    # 2. Core & bonus skill matches
    core_hits = [s for s in (targ.get("core_skills") or []) if s and str(s).lower() in combined]
    bonus_hits = [s for s in (targ.get("bonus_skills") or []) if s and str(s).lower() in combined]
    if core_hits:
        boost = min(2.0, 0.35 * len(core_hits))
        score += boost
        reasons_pos.append("Core skills (" + ", ".join(core_hits[:5]) + ")")
    if bonus_hits:
        boost = min(0.8, 0.2 * len(bonus_hits))
        score += boost
        reasons_pos.append("Bonus skills (" + ", ".join(bonus_hits[:4]) + ")")

    # 3. Work-model & location check
    allow_remote = wm.get("remote", True)
    allow_hybrid = wm.get("hybrid", False)
    allow_onsite = wm.get("onsite", False)
    city_terms = get_city_terms(p)
    blocked_towns = get_blocked_towns(p)

    loc_clean = re.sub(r"\s+remote$", "", loc.strip())
    in_city = bool(city_terms and any(t in loc_clean for t in city_terms))
    in_blocked = bool(blocked_towns and any(t in loc_clean for t in blocked_towns))

    trusted_remote = loc.strip().endswith(" remote") or "(100% remote)" in loc
    explicit_100_remote = bool(
        re.search(
            r"100\s*%\s*(?:remote|remoto|teletrabajo)|full(?:y)?\s+remote|totalmente\s+remoto|work\s+from\s+anywhere",
            f"{title} {desc}",
        )
    )
    mentions_onsite = any(w in desc for w in ("fully onsite", "100% onsite", "100% on-site", "100% presencial", "remote: no"))
    mentions_hybrid = bool(re.search(r"\b(hybrid|híbrido|hibrido|híbrida|hibrida)\b", combined))

    if in_city and (allow_hybrid or allow_onsite) and not in_blocked:
        reasons_pos.append(f"Local city match ({(p.get('location') or {}).get('city')})")
    elif allow_remote and (explicit_100_remote or trusted_remote):
        if mentions_hybrid and not explicit_100_remote:
            job["needs_check"] = True
            reasons_neg.append("Mentions both hybrid and remote — please verify work model *")
        else:
            reasons_pos.append("Remote work model")
    elif mentions_onsite and not (allow_onsite and in_city):
        score -= 4.0
        reasons_neg.append("On-site outside preferred city/model")
    elif mentions_hybrid and not (allow_hybrid and in_city):
        if allow_remote and re.search(r"\b(remote|remoto|teletrabajo|work from home)\b", f"{title} {desc}"):
            job["needs_check"] = True
            reasons_neg.append("Mentions both hybrid and remote — verify manually *")
        else:
            score -= 3.5
            reasons_neg.append("Hybrid outside preferred city/model")

    # 4. Spoken-language blocker check
    spoken = {str(l).strip().lower() for l in (cand.get("languages") or ["english"])}
    # Map Spanish/English aliases
    if "español" in spoken or "espanol" in spoken or "es" in spoken:
        spoken.add("spanish")
    if "en" in spoken:
        spoken.add("english")
    if "deutsch" in spoken:
        spoken.add("german")
    if "français" in spoken or "francais" in spoken:
        spoken.add("french")

    lang_blockers = []
    for lang_name, pat in LANGUAGE_BLOCKER_PATTERNS.items():
        if lang_name in spoken:
            continue
        if re.search(pat, f"{title} {desc[:2500]}", re.IGNORECASE):
            lang_blockers.append(lang_name.title())
    if lang_blockers:
        score -= 3.5
        reasons_neg.append(f"Requires non-spoken language ({', '.join(lang_blockers)})")

    # 5. Optional salary floor check
    min_sal = targ.get("min_salary")
    sal_text = job.get("salary") or ""
    if min_sal and sal_text and sal_text != "Not listed":
        nums = [int(n.replace(".", "").replace(",", "")) for n in re.findall(r"\b(\d{2,3}[.,]?\d{3})\b", sal_text)]
        if nums and max(nums) < int(min_sal):
            score -= 1.0
            reasons_neg.append(f"Salary below floor ({sal_text} < {min_sal})")

    final_score = round(max(0.0, min(10.0, score)), 1)
    pos_str = "; ".join(reasons_pos) if reasons_pos else "General fit"
    summary = f"Pros: {pos_str}. Watch-outs: {'; '.join(reasons_neg)}." if reasons_neg else f"Strong match: {pos_str}."

    if not wm.get("allow_freelance", False) and is_freelance_offer(job):
        final_score = 0.0
        summary = f"⚠️ DISQUALIFIED (Freelance / Contractor offer — marked with *): {summary}"

    return final_score, summary


def _salary(text: str) -> str:
    m = re.search(
        r"([€$£]\s?\d[\d\.,kK]*\s?(?:[-–]\s?[€$£]?\s?\d[\d\.,kK]*)?|\d[\d\.,]*\s?(?:€|EUR|USD|GBP)(?:\s?[-–]\s?\d[\d\.,]*\s?(?:€|EUR|USD|GBP))?)",
        text,
    )
    return m.group(1) if m else "Not listed"


def _load_seen_urls(max_cache_days: int = 14) -> Dict[str, Dict]:
    if not SEEN_URLS_FILE.exists():
        return {}
    try:
        raw = json.loads(SEEN_URLS_FILE.read_text(encoding="utf-8"))
        cutoff = (datetime.date.today() - datetime.timedelta(days=max_cache_days)).isoformat()
        return {u: v for u, v in raw.items() if isinstance(v, dict) and v.get("seen_at", "") >= cutoff}
    except Exception:
        return {}


def _save_seen_urls(cache: Dict[str, Dict]):
    try:
        SEEN_URLS_FILE.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        print(f"[seen_urls] warning: {e}")


def _resolve_linkedin_company(url: str) -> str:
    m = re.search(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?]*-)?(\d+)", url)
    if not m:
        return ""
    try:
        r = requests.get(
            f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{m.group(1)}",
            headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"},
            timeout=15,
        )
        if r.status_code != 200:
            return ""
        node = BeautifulSoup(r.text, "html.parser").select_one(".topcard__org-name-link")
        return node.get_text(strip=True) if node else ""
    except Exception:
        return ""


def verify_jobs(jobs: List[Dict], tracker: Dict[str, Dict], gmail_service) -> List[Dict]:
    from playwright.sync_api import sync_playwright

    profile = load_profile()
    allow_freelance = bool((profile.get("work_model") or {}).get("allow_freelance", False))
    verified = []
    seen_cache = _load_seen_urls()
    today_iso = datetime.date.today().isoformat()

    seen_urls_in_batch = set()
    total = len(jobs)
    stats = {"dup": 0, "tracker": 0, "gmail": 0, "stale": 0, "ok": 0}
    print(f"[Verify] Starting verification of {total} candidate postings...")

    pw_ctx = None
    browser = None
    page = None

    def _get_page():
        nonlocal pw_ctx, browser, page
        if page is None or page.is_closed():
            if pw_ctx is None:
                pw_ctx = sync_playwright().start()
            if browser is None or not browser.is_connected():
                browser = pw_ctx.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_default_timeout(15000)
            page.set_default_navigation_timeout(20000)
        return page

    try:
        for n, job in enumerate(jobs, 1):
            company = job["company"]
            url = job["url"]
            if not url or url in seen_urls_in_batch:
                stats["dup"] += 1
                continue
            print(f"[Verify {n}/{total}] {company or '?'} | {job.get('title', '')[:60]}")
            seen_urls_in_batch.add(url)
            if not company:
                company = _resolve_linkedin_company(url)
                if company:
                    job["company"] = company
            if company and already_in_tracker(company, tracker):
                print("    -> skipped: already in tracker (applied/skipped)")
                stats["tracker"] += 1
                continue
            if company and live_gmail_company_check(gmail_service, company):
                print(f"    -> skipped: Gmail double-check found recent application email for {company}")
                stats["gmail"] += 1
                continue

            cached = seen_cache.get(url)
            if cached is not None:
                if not cached.get("ok"):
                    print("    -> skipped: previously rejected (cache)")
                    stats["stale"] += 1
                    continue
                ok = True
                date_posted = cached.get("date_posted", "Unverified (Check ATS)")
                final_url = cached.get("final_url", url)
                description = cached.get("description") or job.get("description", "")
            elif (not allow_freelance) and is_freelance_offer(job):
                ok = True
                date_posted = job.get("date_hint") or today_iso
                final_url = url
                description = job.get("description", "")
            elif job.get("date_hint") and job.get("description"):
                ok, date_posted, final_url, description = True, job["date_hint"], url, job["description"]
                seen_cache[url] = {
                    "seen_at": today_iso, "ok": True,
                    "date_posted": date_posted, "final_url": final_url, "description": description,
                }
            else:
                fast_done = False
                m_li = re.search(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?]*-)?(\d+)", url)
                if m_li and job.get("date_hint"):
                    meta = fetch_linkedin_job_meta(m_li.group(1))
                    if meta and meta.get("description"):
                        ok = True
                        date_posted = job["date_hint"]
                        final_url = url
                        description = meta["description"]
                        if not job.get("company") and meta.get("company"):
                            job["company"] = meta["company"]
                        fast_done = True
                        seen_cache[url] = {
                            "seen_at": today_iso, "ok": True,
                            "date_posted": date_posted, "final_url": final_url, "description": description,
                        }
                if not fast_done:
                    print("    .. opening posting in headless browser to verify date")
                    ok, date_posted, final_url, description = verify_job_posting_with_playwright(url, page=_get_page())
                    if date_posted == "Unverified (Check ATS)" and job.get("date_hint"):
                        date_posted = job["date_hint"]
                    seen_cache[url] = {
                        "seen_at": today_iso, "ok": ok,
                        "date_posted": date_posted, "final_url": final_url, "description": description,
                    }
            if not ok:
                print("    -> rejected: stale (>7d), aggregator or unreachable")
                stats["stale"] += 1
                continue

            # Guard against LinkedIn f_WT=2 false-positives (on-site jobs in another city mixed into remote search)
            if job.get("linkedin_wt_remote"):
                city_terms = get_city_terms(profile)
                in_target_city = bool(city_terms and any(t in (job.get("location") or "").lower() for t in city_terms))
                desc_full = f"{job.get('title', '')} {description or job.get('description', '')}"
                genuinely_remote = bool(
                    re.search(r"\b(100\s*%\s*(?:remote|remoto|teletrabajo)|fully?\s+remote|remote|remoto|teletrabajo|work\s+from\s+home|desde\s+casa)\b", desc_full, re.I)
                ) and not bool(
                    re.search(r"\b(100\s*%\s*presencial|fully\s+on-?site|on-?site\s+only|trabajo\s+presencial|puesto\s+presencial)\b", desc_full, re.I)
                )
                if not in_target_city and not genuinely_remote:
                    print(f"    -> rejected: LinkedIn f_WT=2 false-positive (on-site outside target cities: {job.get('location')})")
                    stats["stale"] += 1
                    continue
                if genuinely_remote and "remote" not in (job.get("location") or "").lower():
                    job["location"] = f"{job['location']} (remote)"

            job.update(
                date_posted=date_posted,
                final_url=final_url,
                salary=_salary(f"{job['location']} {description}"),
                description=description or job.get("description", ""),
            )
            annotate(job)
            job["category"] = classify_job_category(job, profile)
            job["countries"] = detect_countries(job)
            freelance = is_freelance_offer(job)
            job["is_freelance"] = freelance
            score, summary = score_job(job, profile)
            job["match_score"] = score
            job["score_display"] = f"{score:.1f}*" if (((not allow_freelance) and freelance) or job.get("needs_check")) else f"{score:.1f}"
            job["fit_summary"] = summary
            verified.append(job)
            stats["ok"] += 1
            print(f"    -> VERIFIED  score={score:.1f}{'*' if job.get('needs_check') else ''}  level={job['level']}  tags={job['tags']}")
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if pw_ctx is not None:
            try:
                pw_ctx.stop()
            except Exception:
                pass

    _save_seen_urls(seen_cache)
    verified.sort(key=lambda j: (allow_freelance or not j.get("is_freelance", False), j.get("match_score", 0)), reverse=True)

    if (profile.get("features") or {}).get("ai_review", True):
        try:
            from ai_review import review_jobs_with_ai
            review_jobs_with_ai(verified)
        except Exception as e:
            print(f"[AI Review] skipped due to error: {e}")

    print(f"[Verify] Summary: {stats}")
    print(f"[Verification Complete] {len(verified)}/{len(jobs)} jobs verified")
    return verified
