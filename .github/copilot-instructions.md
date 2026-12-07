# GitHub Copilot Instructions — Job Scout

When helping a user set up or customize this repository, follow **`AI_SETUP_GUIDE.md`**.

- Keep all user-specific settings (CV path/summary, location, remote/hybrid/on-site preferences, target roles, skills, former employers) in `profile.json` (gitignored), accessed through `config.py`.
- Never commit or log secrets (`.env`, `credentials.json`, `token.json`) or personal data (`profile.json`, `cv/*`, `tracker.json`, `data.js`).
- Keep `ai_review.py`'s zero-cost Gemini Free-Tier guardrails and `gmail.readonly` read-only scope intact.
- Point users to `docs/GMAIL_API_TUTORIAL.md` for Gmail OAuth setup and `docs/GEMINI_API_TUTORIAL.md` for the free-tier Gemini API key.
