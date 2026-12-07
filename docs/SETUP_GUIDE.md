# 🛠️ Complete Setup Guide — Job Scout

This guide walks you through **every process required** to get Job Scout running on Windows, macOS, or Linux.

> **Tip:** Using an AI coding assistant (Google Antigravity, Claude Code, Cursor, GitHub Copilot, Codex)? Drop your CV in `cv/` and ask it to follow `AI_SETUP_GUIDE.md` — it can automate most of these steps for you!

---

## 1. Prerequisites & Installation

### Step 1.1 — Install Python 3.10+ and Git
- **Windows:** Download Python from [python.org/downloads](https://www.python.org/downloads/) (check **"Add Python to PATH"** during install) and Git from [git-scm.com](https://git-scm.com/).
- **macOS:** `brew install python git` (or download from python.org).
- **Linux (Ubuntu/Debian):** `sudo apt update && sudo apt install -y python3 python3-venv python3-pip git`

Verify in your terminal:
```bash
python --version   # or python3 --version (needs 3.10+)
```

### Step 1.2 — Clone & Create a Virtual Environment
```bash
git clone https://github.com/JuanFranCrater/job-scout.git job-scout
cd job-scout

# Create virtual environment
python -m venv .venv
```

Activate the virtual environment:
- **Windows (PowerShell):**
  ```powershell
  .venv\Scripts\Activate.ps1
  ```
- **Windows (Command Prompt):**
  ```cmd
  .venv\Scripts\activate.bat
  ```
- **macOS / Linux:**
  ```bash
  source .venv/bin/activate
  ```

### Step 1.3 — Install Python Dependencies & Headless Browser
```bash
pip install -r requirements.txt
playwright install chromium
```
> **Linux users:** If Playwright complains about missing system libraries, run `playwright install-deps chromium`.

---

## 2. Personalize with Your CV, Location & Work Model

### Step 2.1 — Place Your CV in `cv/`
Drop your CV file (`.pdf`, `.txt`, or `.md`) inside the `cv/` folder (for example `cv/resume.pdf`). The `cv/` folder is gitignored so your personal CV is never committed.

### Step 2.2 — Run the Setup Wizard
```bash
python setup_wizard.py
```
The wizard will ask you for:
1. **CV file path** (automatically extracts text from PDF/TXT/MD).
2. **Name, spoken languages, and former employers** (former employers are added as permanent `Skip` entries in `tracker.json`).
3. **Location & work model preferences**:
   - Country & allowed remote regions (e.g., `Spain, European Union, EMEA, Worldwide` or `United States, North America, Worldwide`).
   - Which work models you accept: **100% Remote**, **Hybrid**, and/or **On-site**.
   - Your city, allowed neighborhoods/aliases, and nearby towns to exclude for non-remote roles.
   - Whether to allow or disqualify **Freelance / B2B contractor** roles.
4. **Target roles & core skills**: Primary field category, Tier 1/2/3 job titles, core & bonus skills, and optional salary floor.
   - *Bonus:* If you set up your Free-Tier Gemini key first (Step 4 below), the wizard can **auto-extract** your roles, skills, languages, and former employers directly from your CV in 1 free API call!
5. **Optional features**: Gmail sync, Local City tab, and optional Part-Time tab.

This generates `profile.json` and `ANTIGRAVITY.local.md` (both gitignored; the tracked `ANTIGRAVITY.md` stays a generic template). You can re-run `python setup_wizard.py` or edit `profile.json` manually anytime.

---

## 3. Connect Gmail API (Optional — Recommended)

Connecting Gmail lets Job Scout automatically:
- Track all job applications, recruiter CV views, interview invites, and rejections from the last 60 days in `tracker.json`.
- Skip companies you already applied to so you never double-apply.
- Pull fresh job postings from your Gmail job alert emails (LinkedIn Alerts, etc.).

Follow the click-by-click walkthrough in **[GMAIL_API_TUTORIAL.md](GMAIL_API_TUTORIAL.md)**.

> **Want to test Job Scout without Gmail first?** That works out of the box! If `credentials.json` is missing (or `features.gmail_sync` is `false` in `profile.json`), Job Scout skips Gmail sync cleanly and still runs all job searches and generates the dashboard.

---

## 4. Enable Free-Tier Gemini AI Verification (Optional — Recommended)

Adding a Google AI Studio Free-Tier key lets `ai_review.py` verify real remote/location eligibility, detect hidden B2B/freelance offers, catch foreign-language blockers, score holistic fit against your CV, and accurately classify Gmail application statuses (`In process`, `Rejected`, `Rejected*`, `Viewed`) at **\$0 cost**.

Follow the click-by-click walkthrough in **[GEMINI_API_TUTORIAL.md](GEMINI_API_TUTORIAL.md)**.

---

## 5. Customize Company Watchlists (Optional)

Job Scout queries direct public ATS APIs (no scraping, exact publication dates!):

1. **Global / Remote companies — `ats_watchlist.json`**
   - Pre-populated with ~180 tech companies on **Greenhouse**, **Ashby**, **Lever**, and **Workable**.
   - Add or remove company slugs to match your industry.
2. **Local-city companies — `local_companies.json`**
   - Copy `local_companies.example.json` → `local_companies.json` (gitignored) and add companies with offices in your city.
   - Supports: `greenhouse`, `ashby`, `lever`, `workable`, `teamtailor`, and `smartrecruiters`.

### How to Find a Company's ATS Slug
Visit a company's careers page and inspect the URL:
- `https://boards.greenhouse.io/stripe` → Greenhouse slug: `"stripe"`
- `https://jobs.ashbyhq.com/linear` → Ashby slug: `"linear"`
- `https://jobs.lever.co/spotify` → Lever slug: `"spotify"`
- `https://apply.workable.com/codurance/` → Workable slug: `"codurance"`
- `https://idealista.teamtailor.com/` → Teamtailor slug: `"idealista"` (or custom host like `"careers.freepik.com"`)
- `https://jobs.smartrecruiters.com/BoschGroup` → SmartRecruiters slug: `"BoschGroup"`

---

## 6. Run Readiness Check & First Scan

Check that everything is ready:
```bash
python setup_wizard.py --check
```

Run your first full scan:
- **Windows:** Double-click `run.bat` (or run `python job_scout.py` in terminal)
- **macOS / Linux:**
  ```bash
  chmod +x run.sh
  ./run.sh
  ```

When finished, open **`index.html`** directly in your browser (`run.bat` and `run.sh` open it automatically).

### Standalone Commands
You can run individual modules anytime without running the full pipeline:
```bash
python sync_inbox.py     # Refresh only Gmail -> tracker.json
python local_jobs.py     # Refresh only the Local City tab in data.js
python ai_review.py      # Re-run free-tier Gemini AI review on existing data.js & tracker.json
python apply_fit.py      # Merge optional manual fit_ratings.json notes into data.js
python parttime_jobs.py  # Refresh optional Part-Time tab (if enabled)
```

---

## 7. Schedule Automatic Daily Runs (Optional)

### Windows (Task Scheduler)
1. Open **Task Scheduler** → **Create Basic Task** → Name it `Job Scout Daily`.
2. Trigger: **Daily** (e.g., 08:30 AM).
3. Action: **Start a program**:
   - Program/script: `C:\path\to\JobSearch-public\run.bat`
   - Add arguments: `nopause`
   - Start in: `C:\path\to\JobSearch-public`

### macOS / Linux (`cron`)
Run `crontab -e` and add (runs Monday–Friday at 8:30 AM):
```cron
30 8 * * 1-5 cd /path/to/JobSearch-public && /path/to/JobSearch-public/.venv/bin/python job_scout.py >> run.log 2>&1
```

---

## 8. Troubleshooting

| Symptom | Fix |
| :--- | :--- |
| **`Error 403: access_denied` during Gmail login** | In Google Cloud Console → **OAuth consent screen** → **Test users**, add your own Gmail address. See [GMAIL_API_TUTORIAL.md](GMAIL_API_TUTORIAL.md). |
| **Gmail `RefreshError` / token expired after 7 days** | Google Cloud apps in *Testing* mode expire refresh tokens after 7 days. Delete `token.json` and run `python sync_inbox.py` to re-authenticate in 5 seconds. |
| **`Executable doesn't exist` (Playwright)** | Run `playwright install chromium` inside your activated virtual environment. |
| **LinkedIn shows `rate limited (429)`** | Normal when querying heavily. Job Scout automatically backs off and stops LinkedIn gracefully after 4 strikes while keeping partial results + all ATS/remote feeds. |
| **Gemini AI says `Daily free cap reached` or HTTP 429** | Expected zero-cost guardrail! Rule-based scores are preserved and cached verdicts remain active. Quota resets next day. |
| **Dashboard shows "Waiting for first scan"** | Run `python job_scout.py` first so `data.js` is generated, then click **Refresh data** in `index.html`. |
| **Windows Unicode/emoji errors in terminal** | `run.bat` sets `PYTHONIOENCODING=utf-8` automatically. If running manually in PowerShell, set `$env:PYTHONIOENCODING="utf-8"`. |
