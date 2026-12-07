#!/usr/bin/env python3
"""
ai_review.py — Zero-Cost Guarded Gemini Free-Tier Verifier for Job Scout.

Verifies two things that regex/keywords miss:
  1. Job postings: true work model (eligible remote vs local city vs restricted to another
     country/city), hidden freelance/B2B, required language blockers, and holistic fit
     score against your `profile.json` + CV.
  2. Gmail application emails: exact company, role, and nuanced status (Applied / Pending,
     Viewed, In process [interview invite], Rejected, Rejected* [waitlist / another
     candidate offered], or Ignore [newsletter/promo/receipt]).

STRICT ZERO-COST GUARDRAILS (will NEVER spend money):
  - Intended ONLY for a Google AI Studio Free-Tier API key on a project with NO billing
    account attached (https://aistudio.google.com/apikey).
  - Enforces a free-tier-only model whitelist (refuses paid-only models).
  - Hard daily local cap (MAX_DAILY_REQUESTS = 18/day in ai_usage.json) + polite RPM
    spacing (6.5s between calls).
  - Immediately halts all AI calls for the rest of the run on ANY HTTP 429 / 403 /
    RESOURCE_EXHAUSTED / billing error and falls back cleanly to rule-based results.
  - Persistent local cache (ai_cache.json): every job URL and email ID is analyzed at
    most ONCE, and items are batched (12 jobs or 15 emails per request).

Standalone usage (re-reviews existing data.js without re-scraping):
    python ai_review.py
"""

import datetime
import json
import os
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests

from config import ROOT, get_candidate_profile_text, load_profile

ENV_FILE = ROOT / ".env"
AI_CACHE_FILE = ROOT / "ai_cache.json"
AI_USAGE_FILE = ROOT / "ai_usage.json"

# Strict free-tier-only model whitelist (Google AI Studio free tier)
FREE_TIER_MODELS = (
    "gemini-flash-lite-latest",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-flash-latest",
    "gemini-3.5-flash",
)
DEFAULT_MODEL = "gemini-flash-lite-latest"

# Hard local guardrails (never exceeded even if free tier allows more)
MAX_DAILY_REQUESTS = 18
MIN_SECONDS_BETWEEN_CALLS = 6.5
JOB_BATCH_SIZE = 12
EMAIL_BATCH_SIZE = 15

_LAST_CALL_TS = 0.0
_HALTED_REASON: Optional[str] = None


def _load_env_file():
    """Loads KEY=VALUE lines from local .env without overriding existing environment variables."""
    if not ENV_FILE.exists():
        return
    try:
        for raw in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except Exception:
        pass


def get_api_config() -> Tuple[Optional[str], str]:
    """Returns (api_key, model) or (None, model) if disabled or misconfigured."""
    _load_env_file()
    if os.environ.get("JOB_SCOUT_DISABLE_AI", "").lower() in ("1", "true", "yes"):
        return None, DEFAULT_MODEL
    key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        return None, DEFAULT_MODEL
    model = (os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL).strip()
    if model not in FREE_TIER_MODELS:
        print(
            f"[AI Guardrail] Model '{model}' is NOT in the free-tier whitelist {FREE_TIER_MODELS}. "
            f"Refusing to proceed to guarantee $0 cost."
        )
        return None, DEFAULT_MODEL
    return key, model


def _load_usage() -> Dict:
    today = datetime.date.today().isoformat()
    if AI_USAGE_FILE.exists():
        try:
            data = json.loads(AI_USAGE_FILE.read_text(encoding="utf-8"))
            if data.get("date") == today:
                return data
        except Exception:
            pass
    return {"date": today, "requests": 0}


def _save_usage(usage: Dict):
    try:
        AI_USAGE_FILE.write_text(json.dumps(usage, indent=2), encoding="utf-8")
    except Exception:
        pass


def remaining_daily_budget() -> int:
    usage = _load_usage()
    return max(0, MAX_DAILY_REQUESTS - int(usage.get("requests", 0)))


