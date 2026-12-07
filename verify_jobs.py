#!/usr/bin/env python3
"""Module 3: tracker cross-check, Gmail double-check, date verification, and profile-based scoring."""

import datetime
import difflib
import re
from typing import Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

from config import (
    ROOT,
    get_blocked_towns,
    get_city_terms,
    get_min_match_score,
    load_profile,
    normalize_company_key,
)
from job_scout import (
    LOOKBACK_DAYS,
    fetch_linkedin_job_meta,
    live_gmail_company_check,
    verify_job_posting_with_playwright,
)
from taxonomy import annotate, is_tech_profile
from utils import (
    any_word_in,
    atomic_write_json,
    dedup_company_title,
    guess_language,
    load_json_safe,
    normalize_url,
    role_matches,
    word_in,
)

FUZZY_THRESHOLD = 0.90
SEEN_URLS_FILE = ROOT / "seen_urls.json"

# Freelance wording that is decisive anywhere (title, location, description)
FREELANCE_PATTERNS = re.compile(
    r"\b(?:freelancer\s+(?:needed|wanted|position|role)|freelance\s+(?:role|position|contract|basis|opportunity|project|consultant)|"
    r"this\s+is\s+a\s+freelance|autónomo|autonomo|b2b\s+contract|contractor\s+role|"
    r"independent\s+contractor|contrato\s+mercantil|por\s+cuenta\s+propia|c2c|1099|"
    r"commission-only|commission\s+only)\b",
    re.IGNORECASE,
)
# Bare "freelance"/"contractor" only counts when it is part of the title or location
FREELANCE_TITLE_PATTERNS = re.compile(r"\b(?:freelance|freelancer|contractor|autónomo|autonomo)\b|\(contract\)", re.IGNORECASE)
FREELANCE_SOURCES = {"freelancermap", "toptal", "malt"}
FREELANCE_COMPANIES = {"lemon.io", "toptal", "freelancermap b2b", "turing", "gun.io"}

COUNTRY_RULES = [
    ("ES", "Spain", "🇪🇸", r"\b(?:spain|españa|málaga|malaga|madrid|barcelona|valencia|sevilla|seville|bilbao|zaragoza|granada|andalusia|andalucía|catalonia|cataluña)\b"),
    ("NL", "Netherlands", "🇳🇱", r"\b(?:netherlands|holanda|amsterdam|utrecht|rotterdam|eindhoven|den haag|hague)\b|arbeitnow\.nl"),
    ("DE", "Germany", "🇩🇪", r"\b(?:germany|alemania|deutschland|berlin|munich|münchen|hamburg|frankfurt|cologne|köln)\b"),
    ("GB", "UK", "🇬🇧", r"\b(?:united kingdom|uk|reino unido|england|london|manchester|edinburgh|bristol)\b"),
    ("FR", "France", "🇫🇷", r"\b(?:france|francia|paris|lyon|toulouse)\b"),
    ("PT", "Portugal", "🇵🇹", r"\b(?:portugal|lisbon|lisboa|porto|oeiras|cascais|braga|coimbra|faro)\b"),
    ("PL", "Poland", "🇵🇱", r"\b(?:poland|polonia|warsaw|krakow|wroclaw)\b"),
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
    ("BR", "Brazil", "🇧🇷", r"\b(?:brazil|brasil|são paulo|sao paulo|rio de janeiro)\b"),
    ("MX", "Mexico", "🇲🇽", r"\b(?:mexico|méxico|ciudad de méxico|guadalajara|monterrey)\b"),
    ("IN", "India", "🇮🇳", r"\b(?:india|bangalore|bengaluru|mumbai|hyderabad|pune)\b"),
]

