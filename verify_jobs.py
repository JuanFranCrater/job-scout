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
    get_max_age_days,
    get_min_match_score,
    load_profile,
    location_matches_city,
    normalize_company_key,
)
from job_scout import (
    LOOKBACK_DAYS,
    _roles_compatible,
    fetch_linkedin_job_meta,
    get_verified_page_meta,
    live_gmail_company_check,
    verify_job_posting_with_playwright,
)
from taxonomy import annotate, is_tech_profile
from utils import (
    _dedup_company_norm,
    age_days as _age_days,
    any_word_in,
    atomic_write_json,
    dedup_company_title,
    fix_mojibake,
    guess_language,
    load_json_safe,
    normalize_url,
    role_matches,
    word_in,
)

FUZZY_THRESHOLD = 0.90
SEEN_URLS_FILE = ROOT / "seen_urls.json"

# Freelance wording that is decisive anywhere (title, location, description).
# Note: bare Spanish "autónomo" is intentionally excluded here because "perfil autónomo" /
# "equipo autónomo" means self-directed, not freelance — only contractual forms qualify.
FREELANCE_PATTERNS = re.compile(
    r"\b(?:freelancer\s+(?:needed|wanted|position|role)|"
    r"freelance\s+(?:role|position|contract|basis|opportunity|project|consultant|from|engagement|work|engineer|developer)|"
    r"(?:part[- ]?time|full[- ]?time)\s+freelance|this\s+is\s+a\s+freelance|"
    r"(?:employment|job)\s+type\s*:\s*(?:contractor|freelance(?:r)?)|"
    r"paid\s+per\s+(?:accepted\s+)?task|"
    r"(?:contrato|modalidad|alta|facturar|r[eé]gimen|como|relaci[oó]n)\s+(?:de\s+)?aut[oó]nomos?|"
    r"freelance\s*[/\-]\s*aut[oó]nomo|aut[oó]nomo\s*[/\-]\s*freelance|b2b\s+contract|contractor\s+role|"
    r"independent\s+contractor|contrato\s+mercantil|por\s+cuenta\s+propia|c2c|1099|"
    r"commission-only|commission\s+only)\b",
    re.IGNORECASE,
)
# Bare "freelance"/"contractor" only counts when it is part of the title or location
FREELANCE_TITLE_PATTERNS = re.compile(r"\b(?:freelance|freelancer|contractor|autónomo|autonomo)\b|\(contract\)", re.IGNORECASE)
FREELANCE_SOURCES = {"freelancermap", "toptal", "malt"}
FREELANCE_COMPANIES = {
    "lemon.io", "toptal", "freelancermap b2b", "turing", "gun.io",
    "proxify", "proxify ab", "andela", "bairesdev", "crossover", "flexiple",
    "micro1", "outlier", "outlier.ai", "dataannotation", "dataannotation.tech",
    "mercor", "alignerr", "remotasks", "invisible technologies", "mindrift", "stellar ai",
}
_STAFFING_AGENCY_KEYS = {
    "hays", "alten", "jobgether", "michaelpage", "robertwalters", "randstad",
    "adecco", "manpower", "akkodis", "modis", "procesia", "scalian", "astek",
    "nesfircroft", "ferchau", "harveynash", "nigelfrank", "tenthrevolution",
    "kforce", "pagepersonnel", "springprofessional", "walterspeople",
    "knowmadmood", "talan", "capgemini", "capgeminiengineering", "ust",
}


def is_staffing_agency(company: str) -> bool:
    """True for recruiting agencies / multi-client consultancies whose postings belong to distinct clients."""
    key = normalize_company_key(company)
    return bool(key and key in _STAFFING_AGENCY_KEYS)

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
    ("US", "USA", "🇺🇸", r"\b(?:united states|usa|u\.s\.a?\.?|us-remote|san francisco|new york|seattle|boston|austin|chicago|los angeles)\b|(?-i:\bUS\b)"),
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
    desc_clean = re.sub(
        r"employment\s+or\s+(?:an?\s+)?independent\s+contractor(?:\s+role)?",
        "",
        job.get("description", "") or "",
        flags=re.IGNORECASE,
    )
    return bool(FREELANCE_PATTERNS.search(f"{title_loc} {desc_clean}"))


