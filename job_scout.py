#!/usr/bin/env python3
"""
job_scout.py — Gmail Application Sync & Anti-Aggregator Job Discovery Pipeline

Setup Requirements:
1. pip install -r requirements.txt
2. playwright install chromium
3. Run `python setup_wizard.py` to create `profile.json` from your CV & preferences.
4. (Optional) Place Google Cloud OAuth `credentials.json` (gmail.readonly) for inbox sync.
5. (Optional) Add a Free-Tier `GEMINI_API_KEY` to `.env` for AI job & email verification.
"""

import base64
import datetime
import json
import re
import sys
import time
import unicodedata
from typing import Dict, List, Optional, Tuple

import httplib2
import requests
from bs4 import BeautifulSoup
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from playwright.sync_api import sync_playwright

from config import (
    ROOT,
    get_dashboard_config,
    get_ignored_company_keys,
    get_pre_seeded_companies,
    is_valid_location,
    load_profile,
    normalize_company_key,
)
from utils import atomic_write_json, atomic_write_text, is_junk_location, load_json_safe, normalize_url

# =====================================================================
# CONFIGURATION & CONSTANTS
# =====================================================================

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
TRACKER_FILE = ROOT / "tracker.json"
GMAIL_MSG_CACHE_FILE = ROOT / "gmail_msg_cache.json"
DAILY_REPORT_FILE = ROOT / "daily_jobs.md"
DATA_JS_FILE = ROOT / "data.js"
CREDENTIALS_FILE = ROOT / "credentials.json"
TOKEN_FILE = ROOT / "token.json"

_PROFILE = load_profile()
LOOKBACK_DAYS = int((_PROFILE.get("gmail") or {}).get("lookback_days", 60))
PRE_SEEDED_COMPANIES = get_pre_seeded_companies(_PROFILE)
IGNORED_COMPANY_KEYS = get_ignored_company_keys(_PROFILE)

# Bilingual (EN + ES) Gmail search queries for the configured lookback window
GMAIL_SYNC_QUERIES = [
    f'newer_than:{LOOKBACK_DAYS}d ("application was sent to" OR "your application was viewed by" OR "your application to" OR "your application for" OR "your application at" OR "your application with" OR "application for a position at")',
    f'newer_than:{LOOKBACK_DAYS}d ("thank you for applying" OR "application received" OR "thank you for your interest in" OR "update on your application")',
    f'newer_than:{LOOKBACK_DAYS}d ("tu candidatura" OR "gracias por aplicar" OR "CV ha sido correctamente registrado")',
    f'newer_than:{LOOKBACK_DAYS}d ("tu solicitud" OR "proceso de selección" OR "completa la solicitud para")',
    f'newer_than:{LOOKBACK_DAYS}d ("not to move forward" OR "not moving forward" OR "not be moving forward" OR "won\'t be moving forward" OR "not be able to continue" OR "won\'t be proceeding" OR "will not be proceeding" OR "not been selected" OR "pursue other candidates" OR "interview outcome" OR "recruitment process") -in:sent',
    f'newer_than:{LOOKBACK_DAYS}d (("regret to inform you" OR "sorry to inform you") ("application" OR "interview" OR "position" OR "role" OR "candidacy" OR "recruitment")) -in:sent',
    f'newer_than:{LOOKBACK_DAYS}d ("no continuar con tu" OR "no seguir adelante" OR "no podremos continuar" OR "no podemos continuar" OR "descartar tu candidatura" OR "lamentamos informarte" OR "no ha sido seleccionada" OR "cerrado el proceso") -in:sent',
    # Keep direct ATS senders separate from LinkedIn/Jobgether recommendations so high-volume alerts never truncate ATS emails
    f'newer_than:{LOOKBACK_DAYS}d from:(no-reply@ashbyhq.com OR greenhouse-mail.io OR teamtailor-mail.com OR smartrecruiters.com OR lever.co OR workablemail.com)',
    f'newer_than:{LOOKBACK_DAYS}d from:(jobs-noreply@linkedin.com OR match.jobgether.com) -subject:("new jobs similar to" OR "similar to" OR "recommended" OR "jobs for you")',
]

REJECTION_KEYWORDS_EN = [
    "not moving forward",
    "won't be moving forward",
    "will not be moving forward",
    "unfortunately, we",
    "unfortunately we",
    "not to move forward",
    "unable to move forward",
    "unable to proceed",
    "won't be proceeding",
    "will not be proceeding",
    "not be proceeding",
    "cannot proceed further",
    "decided not to proceed",
    "not to proceed",
    "not be able to continue",
    "regret to inform you",
    "sorry to inform you",
    "other candidates",
    "decided to pursue other",
    "decided to go with another",
    "go in a different direction",
    "go in another direction",
    "position has been filled",
    "role has been filled",
    "not been selected",
]

REJECTION_KEYWORDS_ES = [
    "no continuar con tu candidatura",
    "no ha sido seleccionada",
    "descartar tu candidatura",
    "descartado tu candidatura",
    "lamentablemente no",
    "lamentamos informarte",
    "sentimos informarte",
    "otros candidatos que se ajustan",
    "no seguir adelante",
    "no podremos continuar",
    "no podemos continuar",
    "no continuaremos",
    "hemos decidido no continuar",
    "han decidido no continuar",
    "proceso ha finalizado",
    "proceso ha sido cerrado",
    "puesto ha sido cubierto",
    "infelizmente",
    "outros candidatos",
]

VIEWED_KEYWORDS = [
    "application was viewed",
    "fue vista por",
    "cv reviewed",
    "ha leído tu currículum",
]

# Known aggregator domains that fake "published today" dates
AGGREGATOR_DOMAINS = [
    "jobsora.com",
    "jobijoba.es",
    "jooble.org",
    "trabajo.org",
    "jobleads.com",
    "bebee.com",
    "opcionempleo.com",
]

GENERIC_ROLE = "Target Role"
GENERIC_ROLES = {GENERIC_ROLE, ""}

_GDPR_RETENTION_PHRASES = (
    "candidate data is retained",
    "consent to store your data",
    "keep your details in our talent pool",
    "retain your personal data",
    "extended period",
)

_NON_COMPANY_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com",
    "yahoo.com", "icloud.com", "me.com", "proton.me", "protonmail.com",
    "ashbyhq.com", "ashby.com", "greenhouse.io", "greenhouse-mail.io",
    "us.greenhouse-mail.io", "eu.greenhouse-mail.io",
    "lever.co", "hire.lever.co", "teamtailor.com", "teamtailor-mail.com",
    "smartrecruiters.com", "workable.com", "workablemail.com",
    "linkedin.com", "indeed.com", "infojobs.net", "infoempleo.com",
    "tecnoempleo.com", "jobtoday.com", "glassdoor.com", "getmanfred.com",
    "recruitee.com", "recruitee-inbox.com", "ats.bizneo.com", "bizneo.com",
    "career.datagroup.de", "softgarden.io", "jobgether.com", "match.jobgether.com",
    "myworkdayjobs.com", "workday.com", "icims.com", "bamboohr.com", "breezy.hr",
    "personio.de", "personio.com",
}

_NON_APPLICATION_SENDERS = (
    "jobalerts-noreply@linkedin.com",
    "jobs-listings@linkedin.com",
    "invitations@linkedin.com",
    "glassdoor.com",
    "joinrs.com",
    "getmanfred.com",
    "noreply@github.com",
    "googleplay-noreply@google.com",
)

_ROLE_STOP_WORDS = {
    "a", "an", "and", "at", "con", "d", "de", "del", "en", "f", "for", "h", "in",
    "la", "las", "los", "m", "of", "or", "para", "position", "puesto", "role",
    "the", "w", "with", "x", "y", "all", "genders",
    "remote", "remoto", "teletrabajo", "hybrid", "hibrido", "onsite", "presencial",
    "spain", "espana", "emea", "eu", "europe", "100",
}

_ROLE_SYNONYMS = {
    "desarrollador": "developer",
    "desarrolladora": "developer",
    "programador": "developer",
    "programadora": "developer",
    "ingeniero": "engineer",
    "ingeniera": "engineer",
    "sr": "senior",
    "jr": "junior",
    "movil": "mobile",
    "moviles": "mobile",
    "apps": "app",
}

_LEGAL_SUFFIX_RE = re.compile(
    r"\b(group|spain|españa|espana|iberia|s\.l\.u\.?|s\.l\.?|s\.a\.?|sl|sa|gmbh|inc|ltd|llc|bv|sas)\b",
    re.IGNORECASE,
)


# =====================================================================
# MODULE 1: GMAIL API AUTH & INBOX SYNC (OPTIONAL)
# =====================================================================

