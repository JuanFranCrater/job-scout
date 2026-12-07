# 🤖 Gemini Free-Tier API Setup Tutorial (`GEMINI_API_KEY`)

Job Scout's `ai_review.py` module uses **Google AI Studio's Free Tier** (`gemini-flash-lite-latest`) to:
- Verify whether a job posting is *truly* remote-eligible for your region or silently requires hybrid/on-site attendance.
- Catch hidden freelance / B2B / contractor / C2C / 1099 roles.
- Catch foreign-language requirements not in your profile.
- Compute a holistic `0–10` fit rating against your CV and summarize pros/blockers in 1 sentence.
- Classify recent Gmail application emails accurately (`In process`, `Rejected`, `Rejected*`, `Viewed`, `Ignore`).

---

## Step 1 — Create a Free-Tier API Key (No Credit Card!)

1. Visit **[Google AI Studio — API Keys](https://aistudio.google.com/apikey)** and sign in with your Google account.
2. Click **Create API key**.
3. Select **Create API key in new project** (or choose an existing project that has **NO billing account attached**).
4. **Verify it is Free Tier:**
   - Look at the **Plan** column next to your project/key in Google AI Studio.
   - It should say **Free tier** (`Nivel gratuito`) and show a link to *"Set up billing"* (leave billing **unconfigured**!).
   - With no billing account attached, Google **cannot** charge you under any circumstances — once free quota is reached, the API simply returns HTTP `429`.
5. Copy the generated API key (`AIza...`).

---

## Step 2 — Save the Key in `.env`

1. In the root folder of Job Scout, copy `.env.example` to `.env`:
   - **Windows (PowerShell):** `Copy-Item .env.example .env`
   - **macOS / Linux:** `cp .env.example .env`
2. Open `.env` in a text editor and paste your key:
   ```dotenv
   GEMINI_API_KEY=AIzaSyYourActualKeyHere
   GEMINI_MODEL=gemini-flash-lite-latest
   ```
3. Save the file. `.env` is already in `.gitignore` so it will never be committed to Git.

---

## Step 3 — Verify It Works

Run the readiness check:
```bash
python setup_wizard.py --check
```
You should see:
```text
  [OK     ] .env (Gemini Free-Tier API)
  [OK     ] Gemini AI Review: Enabled (gemini-flash-lite-latest)
```

To run AI review standalone on an already-generated `data.js` without re-scraping:
```bash
python ai_review.py
```

---

## 🛡️ Built-In \$0 Cost Guardrails

Even beyond using a billing-free Google AI Studio project, `ai_review.py` enforces **five local safety rails**:

1. **Free-Tier Model Whitelist:** Only free-tier Flash / Flash-Lite models are permitted (`gemini-flash-lite-latest`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemini-flash-latest`, `gemini-3.5-flash`). Paid-only models are refused automatically.
2. **Hard Daily Cap:** Locally capped at **18 requests/day** tracked in `ai_usage.json`.
3. **Polite Pacing & Batching:** Batches up to **12 jobs** or **15 emails** per single request with **6.5 seconds** between calls.
4. **Persistent Cache (`ai_cache.json`):** Every job URL and email ID is analyzed **at most once** (cached for 45 days), so daily runs typically spend only 1–4 free requests.
5. **Instant Halt on Quota/Error:** Any HTTP `401`, `403`, `429`, or `RESOURCE_EXHAUSTED` response immediately halts AI calls for the rest of the run and keeps all rule-based scores intact.

> **Want to temporarily disable AI calls?** Set `JOB_SCOUT_DISABLE_AI=1` in `.env` (or `"ai_review": false` in `profile.json`).