# Language aliases (native names and common variants) -> canonical English name
LANGUAGE_ALIASES = {
    "español": "spanish", "espanol": "spanish", "castellano": "spanish", "es": "spanish",
    "português": "portuguese", "portugues": "portuguese", "pt": "portuguese",
    "inglés": "english", "ingles": "english", "inglês": "english", "en": "english",
    "deutsch": "german", "alemán": "german", "aleman": "german", "de": "german",
    "français": "french", "francais": "french", "francés": "french", "frances": "french", "fr": "french",
    "italiano": "italian", "it": "italian", "nederlands": "dutch", "polski": "polish",
}


def normalize_languages(raw_languages) -> set:
    """'Spanish (native)', 'Português', 'EN' -> {'spanish', 'portuguese', 'english'}."""
    out = set()
    for item in raw_languages or []:
        word = re.split(r"[\s(,;:/-]+", str(item).strip().lower(), maxsplit=1)[0]
        if word:
            out.add(LANGUAGE_ALIASES.get(word, word))
    return out or {"english"}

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
    title_loc = f"{job.get('title', '')} {job.get('location', '')}"
    if FREELANCE_TITLE_PATTERNS.search(title_loc):
        return True
    return bool(FREELANCE_PATTERNS.search(f"{title_loc} {job.get('description', '')}"))


def already_in_tracker(company: str, tracker: Dict[str, Dict]) -> bool:
    """Matches the company (exact key, shared prefix of >=6 chars, or fuzzy >=0.90);
    True if applied within LOOKBACK_DAYS or marked Skip."""
    key = normalize_company_key(company)
    if not key:
        return False
    cutoff = (datetime.date.today() - datetime.timedelta(days=LOOKBACK_DAYS)).isoformat()

    def _same(n: str) -> bool:
        if not n:
            return False
        if key == n:
            return True
        short, long_ = sorted((key, n), key=len)
        if len(short) >= 6 and long_.startswith(short):
            return True
        return difflib.SequenceMatcher(None, key, n).ratio() >= FUZZY_THRESHOLD

    for tkey, entry in tracker.items():
        names = {tkey, normalize_company_key(entry.get("company_name", ""))}
        if not any(_same(n) for n in names):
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

    if any_word_in(kws, title):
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


def _blocked_languages(text: str, spoken: set) -> List[str]:
    """Languages demanded by `text` that the candidate does not speak (handles 'French/German Speaker' lists)."""
    found: List[str] = []
    for lang_name, pat in LANGUAGE_BLOCKER_PATTERNS.items():
        if lang_name not in spoken and re.search(pat, text, re.IGNORECASE):
            found.append(lang_name.title())
    for m in re.finditer(r"\b((?:[a-z]+\s*[/&,]\s*)+[a-z]+)\s+(?:speaker|speaking|required|mandatory|fluent)", text, re.IGNORECASE):
        for word in re.split(r"\s*[/&,]\s*", m.group(1).lower()):
            if word in LANGUAGE_BLOCKER_PATTERNS and word not in spoken and word.title() not in found:
                found.append(word.title())
    return found


def _matches_role_list(title_low: str, roles: List[str]) -> bool:
    for r in roles:
        if role_matches(str(r), title_low):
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
        reasons_pos.append("General alignment")

    # 2. Core & bonus skill matches (whole words, so "ai" never matches "email")
    core_hits = [s for s in (targ.get("core_skills") or []) if s and word_in(str(s), combined)]
    bonus_hits = [s for s in (targ.get("bonus_skills") or []) if s and word_in(str(s), combined)]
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

    # 4. Spoken-language blocker check (aliases + proficiency suffixes handled by normalize_languages)
    spoken = normalize_languages(cand.get("languages"))

    title_lang_blockers = _blocked_languages(title, spoken)
    lang_blockers = [l for l in _blocked_languages(desc[:2500], spoken) if l not in title_lang_blockers]
    job["language_blocked"] = bool(title_lang_blockers)
    lang_blockers = title_lang_blockers + lang_blockers
    if lang_blockers:
        score -= 3.5
        reasons_neg.append(f"Requires non-spoken language ({', '.join(lang_blockers)})")

    # 5. Optional salary floor check (only comparable when currencies match)
    min_sal = targ.get("min_salary")
    sal_text = job.get("salary") or ""
    if min_sal and sal_text and sal_text != "Not listed":
        amount = _salary_amount(sal_text, (targ.get("currency") or "").upper())
        if amount is not None and amount < int(min_sal):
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