def already_in_tracker(company: str, tracker: Dict[str, Dict], role: str = "") -> bool:
    """Matches the company (exact key, shared prefix of >=6 chars, or fuzzy >=0.90);
    True if marked Skip, or applied within LOOKBACK_DAYS. For staffing agencies and
    multi-client consultancies, requires a compatible role when `role` is supplied."""
    key = normalize_company_key(company)
    if not key:
        return False
    cutoff = (datetime.date.today() - datetime.timedelta(days=LOOKBACK_DAYS)).isoformat()
    agency = bool(role) and key in _STAFFING_AGENCY_KEYS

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
        base_tkey = tkey.split("__", 1)[0]
        names = {base_tkey, normalize_company_key(entry.get("company_name", ""))}
        if not any(_same(n) for n in names):
            continue
        if entry.get("status", "").startswith("Skip"):
            return True
        if entry.get("last_update_date", entry.get("date_applied", "")) >= cutoff:
            if agency:
                ex_role = entry.get("role_title", "")
                if ex_role and _roles_compatible(role, ex_role):
                    return True
                continue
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
    """Detects the country/countries of the offer or company/team (location first, then description)."""
    found: List[Dict[str, str]] = []
    seen_codes = set()

    def _add(code: str, name: str, flag: str):
        if code not in seen_codes:
            seen_codes.add(code)
            found.append({"code": code, "name": name, "flag": flag})

    loc_title = f"{job.get('location', '')} {job.get('title', '')}"
    primary_text = f"{job.get('title', '')} {job.get('location', '')} {job.get('url', '')} {job.get('final_url', '')}"
    for code, name, flag, pat in COUNTRY_RULES:
        if re.search(pat, primary_text, re.IGNORECASE):
            _add(code, name, flag)
    if re.search(r"\b(?:europe|europa|european union|eu|emea|cet|cest)\b", loc_title, re.IGNORECASE):
        _add("EU", "Europe", "🇪🇺")

    if not found and re.search(r"\b(?:worldwide|global|anywhere(?:\s+in\s+the\s+world)?)\b", loc_title, re.IGNORECASE):
        _add("WORLD", "Worldwide", "🌍")

    desc_raw = job.get("description") or ""
    if not found:
        for m in re.finditer(
            r"(?:headquartered|headquarters|based|hq|offices?|sede|ubicad[oa]s?|con sede)\s+(?:is\s+)?(?:in|en)\s+([^.\n;]{0,60})",
            desc_raw,
            re.IGNORECASE,
        ):
            for code, name, flag, pat in COUNTRY_RULES:
                if re.search(pat, m.group(1), re.IGNORECASE):
                    _add(code, name, flag)

    if not found:
        for code, name, flag, pat in COUNTRY_RULES:
            if re.search(pat, desc_raw, re.IGNORECASE):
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

    # 2. Core & bonus skill matches (whole words, with disambiguation for ambiguous/boilerplate terms)
    _has_android_ctx = any(
        word_in(k, combined) for k in ("kotlin", "jetpack", "jetpack compose", "coroutines", "hilt", "androidx", "android sdk", "gradle")
    )
    _has_ios_ctx = any(word_in(k, combined) for k in ("swift", "swiftui", "uikit", "xcode", "cocoapods"))

    def _skill_matches(skill: str) -> bool:
        sl = str(skill or "").strip().lower()
        if not sl or not word_in(sl, combined):
            return False
        if sl == "room":
            return bool(
                re.search(r"\b(?:room\s+(?:db|database|persistence)|androidx\.room)\b", combined)
                or (_has_android_ctx and word_in("room", combined))
            )
        if sl == "android" and category != primary and not word_in("android", title):
            return _has_android_ctx
        if sl == "ios" and category != primary and not word_in("ios", title):
            return _has_ios_ctx
        return True

    core_hits = [s for s in (targ.get("core_skills") or []) if s and _skill_matches(s)]
    bonus_hits = [s for s in (targ.get("bonus_skills") or []) if s and _skill_matches(s)]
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
    in_city = location_matches_city(loc_clean, p)
    in_blocked = bool(blocked_towns and any(word_in(t, loc_clean) for t in blocked_towns))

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
        matched_city = next(
            (c for c in ([((p.get("location") or {}).get("city") or "").strip()] + list((p.get("location") or {}).get("extra_cities") or []))
             if c and word_in(str(c), loc_clean)),
            (p.get("location") or {}).get("city") or "local city",
        )
        reasons_pos.append(f"Local city match ({matched_city})")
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
    desc_lang_sample = desc if len(desc) <= 4500 else f"{desc[:2500]}\n{desc[-2000:]}"
    lang_blockers = [l for l in _blocked_languages(desc_lang_sample, spoken) if l not in title_lang_blockers]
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