def _load_cache() -> Dict[str, Dict]:
    if not AI_CACHE_FILE.exists():
        return {"jobs": {}, "emails": {}}
    try:
        data = json.loads(AI_CACHE_FILE.read_text(encoding="utf-8"))
        cutoff = (datetime.date.today() - datetime.timedelta(days=45)).isoformat()
        jobs = {k: v for k, v in (data.get("jobs") or {}).items() if isinstance(v, dict) and v.get("cached_at", "") >= cutoff}
        emails = {k: v for k, v in (data.get("emails") or {}).items() if isinstance(v, dict) and v.get("cached_at", "") >= cutoff}
        return {"jobs": jobs, "emails": emails}
    except Exception:
        return {"jobs": {}, "emails": {}}


def _save_cache(cache: Dict[str, Dict]):
    try:
        AI_CACHE_FILE.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        print(f"[AI Cache] warning: {e}")


def _call_gemini_json(prompt: str, api_key: str, model: str) -> Optional[object]:
    """Calls Gemini Free Tier REST API expecting JSON. Immediately halts on any quota/billing error."""
    global _LAST_CALL_TS, _HALTED_REASON
    if _HALTED_REASON:
        return None

    usage = _load_usage()
    if usage["requests"] >= MAX_DAILY_REQUESTS:
        _HALTED_REASON = f"Local free-tier daily cap reached ({usage['requests']}/{MAX_DAILY_REQUESTS} requests today)"
        print(f"[AI Guardrail] {_HALTED_REASON}. Stopping AI calls for today (rule-based results kept).")
        return None

    elapsed = time.time() - _LAST_CALL_TS
    if _LAST_CALL_TS > 0 and elapsed < MIN_SECONDS_BETWEEN_CALLS:
        time.sleep(MIN_SECONDS_BETWEEN_CALLS - elapsed)

    models_to_try = [model] + [m for m in FREE_TIER_MODELS if m != model]
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    for try_model in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{try_model}:generateContent"
        try:
            _LAST_CALL_TS = time.time()
            r = requests.post(url, params={"key": api_key}, json=payload, timeout=45)
        except requests.RequestException as e:
            print(f"[AI] Network error: {e}. Skipping batch.")
            return None

        if r.status_code == 404:
            continue

        usage["requests"] += 1
        _save_usage(usage)

        if r.status_code in (401, 403, 429):
            body_low = r.text.lower()
            if r.status_code == 429 or any(k in body_low for k in ("quota", "resource_exhausted", "billing", "rate", "limit")):
                _HALTED_REASON = f"Free-tier quota/limit reached (HTTP {r.status_code})"
            else:
                _HALTED_REASON = f"API key rejected or permission error (HTTP {r.status_code})"
            print(f"[AI Guardrail] {_HALTED_REASON}. Halting AI calls immediately — zero cost guaranteed.")
            return None

        if r.status_code != 200:
            print(f"[AI] Unexpected HTTP {r.status_code}: {r.text[:180]}. Skipping batch.")
            return None

        try:
            data = r.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
            return json.loads(text)
        except Exception as e:
            print(f"[AI] JSON parse error: {e}. Skipping batch.")
            return None

    _HALTED_REASON = "No whitelisted free-tier Gemini model responded"
    print(f"[AI Guardrail] {_HALTED_REASON}.")
    return None


# =====================================================================
# 1. JOB POST AI VERIFIER
# =====================================================================

_VALID_WORK_MODELS = {
    "remote_eligible",
    "local_city_ok",
    "remote_other_region",
    "hybrid_outside_city",
    "onsite_outside_city",
    "unclear",
}


