# 🔎 Job Scout — Automated Job Discovery, Gmail Sync & Zero-Cost AI Verifier

**Job Scout** is a local Python automation tool that scans direct company career boards, remote feeds, and LinkedIn for fresh job postings tailored to **your CV, location, and work-model preferences** (Remote, Hybrid, On-site) — automatically deduplicates them against your Gmail application history, verifies true publication dates, optionally scores them with Google Gemini's **Free Tier (\$0)**, and renders a **zero-server static web dashboard** (`index.html`).

---

## ✨ Features

1. **CV & Preference-Driven (`profile.json` + `setup_wizard.py`)**
   - Drop your CV (`.pdf`, `.txt`, or `.md`) into `cv/` and configure your target roles, core skills, spoken languages, location, work model (`Remote`, `Hybrid`, `On-site`), freelance preference, and former employers to skip.
2. **Direct Multi-Source Discovery (`search_jobs.py` & `local_jobs.py`)**
   - Searches **LinkedIn Jobs** (consolidated Boolean `OR` queries with work-type filters), **direct ATS APIs** (Greenhouse, Ashby, Lever, Workable via `ats_watchlist.json`), **public remote JSON/RSS feeds** (Remotive, RemoteOK, Jobicy, WeWorkRemotely, WorkingNomads, RealWorkFromAnywhere, Arbeitnow, Landing.jobs), and **local company boards** (Teamtailor RSS, SmartRecruiters via `local_companies.json`).
   - Rejects spam aggregators and verifies real `datePosted` JSON-LD metadata using headless Chromium (Playwright).
3. **Optional 60-Day Gmail Application Sync (`job_scout.py` / `sync_inbox.py`)**
   - Uses read-only Gmail API (`gmail.readonly`) to track applications, CV views, interviews (`In process`), and rejections in `tracker.json`, preventing you from re-applying to companies you already contacted.
   - Extracts job links from Gmail job alert emails automatically.
   - **Optional:** Works smoothly even before you configure Gmail OAuth.
4. **Optional Zero-Cost Gemini AI Verification (`ai_review.py`)**
   - Uses Google AI Studio's **Free Tier** (`gemini-flash-lite-latest`) to verify true remote/location eligibility, hidden freelance/B2B contracts, spoken-language blockers, and holistic fit against your CV.
   - Built-in **\$0 guardrails**: free-tier model whitelist, 18 req/day local cap, 6.5s spacing, persistent cache (`ai_cache.json`), and instant halt on any quota/billing response.
5. **Zero-Server Static Web Dashboard (`index.html`)**
   - Double-click `index.html` (no server required). Filter by rating, freshness (48h/7d), field tag, seniority level, country, and local triage (`★ Shortlist`, `✓ Applied`, `✕ Hide`).

---

## 🚀 Quick Start (Choose Your Path)

### Path A — AI-Assisted Setup (Fastest, Recommended)
If you use **Google Antigravity**, **Claude Code**, **Cursor**, **GitHub Copilot**, or **Codex**:
1. Clone or download this repository.
2. Drop your CV (`.pdf`, `.txt`, or `.md`) into the `cv/` folder.
3. Open the folder in your AI IDE/CLI and send this prompt:
   > *"Read `AI_SETUP_GUIDE.md` and set up Job Scout for me using my CV in `cv/`."*
4. Your AI assistant will interview you for location, remote/hybrid/on-site preferences, generate your tailored `profile.json`, install dependencies, and guide you through the Gmail & Gemini API keys.

### Path B — Interactive CLI Setup (Manual)
1. Install Python 3.10+ and dependencies:
   ```bash
   python -m venv .venv
   # Windows (PowerShell): .venv\Scripts\Activate.ps1
   # macOS / Linux:        source .venv/bin/activate
   pip install -r requirements.txt
   playwright install chromium
   ```
2. Run the interactive onboarding wizard (ingests your CV, location, remote/hybrid/on-site preferences):
   ```bash
   python setup_wizard.py
   ```