def get_gmail_service(required: bool = False):
    """Authenticates and returns the Gmail API service client, or None if not configured."""
    creds = None
    if TOKEN_FILE.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
            # Never reuse a token granted with broader scopes than read-only Gmail
            granted = set(creds.scopes or [])
            if granted and not granted.issubset(set(SCOPES)):
                print("[AUTH] token.json has broader scopes than gmail.readonly; ignoring it.")
                creds = None
        except Exception:
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except RefreshError:
                print("[AUTH] Refresh token expired or revoked. Starting re-authentication flow...")
                creds = None
            except TransportError as e:
                print(f"[Gmail] Network error while refreshing token ({type(e).__name__}); continuing without Gmail.")
                return None

        if not creds or not creds.valid:
            if not CREDENTIALS_FILE.exists():
                msg = (
                    "Missing credentials.json. Follow docs/GMAIL_API_TUTORIAL.md to enable Gmail API "
                    "(read-only) and place credentials.json in the project root."
                )
                if required:
                    raise FileNotFoundError(msg)
                print(f"[Gmail] {msg} Continuing without Gmail inbox sync.")
                return None
            if not required and not sys.stdin.isatty():
                print("[Gmail] Authorization needed but this run is non-interactive; run `python job_scout.py` "
                      "once in a terminal to sign in. Continuing without Gmail inbox sync.")
                return None
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
            creds = flow.run_local_server(port=0)

        atomic_write_text(TOKEN_FILE, creds.to_json())

    authed_http = AuthorizedHttp(creds, http=httplib2.Http(timeout=30))
    return build("gmail", "v1", http=authed_http)


def _is_retryable_gmail_error(err: HttpError) -> bool:
    status = getattr(err.resp, "status", None)
    if status in (429, 500, 502, 503, 504):
        return True
    if status == 403:
        msg = str(err).lower()
        return any(k in msg for k in ("ratelimitexceeded", "userratelimitexceeded", "quotaexceeded", "quota exceeded", "units per minute"))
    return False


def _execute_with_backoff(request, retries: int = 6):
    """Executes a Gmail request, waiting and retrying on per-minute quota/transient errors."""
    for attempt in range(retries):
        try:
            return request.execute()
        except HttpError as e:
            if not _is_retryable_gmail_error(e) or attempt == retries - 1:
                raise
            wait_s = min(70, 20 + 15 * attempt)
            print(f"[Gmail] Rate/quota limit hit (HTTP {e.resp.status}); waiting {wait_s}s before retry {attempt + 1}/{retries - 1}...")
            time.sleep(wait_s)


def _load_gmail_msg_cache() -> Dict[str, Dict]:
    if not GMAIL_MSG_CACHE_FILE.exists():
        return {}
    raw = load_json_safe(GMAIL_MSG_CACHE_FILE, {}, use_backup=False)
    if not isinstance(raw, dict):
        return {}
    cutoff_ts = time.time() - (LOOKBACK_DAYS + 7) * 86400
    return {mid: v for mid, v in raw.items() if isinstance(v, dict) and v.get("ts", 0) >= cutoff_ts}


def _save_gmail_msg_cache(cache: Dict[str, Dict]):
    try:
        atomic_write_json(GMAIL_MSG_CACHE_FILE, cache, indent=None)
    except Exception as e:
        print(f"[Gmail Cache] warning: {e}")


def extract_body_text(payload: dict) -> str:
    """Recursively extracts plain text from a Gmail message payload."""
    if "body" in payload and payload["body"].get("data"):
        raw = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="ignore")
        return BeautifulSoup(raw, "html.parser").get_text(separator=" ", strip=True)
    if "parts" in payload:
        texts = [extract_body_text(part) for part in payload["parts"]]
        return " ".join(filter(None, texts))
    return ""


def extract_body_html(payload: dict) -> str:
    """Recursively extracts raw HTML/text from a Gmail message payload for link parsing."""
    if "body" in payload and payload["body"].get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="ignore")
    if "parts" in payload:
        return "\n".join(filter(None, [extract_body_html(part) for part in payload["parts"]]))
    return ""


_LI_META_CACHE: Dict[str, Optional[Dict]] = {}
_LI_META_SESSION: Optional[requests.Session] = None
_LI_META_LAST_TS = 0.0


def fetch_linkedin_job_meta(job_id: str) -> Optional[Dict]:
    """Company, real location and description of a LinkedIn job via the public guest endpoint."""
    global _LI_META_SESSION, _LI_META_LAST_TS
    if job_id in _LI_META_CACHE:
        return _LI_META_CACHE[job_id]
    if _LI_META_SESSION is None:
        _LI_META_SESSION = requests.Session()
    meta = None
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9,es;q=0.8",
    }
    url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
    for attempt in range(2):
        elapsed = time.time() - _LI_META_LAST_TS
        if _LI_META_LAST_TS > 0 and elapsed < 0.9:
            time.sleep(0.9 - elapsed)
        try:
            _LI_META_LAST_TS = time.time()
            r = _LI_META_SESSION.get(url, headers=headers, timeout=15)
            if r.status_code == 200:
                s = BeautifulSoup(r.text, "html.parser")
                org = s.select_one(".topcard__org-name-link, .topcard__flavor a")
                loc = s.select_one(".topcard__flavor--bullet")
                desc = s.select_one(".show-more-less-html__markup")
                meta = {
                    "company": org.get_text(strip=True) if org else "",
                    "location": loc.get_text(strip=True) if loc else "",
                    "description": desc.get_text(" ", strip=True)[:6000] if desc else "",
                }
                break
            if r.status_code == 429 and attempt == 0:
                time.sleep(4.5)
                continue
            break
        except Exception:
            if attempt == 0:
                time.sleep(2.0)
                continue
            meta = None
    _LI_META_CACHE[job_id] = meta
    return meta


