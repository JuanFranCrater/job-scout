# 🤖 AI_SETUP_GUIDE.md — Master Onboarding Playbook for AI Assistants

> **Who is this file for?** Any AI coding assistant (**Google Antigravity**, **Claude Code**, **Cursor**, **GitHub Copilot**, **Codex**, **Windsurf**, etc.) helping a new user set up **Job Scout** from scratch.

Your goal is to get this repository fully configured, verified, and running for the user — tailored to **their CV, location, work-model preferences (Remote / Hybrid / On-site), spoken languages, and target roles** — while keeping all personal data strictly local and gitignored.

---

## 1. System Architecture at a Glance

```text
  profile.json (gitignored)  +  cv/<resume> (gitignored)
             │
             ▼
         config.py  ◄── Single source of truth for all scripts
             │
   ┌─────────┴──────────────────────────────────────────────┐
   │ job_scout.py (Main Orchestrator)                       │
   │  1. Gmail API (optional) -> sync_inbox_to_tracker()    │
   │     -> tracker.json + gmail_msg_cache.json             │
   │  2. search_jobs.py                                     │
   │     -> LinkedIn Boolean OR queries (f_WT=2/3/1)        │
   │     -> Direct ATS APIs (ats_watchlist.json)            │
   │     -> Remote JSON/RSS feeds (Remotive/RemoteOK/...)   │
   │     -> Local company feeds (local_companies.json)      │
   │     -> Gmail Job Alerts (if Gmail connected)           │
   │  3. verify_jobs.py                                     │
   │     -> Fuzzy tracker dedup + zero-quota Gmail check    │
   │     -> Playwright JSON-LD datePosted check (<=7d)      │
   │     -> taxonomy.py tags/level + dynamic score_job()    │
   │     -> ai_review.py (optional $0 Gemini Free Tier)     │
   │  4. local_jobs.py (optional city-wide IT tab)          │
   │  5. parttime_jobs.py (optional local part-time tab)    │
   │  6. Export -> data.js + daily_jobs.md -> index.html    │
   └────────────────────────────────────────────────────────┘
```

### Key Configuration Files
| File | Gitignored? | Purpose |
| :--- | :--- | :--- |
| `profile.json` | **Yes** | Candidate identity, CV path & summary, languages, former employers, location, work model, target roles, LinkedIn queries, skills, feature toggles. |
| `cv/*` | **Yes** | User's CV file (`.pdf`, `.txt`, `.md`). |
| `credentials.json` | **Yes** | Google Cloud OAuth Desktop Client credentials (`gmail.readonly`). |
| `token.json` | **Yes** | Auto-generated OAuth token after first browser consent. |
| `.env` | **Yes** | Holds Free-Tier `GEMINI_API_KEY` and `GEMINI_MODEL`. |
| `local_companies.json` | **Yes** | Optional list of local-city company ATS slugs (`greenhouse`, `ashby`, `lever`, `workable`, `teamtailor`, `smartrecruiters`). |
| `ats_watchlist.json` | No | Curated global/remote tech ATS boards. Can be customized per user. |
| `ANTIGRAVITY.md` | No | Generic template. The wizard writes your personal summary to the gitignored `ANTIGRAVITY.local.md`. |

---

## 2. Step-by-Step Onboarding Protocol (Execute in Order)

When a user asks you to *"set up Job Scout for me"*, follow these 7 phases carefully:

### Phase 1 — Collect User Inputs (Interview & Read CV)
1. Check if the user already placed a CV inside `cv/` (ignore `.gitkeep`).
   - If a PDF/TXT/MD file exists in `cv/`, extract its text using Python (`config.extract_cv_text`) or your file reader.
   - If no CV exists yet, ask the user to drop their CV into `cv/` or paste their experience/resume text.