3. *(Optional)* Set up Gmail 60-day inbox sync → follow **[docs/GMAIL_API_TUTORIAL.md](docs/GMAIL_API_TUTORIAL.md)**.
4. *(Optional)* Enable Free-Tier Gemini AI verification → follow **[docs/GEMINI_API_TUTORIAL.md](docs/GEMINI_API_TUTORIAL.md)**.
5. Run your first scan:
   - **Windows:** double-click `run.bat` (or run `python job_scout.py`)
   - **macOS / Linux:** `chmod +x run.sh && ./run.sh` (or run `python3 job_scout.py`)
6. Open **`index.html`** in your browser!

---

## 📚 Tutorials & Documentation

| Guide | Purpose |
| :--- | :--- |
| **[docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md)** | Complete step-by-step installation, CV setup, watchlist customization, daily scheduling, and troubleshooting. |
| **[docs/GMAIL_API_TUTORIAL.md](docs/GMAIL_API_TUTORIAL.md)** | Click-by-click Google Cloud Console guide to create read-only `credentials.json`. |
| **[docs/GEMINI_API_TUTORIAL.md](docs/GEMINI_API_TUTORIAL.md)** | Click-by-click Google AI Studio guide to get a \$0 Free-Tier `GEMINI_API_KEY`. |
| **[AI_SETUP_GUIDE.md](AI_SETUP_GUIDE.md)** | Master context playbook for AI coding assistants (`AGENTS.md`, `CLAUDE.md`, `ANTIGRAVITY.md` all point here). |

---

## 📁 Project Structure

| File | Description |
| :--- | :--- |
| `setup_wizard.py` | Interactive onboarding CLI: reads your CV + location + Remote/Hybrid/On-site preferences -> generates `profile.json`. |
| `config.py` | Single source of truth loader for `profile.json`, CV extraction, and dynamic location/work-model rules. |
| `job_scout.py` | Main orchestrator: Gmail sync → job discovery → verification → local city flow → `data.js` & `daily_jobs.md`. |
| `search_jobs.py` | Multi-source discovery across LinkedIn, ATS boards (`ats_watchlist.json`), remote JSON/RSS feeds, and local company feeds. |
| `verify_jobs.py` | Tracker fuzzy dedup, Gmail double-check, Playwright JSON-LD date check, scoring, and AI verification hook. |
| `ai_review.py` | Optional zero-cost Gemini Free-Tier verifier for job posts and recent Gmail application statuses. |
| `local_jobs.py` | Dedicated local-city IT scanner driven by `profile.json` and `local_companies.json`. |
| `parttime_jobs.py` | Optional local part-time scanner (disabled by default in `profile.example.json`). |
| `taxonomy.py` | Field tags (`Android`, `iOS`, `AI`, `Backend`, `Product`, etc.) and seniority classification. |
| `sync_inbox.py` | Standalone Gmail inbox sync (`python sync_inbox.py`). |
| `apply_fit.py` | Merges optional manual `fit_ratings.json` notes/scores into `tracker.json` and `data.js`. |
| `index.html` | Zero-server static dashboard with KPIs, filters, and `localStorage` triage. |
| `run.bat` / `run.sh` | One-click daily runners for Windows and macOS/Linux. |

---

## 🔒 Privacy & Local-Only Guarantee

- **Everything runs locally** on your machine. Your CV (`cv/`), preferences (`profile.json`), Gmail OAuth (`credentials.json`, `token.json`), Gemini key (`.env`), application history (`tracker.json`), and scan outputs (`data.js`, `daily_jobs.md`) are all **gitignored** by default.
- Gmail access uses the strictest **`gmail.readonly`** scope — Job Scout can **never** send, delete, or modify emails.
- Bot-protected sites (Cloudflare, login walls) are **never bypassed**; sources that block automated requests are cleanly skipped.

---

## 📄 License

[MIT License](LICENSE)
