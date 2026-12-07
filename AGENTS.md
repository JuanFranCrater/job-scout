# AGENTS.md — Job Scout Agent Instructions

This repository is **Job Scout**, a local Python job discovery, Gmail application tracker, and zero-cost Gemini AI verification tool with a static web dashboard (`index.html`).

## Onboarding a New User
If the user asks you to set up, personalize, or configure this project for them:
1. **Read `AI_SETUP_GUIDE.md` in full first** and follow its 7-phase onboarding protocol.
2. Never hardcode personal data (name, city, CV, former employers, API keys) into `.py` files — all user-specific settings belong in **`profile.json`** (gitignored), loaded via `config.py`.
3. Guide the user through `docs/GMAIL_API_TUTORIAL.md` (`credentials.json`) and `docs/GEMINI_API_TUTORIAL.md` (`.env`) without ever exposing or committing secrets.

## Verification Commands
- Readiness check: `python setup_wizard.py --check`
- Syntax check: `python -m py_compile config.py setup_wizard.py job_scout.py search_jobs.py verify_jobs.py ai_review.py local_jobs.py parttime_jobs.py taxonomy.py sync_inbox.py apply_fit.py utils.py`
- Full scan: `python job_scout.py && python apply_fit.py`
- Re-run AI review only: `python ai_review.py`

## Guardrails
- Keep `gmail.readonly` scope strictly read-only.
- Keep `ai_review.py` free-tier model whitelist, daily cap, and instant-halt guardrails intact.
- Never bypass Cloudflare, CAPTCHAs, or login walls.