def extract_jobs_from_gmail_alerts(service, max_age_days: int = 7) -> List[Dict]:
    """Scans recent Gmail job alert emails and extracts candidate job posting links."""
    if service is None:
        return []
    from search_jobs import is_relevant_title

    profile = load_profile()
    default_remote_label = f"{(profile.get('location') or {}).get('country') or 'Remote'} (100% remote)"

    query = (
        f"newer_than:{max_age_days}d "
        f"(from:(jobalerts-noreply@linkedin.com OR jobs-listings@linkedin.com OR infojobs.net OR glassdoor.com "
        f"OR indeed.com OR getmanfred.com OR tecnoempleo.com OR jobfluent.com OR welcometothejungle.com "
        f"OR wellfound.com OR joppy.me OR workable.com OR smartrecruiters.com OR myworkdayjobs.com "
        f"OR personio.de OR personio.com OR recruitee.com OR match.jobgether.com) "
        f'OR (from:jobs-noreply@linkedin.com subject:("busca personal" OR "está buscando" OR "solicita ya" OR "is hiring" OR "new jobs similar" OR "similar to" OR "jobs for you")) '
        f'OR (from:teamtailor-mail.com subject:("nuevas vacantes" OR "nueva vacante" OR "new jobs")) '
        f'OR subject:("job alert" OR "alerta de empleo" OR "nuevas ofertas" OR "jobs for you"))'
    )
    _ALERT_SKIP_SUBJECTS = (
        "application was sent", "se ha enviado tu solicitud", "your application was viewed",
        "fue vista por", "thank you for applying", "gracias por aplicar",
        "we have received your application", "update on your application",
    )
    _ALERT_DOMAIN_RULES = (
        ("infojobs.net/", ("/of-i", "/empleo-", "/oferta"), "InfoJobs"),
        ("glassdoor.", ("/job-listing/", "/partner/joblisting", "jl="), "Glassdoor"),
        ("indeed.com/", ("/viewjob", "/rc/clk", "jk="), "Indeed"),
        ("welcometothejungle.com/", ("/jobs/",), "Welcome to the Jungle"),
        ("wellfound.com/", ("/jobs/", "/l/"), "Wellfound"),
        ("joppy.me/", ("/jobs/", "/offer", "/ofertas/"), "Joppy"),
        ("tecnoempleo.com/", ("/oferta-trabajo/", "-rf-"), "Tecnoempleo"),
        ("getmanfred.com/ofertas-empleo/", (), "Manfred"),
        ("jobfluent.com/jobs/", (), "JobFluent"),
        ("greenhouse.io", (), "Greenhouse"),
        ("ashbyhq.com", (), "Ashby"),
        ("lever.co", (), "Lever"),
        ("teamtailor.com", (), "Teamtailor"),
        ("workable.com", (), "Workable"),
        ("smartrecruiters.com", (), "SmartRecruiters"),
        ("myworkdayjobs.com", (), "Workday"),
        ("jobs.personio.de", (), "Personio"),
        ("jobs.personio.com", (), "Personio"),
        ("recruitee.com", (), "Recruitee"),
    )
    found: Dict[str, Dict] = {}
    try:
        res = _execute_with_backoff(service.users().messages().list(userId="me", q=query, maxResults=30))
        for msg_meta in res.get("messages", []):
            msg = _execute_with_backoff(service.users().messages().get(userId="me", id=msg_meta["id"], format="full"))
            hdrs = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
            subj_low = (hdrs.get("subject") or "").lower()
            if any(p in subj_low for p in _ALERT_SKIP_SUBJECTS):
                continue
            internal_ts = int(msg.get("internalDate", "0")) / 1000.0
            date_iso = datetime.datetime.fromtimestamp(internal_ts, tz=datetime.timezone.utc).isoformat()[:10]
            html = extract_body_html(msg.get("payload", {}))
            if not html:
                continue
            soup = BeautifulSoup(html, "html.parser")
            for a in soup.find_all("a", href=True):
                href = a["href"]
                lines_in_a = [ln.strip() for ln in a.get_text("\n", strip=True).splitlines() if ln.strip()]
                if not lines_in_a:
                    continue
                if len(" ".join(lines_in_a)) < 5:
                    continue
                m_li = re.search(r"linkedin\.com/(?:comm/)?jobs/view/([0-9]+)", href)
                company = ""
                loc_str = default_remote_label
                location_desc = ""
                title = lines_in_a[0]
                if m_li:
                    url = f"https://www.linkedin.com/jobs/view/{m_li.group(1)}"
                    source = "LinkedIn"
                    meta_line = next((ln for ln in lines_in_a[1:] if "·" in ln), "")
                    if not meta_line:
                        parent = a.find_parent(["td", "tr", "div"])
                        if parent:
                            p_lines = [ln.strip() for ln in parent.get_text("\n", strip=True).splitlines() if ln.strip()]
                            meta_line = next((ln for ln in p_lines if "·" in ln), "")
                    if meta_line:
                        parts = [p.strip() for p in meta_line.split("·", 1)]
                        company = parts[0]
                        loc_raw = re.sub(
                            r"\b(?:Actively recruiting|Fast growing|Easy Apply|\d+\s+connections?|\d+\s+school\s+alumn[ia]s?)\b.*",
                            "",
                            parts[1],
                            flags=re.IGNORECASE,
                        ).strip()
                        if is_junk_location(loc_raw):
                            loc_raw = ""
                        if loc_raw:
                            loc_str = f"{loc_raw} (100% remote)" if "(remote)" in loc_raw.lower() else loc_raw
                    else:
                        meta = fetch_linkedin_job_meta(m_li.group(1))
                        if meta:
                            company = meta["company"]
                            loc_str = meta["location"] or "Unknown location"
                            location_desc = meta["description"]
                        else:
                            loc_str = "Unknown location"
                else:
                    href_low = href.lower()
                    matched_source = None
                    for dom, path_hints, src_label in _ALERT_DOMAIN_RULES:
                        if dom in href_low and (not path_hints or any(ph in href_low for ph in path_hints)):
                            matched_source = src_label
                            break
                    if not matched_source:
                        continue
                    source = matched_source
                    # Preserve essential ID query params (e.g. Indeed ?jk=, Glassdoor ?jl=) while stripping tracking params
                    url = normalize_url(href) if source in ("Indeed", "Glassdoor") else href.split("?")[0]
                    hint_blob = " ".join(lines_in_a)
                    if (
                        re.search(r"\b(?:h[íi]brid[oa]?|hybrid|semipresencial|presencial|on-?site)\b", hint_blob, re.IGNORECASE)
                        and not re.search(r"\b(?:100\s*%\s*(?:remote|remoto|teletrabajo)|full(?:y)?\s+remote)\b", hint_blob, re.IGNORECASE)
                    ):
                        loc_str = hint_blob[:120]
                if not is_relevant_title(title) or not is_valid_location(loc_str, location_desc, profile):
                    continue
                if url not in found or (not found[url]["company"] and company):
                    found[url] = {
                        "title": title[:120],
                        "company": company[:80],
                        "location": loc_str,
                        "url": url,
                        "source": source,
                        "language": "EN",
                        "date_hint": date_iso,
                    }
    except Exception as e:
        print(f"[Gmail Alerts]: {e}")
    if found:
        print(f"[Gmail Alerts] Extracted {len(found)} candidate job links from inbox alerts")
    return list(found.values())


def _normalize_email_text(text: str) -> str:
    """Collapses whitespace and normalizes curly apostrophes/quotes for reliable phrase matching."""
    out = re.sub(r"\s+", " ", text or "").strip().lower()
    return out.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')


