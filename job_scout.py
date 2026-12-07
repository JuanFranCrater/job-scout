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
    f'newer_than:{LOOKBACK_DAYS}d ("application was sent to" OR "your application was viewed by" OR "your application to" OR "your application for" OR "application for a position at")',
    f'newer_than:{LOOKBACK_DAYS}d ("thank you for applying" OR "application received" OR "thank you for your interest in" OR "update on your application")',
    f'newer_than:{LOOKBACK_DAYS}d ("tu candidatura" OR "gracias por aplicar" OR "CV ha sido correctamente registrado")',
    f'newer_than:{LOOKBACK_DAYS}d ("tu solicitud" OR "proceso de selección" OR "completa la solicitud para")',
    f'newer_than:{LOOKBACK_DAYS}d from:(jobs-noreply@linkedin.com OR no-reply@ashbyhq.com OR greenhouse-mail.io OR teamtailor-mail.com OR smartrecruiters.com OR match.jobgether.com OR lever.co OR workablemail.com)',
]

REJECTION_KEYWORDS_EN = [
    "not moving forward",
    "won't be moving forward",
    "will not be moving forward",
    "unfortunately, we",
    "unfortunately we",
    "not to move forward",
    "other candidates",
    "decided to pursue other",
    "not been selected",
]

REJECTION_KEYWORDS_ES = [
    "no continuar con tu candidatura",
    "no ha sido seleccionada",
    "descartar tu candidatura",
    "lamentablemente no",
    "lamentamos informarte",
    "otros candidatos que se ajustan",
    "no seguir adelante",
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


def fetch_linkedin_job_meta(job_id: str) -> Optional[Dict]:
    """Company, real location and description of a LinkedIn job via the public guest endpoint."""
    if job_id in _LI_META_CACHE:
        return _LI_META_CACHE[job_id]
    meta = None
    try:
        r = requests.get(
            f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}",
            headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"},
            timeout=15,
        )
        if r.status_code == 200:
            s = BeautifulSoup(r.text, "html.parser")
            org = s.select_one(".topcard__org-name-link")
            loc = s.select_one(".topcard__flavor--bullet")
            desc = s.select_one(".show-more-less-html__markup")
            meta = {
                "company": org.get_text(strip=True) if org else "",
                "location": loc.get_text(strip=True) if loc else "",
                "description": desc.get_text(" ", strip=True)[:4000] if desc else "",
            }
    except Exception:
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
        f'(from:(jobalerts-noreply@linkedin.com OR jobs-listings@linkedin.com OR infojobs.net OR glassdoor.com OR getmanfred.com OR tecnoempleo.com OR jobfluent.com) '
        f'OR subject:("job alert" OR "alerta de empleo" OR "nuevas ofertas" OR "jobs for you"))'
    )
    found: Dict[str, Dict] = {}
    try:
        res = _execute_with_backoff(service.users().messages().list(userId="me", q=query, maxResults=30))
        for msg_meta in res.get("messages", []):
            msg = _execute_with_backoff(service.users().messages().get(userId="me", id=msg_meta["id"], format="full"))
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
                elif (
                    any(d in href for d in ("getmanfred.com/ofertas-empleo/", "greenhouse.io", "ashbyhq.com", "lever.co", "teamtailor.com", "jobfluent.com/jobs/"))
                    or ("tecnoempleo.com/" in href and ("/oferta-trabajo/" in href or "-rf-" in href))
                ):
                    url = href.split("?")[0]
                    if "tecnoempleo.com/" in href:
                        source = "Tecnoempleo"
                    elif "jobfluent.com/" in href:
                        source = "JobFluent"
                    else:
                        source = "Job Alert"
                else:
                    continue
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


def parse_application_email(subject: str, sender: str, snippet: str, body: str, date_iso: str) -> Optional[Dict]:
    """Parses EN/ES job application emails to extract company_name, role_title, status, portal, language."""
    full_text = f"{subject} {snippet} {body}".lower()
    company = None
    role = GENERIC_ROLE
    portal = "Direct / ATS"
    lang = "EN"

    if "linkedin.com" in sender.lower():
        portal = "LinkedIn"
        m_sent = re.search(r"application was sent to\s+(.+)$", subject, re.IGNORECASE)
        m_to = re.search(r"application to\s+(.+?)\s+at\s+(.+)$", subject, re.IGNORECASE)
        m_viewed = re.search(r"application was viewed by\s+(.+)$", subject, re.IGNORECASE)

        if m_to:
            role, company = m_to.group(1).strip(), m_to.group(2).strip()
        elif m_sent:
            company = m_sent.group(1).strip()
            m_body_role = re.search(
                r"application was sent to\s+" + re.escape(company) + r"\s+(.{3,120}?)\s+" + re.escape(company) + r"\s",
                body, re.IGNORECASE | re.DOTALL,
            )
            if m_body_role:
                role = " ".join(m_body_role.group(1).split())
        elif m_viewed:
            company = m_viewed.group(1).strip()

    elif "teamtailor" in sender.lower():
        portal = "Teamtailor"
        lang = "ES"
        m_comp = re.search(r"@([a-zA-Z0-9\-]+)\.teamtailor", sender)
        if m_comp:
            company = m_comp.group(1).replace("-", " ").title()
        m_role = re.search(r"solicitud para\s+(.+)$", subject, re.IGNORECASE)
        if m_role:
            role = m_role.group(1).strip()

    else:
        m_apply = re.search(
            r"(?:applying to|interest in|update on your application to|application for a position at|application at|interés en|interes en)\s+\[?([A-Za-z0-9\s\.\-&]+?)\]?(?:$|[\!\|\?,;])",
            subject,
            re.IGNORECASE,
        )
        m_hi = re.search(r"Hi from\s+([A-Za-z0-9\s]+?)!", subject, re.IGNORECASE)
        if m_apply:
            company = m_apply.group(1).split("||")[0].strip(" []-–—")
        elif m_hi:
            company = m_hi.group(1).strip()
        else:
            sender_name = sender.split("<")[0].strip().strip('"')
            if sender_name and "no-reply" not in sender_name.lower() and "noreply" not in sender_name.lower():
                company = sender_name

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