def _apply_job_ai_verdict(job: Dict, verdict: Dict, allow_freelance: bool = False):
    """Applies a cached or freshly generated AI verdict onto a job dict."""
    wm = verdict.get("work_model", "unclear")
    if wm not in _VALID_WORK_MODELS:
        wm = "unclear"
    is_fl = bool(verdict.get("is_freelance", False))
    lang_ok = verdict.get("language_ok", True) is not False
    ai_summary = (verdict.get("ai_summary") or "").strip()
    try:
        ai_score = float(verdict.get("ai_score"))
        ai_score = round(max(0.0, min(10.0, ai_score)), 1)
    except Exception:
        ai_score = None

    job["ai_verified"] = True
    job["ai_work_model"] = wm
    job["ai_language_ok"] = lang_ok
    if ai_summary:
        job["ai_summary"] = ai_summary

    ineligible = wm in ("remote_other_region", "hybrid_outside_city", "onsite_outside_city")
    job["ai_ineligible"] = ineligible or (not lang_ok)

    if is_fl and not allow_freelance:
        job["is_freelance"] = True
        job["match_score"] = 0.0
        job["score_display"] = "0.0*"
        job["needs_check"] = False
        job["fit_summary"] = f"⚠️ DISQUALIFIED (AI detected Freelance/B2B): {ai_summary or job.get('fit_summary', '')}"
        return

    base_score = float(job.get("match_score", 5.0))
    if ai_score is not None:
        new_score = round(0.65 * ai_score + 0.35 * base_score, 1)
    else:
        new_score = base_score

    if wm in ("remote_eligible", "local_city_ok"):
        job["needs_check"] = False
    elif wm == "unclear":
        job["needs_check"] = True
    elif ineligible:
        job["needs_check"] = False
        new_score = min(new_score, 2.5)

    if not lang_ok:
        new_score = min(new_score, 2.8)

    new_score = round(max(0.0, min(10.0, new_score)), 1)
    job["match_score"] = new_score
    job["score_display"] = f"{new_score:.1f}*" if job.get("needs_check") else f"{new_score:.1f}"
    if ai_summary:
        old_fit = job.get("fit_summary", "")
        if not old_fit.startswith("🤖 AI:"):
            job["fit_summary"] = f"🤖 AI: {ai_summary} | {old_fit}" if old_fit else f"🤖 AI: {ai_summary}"


def build_job_review_prompt(items_payload: List[Dict], profile: Optional[Dict] = None) -> str:
    """Builds the dynamic Gemini verification prompt from profile.json + CV."""
    p = profile or load_profile()
    cand_text = get_candidate_profile_text(p)
    return (
        f"{cand_text}\n\n"
        "Analyze each job posting below and return a JSON array of objects, one per input id, with EXACT keys:\n"
        '- "id": integer matching input id\n'
        '- "work_model": one of:\n'
        '    "remote_eligible" (100% remote and eligible from the candidate\'s allowed remote regions)\n'
        '    "local_city_ok" (Hybrid or On-site allowed by candidate rules in their target city)\n'
        '    "remote_other_region" (Remote restricted to a country/region the candidate cannot work from)\n'
        '    "hybrid_outside_city" (Hybrid in a city/town the candidate does not accept)\n'
        '    "onsite_outside_city" (On-site in a city/town the candidate does not accept, or on-site when candidate only wants remote)\n'
        '    "unclear" (work model or region eligibility is genuinely ambiguous)\n'
        '- "is_freelance": boolean (true ONLY if freelance/autónomo/B2B contractor/C2C/1099)\n'
        '- "language_ok": boolean (false if the role requires fluency in a language the candidate does NOT speak)\n'
        '- "ai_score": number 0.0 to 10.0 representing true fit for the candidate (be strict: <=2.5 if ineligible location or wrong language, '
        '7.5-9.5 for strong matches eligible under their rules)\n'
        '- "ai_summary": concise 1-sentence verdict (max 140 chars) highlighting work-model truth, stack fit, and any blocker.\n\n'
        f"JOBS:\n{json.dumps(items_payload, ensure_ascii=False)}"
    )