def _ascii_lower(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def is_gdpr_or_retention_email(subject: str, snippet: str = "", body: str = "") -> bool:
    """True for post-process GDPR / talent-pool data-retention notices that aren't status updates."""
    subj_n = _normalize_email_text(subject)
    full_n = _normalize_email_text(f"{subject} {snippet} {body}")
    if any(k in full_n for k in REJECTION_KEYWORDS_EN + REJECTION_KEYWORDS_ES):
        return False
    if "gdpr" in subj_n or "data retention" in subj_n or "talent pool" in subj_n:
        return True
    return any(p in full_n for p in _GDPR_RETENTION_PHRASES)


def _extract_email_company_hint(subject: str, sender: str) -> str:
    """Best-effort company name from subject/sender for tracking ignored/GDPR email dates."""
    clean_subj = re.sub(r"\s+", " ", subject or "").strip()
    m = re.search(
        r"(?:from|at|to|with)\s+([A-Za-z0-9\s\.\-&]+?)(?:$|[\!\|\?,;:\-–—])",
        clean_subj,
        re.IGNORECASE,
    )
    if m:
        return m.group(1).strip()
    sender_name = (sender or "").split("<")[0].strip().strip('"')
    if sender_name and "no-reply" not in sender_name.lower() and "noreply" not in sender_name.lower():
        return sender_name
    return ""


def _company_from_recruiter_sender(sender: str, sender_name: str) -> Optional[str]:
    """If sender looks like a human recruiter on a corporate domain, return the company name from the domain."""
    m_addr = re.search(r"<([^>\s]+@([^>\s]+))>", sender or "")
    if not m_addr:
        return None
    local_part = _ascii_lower(m_addr.group(1).split("@", 1)[0])
    domain = m_addr.group(2).lower().strip()
    if domain in _NON_COMPANY_EMAIL_DOMAINS or any(domain.endswith("." + d) for d in _NON_COMPANY_EMAIL_DOMAINS):
        return None
    words = [w for w in re.findall(r"[a-z]{2,}", _ascii_lower(sender_name)) if w not in {"team", "hiring", "talent", "careers", "jobs", "hr", "recruitment", "recruiting"}]
    if len(words) < 2:
        return None
    if not any(len(w) >= 3 and w in local_part for w in words):
        return None
    parts = domain.split(".")
    root = parts[-2] if len(parts) >= 2 else parts[0]
    root = re.sub(r"-(?:company|group|tech|careers|jobs|hr)$", "", root)
    root = re.sub(r"(?:group)$", "", root) if len(root) > 8 else root
    if len(root) >= 3:
        return root.replace("-", " ").title()
    return None


def _clean_company_candidate(company: Optional[str]) -> Optional[str]:
    """Cleans raw email addresses or 'Team @ Brand' strings so emails never become tracker company names."""
    if not company:
        return None
    comp = re.sub(r"\s+", " ", company).strip(" \"'<>-–—")
    if not comp or "@" not in comp:
        return comp or None
    # Patterns like "Talent Acquisition @ Acme" -> "Acme"
    m_at_brand = re.search(r"\s@\s+(.+)$", comp)
    if m_at_brand:
        return m_at_brand.group(1).strip(" \"'<>-–—") or None
    # Raw email address like "careers@acme.com" or "notifications@ats.bizneo.com"
    m_email = re.search(r"[\w.\-+]+@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})", comp)
    if m_email:
        domain = m_email.group(1).lower().strip()
        if domain in _NON_COMPANY_EMAIL_DOMAINS or any(domain.endswith("." + d) for d in _NON_COMPANY_EMAIL_DOMAINS):
            return None
        parts = domain.split(".")
        root = parts[-3] if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net") else parts[-2]
        root = re.sub(r"-(?:company|group|tech|careers|jobs|hr)$", "", root)
        if len(root) >= 3:
            return root.replace("-", " ").title()
        return None
    return comp


def parse_application_email(subject: str, sender: str, snippet: str, body: str, date_iso: str) -> Optional[Dict]:
    """Parses EN/ES job application emails to extract company_name, role_title, status, portal, language."""
    sender_low = (sender or "").lower()
    if any(s in sender_low for s in _NON_APPLICATION_SENDERS) or "newsletter" in sender_low:
        return None
    subj_low = (subject or "").lower()
    if subj_low.startswith("new jobs similar to") or any(
        w in subj_low for w in (
            "job alert", "alerta de empleo", "nuevas ofertas", "jobs for you",
            "nuevas vacantes encajan", "nueva vacante encaja",
        )
    ):
        return None
    if is_gdpr_or_retention_email(subject, snippet, body):
        return None

    clean_subj = re.sub(r"\s+", " ", subject or "").strip()
    clean_body = re.sub(r"\s+", " ", body or "").strip()
    full_text = _normalize_email_text(f"{subject} {snippet} {body}")
    company = None
    role = GENERIC_ROLE
    portal = "Direct / ATS"
    lang = "EN"

    if "linkedin.com" in sender_low:
        portal = "LinkedIn"
        m_sent = re.search(r"application was sent to\s+(.+)$", clean_subj, re.IGNORECASE)
        m_sent_es = re.search(r"se ha enviado tu solicitud a\s+(.+)$", clean_subj, re.IGNORECASE)
        m_to = re.search(r"application to\s+(.+?)\s+at\s+(.+)$", clean_subj, re.IGNORECASE)
        m_to_es = re.search(r"tu solicitud para\s+(.+?)\s+en\s+(.+)$", clean_subj, re.IGNORECASE)
        m_viewed = re.search(r"application was viewed by\s+(.+)$", clean_subj, re.IGNORECASE)
        m_viewed_es = re.search(r"(?:tu solicitud|tu candidatura).*?(?:fue vista|ha sido vista)\s+por\s+(.+)$", clean_subj, re.IGNORECASE)

        if m_to:
            role, company = m_to.group(1).strip(), m_to.group(2).strip()
        elif m_to_es:
            role, company = m_to_es.group(1).strip(), m_to_es.group(2).strip()
            lang = "ES"
        elif m_sent:
            company = m_sent.group(1).strip()
            m_body_role = re.search(
                r"application was sent to\s+" + re.escape(company) + r"\.?\s+(.{2,120}?)\s+" + re.escape(company) + r"\s",
                body, re.IGNORECASE | re.DOTALL,
            )
            if m_body_role:
                role = " ".join(m_body_role.group(1).split())
        elif m_sent_es:
            company = m_sent_es.group(1).strip().rstrip(".")
            lang = "ES"
            m_body_role = re.search(
                r"se ha enviado tu solicitud a\s+" + re.escape(company) + r"\.?\s+(.{2,120}?)\s+" + re.escape(company) + r"\s",
                body, re.IGNORECASE | re.DOTALL,
            )
            if m_body_role:
                role = " ".join(m_body_role.group(1).split())
        elif m_viewed:
            company = m_viewed.group(1).strip()
        elif m_viewed_es:
            company = m_viewed_es.group(1).strip().rstrip(".")
            lang = "ES"
        if company and (" - " in company or " | " in company):
            base_c = re.split(r"\s+[-|]\s+", company, maxsplit=1)[0].strip()
            if len(base_c) >= 3:
                company = base_c

    elif "teamtailor" in sender_low:
        portal = "Teamtailor"
        lang = "ES"
        sender_name = sender.split("<")[0].strip().strip('"')
        # Prefer explicit company in "Recruiter Name - COMPANY" or clean sender display name over demo/staging subdomains
        if " - " in sender_name:
            cand_right = sender_name.rsplit(" - ", 1)[1].strip()
            if cand_right and not any(k in cand_right.lower() for k in ("no-reply", "noreply", "teamtailor", "recruitment")):
                company = cand_right
        if not company and sender_name and not any(k in sender_name.lower() for k in ("no-reply", "noreply", "teamtailor")):
            if not re.fullmatch(r"[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+", sender_name):
                company = sender_name
        if not company:
            m_comp = re.search(r"@([a-zA-Z0-9\-]+)\.teamtailor", sender)
            if m_comp:
                slug_clean = re.sub(r"(?:-(?:demo|staging|sandbox|test))+$", "", m_comp.group(1), flags=re.IGNORECASE)
                company = (slug_clean or m_comp.group(1)).replace("-", " ").title()
        m_role = (
            re.search(r"(?:solicitud|candidatura)\s+para\s+(?:el\s+puesto\s+de\s+)?(.+)$", clean_subj, re.IGNORECASE)
            or re.search(
                r"(?:para\s+el\s+puesto\s+de|para\s+la\s+vacante\s+de|para\s+la\s+oferta\s+de)\s+([^.!?\n]{3,90}?)(?:\s+en\s+breve|\s+en\s+|\s*[.!?\n])",
                clean_body,
                re.IGNORECASE,
            )
        )
        if m_role:
            role = m_role.group(1).strip(" \"'*-–—:,.")

    else:
        sender_name = sender.split("<")[0].strip().strip('"')
        m_role_at = re.search(
            r"(?:interview outcome|interview reminder|schedule your interview|application to|application for)\s*[-–—:!]+\s*(.+?)\s+at\s+([A-Za-z0-9\s\.\-&]+?)(?:$|[\!\|\?,;])",
            clean_subj,
            re.IGNORECASE,
        ) or re.search(
            r"application as\s+(.+?)\s+at\s+([A-Za-z0-9\s\.\-&]+?)(?:$|[\!\|\?,;])",
            clean_subj,
            re.IGNORECASE,
        )
        m_apply = re.search(
            r"(?:applying to|interest in|update on your application to|your application to|application for a position at|your application at|application at|interview with|interés en|interes en)\s+\[?([A-Za-z0-9\s\.\-&]+?)\]?(?:$|[\!\|\?,;:\-–—])",
            clean_subj,
            re.IGNORECASE,
        )
        m_dash = re.search(
            r"(?:(?:thank you for your application|interview confirmation)\s*[!]?\s*[-–—:]\s*|(?:take home test from|quick update from|update from)\s+)([A-Za-z0-9\s\.\-&]+?)(?:$|[\!\|\?,;])",
            clean_subj,
            re.IGNORECASE,
        )
        m_hi = re.search(r"Hi from\s+([A-Za-z0-9\s]+?)!", clean_subj, re.IGNORECASE)
        if m_role_at:
            role = m_role_at.group(1).strip(" -–—:")
            company = m_role_at.group(2).split("||")[0].strip(" []-–—")
        elif m_apply:
            company = m_apply.group(1).split("||")[0].strip(" []-–—")
            if (
                sender_name
                and "no-reply" not in sender_name.lower()
                and "noreply" not in sender_name.lower()
                and company.lower().startswith(sender_name.lower())
                and (len(company) == len(sender_name) or company[len(sender_name)] in (" ", "."))
            ):
                company = sender_name
        elif m_dash:
            company = m_dash.group(1).split("||")[0].strip(" []-–—")
        elif m_hi:
            company = m_hi.group(1).strip()
        elif sender_name and "no-reply" not in sender_name.lower() and "noreply" not in sender_name.lower():
            company = _company_from_recruiter_sender(sender, sender_name) or sender_name

        if role == GENERIC_ROLE and clean_body:
            m_body_role = (
                re.search(
                    r"(?:for|in)\s+(?:the|our)\s+(?:position|role)\s+of\s+([^.!?\n]{3,85}?)(?:\s+at\s+|\s*[.!?\n])",
                    clean_body,
                    re.IGNORECASE,
                )
                or re.search(
                    r"(?:for|in)\s+(?:the|our)\s+([^.!?\n]{3,85}?)\s+(?:position|role)\b",
                    clean_body,
                    re.IGNORECASE,
                )
                or re.search(
                    r"(?:para\s+el\s+puesto\s+de|para\s+la\s+vacante\s+de|para\s+la\s+oferta\s+de)\s+([^.!?\n]{3,85}?)(?:\s+en\s+breve|\s+en\s+|\s*[.!?\n])",
                    clean_body,
                    re.IGNORECASE,
                )
            )
            if m_body_role:
                cand_role = m_body_role.group(1).strip(" \"'*-–—:,")
                if (
                    3 <= len(cand_role) <= 85
                    and cand_role.lower() not in ("this", "that", "the", "a", "an", "open", "above", "advertised", "future")
                    and not cand_role.lower().startswith(("this ", "that ", "an ", "a ", "our ", "your ", "any "))
                ):
                    role = cand_role

    company = _clean_company_candidate(company)
    if not company:
        return None

    if any(w in full_text for w in ["candidatura", "oferta", "solicitud", "gracias por aplicar", "currículum"]):
        lang = "ES"

    status = "Applied / Pending"
    if any(k in full_text for k in REJECTION_KEYWORDS_EN + REJECTION_KEYWORDS_ES):
        status = "Rejected"
    elif any(k in full_text for k in VIEWED_KEYWORDS):
        status = "Viewed"

    return {
        "company_name": company,
        "role_title": role,
        "date_applied": date_iso[:10],
        "last_update_date": date_iso[:10],
        "source_portal": portal,
        "status": status,
        "language": lang,
    }


def _role_key(role: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (role or "").lower())


def _role_token_set(role: str, strip_qualifiers: bool = False) -> set:
    s = _ascii_lower(role)
    if strip_qualifiers:
        s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s)
        s = re.split(r"\s+[-–—|·]\s+", s, maxsplit=1)[0]
    s = re.sub(r"/a\b", "", s)
    out = set()
    for t in re.findall(r"[a-z0-9]+", s):
        t = _ROLE_SYNONYMS.get(t, t)
        if t in _ROLE_STOP_WORDS or len(t) <= 1:
            continue
        out.add(t)
    return out


