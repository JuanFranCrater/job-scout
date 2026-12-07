# CLAUDE.md — Job Scout Context for Claude Code

Read **`AI_SETUP_GUIDE.md`** for the complete architecture and step-by-step onboarding playbook.

## Quick Rules
- **Single source of truth:** All user personalization (CV, location, Remote/Hybrid/On-site, spoken languages, target roles, former employers, feature toggles) lives in **`profile.json`** (gitignored), loaded by `config.py`.
- **Never hardcode** personal details, cities, or former employers into Python scripts (`job_scout.py`, `search_jobs.py`, `verify_jobs.py`, `ai_review.py`, `local_jobs.py`).
- **Never print or commit secrets** (`.env`, `credentials.json`, `token.json`, `profile.json`, `cv/*`, `tracker.json`).
- **Tutorials to reference for user steps:**
  - `docs/SETUP_GUIDE.md`
  - `docs/GMAIL_API_TUTORIAL.md`
  - `docs/GEMINI_API_TUTORIAL.md`
- **Verify changes** with `python setup_wizard.py --check` and `python -m py_compile *.py`.