def resolve_tracker_key(tracker: Dict[str, Dict], company_key: str, parsed: Dict) -> str:
    """Tracks separate applications to the same company independently by role."""
    role = parsed["role_title"]
    entries = {k: v for k, v in tracker.items() if k == company_key or k.startswith(company_key + "__")}
    if not entries:
        return company_key
    if role != GENERIC_ROLE:
        rk = _role_key(role)
        for k, v in entries.items():
            if _role_key(v.get("role_title", "")) == rk:
                return k
        for k, v in entries.items():
            if v.get("role_title") == GENERIC_ROLE:
                return k
        return f"{company_key}__{rk}"
    prior = [(v["date_applied"], k) for k, v in entries.items() if v["date_applied"] <= parsed["date_applied"]]
    if prior:
        return max(prior)[1]
    return min((v["date_applied"], k) for k, v in entries.items())[1]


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

    for query in GMAIL_SYNC_QUERIES:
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

                parsed = parse_application_email(subject, sender, snippet, body, date_iso)
                if not parsed:
                    continue

                key = normalize_company_key(parsed["company_name"])
                if not key or key in pre_seeded or key in ignored_keys:
                    continue

                key = resolve_tracker_key(tracker, key, parsed)
                if key not in tracker:
                    tracker[key] = parsed
                else:
                    existing = tracker[key]
                    if parsed["date_applied"] < existing["date_applied"]:
                        existing["date_applied"] = parsed["date_applied"]
                    if parsed["last_update_date"] >= existing["last_update_date"]:
                        existing["last_update_date"] = parsed["last_update_date"]
                    if parsed["status"] == "Rejected" and (
                        existing["status"] != "In process" or parsed["last_update_date"] >= existing["last_update_date"]
                    ):
                        existing["status"] = "Rejected"
                    elif parsed["status"] == "Viewed" and not existing["status"].startswith(("Rejected", "In process")):
                        existing["status"] = "Viewed"
                    if parsed["role_title"] != GENERIC_ROLE:
                        existing["role_title"] = parsed["role_title"]

            page_token = results.get("nextPageToken")
            if not page_token:
                break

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
    in_sender_name = bool(sender_norm and (sender_norm == norm_key or sender_norm.startswith(norm_key)))
    in_sender_domain = bool(len(norm_key) >= 4 and norm_key in email_domain.replace("-", ""))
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


def _extract_job_description(soup: BeautifulSoup, json_ld_items: list) -> str:
    """Extracts plain-text job description from JSON-LD or common job board selectors."""
    for item in json_ld_items:
        if isinstance(item, dict) and item.get("description"):
            first_pass = BeautifulSoup(str(item["description"]), "html.parser").get_text(separator="\n", strip=True)
            raw = BeautifulSoup(first_pass, "html.parser").get_text(separator="\n", strip=True)
            if len(raw) > 40:
                return raw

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
                return text[:4000]
    return ""


def _iter_json_ld(data):
    """Yields JSON-LD objects, flattening lists and @graph containers."""
    if isinstance(data, list):
        for d in data:
            yield from _iter_json_ld(d)
    elif isinstance(data, dict):
        yield data
        if isinstance(data.get("@graph"), list):
            yield from _iter_json_ld(data["@graph"])


def _verify_page(page, url: str, max_age_days: int = 7) -> Tuple[bool, Optional[str], str, str]:
    """Returns (ok, date_or_status, final_url, description).
    A status starting with "Error:" is a transient failure (timeout/network) and must not be cached as a verdict;
    "Gone:" means the posting no longer exists (HTTP 404/410)."""
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=20000)
        final_url = page.url
        if resp is not None and resp.status in (404, 410):
            return False, f"Gone: HTTP {resp.status}", final_url, ""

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

        if date_posted_result is not None:
            return is_valid_date, date_posted_result, final_url, description

        return True, "Unverified (Check ATS)", final_url, description
    except Exception as e:
        return False, f"Error: {type(e).__name__}", url, ""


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

def generate_daily_report(tracker: Dict[str, Dict], verified_jobs: List[Dict]):
    """Writes the daily Markdown report with both Tracker summary and Verified Jobs."""
    today_str = datetime.date.today().isoformat()
    lines = [
        f"# Daily Job Scout Report — {today_str}",
        "",
        "## 1. Verified New & Unapplied Opportunities",
        "",
    ]

    if not verified_jobs:
        lines.append("*No genuinely new, unapplied postings passed verification today.*")
    else:
        for job in verified_jobs:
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
    generate_daily_report(current_tracker, verified_jobs=verified)
    print(f"[Done] {len(verified)} verified offers. Open index.html to browse.")