_FUNDING_CONTEXT_RE = re.compile(
    r"\b(?:raised|raising|funding|valuation|valued|series\s+[a-f]|revenue|arr\b|gmv\b|turnover|"
    r"volume|loans?\s+worth|market\s+cap|backed\s+by|investors?|seed\s+round|million|billion|millones)\b",
    re.IGNORECASE,
)
_SALARY_HINT_RE = re.compile(
    r"\b(?:salary|compensation|pay\s+range|base\s+pay|banda\s+salarial|salario|retribuci[oó]n|"
    r"sueldo|remuneraci[oó]n|gross|brut[oa]s?|annual(?:ly)?|anual(?:es)?|per\s+year|/\s*(?:yr|year|a[ñn]o))\b",
    re.IGNORECASE,
)
_SAL_NUM = r"(?:\d{2,3}(?:[.,]\d{3})+|\d{2,3}(?:[.,]\d)?\s?[kK]\b|[1-9]\d{4,5}\b)"
_SAL_CUR_PRE = r"(?:[€$£]\s?|(?:EUR|USD|GBP)\s+)"
_SAL_CUR_POST = r"(?:\s?(?:€|(?:EUR|USD|GBP)\b))"
_SALARY_AMOUNT_RE = re.compile(
    rf"(?:"
    rf"{_SAL_CUR_PRE}{_SAL_NUM}(?:\s*(?:[-–]|to|and|y|a)\s*(?:{_SAL_CUR_PRE})?{_SAL_NUM})?|"
    rf"{_SAL_NUM}\s*(?:[-–]|to|and|y|a)\s*{_SAL_NUM}{_SAL_CUR_POST}|"
    rf"{_SAL_NUM}{_SAL_CUR_POST}(?:\s*(?:[-–]|to|and|y|a)\s*{_SAL_NUM}(?:{_SAL_CUR_POST})?)?"
    rf")",
    re.IGNORECASE,
)


def _salary(text: str) -> str:
    """Extracts an annual salary/range while ignoring funding, valuation, ARR, and revenue figures."""
    if not text:
        return "Not listed"
    # Normalize template brackets around salary figures (e.g. "entre [44.000] y [48.000] €")
    norm_text = re.sub(r"\[(\d[\d.,]*)\]", r"\1", text)
    best = None
    for m in _SALARY_AMOUNT_RE.finditer(norm_text):
        after = norm_text[m.end() : m.end() + 20]
        if re.match(r"\s*(?:[mMbB]\b|million|billion|millones|mil\s+millones|\+?\s*(?:m|b)\b)", after, re.I):
            continue
        ctx = norm_text[max(0, m.start() - 60) : min(len(norm_text), m.end() + 60)]
        has_sal_hint = bool(_SALARY_HINT_RE.search(ctx))
        if _FUNDING_CONTEXT_RE.search(ctx) and not has_sal_hint:
            continue
        val = re.sub(r"\s+", " ", m.group(0)).strip()
        if has_sal_hint:
            return val
        if best is None:
            best = val
    return best or "Not listed"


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