def _has_track_conflict(toks_a: set, toks_b: set) -> bool:
    a_android, b_android = "android" in toks_a, "android" in toks_b
    a_ios = bool(toks_a & {"ios", "swift", "swiftui", "uikit"})
    b_ios = bool(toks_b & {"ios", "swift", "swiftui", "uikit"})
    if (a_android and not a_ios and b_ios and not b_android) or (b_android and not b_ios and a_ios and not a_android):
        return True

    a_fe = bool(toks_a & {"frontend", "front"}) and "fullstack" not in toks_a
    b_fe = bool(toks_b & {"frontend", "front"}) and "fullstack" not in toks_b
    a_be = bool(toks_a & {"backend", "back"}) and "fullstack" not in toks_a
    b_be = bool(toks_b & {"backend", "back"}) and "fullstack" not in toks_b
    if (a_fe and not a_be and b_be and not b_fe) or (b_fe and not b_be and a_be and not a_fe):
        return True

    a_pm = "product" in toks_a and bool(toks_a & {"owner", "manager"}) and not bool(toks_a & {"developer", "engineer"})
    b_pm = "product" in toks_b and bool(toks_b & {"owner", "manager"}) and not bool(toks_b & {"developer", "engineer"})
    a_eng = bool(toks_a & {"developer", "engineer"}) and not bool(toks_a & {"owner", "manager"})
    b_eng = bool(toks_b & {"developer", "engineer"}) and not bool(toks_b & {"owner", "manager"})
    if (a_pm and b_eng) or (b_pm and a_eng):
        return True
    return False


def _roles_compatible(role_a: str, role_b: str) -> bool:
    """True when two role titles describe the same position (ignoring location/work-model/parenthetical variants)."""
    if not role_a or not role_b:
        return False
    if _role_key(role_a) == _role_key(role_b):
        return True
    full_a = _role_token_set(role_a, strip_qualifiers=False)
    full_b = _role_token_set(role_b, strip_qualifiers=False)
    if not full_a or not full_b or _has_track_conflict(full_a, full_b):
        return False
    base_a = _role_token_set(role_a, strip_qualifiers=True)
    base_b = _role_token_set(role_b, strip_qualifiers=True)
    if base_a and base_b:
        if base_a == base_b:
            return True
        if len(base_a) >= 2 and base_a.issubset(full_b):
            return True
        if len(base_b) >= 2 and base_b.issubset(full_a):
            return True
    return False


def resolve_tracker_key(tracker: Dict[str, Dict], company_key: str, parsed: Dict) -> str:
    """Tracks separate applications to the same company independently by role."""
    role = parsed["role_title"]
    entries = {k: v for k, v in tracker.items() if k == company_key or k.startswith(company_key + "__")}
    if not entries:
        return company_key
    if role not in GENERIC_ROLES:
        rk = _role_key(role)
        for k, v in entries.items():
            if _role_key(v.get("role_title", "")) == rk:
                return k
        compat = [
            (v.get("date_applied", ""), k)
            for k, v in entries.items()
            if _roles_compatible(role, v.get("role_title", ""))
        ]
        if compat:
            prior_compat = [item for item in compat if item[0] <= parsed["date_applied"]]
            return max(prior_compat)[1] if prior_compat else min(compat)[1]
        for k, v in entries.items():
            if v.get("role_title", "") in GENERIC_ROLES:
                return k
        return f"{company_key}__{rk}"
    prior = [(v.get("date_applied", ""), k) for k, v in entries.items() if v.get("date_applied", "") <= parsed["date_applied"]]
    if prior:
        return max(prior)[1]
    return min((v.get("date_applied", ""), k) for k, v in entries.items())[1]


def apply_tracker_event(
    tracker: Dict[str, Dict],
    company_key: str,
    parsed: Dict,
    *,
    in_process_dates: Optional[Dict[str, str]] = None,
    ignored_dates_by_company: Optional[Dict[str, set]] = None,
    allow_in_process: bool = False,
) -> int:
    """Applies one email event onto tracker; returns number of created/status-changed entries."""
    status = parsed["status"]
    date_str = parsed["last_update_date"]
    role = parsed["role_title"]
    in_proc_map = in_process_dates or {}
    ignored_dates = (ignored_dates_by_company or {}).get(company_key, set())

    if status in ("Rejected", "Rejected*"):
        entries = {k: v for k, v in tracker.items() if k == company_key or k.startswith(company_key + "__")}
        target_keys: List[str] = []
        if entries:
            if role not in GENERIC_ROLES:
                for k, v in entries.items():
                    ex_role = v.get("role_title", "")
                    if (_roles_compatible(role, ex_role) or ex_role in GENERIC_ROLES) and v.get("date_applied", "") <= date_str:
                        target_keys.append(k)
            if not target_keys:
                target_keys = [resolve_tracker_key(tracker, company_key, parsed)]
        else:
            target_keys = [company_key]
    else:
        target_keys = [resolve_tracker_key(tracker, company_key, parsed)]

    changes = 0
    for tkey in target_keys:
        if tkey not in tracker:
            tracker[tkey] = dict(parsed)
            changes += 1
            continue

        ex = tracker[tkey]
        if parsed["date_applied"] and parsed["date_applied"] < ex.get("date_applied", "9999"):
            ex["date_applied"] = parsed["date_applied"]

        cur = ex.get("status", "")
        cur_upd = ex.get("last_update_date", "")
        is_newer_or_same = date_str >= cur_upd

        if status in ("Rejected", "Rejected*"):
            if cur == "In process":
                in_proc_floor = in_proc_map.get(tkey, "")
                has_newer_interview = bool(in_proc_floor and date_str < in_proc_floor)
                date_after_apply = date_str >= ex.get("date_applied", "")
                upd_was_ignored = cur_upd in ignored_dates
                can_reject = date_after_apply and not has_newer_interview and (
                    is_newer_or_same or upd_was_ignored or (bool(in_proc_floor) and date_str >= in_proc_floor)
                )
                if can_reject:
                    ex["status"] = status
                    ex["last_update_date"] = date_str if (upd_was_ignored and date_str < cur_upd) else max(cur_upd, date_str)
                    changes += 1
            elif cur != "Rejected*" and date_str >= ex.get("date_applied", ""):
                if cur != status:
                    ex["status"] = status
                    changes += 1
                if is_newer_or_same:
                    ex["last_update_date"] = date_str
        elif status == "In process" and allow_in_process:
            if is_newer_or_same:
                ex["last_update_date"] = date_str
            if cur in ("Applied / Pending", "Viewed") and is_newer_or_same:
                ex["status"] = "In process"
                changes += 1
        elif status == "Viewed":
            if cur == "Applied / Pending":
                ex["status"] = "Viewed"
                if is_newer_or_same:
                    ex["last_update_date"] = date_str
                changes += 1
            elif cur == "Viewed" and is_newer_or_same:
                ex["last_update_date"] = date_str
        else:
            if cur == "Applied / Pending" and is_newer_or_same:
                ex["last_update_date"] = date_str

        if role not in GENERIC_ROLES and ex.get("role_title", "") in GENERIC_ROLES:
            ex["role_title"] = role

    return changes


def _build_in_process_queries(tracker: Dict[str, Dict]) -> List[str]:
    """Builds targeted Gmail queries for companies currently 'In process' so custom-worded recruiter outcomes aren't missed."""
    terms: List[str] = []
    seen = set()
    for entry in tracker.values():
        if entry.get("status") != "In process":
            continue
        raw = (entry.get("company_name") or "").strip().replace('"', "")
        base = re.sub(r"\s+", " ", _LEGAL_SUFFIX_RE.sub("", raw)).strip(" ,.-")
        cand = base if len(base) >= 4 else raw
        if len(cand) >= 4 and cand.lower() not in seen:
            seen.add(cand.lower())
            terms.append(f'"{cand}"')
    if not terms:
        return []
    exclude = (
        "-in:sent -from:(jobalerts-noreply@linkedin.com OR jobs-listings@linkedin.com OR jobs-noreply@linkedin.com "
        "OR glassdoor.com OR joinrs.com OR getmanfred.com OR match.jobgether.com OR invitations@linkedin.com OR noreply@github.com)"
    )
    return [
        f"newer_than:{LOOKBACK_DAYS}d ({' OR '.join(terms[i : i + 8])}) {exclude}"
        for i in range(0, len(terms), 8)
    ]