def review_jobs_with_ai(jobs: List[Dict], max_batches: int = 8) -> int:
    """Enriches verified jobs with free-tier Gemini AI checks (location eligibility, language, freelance, fit)."""
    global _HALTED_REASON
    profile = load_profile()
    allow_freelance = bool((profile.get("work_model") or {}).get("allow_freelance", False))
    cache = _load_cache()
    today_iso = datetime.date.today().isoformat()

    uncached: List[Dict] = []
    applied_cached = 0
    for j in jobs:
        url = j.get("final_url") or j.get("url") or ""
        if not url:
            continue
        cached = cache["jobs"].get(url)
        if cached:
            _apply_job_ai_verdict(j, cached, allow_freelance=allow_freelance)
            applied_cached += 1
        elif (allow_freelance or not j.get("is_freelance")) and float(j.get("match_score", 0)) >= 5.0 and j.get("description"):
            uncached.append(j)

    api_key, model = get_api_config()
    if not api_key:
        if not _HALTED_REASON and uncached:
            print(
                f"[AI Review] No GEMINI_API_KEY in env/.env — skipped ({applied_cached} cached verdicts applied). "
                "See docs/GEMINI_API_TUTORIAL.md to enable free-tier AI verification."
            )
        return applied_cached

    if not uncached:
        print(f"[AI Review] All eligible jobs already cached ({applied_cached} AI verdicts applied, 0 API calls).")
        return applied_cached

    uncached.sort(key=lambda x: (float(x.get("match_score", 0)), str(x.get("date_posted", ""))), reverse=True)
    budget = min(max_batches, remaining_daily_budget())
    if budget <= 0:
        print(f"[AI Guardrail] Daily free cap reached (0 calls left today). Applied {applied_cached} cached verdicts.")
        return applied_cached

    reviewed_new = 0
    for b_idx in range(budget):
        batch = uncached[b_idx * JOB_BATCH_SIZE : (b_idx + 1) * JOB_BATCH_SIZE]
        if not batch or _HALTED_REASON:
            break

        items_payload = []
        for idx, j in enumerate(batch):
            items_payload.append({
                "id": idx,
                "company": j.get("company", ""),
                "title": j.get("title", ""),
                "location": j.get("location", ""),
                "source": j.get("source", ""),
                "description": (j.get("description") or "")[:1600],
            })

        prompt = build_job_review_prompt(items_payload, profile)

        print(f"[AI Review] Reviewing job batch {b_idx + 1}/{min(budget, (len(uncached) + JOB_BATCH_SIZE - 1) // JOB_BATCH_SIZE)} ({len(batch)} jobs, model={model})...")
        result = _call_gemini_json(prompt, api_key, model)
        if not isinstance(result, list):
            continue

        by_id = {int(item["id"]): item for item in result if isinstance(item, dict) and "id" in item}
        for idx, j in enumerate(batch):
            verdict = by_id.get(idx)
            if not verdict:
                continue
            verdict["cached_at"] = today_iso
            url = j.get("final_url") or j.get("url") or ""
            if url:
                cache["jobs"][url] = verdict
            _apply_job_ai_verdict(j, verdict, allow_freelance=allow_freelance)
            reviewed_new += 1
        _save_cache(cache)

    jobs.sort(
        key=lambda j: (
            allow_freelance or not j.get("is_freelance", False),
            not j.get("ai_ineligible", False),
            float(j.get("match_score", 0)),
        ),
        reverse=True,
    )
    print(f"[AI Review] Done: {reviewed_new} newly reviewed + {applied_cached} cached (daily calls left: {remaining_daily_budget()}/{MAX_DAILY_REQUESTS})")
    return reviewed_new + applied_cached


# =====================================================================
# 2. GMAIL APPLICATION EMAIL AI CLASSIFIER
# =====================================================================

_VALID_EMAIL_STATUSES = {"Applied / Pending", "Viewed", "In process", "Rejected", "Rejected*", "Ignore"}


