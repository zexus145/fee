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

## Publish free on Render

The included `render.yaml` uses Render's free web service with a Neon PostgreSQL database, so it does not need a paid persistent disk. Free services can sleep, take about a minute to wake, and have usage limits. Neon can pause its free database when idle. These plans can change; check the provider dashboards and avoid adding a payment method if you want to stay within a $0 budget.

1. Create a **private** GitHub repository. Push `index.html`, `server.py`, `test_server.py`, `requirements.txt`, `render.yaml`, `.gitignore`, and this README. Do not upload `data\payments.sqlite3`; `.gitignore` excludes local data when using Git.
2. Create a free project at [Neon](https://neon.com/). Copy its PostgreSQL connection string (use the pooled connection string if offered).
3. Create a free [Brevo](https://www.brevo.com/) account. Add a sender using an email address you can verify, then create a transactional email API key. You can verify a personal email address without owning a domain; domain authentication is recommended for deliverability, and free-email senders may be flagged by inbox providers. See [Brevo's sender setup](https://help.brevo.com/hc/en-us/articles/208836149-Create-a-new-sender-From-name-and-From-email) and [transactional email API](https://developers.brevo.com/docs/send-a-transactional-email).
4. In [Render](https://dashboard.render.com/), create a Blueprint from your GitHub repository and choose the **Free** service plan. Enter the Neon connection string as `DATABASE_URL`, the Brevo API key as `BREVO_API_KEY`, and your verified sender as `MAIL_FROM_EMAIL`. Keep secrets in Render's environment settings, not in GitHub.
5. After the first deploy, copy your Render HTTPS address (for example, `https://your-service.onrender.com`) and add it as `PUBLIC_BASE_URL` in the Render environment settings. Save and redeploy.
6. Test sign-up and **Forgot password?** using an email account you control.

Render blocks SMTP ports on free services, which is why password-reset email uses Brevo's HTTPS API. No custom website domain is needed; Render provides an `onrender.com` address. Free services have limits and are not guaranteed to stay online continuously.

The hosted database starts empty; your local SQLite account and payment history are not automatically copied to Neon. Keep a backup of `data\payments.sqlite3` if you need that data.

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