def sync_inbox_to_tracker(service) -> Dict[str, Dict]:
    """Scans the configured lookback window of Gmail and updates tracker.json."""
    profile = load_profile()
    pre_seeded = get_pre_seeded_companies(profile)
    ignored_keys = get_ignored_company_keys(profile)

    tracker: Dict[str, Dict] = load_json_safe(TRACKER_FILE, {})
    if not isinstance(tracker, dict):
        tracker = {}

    for k, v in pre_seeded.items():
        tracker[k] = v

    if service is None:
        atomic_write_json(TRACKER_FILE, tracker, backup=True)
        print(f"[Sync Skipped] Gmail not connected. {len(tracker)} pre-seeded/existing entries loaded.")
        return tracker

    msg_cache = _load_gmail_msg_cache()
    seen_msg_ids = set()
    fetched_new = 0
    cache_hits = 0
    collected_events: List[Tuple[str, str, Dict]] = []
    ignored_dates_by_company: Dict[str, set] = {}

    queries = list(GMAIL_SYNC_QUERIES) + _build_in_process_queries(tracker)

    for query in queries:
        page_token = None
        for _ in range(2):
            req = service.users().messages().list(
                userId="me",
                q=query,
                maxResults=100,
                pageToken=page_token,
            )
            results = _execute_with_backoff(req)
            messages = results.get("messages", [])

            for msg_meta in messages:
                msg_id = msg_meta["id"]
                if msg_id in seen_msg_ids:
                    continue
                seen_msg_ids.add(msg_id)

                cached_msg = msg_cache.get(msg_id)
                if cached_msg is not None:
                    cache_hits += 1
                    subject = cached_msg.get("subject", "")
                    sender = cached_msg.get("sender", "")
                    date_iso = cached_msg.get("date_iso", "")
                    snippet = cached_msg.get("snippet", "")
                    body = cached_msg.get("body", "")
                else:
                    msg = _execute_with_backoff(
                        service.users().messages().get(userId="me", id=msg_id, format="full")
                    )
                    headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
                    subject = headers.get("subject", "")
                    sender = headers.get("from", "")
                    internal_ts = int(msg.get("internalDate", "0")) / 1000.0
                    date_iso = datetime.datetime.fromtimestamp(internal_ts, tz=datetime.timezone.utc).isoformat()
                    snippet = msg.get("snippet", "")
                    body = extract_body_text(msg.get("payload", {}))[:3000]
                    msg_cache[msg_id] = {
                        "ts": internal_ts,
                        "subject": subject,
                        "sender": sender,
                        "date_iso": date_iso,
                        "snippet": snippet,
                        "body": body,
                    }
                    fetched_new += 1
                    if fetched_new % 40 == 0:
                        _save_gmail_msg_cache(msg_cache)
                    time.sleep(0.08)

                if is_gdpr_or_retention_email(subject, snippet, body):
                    hint = normalize_company_key(_extract_email_company_hint(subject, sender))
                    if hint and date_iso:
                        ignored_dates_by_company.setdefault(hint, set()).add(date_iso[:10])
                    continue

                parsed = parse_application_email(subject, sender, snippet, body, date_iso)
                if not parsed:
                    continue

                key = normalize_company_key(parsed["company_name"])
                if not key or key in pre_seeded or key in ignored_keys:
                    continue

                collected_events.append((date_iso, key, parsed))

            page_token = results.get("nextPageToken")
            if not page_token:
                break

    # Apply events chronologically (oldest -> newest) so later updates never get shadowed by newest-first Gmail order
    collected_events.sort(key=lambda item: item[0])
    for _, key, parsed in collected_events:
        apply_tracker_event(
            tracker,
            key,
            parsed,
            ignored_dates_by_company=ignored_dates_by_company,
            allow_in_process=False,
        )

    global _LOCAL_MSG_INDEX
    _save_gmail_msg_cache(msg_cache)
    _LOCAL_MSG_INDEX = list(msg_cache.values())
    _GMAIL_COMPANY_CHECK_CACHE.clear()

    if (profile.get("features") or {}).get("ai_review", True) and (profile.get("features") or {}).get("ai_gmail", False):
        try:
            from ai_review import review_gmail_messages_with_ai
            review_gmail_messages_with_ai(
                msg_cache,
                tracker,
                normalize_company_key,
                resolve_tracker_key,
                set(pre_seeded.keys()),
                ignored_keys,
                apply_event_fn=apply_tracker_event,
                is_gdpr_fn=is_gdpr_or_retention_email,
                ignored_dates_by_company=ignored_dates_by_company,
            )
        except Exception as e:
            print(f"[AI Gmail] skipped due to error: {e}")

    atomic_write_json(TRACKER_FILE, tracker, backup=True)
    print(f"[Sync Complete] {len(tracker)} companies tracked in {TRACKER_FILE.name} (Gmail API fetched {fetched_new} new msgs, {cache_hits} cached)")
    return tracker


# =====================================================================
# MODULE 2 & 3: ANTI-AGGREGATOR VERIFICATION & GMAIL LIVE DOUBLE-CHECK
# =====================================================================

_GMAIL_COMPANY_CHECK_CACHE: Dict[str, bool] = {}
_LOCAL_MSG_INDEX: Optional[List[Dict]] = None
_SKIP_GMAIL_CHECK_KEYS = {
    "freelancermapb2b", "ticjobemployer", "landingjobspartner", "unknown",
}
_IGNORED_CHECK_SENDERS = (
    "jobalerts-noreply@linkedin.com", "jobs-listings@linkedin.com",
    "match.jobgether.com", "glassdoor.com", "getmanfred.com", "googleplay-noreply@google.com",
)
_IGNORED_CHECK_SUBJECTS = (
    "job alert", "alerta de empleo", "nuevas ofertas", "jobs for you",
    "new jobs similar to", "similar to", "recommended", "order receipt",
)


def _header_matches_company(subj: str, sender: str, clean_name: str, norm_key: str) -> bool:
    subj_low = (subj or "").lower()
    sender_low = (sender or "").lower()
    if any(s in sender_low for s in _IGNORED_CHECK_SENDERS) or "newsletter" in sender_low:
        return False
    if any(s in subj_low for s in _IGNORED_CHECK_SUBJECTS):
        return False
    word_re = re.compile(rf"(?:^|[\s\[\(\-\|:,/@]){re.escape(clean_name.lower())}(?:$|[\s\]\)\-\|:,/\.!])", re.IGNORECASE)
    sender_name = sender.split("<")[0].strip().strip('"')
    sender_norm = normalize_company_key(sender_name)
    email_addr = sender_low.split("<")[-1].rstrip(">")
    email_domain = email_addr.split("@")[-1] if "@" in email_addr else ""
    in_subject = bool(word_re.search(subj))
    in_sender_name = bool(
        sender_norm
        and (sender_norm == norm_key or (len(norm_key) >= 6 and sender_norm.startswith(norm_key)))
    )
    is_non_company_dom = bool(
        email_domain
        and (
            email_domain in _NON_COMPANY_EMAIL_DOMAINS
            or any(email_domain.endswith("." + d) for d in _NON_COMPANY_EMAIL_DOMAINS)
        )
    )
    in_sender_domain = False
    if email_domain and not is_non_company_dom and len(norm_key) >= 4:
        dom_parts = email_domain.split(".")
        dom_root = dom_parts[-3] if len(dom_parts) >= 3 and dom_parts[-2] in ("co", "com", "org", "net") else (dom_parts[-2] if len(dom_parts) >= 2 else dom_parts[0])
        dom_root_norm = re.sub(r"[^a-z0-9]", "", dom_root)
        in_sender_domain = bool(
            dom_root_norm == norm_key
            or (len(norm_key) >= 6 and dom_root_norm.startswith(norm_key))
        )
    return in_subject or in_sender_name or in_sender_domain


