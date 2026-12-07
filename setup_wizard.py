#!/usr/bin/env python3
"""Interactive setup wizard for Job Scout.

Ingests the user's CV (.pdf, .txt, .md), captures location and work-model preferences
(remote / hybrid / on-site / freelance), optionally extracts target roles & skills with
your Free-Tier Gemini key, and generates `profile.json` + `ANTIGRAVITY.local.md` (both gitignored).

Usage:
    python setup_wizard.py          # interactive setup
    python setup_wizard.py --check  # verify credentials, .env, Playwright, and profile.json
"""

import argparse
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional

from config import ROOT, PROFILE_FILE, extract_cv_text
from utils import atomic_write_json, atomic_write_text

CV_DIR = ROOT / "cv"
LOCAL_COMPANIES_FILE = ROOT / "local_companies.json"
LOCAL_COMPANIES_EXAMPLE = ROOT / "local_companies.example.json"
ANTIGRAVITY_FILE = ROOT / "ANTIGRAVITY.local.md"  # the tracked ANTIGRAVITY.md stays a generic template


def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        ans = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        return default
    return ans if ans else default


def _ask_bool(prompt: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    ans = _ask(f"{prompt} ({hint})", "").lower()
    if not ans:
        return default
    return ans in ("y", "yes", "s", "si", "sí", "1", "true")


def _ask_list(prompt: str, default: List[str]) -> List[str]:
    default_str = ", ".join(default)
    raw = _ask(f"{prompt} (comma-separated)", default_str)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _default_remote_regions(country: str) -> List[str]:
    c = (country or "").strip()
    cl = c.lower()
    if cl in ("spain", "españa", "espana"):
        return ["Spain", "European Union", "EMEA", "Worldwide"]
    if cl in ("united states", "usa", "us"):
        return ["United States", "North America", "Worldwide"]
    if cl in ("united kingdom", "uk"):
        return ["United Kingdom", "Europe", "Worldwide"]
    if cl in ("germany", "deutschland", "france", "netherlands", "portugal", "italy", "poland", "ireland", "sweden"):
        return [c, "European Union", "EMEA", "Worldwide"]
    if cl in ("canada",):
        return ["Canada", "North America", "Worldwide"]
    return [c, "Worldwide"] if c else ["Worldwide"]


def _guess_country_code(country: str) -> str:
    mapping = {
        "spain": "ES", "españa": "ES", "espana": "ES",
        "united states": "US", "usa": "US", "us": "US",
        "united kingdom": "GB", "uk": "GB",
        "germany": "DE", "deutschland": "DE",
        "france": "FR", "netherlands": "NL", "portugal": "PT",
        "italy": "IT", "poland": "PL", "ireland": "IE",
        "sweden": "SE", "switzerland": "CH", "canada": "CA",
        "mexico": "MX", "méxico": "MX", "argentina": "AR", "brazil": "BR",
        "australia": "AU", "india": "IN",
    }
    return mapping.get((country or "").strip().lower(), "US")


def _build_linkedin_queries(tier1: List[str], tier2: List[str], tier3: List[str], languages: List[str]) -> Dict[str, List[str]]:
    def _chunk_or(items: List[str], size: int = 4) -> List[str]:
        out = []
        for i in range(0, len(items), size):
            chunk = [f'"{x}"' for x in items[i : i + size] if x]
            if chunk:
                out.append(" OR ".join(chunk))
        return out

    en_queries = _chunk_or(tier1) + _chunk_or(tier2) + _chunk_or(tier3)
    result: Dict[str, List[str]] = {"EN": en_queries or ['"Software Engineer"']}
    if any(l.lower() in ("spanish", "español", "espanol", "es") for l in languages):
        result["ES"] = _chunk_or(tier1[:4])
    return result


def _try_ai_cv_extraction(cv_text: str) -> Optional[Dict]:
    """Optionally uses the user's Free-Tier Gemini API key (if already in .env) to pre-fill CV fields."""
    if not cv_text:
        return None
    try:
        from ai_review import _call_gemini_json, get_api_config
        api_key, model = get_api_config()
    except Exception:
        return None

    if not api_key:
        return None

    if not _ask_bool(
        f"Free-tier Gemini API key detected ({model}). Auto-extract roles, skills & summary from your CV?",
        default=True,
    ):
        return None

    prompt = (
        "Extract structured job-search profile data from the CV below. Return ONLY valid JSON with EXACT keys:\n"
        '- "name": candidate full name (string)\n'
        '- "cv_summary": concise 4-6 sentence professional summary of experience, stack, and achievements\n'
        '- "languages": list of spoken human languages (e.g. ["English", "Spanish"])\n'
        '- "former_employers": list of past company names (strings, max 6)\n'
        '- "primary_category": one of ["Android", "iOS", "Cross-platform", "AI", "Backend", "Frontend", "Full-stack", "QA", "DevOps", "Product", "Data", "Solutions", "GameDev"]\n'
        '- "primary_category_keywords": list of 4-8 lowercase keywords identifying primary_category in job titles\n'
        '- "tier1": list of 4-6 best-fit target job titles (English)\n'
        '- "tier2": list of 2-4 adjacent/AI/builder job titles (English)\n'
        '- "tier3": list of 2-4 stretch/bridge job titles (English)\n'
        '- "core_skills": list of 6-12 lowercase core technical skills\n'
        '- "bonus_skills": list of 4-8 lowercase secondary/bonus skills\n\n'
        f"CV TEXT:\n{cv_text[:5000]}"
    )
    print("[Wizard] Analyzing CV with Gemini Free Tier (1 request)...")
    res = _call_gemini_json(prompt, api_key, model)
    return res if isinstance(res, dict) else None


def _write_antigravity_md(profile: Dict):
    """Generates a personalized ANTIGRAVITY.local.md context file from profile.json."""
    cand = profile["candidate"]
    loc = profile["location"]
    wm = profile["work_model"]
    targ = profile["targeting"]

    models = []
    if wm.get("remote"):
        models.append(f"**100% Remote** (eligible from {', '.join(loc.get('remote_regions') or ['Worldwide'])})")
    if wm.get("hybrid"):
        models.append(f"**Hybrid** in {loc.get('city') or loc.get('country')}")
    if wm.get("onsite"):
        models.append(f"**On-site** in {loc.get('city') or loc.get('country')}")

    roles = targ["target_roles"]
    employers = cand.get("former_employers") or []
    emp_lines = "\n".join(
        f"  - `{e['company_name']}` -> `{e.get('status', 'Skip (Former Employer)')}`"
        for e in employers
        if isinstance(e, dict) and e.get("company_name")
    ) or "  - *(None configured yet)*"

    md = f"""# ANTIGRAVITY.md — Job Scout Candidate Context

> Generated automatically from `profile.json` by `setup_wizard.py`. Edit `profile.json` as the single source of truth (or ask your AI assistant to update both).

## 1. Candidate Profile
- **Name:** {cand.get('name', 'Your Name')}
- **Location:** {', '.join(filter(None, [loc.get('city'), loc.get('country')])) or 'Not specified'}
- **Languages:** {', '.join(cand.get('languages') or ['English'])}
- **CV File:** `{cand.get('cv_path') or 'Not set'}`

### Summary
{cand.get('cv_summary') or 'Add a summary of your experience and value proposition in profile.json.'}

### Skills
- **Core:** {', '.join(targ.get('core_skills') or [])}
- **Bonus:** {', '.join(targ.get('bonus_skills') or [])}

---

## 2. Target Roles
- **Primary Category:** `{targ.get('primary_category', 'Software Engineering')}`
- **Tier 1 (Core):** {', '.join(roles.get('tier1') or [])}
- **Tier 2 (Adjacent / AI):** {', '.join(roles.get('tier2') or [])}
- **Tier 3 (Stretch / Bridge):** {', '.join(roles.get('tier3') or [])}

---

## 3. Filtering Rules
- **Allowed Work Models:** {' | '.join(models) or '100% Remote'}
- **Blocked Nearby Towns (for non-remote):** {', '.join(loc.get('blocked_nearby_towns') or []) or 'None'}
- **Freelance / B2B Contractor Roles:** {'Allowed' if wm.get('allow_freelance') else 'Disqualified (Permanent employee only)'}
- **Minimum Salary Floor:** {f"{targ['min_salary']} {targ.get('currency', '')}" if targ.get('min_salary') else 'Disabled'}
- **Permanent Skip List (Former Employers):**
{emp_lines}
"""
    atomic_write_text(ANTIGRAVITY_FILE, md)


def run_check():
    """Prints setup readiness checklist without modifying files."""
    print("\n=== Job Scout Readiness Check ===")
    checks = [
        ("profile.json", PROFILE_FILE.exists(), "Run `python setup_wizard.py` or copy `profile.example.json` -> `profile.json`"),
        ("credentials.json (Gmail API)", (ROOT / "credentials.json").exists(), "Optional — see docs/GMAIL_API_TUTORIAL.md"),
        (".env (Gemini Free-Tier API)", (ROOT / ".env").exists(), "Optional — copy `.env.example` -> `.env` (see docs/GEMINI_API_TUTORIAL.md)"),
        ("local_companies.json", LOCAL_COMPANIES_FILE.exists(), "Optional — copy `local_companies.example.json` -> `local_companies.json`"),
    ]
    for label, ok, hint in checks:
        icon = "OK " if ok else "MISSING"
        print(f"  [{icon:7}] {label}" + ("" if ok else f"\n            -> {hint}"))

    # Check GEMINI_API_KEY value
    try:
        from ai_review import get_api_config
        key, model = get_api_config()
        print(f"  [{'OK ' if key else 'INFO':7}] Gemini AI Review: {'Enabled (' + model + ')' if key else 'Disabled (no GEMINI_API_KEY in .env)'}")
    except Exception as e:
        print(f"  [WARN   ] Gemini AI Review check failed: {e}")

    # Check Playwright Chromium
    try:
        import playwright  # noqa: F401
        print("  [OK     ] Playwright installed (run `playwright install chromium` if first time)")
    except ImportError:
        print("  [MISSING] Playwright not installed -> run `pip install -r requirements.txt && playwright install chromium`")
    print()


def main():
    parser = argparse.ArgumentParser(description="Job Scout interactive setup wizard")
    parser.add_argument("--check", action="store_true", help="Check current setup readiness without changing files")
    args = parser.parse_args()

    if args.check:
        run_check()
        return

    print("============================================================")
    print("  Job Scout — Interactive Onboarding Wizard")
    print("============================================================")
    print("This wizard creates your local `profile.json` (gitignored)\n"
          "from your CV, location, and work-model preferences.\n")

    CV_DIR.mkdir(exist_ok=True)
    cv_candidates = [p for p in CV_DIR.iterdir() if p.is_file() and p.name != ".gitkeep" and p.suffix.lower() in (".pdf", ".txt", ".md", ".html")]
    default_cv = str(cv_candidates[0].relative_to(ROOT)) if cv_candidates else ""

    print("--- Step 1/5: Your CV ---")
    cv_input = _ask("Path to your CV file (.pdf, .txt, .md) — leave empty to skip", default_cv)
    cv_rel_path = ""
    cv_text = ""
    if cv_input:
        src = Path(cv_input).expanduser()
        if not src.is_absolute():
            src = ROOT / src
        if src.exists() and src.is_file():
            # Copy into cv/ if located outside the project
            if CV_DIR not in src.resolve().parents:
                if _ask_bool(f"Copy '{src.name}' into ./cv/ (gitignored)?", default=True):
                    dest = CV_DIR / src.name
                    shutil.copy2(src, dest)
                    src = dest
            try:
                cv_rel_path = str(src.resolve().relative_to(ROOT.resolve())).replace("\\", "/")
            except ValueError:
                cv_rel_path = str(src)
            cv_text = extract_cv_text(cv_rel_path)
            print(f"[CV] Loaded {len(cv_text)} characters from {cv_rel_path}")
        else:
            print(f"[CV] File not found at '{src}'. Continuing without CV file (you can set cv_path later).")

    ai_data = _try_ai_cv_extraction(cv_text) or {}

    print("\n--- Step 2/5: Candidate Identity ---")
    name = _ask("Your full name", ai_data.get("name", ""))
    languages = _ask_list("Languages you can work in", ai_data.get("languages") or ["English"])
    cv_summary = _ask(
        "Short professional summary (1-3 sentences; press Enter to keep extracted)",
        (ai_data.get("cv_summary") or (cv_text[:500].replace("\n", " ") if cv_text else "")),
    )
    former_names = _ask_list("Former employers to always skip", ai_data.get("former_employers") or [])
    former_employers = [
        {
            "company_name": comp,
            "role_title": "Former Employer",
            "date_applied": "2020-01-01",
            "last_update_date": "2025-01-01",
            "status": "Skip (Former Employer)",
            "language": "EN",
        }
        for comp in former_names
    ]

    print("\n--- Step 3/5: Location & Work Model ---")
    country = _ask("Country you live / have work authorization in", "Spain")
    want_remote = _ask_bool("Do you want 100% Remote jobs?", default=True)
    want_hybrid = _ask_bool("Do you want Hybrid jobs?", default=True)
    want_onsite = _ask_bool("Do you want On-site jobs?", default=False)
    if not (want_remote or want_hybrid or want_onsite):
        print("[Note] At least one work model is needed — enabling Remote.")
        want_remote = True

    remote_regions = _ask_list("Allowed remote regions/countries", _default_remote_regions(country)) if want_remote else []
    city = _ask("Your primary city (needed for Hybrid/On-site or local tab; leave blank for remote-only)", "")
    extra_cities = _ask_list("Additional target cities, if any (optional)", []) if city else []
    city_aliases = _ask_list(f"Allowed neighborhoods / aliases for {city}", [city]) if city else []
    blocked_towns = _ask_list("Nearby towns to EXCLUDE for Hybrid/On-site (optional)", []) if city and (want_hybrid or want_onsite) else []
    allow_freelance = _ask_bool("Include Freelance / B2B contractor roles? (No = permanent employee only)", default=False)

    print("\n--- Step 4/5: Target Roles & Skills ---")
    primary_category = _ask(
        "Primary field category (e.g. Android, iOS, Backend, Frontend, Full-stack, AI, Data, DevOps, QA, Product)",
        ai_data.get("primary_category", "Backend"),
    )
    primary_keywords = _ask_list(
        "Keywords identifying your primary category in titles",
        ai_data.get("primary_category_keywords") or [primary_category.lower()],
    )
    tier1 = _ask_list("Tier 1 target job titles (best fit)", ai_data.get("tier1") or [f"Senior {primary_category} Engineer"])
    tier2 = _ask_list("Tier 2 target job titles (adjacent / AI)", ai_data.get("tier2") or ["AI Product Engineer"])
    tier3 = _ask_list("Tier 3 target job titles (stretch / bridge)", ai_data.get("tier3") or [])
    core_skills = _ask_list("Core technical skills", ai_data.get("core_skills") or [primary_category.lower()])
    bonus_skills = _ask_list("Bonus / secondary skills", ai_data.get("bonus_skills") or ["ci/cd", "ai"])

    min_sal_raw = _ask("Minimum annual salary floor (number only, or leave blank to disable)", "")
    min_salary = int(min_sal_raw) if min_sal_raw.isdigit() else None
    default_curr = "EUR" if _guess_country_code(country) in ("ES", "DE", "FR", "NL", "PT", "IT", "IE") else ("GBP" if _guess_country_code(country) == "GB" else "USD")
    currency = _ask("Salary currency", default_curr)

    print("\n--- Step 5/5: Integrations & Tabs ---")
    enable_gmail = _ask_bool("Enable 60-day Gmail inbox sync? (requires credentials.json — skips cleanly if missing)", default=True)
    enable_local = _ask_bool(f"Enable dedicated Local City tab for {city}?", default=bool(city and (want_hybrid or want_onsite))) if city else False
    enable_parttime = _ask_bool("Enable optional Local Part-Time / bridge jobs tab?", default=False) if city else False
    enable_spain = country.strip().lower() in ("spain", "españa", "espana")

    profile = {
        "candidate": {
            "name": name or "Candidate",
            "cv_path": cv_rel_path,
            "cv_summary": cv_summary,
            "languages": languages or ["English"],
            "former_employers": former_employers,
        },
        "location": {
            "country": country,
            "country_code": _guess_country_code(country),
            "city": city,
            "extra_cities": extra_cities,
            "city_aliases": city_aliases,
            "blocked_nearby_towns": blocked_towns,
            "remote_regions": remote_regions,
        },
        "work_model": {
            "remote": want_remote,
            "hybrid": want_hybrid,
            "onsite": want_onsite,
            "hybrid_onsite_city_only": bool(city),
            "allow_freelance": allow_freelance,
        },
        "targeting": {
            "primary_category": primary_category,
            "primary_category_keywords": [k.lower() for k in primary_keywords],
            "target_roles": {"tier1": tier1, "tier2": tier2, "tier3": tier3},
            "linkedin_queries": _build_linkedin_queries(tier1, tier2, tier3, languages),
            "core_skills": [s.lower() for s in core_skills],
            "bonus_skills": [s.lower() for s in bonus_skills],
            "reject_title_keywords": [
                "intern", "internship", "prácticas", "practicas", "becario",
                "marketing manager", "sales manager", "sales representative",
                "counsel", "lawyer", "attorney", "talent community", "partnerships", "rater",
            ],
            "exclude_senior_generic_product": False,
            "include_all_tech_fields": False,
            "min_salary": min_salary,
            "currency": currency,
        },
        "gmail": {
            "lookback_days": 60,
            "extra_ignored_company_keys": [],
        },
        "features": {
            "gmail_sync": enable_gmail,
            "ai_review": True,
            "local_city_tab": enable_local,
            "parttime_tab": enable_parttime,
            "spain_boards": enable_spain,
        },
    }

    atomic_write_json(PROFILE_FILE, profile, backup=True)
    _write_antigravity_md(profile)
    if enable_local and not LOCAL_COMPANIES_FILE.exists() and LOCAL_COMPANIES_EXAMPLE.exists():
        shutil.copy2(LOCAL_COMPANIES_EXAMPLE, LOCAL_COMPANIES_FILE)

    print(f"\n[Saved] Wrote {PROFILE_FILE.name} and updated {ANTIGRAVITY_FILE.name}.")
    run_check()
    print("Next step: run `python job_scout.py` (or double-click `run.bat` / `./run.sh`) and open `index.html`!")


if __name__ == "__main__":
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    main()
