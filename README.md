# Tutor fee tracker

This app supports separate accounts. Each account can add multiple tutors; every tutor has an independent monthly fee, tuition start month, and payment history. Accounts and payments are stored in the server's SQLite database.

## Run locally

From this folder, run:

```powershell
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

## Publish on Render and configure reset email

The included `render.yaml` prepares a Render web service with a persistent disk for the SQLite database. Render requires a paid web-service plan for persistent disks; without one, account and payment records would be lost when the service restarts or redeploys.

1. Create a private GitHub repository and push the app files. The `.gitignore` deliberately excludes the local `data\` database and secrets.
2. In Render, create a Blueprint from that repository and deploy `render.yaml`.
3. Create a Resend account, verify a sending domain, and create an API key. See [Resend SMTP setup](https://resend.com/docs/send-with-smtp).
4. In the Render service's environment settings, add `SMTP_FROM` using an address on the verified domain, `SMTP_PASSWORD` using the Resend API key, and `PUBLIC_BASE_URL` using the deployed HTTPS address (for example, `https://your-service.onrender.com`). Do not put the API key in source code or commit it.
5. Redeploy after saving the environment values. Test **Forgot password?** with an account email.

The email service settings use Resend SMTP (`smtp.resend.com`, port `587`, username `resend`). To use a different SMTP provider, change `SMTP_HOST`, `SMTP_PORT`, and `SMTP_USER` in the Render environment settings. `SMTP_PASSWORD`, `SMTP_FROM`, and `PUBLIC_BASE_URL` must also be set there.

Render's [Blueprint documentation](https://render.com/docs/blueprint-spec) and [persistent disk documentation](https://render.com/docs/disks) explain deployment and storage. The public site and reset emails are not active until you create your hosting/email accounts and configure those environment settings.

## Use from other devices

To share an account across devices, host the server somewhere those devices can reach. Put it behind HTTPS, set `APP_COOKIE_SECURE=1`, and set `APP_HOST` to the appropriate interface (for example, `0.0.0.0` on a trusted private network). Do not expose the server over public, unencrypted HTTP. Back up the SQLite database regularly.

Optional settings:

- `APP_HOST` — interface to bind; defaults to `127.0.0.1`.
- `APP_PORT` — port override; otherwise the server uses the host's `PORT`, defaulting to `8000`.
- `APP_DB` — SQLite database path; defaults to `data\payments.sqlite3` in this folder.
- `APP_COOKIE_SECURE` — set to `1` when serving through HTTPS.
- `PUBLIC_BASE_URL` — public HTTPS URL used to build reset links.
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` — credentials and settings for the SMTP provider. Port `465`/`2465` uses implicit TLS; other ports use STARTTLS.
