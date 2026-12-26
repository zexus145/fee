# Tutor fee tracker

This app supports separate accounts. Each account can add multiple tutors; every tutor has an independent monthly fee, tuition start month, and payment history. Local runs use SQLite. Public deployments can use PostgreSQL through `DATABASE_URL`.

## Run locally

From this folder, run:

```powershell
python -m pip install -r requirements.txt
python server.py
```

Open `http://127.0.0.1:8000`, choose **Create an account**, then add tutors from **Tutor settings**. The database is created at `data\payments.sqlite3`.

## Reset a forgotten password

For a published app, choose **Forgot password?** on the login page, enter the account email, and follow the one-time reset link sent to that address. Links expire after one hour; only three requests per email are accepted each hour.

Email sending must be configured on the server. For a local recovery (or if email is unavailable), on the computer hosting the app open a second PowerShell window in this folder and run:

```powershell
python server.py reset-password your@email.com
```

Use the email address for your account. Enter and confirm a new password when prompted; the password is not displayed as you type. Choose at least 10 characters. The command preserves tutor/payment data and signs out existing sessions for that account. It can run while the app server is running.

## Use from other devices

To share an account across devices, host the server somewhere those devices can reach. Put it behind HTTPS, set `APP_COOKIE_SECURE=1`, and set `APP_HOST` to the appropriate interface (for example, `0.0.0.0` on a trusted private network). Do not expose the server over public, unencrypted HTTP. Back up the SQLite database regularly.

Optional settings:

- `APP_HOST` — interface to bind; defaults to `127.0.0.1`.
- `APP_PORT` — port override; otherwise the server uses the host's `PORT`, defaulting to `8000`.
- `APP_DB` — local SQLite database path; defaults to `data\payments.sqlite3` in this folder. Ignored when `DATABASE_URL` is set.
- `DATABASE_URL` — PostgreSQL connection string for the hosted database.
- `APP_COOKIE_SECURE` — set to `1` when serving through HTTPS.
- `PUBLIC_BASE_URL` — public HTTPS URL used to build reset links.
- `BREVO_API_KEY`, `MAIL_FROM_EMAIL`, `MAIL_FROM_NAME` — Brevo API credentials and verified sender settings for reset emails.