def live_gmail_company_check(service, company_name: str) -> bool:
    """Checks if there is any recent application email for `company_name` (uses local cache first)."""
    global _LOCAL_MSG_INDEX
    clean_name = company_name.replace('"', "").strip()
    norm_key = normalize_company_key(clean_name)
    if not norm_key or len(norm_key) < 3 or norm_key in _SKIP_GMAIL_CHECK_KEYS:
        return False
    if norm_key in _GMAIL_COMPANY_CHECK_CACHE:
        return _GMAIL_COMPANY_CHECK_CACHE[norm_key]

    if _LOCAL_MSG_INDEX is None and GMAIL_MSG_CACHE_FILE.exists():
        _LOCAL_MSG_INDEX = list(_load_gmail_msg_cache().values())

    if _LOCAL_MSG_INDEX:
        matched = any(
            _header_matches_company(m.get("subject", ""), m.get("sender", ""), clean_name, norm_key)
            for m in _LOCAL_MSG_INDEX
        )
        _GMAIL_COMPANY_CHECK_CACHE[norm_key] = matched
        return matched

    if service is None:
        return False

    query = (
        f'newer_than:{LOOKBACK_DAYS}d "{clean_name}" '
        f'("application was sent" OR "your application to" OR "your application for" OR "thank you for applying" '
        f'OR "application received" OR "update on your application" OR "your application was viewed" '
        f'OR "tu candidatura" OR "tu solicitud" OR "proceso de selección" OR "gracias por aplicar") '
        f'-from:(jobalerts-noreply@linkedin.com OR jobs-listings@linkedin.com OR match.jobgether.com OR glassdoor.com OR getmanfred.com OR googleplay-noreply@google.com) '
        f'-subject:("job alert" OR "alerta de empleo" OR "nuevas ofertas" OR "jobs for you" OR "new jobs similar to" OR "order receipt")'
    )
    res = _execute_with_backoff(service.users().messages().list(userId="me", q=query, maxResults=3))
    matched = False
    for m in res.get("messages", [])[:3]:
        meta = _execute_with_backoff(
            service.users().messages().get(
                userId="me", id=m["id"], format="metadata", metadataHeaders=["From", "Subject"]
            )
        )
        hdrs = {h["name"].lower(): h["value"] for h in meta.get("payload", {}).get("headers", [])}
        if _header_matches_company(hdrs.get("subject", ""), hdrs.get("from", ""), clean_name, norm_key):
            matched = True
            break

    _GMAIL_COMPANY_CHECK_CACHE[norm_key] = matched
    return matched


_VERIFIED_PAGE_META: Dict[str, Dict[str, str]] = {}


def get_verified_page_meta(url: str) -> Dict[str, str]:
    """Returns extra JSON-LD metadata (such as hiringOrganization name) captured by `_verify_page`."""
    return _VERIFIED_PAGE_META.get(url) or {}


def _extract_json_ld_company(json_ld_items: list) -> str:
    for item in json_ld_items:
        if not isinstance(item, dict):
            continue
        org = item.get("hiringOrganization")
        if isinstance(org, dict):
            name = (org.get("name") or "").strip()
            if name:
                return name
        elif isinstance(org, str) and org.strip():
            return org.strip()
    return ""


def _extract_json_ld_salary(json_ld_items: list) -> str:
    for item in json_ld_items:
        if not isinstance(item, dict):
            continue
        bs = item.get("baseSalary")
        if not isinstance(bs, dict):
            continue
        cur = (bs.get("currency") or "").strip()
        val = bs.get("value")
        if isinstance(val, dict):
            raw_v = val.get("value")
            if isinstance(raw_v, str) and raw_v.strip():
                return raw_v.strip()
            lo, hi = val.get("minValue"), val.get("maxValue")
            if lo and hi and lo != hi:
                return f"{cur}{lo} - {cur}{hi}".strip()
            if hi or lo:
                return f"{cur}{hi or lo}".strip()
        elif isinstance(val, (str, int, float)) and str(val).strip():
            return f"{cur}{val}".strip()
    return ""


def _extract_job_description(soup: BeautifulSoup, json_ld_items: list) -> str:
    """Extracts plain-text job description from JSON-LD or common job board selectors."""
    sal_prefix = _extract_json_ld_salary(json_ld_items)
    body = ""
    for item in json_ld_items:
        if isinstance(item, dict) and item.get("description"):
            first_pass = BeautifulSoup(str(item["description"]), "html.parser").get_text(separator="\n", strip=True)
            raw = BeautifulSoup(first_pass, "html.parser").get_text(separator="\n", strip=True)
            if len(raw) > 40:
                body = raw
                break

    if not body:
        for sel in (
            ".show-more-less-html__markup",
            ".description__text",
            "[data-testid='job-description']",
            "main",
            "article",
        ):
            node = soup.select_one(sel)
            if node:
                text = node.get_text(separator="\n", strip=True)
                if len(text) > 80:
                    body = text[:6000]
                    break

    if sal_prefix and sal_prefix.lower() not in body.lower():
        return f"Salary: {sal_prefix}\n{body}"[:6000]
    return body


def _iter_json_ld(data):
    """Yields JSON-LD objects, flattening lists and @graph containers."""
    if isinstance(data, list):
        for d in data:
            yield from _iter_json_ld(d)
    elif isinstance(data, dict):
        yield data
        if isinstance(data.get("@graph"), list):
            yield from _iter_json_ld(data["@graph"])


_CLOUDFLARE_CHALLENGE_MARKERS = (
    "just a moment",
    "cf-browser-verification",
    "/cdn-cgi/challenge-platform",
    "attention required! | cloudflare",
    "verify you are human",
    "checking your browser before accessing",
)


def _is_bot_challenge_page(final_url: str, status: Optional[int], html: str, description: str) -> bool:
    """Detects Cloudflare or similar anti-bot challenge interstitials (never bypasses them)."""
    u_low = (final_url or "").lower()
    if "__cf_chl" in u_low or "/cdn-cgi/challenge" in u_low:
        return True
    h_head = (html or "")[:12000].lower()
    has_marker = any(m in h_head for m in _CLOUDFLARE_CHALLENGE_MARKERS)
    if has_marker and not description:
        return True
    if status in (403, 429, 503) and (not description or has_marker):
        return True
    return False


def _verify_page(page, url: str, max_age_days: int = 7) -> Tuple[bool, Optional[str], str, str]:
    """Returns (ok, date_or_status, final_url, description).
    A status starting with "Error:" is a transient failure (timeout/network) and must not be cached as a verdict;
    "Gone:" means the posting no longer exists (HTTP 404/410);
    "Blocked:" means the target site served a bot-protection / Cloudflare challenge."""
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=20000)
        final_url = page.url
        status = resp.status if resp is not None else None
        if status in (404, 410):
            return False, f"Gone: HTTP {status}", final_url, ""

        if any(agg in final_url.lower() for agg in AGGREGATOR_DOMAINS):
            return False, None, final_url, ""

        try:
            html = page.content()
        except Exception as e_content:
            if "navigating" not in str(e_content).lower():
                raise
            try:
                page.wait_for_load_state("load", timeout=5000)
            except Exception:
                pass
            final_url = page.url
            if any(agg in final_url.lower() for agg in AGGREGATOR_DOMAINS):
                return False, None, final_url, ""
            html = page.content()
        soup = BeautifulSoup(html, "html.parser")

        json_ld_items = []
        date_posted_result = None
        is_valid_date = True

        for script in soup.find_all("script", type="application/ld+json"):
            try:
                items = list(_iter_json_ld(json.loads(script.string or "{}")))
                json_ld_items.extend(items)
                for item in items:
                    if "datePosted" in item and date_posted_result is None:
                        date_str = str(item["datePosted"])[:10]
                        posted_dt = datetime.date.fromisoformat(date_str)
                        posted_age = (datetime.date.today() - posted_dt).days
                        is_valid_date = posted_age <= max_age_days
                        date_posted_result = date_str
            except (ValueError, TypeError, AttributeError):
                continue

        description = _extract_job_description(soup, json_ld_items)
        if _is_bot_challenge_page(final_url, status, html, description):
            return False, "Blocked: bot protection", final_url, ""

        ld_company = _extract_json_ld_company(json_ld_items)
        if ld_company:
            meta_entry = {"company": ld_company}
            _VERIFIED_PAGE_META[url] = meta_entry
            _VERIFIED_PAGE_META[final_url] = meta_entry

        if date_posted_result is not None:
            return is_valid_date, date_posted_result, final_url, description

        return True, "Unverified (Check ATS)", final_url, description
    except Exception as e:
        detail = str(e).splitlines()[0].strip()[:120] if str(e) else ""
        msg = f"{type(e).__name__}: {detail}" if detail else type(e).__name__
        return False, f"Error: {msg}", url, ""


def verify_job_posting_with_playwright(url: str, max_age_days: int = 7, page=None) -> Tuple[bool, Optional[str], str, str]:
    """Uses headless Chromium to resolve redirects, inspect JSON-LD datePosted, and reject spam aggregators."""
    if page is not None:
        return _verify_page(page, url, max_age_days=max_age_days)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        own_page = browser.new_page()
        own_page.set_default_timeout(15000)
        own_page.set_default_navigation_timeout(20000)
        try:
            return _verify_page(own_page, url, max_age_days=max_age_days)
        finally:
            browser.close()