def _stale_job_key(company: str, title: str) -> Optional[Tuple[str, str]]:
    ck = _dedup_company_norm(company or "")
    tk = re.sub(r"\W+", "", (title or "").lower())
    return (ck, tk) if (ck and tk) else None


def _is_cloudflare_url(url: str) -> bool:
    u = (url or "").lower()
    return "__cf_chl" in u or "/cdn-cgi/challenge" in u


def verify_jobs(jobs: List[Dict], tracker: Dict[str, Dict], gmail_service) -> List[Dict]:
    from playwright.sync_api import sync_playwright

    profile = load_profile()
    allow_freelance = bool((profile.get("work_model") or {}).get("allow_freelance", False))
    verified = []
    min_score = get_min_match_score(profile)
    max_age_days = get_max_age_days(profile)
    seen_cache = _load_seen_urls()
    today_iso = datetime.date.today().isoformat()

    seen_urls_in_batch = set()
    rejected_stale_keys = set()
    total = len(jobs)
    stats = {"dup": 0, "tracker": 0, "gmail": 0, "fwt2": 0, "stale": 0, "blocked": 0, "err": 0, "lang": 0, "low": 0, "ok": 0}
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
            if company and already_in_tracker(company, tracker, role=job.get("title", "")):
                print("    -> skipped: already in tracker (applied/skipped)")
                stats["tracker"] += 1
                continue
            if company and not is_staffing_agency(company) and live_gmail_company_check(gmail_service, company):
                print(f"    -> skipped: Gmail double-check found recent application email for {company}")
                stats["gmail"] += 1
                continue
            skey = _stale_job_key(company, job.get("title", "")) if company else None
            if skey and skey in rejected_stale_keys:
                print("    -> skipped: same company/title already rejected as stale")
                stats["stale"] += 1
                continue

            cached = seen_cache.get(url)
            cached_poisoned = bool(
                cached
                and cached.get("ok")
                and (
                    _is_cloudflare_url(cached.get("final_url", ""))
                    or (not cached.get("description") and not cached.get("company") and not company)
                )
            )
            use_cache = cached is not None and not cached_poisoned and (not cached.get("ok") or bool(company or ("company" in cached)))
            if use_cache:
                if not cached.get("ok"):
                    c_dp = str(cached.get("date_posted", ""))
                    if c_dp.startswith("Blocked:"):
                        print("    -> skipped: previously blocked by bot protection (cache)")
                        stats["blocked"] += 1
                    else:
                        c_age = _age_days(c_dp)
                        if (c_age is not None and c_age > max_age_days) or c_dp.startswith("Gone:"):
                            rk = _stale_job_key(company or cached.get("company", ""), job.get("title", ""))
                            if rk:
                                rejected_stale_keys.add(rk)
                        print("    -> skipped: previously rejected (cache)")
                        stats["stale"] += 1
                    continue
                ok = True
                date_posted = cached.get("date_posted", "Unverified (Check ATS)")
                final_url = cached.get("final_url", url)
                description = cached.get("description") or job.get("description", "")
                if not job.get("company") and cached.get("company"):
                    job["company"] = cached["company"]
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
                    "company": job.get("company", ""),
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
                            "company": job.get("company", ""),
                        }
                if not fast_done:
                    print("    .. opening posting in headless browser to verify date")
                    ok, date_posted, final_url, description = verify_job_posting_with_playwright(
                        url, max_age_days=max_age_days, page=_get_page()
                    )
                    if date_posted == "Unverified (Check ATS)" and job.get("date_hint"):
                        date_posted = job["date_hint"]
                    pmeta = get_verified_page_meta(final_url) or get_verified_page_meta(url)
                    if not job.get("company") and pmeta.get("company"):
                        job["company"] = pmeta["company"]
                    # Transient errors must not poison the cache; "Gone"/stale results are cached.
                    if not str(date_posted).startswith("Error"):
                        seen_cache[url] = {
                            "seen_at": today_iso, "ok": ok,
                            "date_posted": date_posted, "final_url": final_url, "description": description,
                            "company": job.get("company", ""),
                        }
            if not ok:
                dp_str = str(date_posted or "")
                if dp_str.startswith("Error:"):
                    print(f"    -> rejected: transient fetch error ({date_posted})")
                    stats["err"] += 1
                elif dp_str.startswith("Blocked:"):
                    print("    -> rejected: blocked by bot protection (Cloudflare)")
                    stats["blocked"] += 1
                else:
                    r_age = _age_days(dp_str)
                    if (r_age is not None and r_age > max_age_days) or dp_str.startswith("Gone:"):
                        rk = _stale_job_key(company or job.get("company", ""), job.get("title", ""))
                        if rk:
                            rejected_stale_keys.add(rk)
                    print(f"    -> rejected: stale (>{max_age_days}d), aggregator or unreachable")
                    stats["stale"] += 1
                continue
            posted_age = _age_days(date_posted)
            if posted_age is not None and posted_age > max_age_days:
                rk = _stale_job_key(company or job.get("company", ""), job.get("title", ""))
                if rk:
                    rejected_stale_keys.add(rk)
                print(f"    -> rejected: stale posting ({date_posted}, >{max_age_days}d)")
                stats["stale"] += 1
                continue

            if _is_cloudflare_url(final_url) or _is_cloudflare_url(url):
                seen_cache[url] = {
                    "seen_at": today_iso, "ok": False,
                    "date_posted": "Blocked: bot protection", "final_url": final_url, "description": "",
                    "company": job.get("company", ""),
                }
                print("    -> rejected: blocked by bot protection (Cloudflare)")
                stats["blocked"] += 1
                continue

            # If company was unknown initially and recovered from cache/LinkedIn/JSON-LD, enforce tracker & Gmail checks now
            if not company and job.get("company"):
                company = job["company"]
                if already_in_tracker(company, tracker, role=job.get("title", "")):
                    print(f"    -> skipped: already in tracker ({company})")
                    stats["tracker"] += 1
                    continue
                if not is_staffing_agency(company) and live_gmail_company_check(gmail_service, company):
                    print(f"    -> skipped: Gmail double-check found recent application email for {company}")
                    stats["gmail"] += 1
                    continue
                skey = _stale_job_key(company, job.get("title", ""))
                if skey and skey in rejected_stale_keys:
                    print("    -> skipped: same company/title already rejected as stale")
                    stats["stale"] += 1
                    continue

            if not (description or job.get("description")) and not (company or job.get("company")):
                seen_cache[url] = {
                    "seen_at": today_iso, "ok": False,
                    "date_posted": "Blocked: empty posting", "final_url": final_url, "description": "",
                    "company": "",
                }
                print("    -> rejected: empty posting (missing company and description)")
                stats["blocked"] += 1
                continue

            # Guard against LinkedIn f_WT=2 false-positives (on-site/hybrid jobs in another city mixed into remote search)
            if job.get("linkedin_wt_remote"):
                in_target_city = location_matches_city(job.get("location") or "", profile)
                desc_full = f"{job.get('title', '')} {description or job.get('description', '')}"
                strong_remote = bool(
                    re.search(
                        r"\b(?:100\s*%\s*(?:remote|remoto|teletrabajo)|full(?:y)?\s+remote|totalmente\s+remoto|"
                        r"work\s+from\s+anywhere|trabajo\s+en\s+remoto|modalidad\s+100\s*%\s*remota?)\b",
                        desc_full,
                        re.I,
                    )
                )
                plain_remote = bool(
                    re.search(
                        r"(?<!no\s)(?<!not\s)(?<!non-)(?<!sin\s)(?:"
                        r"\b(?:teletrabajo|work\s+from\s+home|working\s+from\s+home|desde\s+casa|"
                        r"work(?:ing)?\s+remotely|remote[- ]first|remote[- ]friendly|"
                        r"remote\s+(?:work|working|role|position|job|opportunity|contract|team|company|culture|setup|model|option|flexibility|in\s+spain|from\s+spain|across|europe|eu|emea)|"
                        r"(?:en|de|trabajo|puesto|modalidad|posici[oó]n|opci[oó]n|100%)\s+remot[oa]s?)\b|"
                        r"\(\s*(?:remote|remoto|teletrabajo)\s*\)"
                        r")",
                        desc_full,
                        re.I,
                    )
                )
                explicit_non_remote = bool(
                    re.search(
                        r"\b(?:100\s*%\s*presencial|fully\s+on-?site|on-?site\s+only|trabajo\s+presencial|"
                        r"puesto\s+presencial|no\s+remote|not\s+remote|on-?site\s+versus\s+hybrid|"
                        r"\d\s+days?\s+(?:a|per)\s+week\s+in\s+(?:the\s+)?office|"
                        r"\d\s+d[íi]as?\s+(?:a\s+la\s+semana|por\s+semana)\s+(?:en\s+(?:la\s+)?oficina|presencial(?:es)?))\b",
                        desc_full,
                        re.I,
                    )
                )
                # Explicit residence requirement in another city (e.g. "100% remoto con residencia en Madrid")
                m_res = re.search(r"(?:residencia|residir|resident|based|ubicad[oa])\s+(?:en|in)\s+([A-Za-zÁÉÍÓÚÜÑáéíóúüñ\s]{3,30})", desc_full, re.I)
                other_city_residence = False
                if m_res:
                    res_place = m_res.group(1).strip()
                    other_city_names = ("madrid", "barcelona", "sevilla", "seville", "bilbao", "málaga", "malaga", "zaragoza", "valencia", "granada", "alicante", "murcia")
                    my_terms = set(get_city_terms(profile))
                    if any(word_in(c, res_place) and c not in my_terms for c in other_city_names):
                        other_city_residence = True
                # Mentions hybrid alongside a specific non-target city without explicit 100% remote
                mentions_hybrid_local = bool(re.search(r"\b(?:hybrid|h[íi]brid[oa])\b", desc_full, re.I)) and not strong_remote
                genuinely_remote = (strong_remote or (plain_remote and not mentions_hybrid_local)) and not explicit_non_remote and not other_city_residence
                if not in_target_city and not genuinely_remote:
                    print(f"    -> rejected: LinkedIn f_WT=2 false-positive (non-remote or other-city residence: {job.get('location')})")
                    stats["fwt2"] += 1
                    continue
                if genuinely_remote and "remote" not in (job.get("location") or "").lower():
                    job["location"] = f"{job['location']} (remote)"

            clean_desc = fix_mojibake(description or job.get("description", ""))
            job.update(
                date_posted=date_posted,
                final_url=final_url,
                salary=_salary(f"{job['location']} {clean_desc}"),
                description=clean_desc,
            )
            annotate(job, tech=is_tech_profile(profile))
            if (profile.get("targeting") or {}).get("exclude_senior_generic_product", False):
                t_low = (job.get("title") or "").lower()
                if (
                    job.get("tags") == ["Product"]
                    and job.get("level") == "Senior"
                    and any_word_in(("product owner", "product manager"), t_low)
                    and not any_word_in(("technical", "técnico", "tecnico", "ai", "ia", "mobile", "android", "ios"), t_low)
                ):
                    print("    -> rejected: senior generic Product role (exclude_senior_generic_product)")
                    stats["low"] = stats.get("low", 0) + 1
                    continue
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

    before_prune = len(verified)
    verified = [
        j for j in verified
        if j.get("ai_ineligible")
        or ((allow_freelance or not j.get("is_freelance", False)) and float(j.get("match_score", 0)) >= min_score)
    ]
    pruned = before_prune - len(verified)
    if pruned:
        print(f"[Verify] Pruned {pruned} post-AI low-score/disqualified job(s) (< {min_score:.1f} or freelance)")
        stats["low"] = stats.get("low", 0) + pruned
        stats["ok"] = max(0, stats["ok"] - pruned)

    print(f"[Verify] Summary: {stats}")
    print(f"[Verification Complete] {len(verified)}/{len(jobs)} jobs verified")
    return verified
