# 📧 Gmail API Setup Tutorial (`credentials.json`)

Job Scout uses the **read-only Gmail API (`gmail.readonly`)** to sync your last 60 days of job application emails into `tracker.json` and extract links from job alert emails.

- **Cost:** **Free** (no credit card or Google Cloud billing required).
- **Permissions:** Read-only (`gmail.readonly`). Job Scout **cannot** send, edit, or delete any email.
- **Time required:** ~5 minutes (one-time setup).

---

## Step 1 — Create a Google Cloud Project

1. Go to the [Google Cloud Console](https://console.cloud.google.com/) and sign in with the Gmail account you use for job applications.
2. Click the project selector dropdown in the top-left bar → click **New Project**.
3. Give it a name (e.g., `Job Scout Local`) → click **Create**.
4. Wait a few seconds, then make sure `Job Scout Local` is selected in the top-left project dropdown.

---

## Step 2 — Enable the Gmail API

1. In the left navigation menu, go to **APIs & Services → Library** (or search `"Gmail API"` in the top search bar).
2. Click **Gmail API**.
3. Click the blue **Enable** button.

---

## Step 3 — Configure the OAuth Consent Screen

> Google Cloud recently rolled out **Google Auth Platform** alongside the classic OAuth consent screen. Both have the same fields below.

1. Go to **APIs & Services → OAuth consent screen** (or **Google Auth Platform → Branding / Audience**).
2. Choose **External** as the User Type (required for personal `@gmail.com` accounts) → click **Create**.
3. Fill in the required fields:
   - **App name:** `Job Scout Local`
   - **User support email:** select your Gmail address
   - **Developer contact information:** enter your Gmail address
   - Click **Save and Continue**.
4. **Scopes** (optional in Testing mode, good practice to add):
   - Click **Add or Remove Scopes**.
   - Filter for `gmail.readonly` and check `https://www.googleapis.com/auth/gmail.readonly`.
   - Click **Update** → **Save and Continue**.
5. **Test Users (CRITICAL STEP — do not skip!):**
   - Under **Test users**, click **+ Add Users**.
   - Enter **your own Gmail address** (the exact one you use for job applications).
   - Click **Add** → **Save and Continue**.
   - *Leave Publishing status as **Testing** — you do NOT need to submit the app for Google verification.*

---

## Step 4 — Create OAuth Desktop Credentials

1. Go to **APIs & Services → Credentials** (or **Google Auth Platform → Clients**).
2. Click **+ Create Credentials → OAuth client ID**.
3. For **Application type**, select **Desktop app**.
4. Give it a name (e.g., `Job Scout Desktop`) → click **Create**.
5. In the popup dialog, click **Download JSON**.
6. **Rename** the downloaded file (`client_secret_....json`) to:
   ```text
   credentials.json
   ```
7. Move `credentials.json` directly into the **root folder** of Job Scout (next to `job_scout.py`).

> **Security check:** `credentials.json` and `token.json` are already listed in `.gitignore`. **Never** commit or share them publicly.

---

## Step 5 — Authorize on First Run

Run the inbox sync to complete the OAuth handshake:
```bash
python sync_inbox.py
```

1. Your default browser will open a Google Sign-In screen.
2. Pick your Gmail account.
3. Because the app is personal and in *Testing* mode, Google will show a warning: **"Google hasn't verified this app."**
   - Click **Advanced** → click **Go to Job Scout Local (unsafe)**.
4. Review that the only requested permission is **"View your email messages and settings"** (`gmail.readonly`), then click **Continue**.
5. Once the browser shows *"The authentication flow has completed"*, you can close the tab!
6. Job Scout saves a local `token.json` and syncs your last 60 days of job applications into `tracker.json`.

---

## Common Notes & Pitfalls

- **`Error 403: access_denied`:** You forgot Step 3.5! Go back to **OAuth consent screen / Audience → Test users** and add your exact Gmail address.
- **Re-authenticating every 7 days:** For personal apps in *Testing* mode, Google automatically expires OAuth refresh tokens after 7 days. When that happens, Job Scout detects `RefreshError` and automatically re-opens the browser login (or you can manually delete `token.json` and re-run).
- **Skipping Gmail completely:** If you only want job discovery without Gmail tracking, set `"gmail_sync": false` inside `profile.json` (under `"features"`).