2. Ask the user concisely for any missing preferences (in a single short message — do not drag out 10 turns!):
   - **Location:** Country + City (if they want local options) + allowed remote regions (e.g., `Spain / EU / EMEA`, `US / North America`, `Worldwide`).
   - **Work model:** Do they want **100% Remote**, **Hybrid**, and/or **On-site**? If Hybrid/On-site, should it be restricted to their city (and are there nearby towns to exclude)?
   - **Employment type:** Permanent employee only (`allow_freelance: false`), or also open to Freelance / B2B contractor (`allow_freelance: true`)?
   - **Spoken work languages:** e.g. `["English"]` or `["English", "Spanish"]`.
   - **Former employers to always skip** (verify from CV + ask if any should be excluded).
   - **Optional integrations:** Do they want Gmail 60-day sync (`credentials.json`), Gemini Free-Tier AI verification (`.env`), a dedicated Local City IT tab, or an optional Part-Time tab?

### Phase 2 — Generate `profile.json` (and `local_companies.json`)
1. Inspect `profile.example.json` so you follow the exact JSON schema.
2. From the user's CV + answers, craft a **high-signal** `profile.json`:
   - `candidate.cv_summary`: Write a dense, accurate 5–8 sentence summary covering years of experience, core technical stack, secondary stack, notable projects/leadership, and certifications. (`ai_review.py` uses this directly to score every job!)
   - `targeting.primary_category`: Match the user's actual field (e.g. `Backend`, `Android`, `Product`, `Tourism`, `Marketing`, `Design`, `Finance`, etc.).
   - `targeting.allow_junior`: Keep `false` for experienced candidates; junior/trainee/intern/Werkstudent titles are then rejected during discovery.
   - `features.ai_gmail`: Opt-in (default `false`). When `true`, recent Gmail application emails are sent to Gemini for status classification; otherwise Gmail parsing is rule-based and no email text leaves your machine.
   - `targeting.min_match_score`: Postings scoring below this (default `3.0`, `0` disables) are dropped before they reach the dashboard.
   - `targeting.include_all_tech_fields`: Keep `false` for non-tech or focused searches so unrelated IT roles do not flood the results; set `true` only for software engineers explicitly wanting career-pivot discovery across all 11 tech taxonomy fields. Non-tech profiles also skip IT-only boards (Landing.jobs, GermanTechJobs, SwissDevJobs) and get business tags (Finance, Legal, Operations, ...) instead of tech tags.
   - `location.extra_cities`: If the user is open to multiple cities (e.g., Málaga + Madrid), list additional cities here so both LinkedIn and `local_jobs.py` scan every city.
   - `targeting.primary_category_keywords`: 4–8 lowercase title keywords that identify their core role.
   - `targeting.target_roles`:
     - `tier1`: 4–8 strongest core job titles.
     - `tier2`: 2–5 adjacent / AI-first / builder titles.
     - `tier3`: 2–5 stretch / leadership / bridge titles.
   - `targeting.linkedin_queries`: Group target titles into **3–6 consolidated Boolean `OR` queries per language** (e.g. `'"Senior Backend Engineer" OR "Python Engineer" OR "Staff Backend Engineer"'`). Consolidated `OR` queries reduce LinkedIn requests by ~75% and prevent `429` rate limits!
   - `targeting.core_skills` & `targeting.bonus_skills`: Lowercase skill keywords extracted from the CV that drive rule-based scoring in `verify_jobs.py`.
   - `features.spain_boards`: Set `true` only if the user's country is Spain.
   - `features.local_city_tab`: Set `true` only if the user provided a city and wants local roles.
3. If `features.local_city_tab` is `true`, help create `local_companies.json` (from `local_companies.example.json`) populated with real ATS slugs for tech employers in the user's city if known.
4. Optionally write a local summary to `ANTIGRAVITY.local.md` (gitignored, generated by the wizard); never put personal info into the tracked `ANTIGRAVITY.md`.

### Phase 3 — Environment & Dependencies Setup
1. Check Python version (`python --version` or `py --version` — must be 3.10+).
2. Create or verify `.venv`, install `requirements.txt`, and install Playwright Chromium:
   ```bash
   python -m venv .venv
   # Activate .venv, then:
   pip install -r requirements.txt
   playwright install chromium
   ```