_CURRENCY_SYMBOLS = {"€": "EUR", "$": "USD", "£": "GBP"}


def _salary_amount(sal_text: str, floor_currency: str = "") -> Optional[int]:
    """Highest annual amount in a salary string; None if unparseable or in a different currency than the floor."""
    cur = ""
    for sym, code in _CURRENCY_SYMBOLS.items():
        if sym in sal_text:
            cur = code
    for code in ("EUR", "USD", "GBP"):
        if code in sal_text.upper():
            cur = code
    if floor_currency and cur and cur != floor_currency:
        return None
    nums = []
    for raw, k in re.findall(r"(\d[\d.,]*)\s*([kK])?", sal_text):
        digits = re.sub(r"[.,](?=\d{3}\b)", "", raw)
        try:
            val = float(digits.replace(",", ".")) * (1000 if k else 1)
        except ValueError:
            continue
        if val >= 1000:
            nums.append(int(val))
    return max(nums) if nums else None


def _load_seen_urls(max_cache_days: int = 14) -> Dict[str, Dict]:
    raw = load_json_safe(SEEN_URLS_FILE, {})
    if not isinstance(raw, dict):
        return {}
    cutoff = (datetime.date.today() - datetime.timedelta(days=max_cache_days)).isoformat()
    return {u: v for u, v in raw.items() if isinstance(v, dict) and v.get("seen_at", "") >= cutoff}


def _save_seen_urls(cache: Dict[str, Dict]):
    try:
        atomic_write_json(SEEN_URLS_FILE, cache)
    except OSError as e:
        print(f"[seen_urls] warning: {type(e).__name__}")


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
    min_score = get_min_match_score(profile)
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
            nurl = normalize_url(url) if url else ""
            if not url or nurl in seen_urls_in_batch:
                stats["dup"] += 1
                continue
            print(f"[Verify {n}/{total}] {company or '?'} | {job.get('title', '')[:60]}")
            seen_urls_in_batch.add(nurl)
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
                    # Transient errors must not poison the cache; "Gone"/stale results are cached.
                    if not str(date_posted).startswith("Error"):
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
            annotate(job, tech=is_tech_profile(profile))
            job["language"] = guess_language(job.get("title", ""), job.get("description", ""))
            job["category"] = classify_job_category(job, profile)
            job["countries"] = detect_countries(job)
            freelance = is_freelance_offer(job)
            job["is_freelance"] = freelance
            score, summary = score_job(job, profile)
            if job.get("language_blocked"):
                print(f"    -> rejected: title requires a language you do not speak ({summary[:80]})")
                stats["lang"] = stats.get("lang", 0) + 1
                continue
            if score < min_score:
                print(f"    -> rejected: score {score:.1f} below min_match_score {min_score}")
                stats["low"] = stats.get("low", 0) + 1
                continue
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
    before = len(verified)
    verified = dedup_company_title(verified)
    if before != len(verified):
        print(f"[Verify] Removed {before - len(verified)} duplicate postings (same company and title)")
        stats["dup"] += before - len(verified)
        stats["ok"] -= before - len(verified)

    if (profile.get("features") or {}).get("ai_review", True):
        try:
            from ai_review import review_jobs_with_ai
            review_jobs_with_ai(verified)
        except Exception as e:
            print(f"[AI Review] skipped due to error: {e}")

    print(f"[Verify] Summary: {stats}")
    print(f"[Verification Complete] {len(verified)}/{len(jobs)} jobs verified")
    return verified