def review_gmail_messages_with_ai(
    msg_cache: Dict[str, Dict],
    tracker: Dict[str, Dict],
    normalize_company_key_fn,
    resolve_tracker_key_fn,
    pre_seeded_keys: set,
    ignored_keys: set,
    max_batches: int = 3,
    recent_days: int = 30,
) -> int:
    """Classifies recent uncached Gmail messages using free-tier Gemini."""
    global _HALTED_REASON
    profile = load_profile()
    cand_name = ((profile.get("candidate") or {}).get("name") or "the candidate").strip()
    cache = _load_cache()
    today_iso = datetime.date.today().isoformat()
    cutoff_ts = time.time() - recent_days * 86400

    candidates: List[Tuple[str, Dict]] = []
    for mid, m in msg_cache.items():
        if not isinstance(m, dict) or m.get("ts", 0) < cutoff_ts:
            continue
        if mid not in cache["emails"]:
            candidates.append((mid, m))

    candidates.sort(key=lambda x: x[1].get("ts", 0), reverse=True)

    api_key, model = get_api_config()
    newly_classified = 0
    if api_key and candidates and not _HALTED_REASON:
        budget = min(max_batches, remaining_daily_budget())
        for b_idx in range(budget):
            batch = candidates[b_idx * EMAIL_BATCH_SIZE : (b_idx + 1) * EMAIL_BATCH_SIZE]
            if not batch or _HALTED_REASON:
                break

            items_payload = []
            for idx, (mid, m) in enumerate(batch):
                items_payload.append({
                    "id": idx,
                    "date": (m.get("date_iso") or "")[:10],
                    "from": (m.get("sender") or "")[:160],
                    "subject": (m.get("subject") or "")[:200],
                    "text": (m.get("body") or m.get("snippet") or "")[:900],
                })

            prompt = (
                f"You classify job-application emails for a job seeker ({cand_name}).\n"
                "Return a JSON array with one object per input id, EXACT keys:\n"
                '- "id": integer matching input id\n'
                '- "company_name": real hiring company name (empty string if not a job application email)\n'
                '- "role_title": job title if mentioned, else "Target Role"\n'
                '- "status": one of:\n'
                '    "Ignore" (newsletters, job alerts/recommendations, receipts, promos, unrelated emails)\n'
                '    "Applied / Pending" (application received/confirmation)\n'
                '    "Viewed" (application/CV viewed by recruiter)\n'
                '    "In process" (interview invite, technical test, recruiter scheduling a call)\n'
                '    "Rejected" (explicit or polite rejection / not moving forward / position closed)\n'
                '    "Rejected*" (likely out: offering to another candidate, waitlisted, on hold)\n'
                '- "reason": short 6-12 word reason.\n\n'
                f"EMAILS:\n{json.dumps(items_payload, ensure_ascii=False)}"
            )

            print(f"[AI Gmail] Classifying email batch {b_idx + 1}/{min(budget, (len(candidates) + EMAIL_BATCH_SIZE - 1) // EMAIL_BATCH_SIZE)} ({len(batch)} emails)...")
            result = _call_gemini_json(prompt, api_key, model)
            if not isinstance(result, list):
                continue

            by_id = {int(item["id"]): item for item in result if isinstance(item, dict) and "id" in item}
            for idx, (mid, m) in enumerate(batch):
                verdict = by_id.get(idx)
                if not verdict:
                    continue
                verdict["cached_at"] = today_iso
                verdict["date"] = (m.get("date_iso") or "")[:10]
                cache["emails"][mid] = verdict
                newly_classified += 1
            _save_cache(cache)

    updates = 0
    ordered = sorted(
        [(mid, v) for mid, v in cache["emails"].items() if mid in msg_cache],
        key=lambda x: x[1].get("date", ""),
    )
    for mid, v in ordered:
        status = v.get("status", "Ignore")
        if status not in _VALID_EMAIL_STATUSES or status == "Ignore":
            continue
        comp = (v.get("company_name") or "").strip()
        if not comp:
            continue
        key = normalize_company_key_fn(comp)
        if not key or key in pre_seeded_keys or key in ignored_keys:
            continue

        date_str = v.get("date") or (msg_cache[mid].get("date_iso") or "")[:10]
        role = (v.get("role_title") or "Target Role").strip() or "Target Role"
        parsed = {
            "company_name": comp,
            "role_title": role,
            "date_applied": date_str,
            "last_update_date": date_str,
            "source_portal": "AI Gmail Sync",
            "status": status,
            "language": "ES" if any(w in (msg_cache[mid].get("subject", "") + " " + msg_cache[mid].get("snippet", "")).lower() for w in ("candidatura", "solicitud", "proceso", "gracias por")) else "EN",
        }
        tkey = resolve_tracker_key_fn(tracker, key, parsed)
        if tkey not in tracker:
            tracker[tkey] = parsed
            updates += 1
        else:
            ex = tracker[tkey]
            if date_str and date_str < ex.get("date_applied", "9999"):
                ex["date_applied"] = date_str
            is_newer_or_same = date_str >= ex.get("last_update_date", "")
            if is_newer_or_same:
                ex["last_update_date"] = date_str
            cur = ex.get("status", "")
            if status in ("Rejected", "Rejected*") and is_newer_or_same and cur != "Rejected*":
                ex["status"] = status
                updates += 1
            elif status == "In process" and cur in ("Applied / Pending", "Viewed") and is_newer_or_same:
                ex["status"] = "In process"
                updates += 1
            elif status == "Viewed" and cur == "Applied / Pending":
                ex["status"] = "Viewed"
                updates += 1
            if role != "Target Role" and ex.get("role_title") == "Target Role":
                ex["role_title"] = role

    if newly_classified or updates:
        print(f"[AI Gmail] Classified {newly_classified} new emails; applied {updates} tracker refinements.")
    return newly_classified