3. Run `python setup_wizard.py --check` to verify installed components and see what credentials are still needed.

### Phase 4 — Guide the User Through Gmail API (`credentials.json`)
- If `features.gmail_sync` is `true` and `credentials.json` does not exist yet:
  - Walk the user through `docs/GMAIL_API_TUTORIAL.md` step-by-step (Google Cloud Project → Enable Gmail API → OAuth Consent Screen External/Testing → **Add their Gmail under Test Users** → Scope `gmail.readonly` → Desktop App OAuth Client ID → Download & save as `credentials.json`).
  - Wait for the user to place `credentials.json` in the repo root, then run `python sync_inbox.py` so they can complete the browser OAuth consent (`token.json`).
- Note: If the user prefers to skip Gmail for now, tell them Job Scout works cleanly without `credentials.json` (it skips Gmail sync gracefully).

### Phase 5 — Guide the User Through Gemini Free-Tier API (`.env`)
- If `.env` does not exist or `GEMINI_API_KEY` is empty:
  - Walk the user through `docs/GEMINI_API_TUTORIAL.md` (go to `https://aistudio.google.com/apikey` → create key in a **Free Tier project with NO billing attached** → copy `.env.example` to `.env` and paste `GEMINI_API_KEY=...`).
  - **NEVER print or echo the user's secret key back into logs or chat.** Just verify it is set via `python setup_wizard.py --check`.

### Phase 6 — Smoke Test & First Run
1. Verify syntax and config loading:
   ```bash
   python -c "import config, verify_jobs, ai_review; p = config.load_profile(); print('Loaded OK:', p['targeting']['primary_category'], p['location'])"
   ```
2. Run a full first scan:
   ```bash
   python job_scout.py
   python apply_fit.py
   ```
3. Confirm that:
   - `data.js` and `daily_jobs.md` were generated without fatal errors.
   - Open `index.html` (or instruct the user to double-click `index.html`) and verify tabs, KPIs, and scored offers look accurate for their CV and location.
4. Inspect top 5–10 scored jobs and ask the user if any title keywords, blocked towns, or skill weights in `profile.json` should be tuned.

### Phase 7 — Handover & Daily Workflow
Show the user:
- Daily one-click scan: `run.bat` (Windows) or `./run.sh` (macOS/Linux).
- Standalone refreshes: `python sync_inbox.py`, `python local_jobs.py`, `python ai_review.py`, `python apply_fit.py`.
- How to add new companies to `ats_watchlist.json` or `local_companies.json`.

---

## 3. Strict Safety & Guardrail Rules for AI Assistants

1. **Zero Secret / PII Leaks:** Never commit, print, or hardcode `credentials.json`, `token.json`, `.env`, `GEMINI_API_KEY`, `profile.json`, `tracker.json`, or CV contents into tracked source files. Keep all personalization inside `profile.json` (gitignored).
2. **Preserve Zero-Cost Gemini Guardrails:** Never add paid-only models to `FREE_TIER_MODELS` in `ai_review.py`, and never disable the daily request cap or 429/403 instant-halt guardrail unless the user explicitly asks to switch to a paid billing plan.
3. **Never Bypass Bot Protection or CAPTCHAs:** Do not add Cloudflare bypasses, stealth evasion scripts, or CAPTCHA solvers for blocked boards (e.g., Tecnoempleo, Indeed, InfoJobs). Skip blocked sources cleanly.
4. **Keep `config.py` / `profile.json` as Single Source of Truth:** Do not hardcode the user's name, city, former employers, or target stack back into `job_scout.py`, `search_jobs.py`, `verify_jobs.py`, or `ai_review.py` — always configure them in `profile.json`.
5. **Respect `gmail.readonly`:** Never expand Gmail OAuth scopes beyond read-only.
