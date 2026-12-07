# ANTIGRAVITY.md — Job Scout Candidate Context Template

> **For AI Assistants:** If this file still contains placeholder values below, read **`AI_SETUP_GUIDE.md`** and run the onboarding workflow with the user (or run `python setup_wizard.py`) to populate `profile.json` and update this file locally.

## 1. Candidate Profile
- **Name:** *(Set in `profile.json`)*
- **Location:** *(City, Country — set in `profile.json`)*
- **Languages:** *(e.g. English, Spanish — set in `profile.json`)*
- **CV File:** `cv/resume.pdf` *(drop your CV into `cv/`)*

### Summary
*(Generated from your CV during `setup_wizard.py` or AI onboarding.)*

---

## 2. Target Roles & Queries
- **Primary Category:** *(e.g. Backend, Android, Frontend, Full-stack, AI, Data, Product)*
- **Tier 1 (Core):** *(Configured in `profile.json` → `targeting.target_roles.tier1`)*
- **Tier 2 (Adjacent / AI):** *(Configured in `profile.json` → `targeting.target_roles.tier2`)*
- **Tier 3 (Stretch / Bridge):** *(Configured in `profile.json` → `targeting.target_roles.tier3`)*

---

## 3. Filtering Rules
- **Work Model:** Configured in `profile.json` (`work_model.remote`, `work_model.hybrid`, `work_model.onsite`, `location.remote_regions`, `location.city`).
- **Freelance / B2B:** Configured in `profile.json` (`work_model.allow_freelance`).
- **Anti-Aggregator Verification:** Reject known aggregators and postings older than 7 days via JSON-LD `datePosted` inspection.
- **Gmail 60-Day Sync & Permanent Skip List:** Former employers configured in `profile.json` (`candidate.former_employers`) are automatically skipped.