# =====================================================================
# MODULE 4: DAILY MARKDOWN REPORT & DATA.JS GENERATOR
# =====================================================================

def generate_daily_report(
    tracker: Dict[str, Dict],
    verified_jobs: List[Dict],
    local_jobs: Optional[List[Dict]] = None,
):
    """Writes the daily Markdown report with Verified Jobs, optional Local City offers, and Tracker summary."""
    today_str = datetime.date.today().isoformat()
    eligible_jobs = [j for j in verified_jobs if not j.get("ai_ineligible")]
    ineligible_count = len(verified_jobs) - len(eligible_jobs)
    lines = [
        f"# Daily Job Scout Report — {today_str}",
        "",
        "## 1. Verified New & Unapplied Opportunities",
        "",
    ]

    if not eligible_jobs:
        lines.append("*No genuinely new, unapplied postings passed verification today.*")
    else:
        for job in eligible_jobs:
            is_fl = job.get("is_freelance", False)
            score_val = job.get("score_display") or (f"{job.get('match_score', 0.0):.1f}*" if is_fl else f"{job.get('match_score', 'N/A')}")
            cat_val = job.get("category", "Other")
            fl_tag = " [⚠️ FREELANCE - DISQUALIFIED]" if is_fl else ""
            countries = job.get("countries") or [{"code": "?", "name": "Unknown", "flag": "🏳️?"}]
            flags_str = " ".join(c.get("flag", "🏳️?") for c in countries)
            countries_str = ", ".join(f"{c.get('flag', '🏳️?')} {c.get('name', 'Unknown')}" for c in countries)
            lines.extend([
                f"### {flags_str} {job['company']} — {job['title']} ({job['language']}) — ⭐ {score_val}/10 [{cat_val}]{fl_tag}",
                f"- **Match Rating:** {score_val}/10 ({cat_val}){fl_tag}",
                f"- **Country / Team Location:** {countries_str}",
                f"- **Location / Model:** {job['location']}",
                f"- **Original Date Posted:** {job['date_posted']}",
                f"- **Salary:** {job.get('salary', 'Not listed')}",
                f"- **Direct Link:** [{job['final_url']}]({job['final_url']})",
                f"- **Fit Summary:** {job.get('fit_summary', 'Matches target stack and location criteria.')}",
                "",
            ])

    if ineligible_count:
        lines.extend([
            f"*({ineligible_count} AI-flagged ineligible offer(s) hidden from this list — toggle \"Hide AI-ineligible\" in `index.html` to inspect them.)*",
            "",
        ])

    eligible_local = [j for j in (local_jobs or []) if not j.get("ai_ineligible")]
    if eligible_local:
        lines.extend([
            "---",
            "",
            f"## 1b. Local City Opportunities ({len(eligible_local)})",
            "",
        ])
        for job in eligible_local:
            score_val = job.get("score_display") or f"{job.get('match_score', 'N/A')}"
            lines.extend([
                f"- **{job.get('company', '?')} — {job.get('title', '')}** ({job.get('language', 'EN')}) — ⭐ {score_val}/10 | {job.get('location', '')} | [{job.get('final_url') or job.get('url')}]({job.get('final_url') or job.get('url')})",
            ])
        lines.append("")

    lines.extend([
        "---",
        "",
        f"## 2. {LOOKBACK_DAYS}-Day Application Tracker Summary ({len(tracker)} Companies)",
        "",
        "| Company | Role | Applied | Last Update | Status | Lang |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ])

    def _md(v) -> str:
        return str(v).replace("|", "\\|").replace("\n", " ")

    sorted_entries = sorted(
        tracker.values(),
        key=lambda x: x.get("last_update_date", ""),
        reverse=True,
    )
    for entry in sorted_entries:
        lines.append(
            f"| **{_md(entry.get('company_name', '?'))}** | {_md(entry.get('role_title', ''))} | "
            f"{entry.get('date_applied', '')} | {entry.get('last_update_date', '')} | "
            f"`{entry.get('status', '')}` | {entry.get('language', 'EN')} |"
        )

    atomic_write_text(DAILY_REPORT_FILE, "\n".join(lines))
    print(f"[Report Generated] Saved to {DAILY_REPORT_FILE.name}")


def _job_dedup_keys(job: Dict) -> Tuple[str, str]:
    return (
        normalize_company_key(job.get("company", "")),
        re.sub(r"\s+", " ", (job.get("title") or "").lower()).strip(),
    )


def _load_previous_payload() -> Dict:
    """Parses the existing data.js (if any) so a failed flow can keep its previous tab."""
    try:
        text = DATA_JS_FILE.read_text(encoding="utf-8-sig")
        start, end = text.index("{"), text.rindex("}")
        data = json.loads(text[start:end + 1])
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_data_js(
    tracker: Dict[str, Dict],
    verified_jobs: List[Dict],
    local_jobs: Optional[List[Dict]] = None,
    parttime_jobs: Optional[List[Dict]] = None,
):
    """Writes data.js so the static index.html works from file:// without a server."""
    now_iso = datetime.datetime.now().isoformat(timespec="seconds")
    profile = load_profile()
    payload = {
        "generated_at": now_iso,
        "config": get_dashboard_config(profile),
        "tracker": list(tracker.values()),
        "jobs": verified_jobs,
        "local_jobs": local_jobs or [],
        "local_generated_at": now_iso if local_jobs is not None else None,
        "parttime_jobs": parttime_jobs or [],
        "parttime_generated_at": now_iso if parttime_jobs is not None else None,
    }
    atomic_write_text(
        DATA_JS_FILE,
        "window.JOB_SCOUT_DATA = " + json.dumps(payload, indent=2, ensure_ascii=False) + ";\n",
    )
    print(f"[Data Exported] {DATA_JS_FILE.name} (open index.html)")


if __name__ == "__main__":
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    from search_jobs import search_jobs
    from verify_jobs import verify_jobs

    profile = load_profile()
    features = profile.get("features") or {}
    city = ((profile.get("location") or {}).get("city") or "").strip()

    print("Starting Job Scout...")
    gmail_service = None
    if features.get("gmail_sync", True):
        print("[Step 1/5] Authenticating with Gmail...")
        gmail_service = get_gmail_service(required=False)
    else:
        print("[Step 1/5] Gmail sync disabled in profile.json (skipping).")

    print(f"[Step 2/5] Syncing last {LOOKBACK_DAYS} days of Gmail into tracker..." if gmail_service is not None
          else "[Step 2/5] Loading tracker (no Gmail connection)...")
    current_tracker = sync_inbox_to_tracker(gmail_service)

    print("[Step 3/5] Searching job sources (LinkedIn, ATS boards, remote feeds)...")
    searched = search_jobs()
    alerts = []
    if gmail_service is not None:
        print("[Step 3/5] Reading job-alert emails from Gmail...")
        alerts = extract_jobs_from_gmail_alerts(gmail_service)
    candidates = searched + alerts
    print(f"[Step 3/5] Done: {len(searched)} from search + {len(alerts)} from alerts = {len(candidates)} candidates")

    print("[Step 4/5] Verifying candidates (dedup, dates, tags, level, scoring)...")
    verified = verify_jobs(candidates, current_tracker, gmail_service)

    previous = _load_previous_payload()
    local_results = None
    if features.get("local_city_tab", False) and city:
        print(f"[Step 4b/5] Local City flow ({city})...")
        try:
            from local_jobs import run_local
            local_results = run_local(current_tracker, gmail_service)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"[Local] FAILED, keeping the previous Local tab: {e}")
            local_results = previous.get("local_jobs") or None
        if local_results is not None:
            main_keys = {_job_dedup_keys(j) for j in verified}
            main_urls = {normalize_url(j.get("final_url") or j.get("url") or "") for j in verified}
            local_results = [
                j for j in local_results
                if _job_dedup_keys(j) not in main_keys
                and normalize_url(j.get("final_url") or j.get("url") or "") not in main_urls
            ]
            print(f"[Local] {len(local_results)} offers for the {city} tab (jobs already in the main tab removed)")

    parttime_results = None
    if features.get("parttime_tab", False) and city:
        print(f"[Step 4c/5] Optional Part-Time local flow ({city})...")
        try:
            from parttime_jobs import run_parttime
            parttime_results = run_parttime(current_tracker)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"[PartTime] FAILED, keeping the previous Part-Time tab: {e}")
            parttime_results = previous.get("parttime_jobs") or None
        print(f"[PartTime] {len(parttime_results or [])} offers for the Part-Time tab")

    print("[Step 5/5] Writing dashboard data and daily report...")
    write_data_js(current_tracker, verified, local_results, parttime_results)
    generate_daily_report(current_tracker, verified_jobs=verified, local_jobs=local_results)
    print(f"[Done] {len(verified)} verified offers. Open index.html to browse.")