if __name__ == "__main__":
    from job_scout import (
        DATA_JS_FILE,
        IGNORED_COMPANY_KEYS,
        PRE_SEEDED_COMPANIES,
        TRACKER_FILE,
        _load_gmail_msg_cache,
        generate_daily_report,
        normalize_company_key,
        resolve_tracker_key,
    )

    api_key, model = get_api_config()
    print(f"[AI Review] Model={model} | Daily free budget remaining={remaining_daily_budget()}/{MAX_DAILY_REQUESTS}")
    if not api_key:
        print("[AI Review] Set GEMINI_API_KEY in .env (from Google AI Studio Free Tier, NO billing attached) to run.")
        raise SystemExit(0)

    if TRACKER_FILE.exists():
        tracker = json.loads(TRACKER_FILE.read_text(encoding="utf-8"))
        msg_cache = _load_gmail_msg_cache()
        if msg_cache:
            review_gmail_messages_with_ai(
                msg_cache, tracker, normalize_company_key, resolve_tracker_key,
                set(PRE_SEEDED_COMPANIES.keys()), IGNORED_COMPANY_KEYS,
            )
            TRACKER_FILE.write_text(json.dumps(tracker, indent=2, ensure_ascii=False), encoding="utf-8")
    else:
        tracker = {}

    if DATA_JS_FILE.exists():
        raw = DATA_JS_FILE.read_text(encoding="utf-8")
        m = re.match(r"window\.JOB_SCOUT_DATA = (.*);\s*$", raw, re.S)
        if m:
            data = json.loads(m.group(1))
            review_jobs_with_ai(data.get("jobs", []))
            review_jobs_with_ai(data.get("local_jobs", []), max_batches=2)
            if tracker:
                data["tracker"] = list(tracker.values())
            DATA_JS_FILE.write_text(
                "window.JOB_SCOUT_DATA = " + json.dumps(data, indent=2, ensure_ascii=False) + ";\n",
                encoding="utf-8",
            )
            generate_daily_report(tracker, data.get("jobs", []))
            print("[AI Review] Updated data.js and daily_jobs.md.")
