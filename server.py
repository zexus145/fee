import argparse
import hashlib
import getpass
import hmac
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import sys
import time
from contextlib import contextmanager
from email.message import EmailMessage
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


APP_DIR = Path(__file__).resolve().parent
DATABASE_PATH = Path(os.environ.get("APP_DB", APP_DIR / "data" / "payments.sqlite3"))
SESSION_COOKIE = "sir_tracker_session"
SESSION_LIFETIME = 30 * 24 * 60 * 60
PASSWORD_RESET_LIFETIME = 60 * 60
PASSWORD_RESET_LIMIT = 3
PASSWORD_RESET_WINDOW = 60 * 60
PASSWORD_SCRYPT_N = 2**14
PASSWORD_SCRYPT_R = 8
PASSWORD_SCRYPT_P = 1
MAX_REQUEST_SIZE = 64 * 1024
MONTH_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 10

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_salt BLOB NOT NULL,
    password_hash BLOB NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash BLOB PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
CREATE TABLE IF NOT EXISTS password_reset_tokens (
    token_hash BLOB PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS password_reset_requests (
    email_hash BLOB PRIMARY KEY,
    window_started_at INTEGER NOT NULL,
    request_count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tutors (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    fee_paise INTEGER NOT NULL CHECK (fee_paise >= 0),
    start_month TEXT NOT NULL,
    UNIQUE(user_id, name COLLATE NOCASE)
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    tutor_id INTEGER NOT NULL REFERENCES tutors(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
    paid_at TEXT NOT NULL,
    UNIQUE(tutor_id, month)
);
CREATE INDEX IF NOT EXISTS payments_tutor_month ON payments(tutor_id, month DESC);
"""


@contextmanager
def connect(database_path):
    connection = sqlite3.connect(database_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database(database_path):
    database_path = Path(database_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(database_path) as database:
        database.executescript(SCHEMA)


def password_digest(password, salt):
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=PASSWORD_SCRYPT_N,
        r=PASSWORD_SCRYPT_R,
        p=PASSWORD_SCRYPT_P,
        dklen=64,
    )


def password_reset_mail_settings():
    required = ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "PUBLIC_BASE_URL")
    settings = {name: os.environ.get(name, "").strip() for name in required}
    missing = [name for name, value in settings.items() if not value]
    if missing:
        raise ValueError("Password reset email is not configured on the server.")

    try:
        port = int(os.environ.get("SMTP_PORT", "587"))
    except ValueError as error:
        raise ValueError("SMTP_PORT must be a valid port number.") from error
    if not 1 <= port <= 65535:
        raise ValueError("SMTP_PORT must be a valid port number.")

    public_url = urlsplit(settings["PUBLIC_BASE_URL"])
    if (
        public_url.scheme not in ("https", "http")
        or not public_url.hostname
        or public_url.path not in ("", "/")
        or public_url.query
        or public_url.fragment
        or (
            public_url.scheme != "https"
            and public_url.hostname not in ("localhost", "127.0.0.1", "::1")
        )
    ):
        raise ValueError("PUBLIC_BASE_URL must be an HTTPS website URL.")

    return {
        "host": settings["SMTP_HOST"],
        "port": port,
        "username": settings["SMTP_USER"],
        "password": settings["SMTP_PASSWORD"],
        "sender": settings["SMTP_FROM"],
        "base_url": settings["PUBLIC_BASE_URL"].rstrip("/"),
    }


def send_password_reset_email(email, token, settings):
    reset_url = f"{settings['base_url']}/#reset={token}"
    message = EmailMessage()
    message["Subject"] = "Reset your tutor fee tracker password"
    message["From"] = settings["sender"]
    message["To"] = email
    message.set_content(
        "We received a request to reset your tutor fee tracker password.\n\n"
        f"Choose a new password using this one-time link (expires in one hour):\n{reset_url}\n\n"
        "If you did not request this change, you can ignore this email."
    )

    if settings["port"] in (465, 2465):
        with smtplib.SMTP_SSL(
            settings["host"],
            settings["port"],
            timeout=20,
            context=ssl.create_default_context(),
        ) as smtp:
            smtp.login(settings["username"], settings["password"])
            smtp.send_message(message)
        return

    with smtplib.SMTP(settings["host"], settings["port"], timeout=20) as smtp:
        smtp.ehlo()
        smtp.starttls(context=ssl.create_default_context())
        smtp.ehlo()
        smtp.login(settings["username"], settings["password"])
        smtp.send_message(message)


def reset_user_password(database_path, email, password):
    email = email.strip().casefold()
    if EMAIL_PATTERN.fullmatch(email) is None:
        raise ValueError("Enter a valid account email.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Use a password with at least {MIN_PASSWORD_LENGTH} characters.")

    initialize_database(database_path)
    with connect(database_path) as database:
        user = database.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if user is None:
            return False
        salt = secrets.token_bytes(16)
        database.execute(
            "UPDATE users SET password_salt = ?, password_hash = ? WHERE id = ?",
            (salt, password_digest(password, salt), user["id"]),
        )
        database.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
        database.execute("DELETE FROM password_reset_tokens WHERE user_id = ?", (user["id"],))
    return True


def valid_month(value):
    return isinstance(value, str) and MONTH_PATTERN.fullmatch(value) is not None


class PaymentHandler(BaseHTTPRequestHandler):
    server_version = "SirPaymentTracker/1.0"

    def log_message(self, format_string, *args):
        super().log_message(format_string, *args)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        )
        super().end_headers()

    def _json(self, status, payload, extra_headers=None):
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for name, value in extra_headers:
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(encoded)

    def _error(self, status, message):
        self._json(status, {"error": message})

    def _body(self):
        content_length = self.headers.get("Content-Length", "")
        if not content_length.isdecimal():
            self._error(HTTPStatus.BAD_REQUEST, "Invalid request body.")
            return None
        length = int(content_length)
        if length > MAX_REQUEST_SIZE:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request body is too large.")
            return None
        try:
            raw = self.rfile.read(length)
            value = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._error(HTTPStatus.BAD_REQUEST, "Request body must be valid JSON.")
            return None
        if not isinstance(value, dict):
            self._error(HTTPStatus.BAD_REQUEST, "Request body must be a JSON object.")
            return None
        return value

    def _same_origin(self):
        origin = self.headers.get("Origin")
        return origin is not None and urlsplit(origin).netloc == self.headers.get("Host")

    def _session_cookie(self, token, max_age):
        secure = getattr(self.server, "cookie_secure", False)
        value = (
            f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; "
            f"Max-Age={max_age}"
        )
        if secure:
            value += "; Secure"
        return ("Set-Cookie", value)

    def _create_session(self, user_id):
        token = secrets.token_urlsafe(32)
        expires_at = int(time.time()) + SESSION_LIFETIME
        with connect(self.server.database_path) as database:
            database.execute("DELETE FROM sessions WHERE expires_at <= ?", (int(time.time()),))
            database.execute(
                "INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                (hashlib.sha256(token.encode("ascii")).digest(), user_id, expires_at),
            )
        return self._session_cookie(token, SESSION_LIFETIME)

    def _clear_session_cookie(self):
        return self._session_cookie("", 0)

    def _user_id(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        if morsel is None or not morsel.value:
            return None
        token_hash = hashlib.sha256(morsel.value.encode("utf-8")).digest()
        now = int(time.time())
        with connect(self.server.database_path) as database:
            row = database.execute(
                "SELECT user_id FROM sessions WHERE token_hash = ? AND expires_at > ?",
                (token_hash, now),
            ).fetchone()
            if row is None:
                database.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                return None
            return row["user_id"]

    def _require_user(self):
        user_id = self._user_id()
        if user_id is None:
            self._error(HTTPStatus.UNAUTHORIZED, "Please sign in to continue.")
            return None
        return user_id

    def _read_tutor(self, database, tutor_id, user_id):
        return database.execute(
            "SELECT id, name, fee_paise, start_month FROM tutors WHERE id = ? AND user_id = ?",
            (tutor_id, user_id),
        ).fetchone()

    def _tutor_id_from_path(self, path, suffix=""):
        match = re.fullmatch(r"/api/tutors/([1-9]\d*)" + re.escape(suffix), path)
        return int(match.group(1)) if match else None

    def _serve_app(self):
        content = (APP_DIR / "index.html").read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            self._serve_app()
            return
        if path != "/api/me":
            self._error(HTTPStatus.NOT_FOUND, "Not found.")
            return

        user_id = self._require_user()
        if user_id is None:
            return
        with connect(self.server.database_path) as database:
            user = database.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()
            tutors = database.execute(
                "SELECT id, name, fee_paise, start_month FROM tutors "
                "WHERE user_id = ? ORDER BY id",
                (user_id,),
            ).fetchall()
            tutor_data = []
            for tutor in tutors:
                payments = database.execute(
                    "SELECT month, amount_paise, paid_at FROM payments "
                    "WHERE tutor_id = ? ORDER BY month DESC",
                    (tutor["id"],),
                ).fetchall()
                tutor_data.append({
                    "id": tutor["id"],
                    "name": tutor["name"],
                    "feePaise": tutor["fee_paise"],
                    "startMonth": tutor["start_month"],
                    "payments": [
                        {"month": payment["month"], "amountPaise": payment["amount_paise"], "paidAt": payment["paid_at"]}
                        for payment in payments
                    ],
                })
        if user is None:
            self._error(HTTPStatus.UNAUTHORIZED, "Please sign in to continue.")
            return
        self._json(HTTPStatus.OK, {"email": user["email"], "tutors": tutor_data})

    def do_POST(self):
        path = urlsplit(self.path).path
        if not self._same_origin():
            self._error(HTTPStatus.FORBIDDEN, "Request origin could not be verified.")
            return
        body = self._body()
        if body is None:
            return

        if path in ("/api/register", "/api/login"):
            self._authenticate(path, body)
            return
        if path == "/api/forgot-password":
            self._request_password_reset(body)
            return
        if path == "/api/reset-password":
            self._complete_password_reset(body)
            return
        if path == "/api/logout":
            self._logout()
            return
        if path == "/api/tutors":
            self._create_tutor(body)
            return
        match = re.fullmatch(r"/api/tutors/([1-9]\d*)/payments/(\d{4}-(?:0[1-9]|1[0-2]))", path)
        if match:
            self._mark_payment(int(match.group(1)), match.group(2))
            return
        self._error(HTTPStatus.NOT_FOUND, "Not found.")

    def _request_password_reset(self, body):
        email = body.get("email")
        if not isinstance(email, str):
            self._error(HTTPStatus.BAD_REQUEST, "Enter your email address first.")
            return
        email = email.strip().casefold()
        if not email:
            self._error(HTTPStatus.BAD_REQUEST, "Enter your email address first.")
            return
        if len(email) > 254 or EMAIL_PATTERN.fullmatch(email) is None:
            self._error(HTTPStatus.BAD_REQUEST, "Enter a valid email address.")
            return
        try:
            mail_settings = password_reset_mail_settings()
        except ValueError as error:
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, str(error))
            return

        now = int(time.time())
        email_hash = hashlib.sha256(email.encode("utf-8")).digest()
        token = None
        user_id = None
        with connect(self.server.database_path) as database:
            database.execute(
                "DELETE FROM password_reset_requests WHERE window_started_at < ?",
                (now - 24 * PASSWORD_RESET_WINDOW,),
            )
            rate = database.execute(
                "SELECT window_started_at, request_count FROM password_reset_requests "
                "WHERE email_hash = ?",
                (email_hash,),
            ).fetchone()
            rate_limited = (
                rate is not None
                and now - rate["window_started_at"] < PASSWORD_RESET_WINDOW
                and rate["request_count"] >= PASSWORD_RESET_LIMIT
            )
            if not rate_limited:
                if rate is not None and now - rate["window_started_at"] < PASSWORD_RESET_WINDOW:
                    database.execute(
                        "UPDATE password_reset_requests SET request_count = request_count + 1 "
                        "WHERE email_hash = ?",
                        (email_hash,),
                    )
                else:
                    database.execute(
                        "INSERT INTO password_reset_requests(email_hash, window_started_at, request_count) "
                        "VALUES (?, ?, 1) ON CONFLICT(email_hash) DO UPDATE SET "
                        "window_started_at = excluded.window_started_at, request_count = 1",
                        (email_hash, now),
                    )
                user = database.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
                if user is not None:
                    user_id = user["id"]
                    token = secrets.token_urlsafe(32)
                    database.execute(
                        "DELETE FROM password_reset_tokens WHERE user_id = ? OR expires_at <= ?",
                        (user_id, now),
                    )
                    database.execute(
                        "INSERT INTO password_reset_tokens(token_hash, user_id, expires_at) "
                        "VALUES (?, ?, ?)",
                        (
                            hashlib.sha256(token.encode("ascii")).digest(),
                            user_id,
                            now + PASSWORD_RESET_LIFETIME,
                        ),
                    )

        if rate_limited:
            self._error(
                HTTPStatus.TOO_MANY_REQUESTS,
                "Too many password reset requests. Please try again later.",
            )
            return
        if token is not None:
            try:
                send_password_reset_email(email, token, mail_settings)
            except (OSError, smtplib.SMTPException) as error:
                with connect(self.server.database_path) as database:
                    database.execute(
                        "DELETE FROM password_reset_tokens WHERE user_id = ?",
                        (user_id,),
                    )
                self.log_error("Could not send password reset email: %s", error)
                self._error(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    "We could not send the reset email. Please try again later.",
                )
                return
        self._json(
            HTTPStatus.OK,
            {"message": "If an account exists for that email, a password reset link has been sent."},
        )

    def _complete_password_reset(self, body):
        token = body.get("token")
        password = body.get("password")
        if not isinstance(token, str) or not token or len(token) > 256:
            self._error(HTTPStatus.BAD_REQUEST, "This reset link is invalid or expired. Request another one.")
            return
        if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
            self._error(
                HTTPStatus.BAD_REQUEST,
                f"Use a password with at least {MIN_PASSWORD_LENGTH} characters.",
            )
            return
        if len(password) > 1024:
            self._error(HTTPStatus.BAD_REQUEST, "Password cannot exceed 1024 characters.")
            return

        token_hash = hashlib.sha256(token.encode("utf-8")).digest()
        now = int(time.time())
        with connect(self.server.database_path) as database:
            reset = database.execute(
                "SELECT user_id FROM password_reset_tokens WHERE token_hash = ? AND expires_at > ?",
                (token_hash, now),
            ).fetchone()
            if reset is None:
                self._error(
                    HTTPStatus.BAD_REQUEST,
                    "This reset link is invalid or expired. Request another one.",
                )
                return
            salt = secrets.token_bytes(16)
            database.execute(
                "UPDATE users SET password_salt = ?, password_hash = ? WHERE id = ?",
                (salt, password_digest(password, salt), reset["user_id"]),
            )
            database.execute("DELETE FROM sessions WHERE user_id = ?", (reset["user_id"],))
            database.execute("DELETE FROM password_reset_tokens WHERE user_id = ?", (reset["user_id"],))
        self._json(HTTPStatus.OK, {"message": "Password updated. Sign in with your new password."})

    def do_PUT(self):
        path = urlsplit(self.path).path
        if not self._same_origin():
            self._error(HTTPStatus.FORBIDDEN, "Request origin could not be verified.")
            return
        body = self._body()
        if body is None:
            return
        match = re.fullmatch(r"/api/tutors/([1-9]\d*)", path)
        if match:
            self._update_tutor(int(match.group(1)), body)
            return
        self._error(HTTPStatus.NOT_FOUND, "Not found.")

    def do_DELETE(self):
        path = urlsplit(self.path).path
        if not self._same_origin():
            self._error(HTTPStatus.FORBIDDEN, "Request origin could not be verified.")
            return
        match = re.fullmatch(
            r"/api/tutors/([1-9]\d*)/payments/(\d{4}-(?:0[1-9]|1[0-2]))",
            path,
        )
        if not match:
            self._error(HTTPStatus.NOT_FOUND, "Not found.")
            return
        user_id = self._require_user()
        if user_id is None:
            return
        tutor_id, month = int(match.group(1)), match.group(2)
        with connect(self.server.database_path) as database:
            if self._read_tutor(database, tutor_id, user_id) is None:
                self._error(HTTPStatus.NOT_FOUND, "Tutor not found.")
                return
            database.execute(
                "DELETE FROM payments WHERE tutor_id = ? AND month = ?",
                (tutor_id, month),
            )
        self._json(HTTPStatus.OK, {"ok": True})

    def _authenticate(self, path, body):
        email = body.get("email")
        password = body.get("password")
        if not isinstance(email, str) or not isinstance(password, str):
            self._error(HTTPStatus.BAD_REQUEST, "Enter your email and password.")
            return
        email = email.strip().casefold()
        if len(email) > 254 or EMAIL_PATTERN.fullmatch(email) is None or len(password) > 1024:
            self._error(HTTPStatus.BAD_REQUEST, "Enter a valid email and password.")
            return

        with connect(self.server.database_path) as database:
            user = database.execute(
                "SELECT id, password_salt, password_hash FROM users WHERE email = ?",
                (email,),
            ).fetchone()
            if path == "/api/register":
                if len(password) < MIN_PASSWORD_LENGTH:
                    self._error(
                        HTTPStatus.BAD_REQUEST,
                        f"Use a password with at least {MIN_PASSWORD_LENGTH} characters.",
                    )
                    return
                if user is not None:
                    self._error(HTTPStatus.CONFLICT, "An account with that email already exists.")
                    return
                salt = secrets.token_bytes(16)
                password_hash = password_digest(password, salt)
                cursor = database.execute(
                    "INSERT INTO users(email, password_salt, password_hash, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (email, salt, password_hash, int(time.time())),
                )
                user_id = cursor.lastrowid
            else:
                if user is None:
                    password_digest(password, bytes(16))
                    self._error(HTTPStatus.UNAUTHORIZED, "Email or password is incorrect.")
                    return
                candidate = password_digest(password, user["password_salt"])
                if not hmac.compare_digest(candidate, user["password_hash"]):
                    self._error(HTTPStatus.UNAUTHORIZED, "Email or password is incorrect.")
                    return
                user_id = user["id"]
        cookie = self._create_session(user_id)
        self._json(HTTPStatus.OK, {"ok": True}, [cookie])

    def _logout(self):
        cookie = SimpleCookie()
        cookie.load(self.headers.get("Cookie", ""))
        morsel = cookie.get(SESSION_COOKIE)
        if morsel is not None and morsel.value:
            token_hash = hashlib.sha256(morsel.value.encode("utf-8")).digest()
            with connect(self.server.database_path) as database:
                database.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
        self._json(HTTPStatus.OK, {"ok": True}, [self._clear_session_cookie()])

    def _tutor_values(self, body):
        name = body.get("name")
        fee = body.get("fee")
        start_month = body.get("startMonth")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60:
            return None, "Enter a tutor name (up to 60 characters)."
        if isinstance(fee, bool) or not isinstance(fee, (int, float)) or not 0 <= fee <= 1_000_000_000:
            return None, "Enter a monthly fee between ₹0 and ₹1,000,000,000."
        if not valid_month(start_month):
            return None, "Choose a valid tuition start month."
        fee_paise = round(fee * 100)
        if fee_paise > 100_000_000_000:
            return None, "The monthly fee is too large."
        return (name.strip(), fee_paise, start_month), None

    def _create_tutor(self, body):
        user_id = self._require_user()
        if user_id is None:
            return
        values, error = self._tutor_values(body)
        if error:
            self._error(HTTPStatus.BAD_REQUEST, error)
            return
        name, fee_paise, start_month = values
        with connect(self.server.database_path) as database:
            count = database.execute("SELECT COUNT(*) FROM tutors WHERE user_id = ?", (user_id,)).fetchone()[0]
            if count >= 50:
                self._error(HTTPStatus.CONFLICT, "You can add up to 50 tutors.")
                return
            try:
                cursor = database.execute(
                    "INSERT INTO tutors(user_id, name, fee_paise, start_month) VALUES (?, ?, ?, ?)",
                    (user_id, name, fee_paise, start_month),
                )
            except sqlite3.IntegrityError:
                self._error(HTTPStatus.CONFLICT, "A tutor with that name already exists.")
                return
            tutor_id = cursor.lastrowid
        self._json(HTTPStatus.CREATED, {"id": tutor_id})

    def _update_tutor(self, tutor_id, body):
        user_id = self._require_user()
        if user_id is None:
            return
        values, error = self._tutor_values(body)
        if error:
            self._error(HTTPStatus.BAD_REQUEST, error)
            return
        name, fee_paise, start_month = values
        with connect(self.server.database_path) as database:
            if self._read_tutor(database, tutor_id, user_id) is None:
                self._error(HTTPStatus.NOT_FOUND, "Tutor not found.")
                return
            try:
                database.execute(
                    "UPDATE tutors SET name = ?, fee_paise = ?, start_month = ? "
                    "WHERE id = ? AND user_id = ?",
                    (name, fee_paise, start_month, tutor_id, user_id),
                )
            except sqlite3.IntegrityError:
                self._error(HTTPStatus.CONFLICT, "A tutor with that name already exists.")
                return
        self._json(HTTPStatus.OK, {"ok": True})

    def _mark_payment(self, tutor_id, month):
        user_id = self._require_user()
        if user_id is None:
            return
        with connect(self.server.database_path) as database:
            tutor = self._read_tutor(database, tutor_id, user_id)
            if tutor is None:
                self._error(HTTPStatus.NOT_FOUND, "Tutor not found.")
                return
            if month < tutor["start_month"]:
                self._error(HTTPStatus.BAD_REQUEST, "This tuition has not started for that month.")
                return
            database.execute(
                "INSERT INTO payments(tutor_id, month, amount_paise, paid_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(tutor_id, month) DO UPDATE SET "
                "amount_paise = excluded.amount_paise, paid_at = excluded.paid_at",
                (tutor_id, month, tutor["fee_paise"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
            )
        self._json(HTTPStatus.OK, {"ok": True})

    def do_OPTIONS(self):
        self._error(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed.")


def main():
    parser = argparse.ArgumentParser(description="Run the tutor fee tracker.")
    subcommands = parser.add_subparsers(dest="command")
    reset_parser = subcommands.add_parser(
        "reset-password",
        help="securely set a new password for an account",
    )
    reset_parser.add_argument("email", help="email address used for the account")
    arguments = parser.parse_args()
    database_path = Path(os.environ.get("APP_DB", DATABASE_PATH))

    if arguments.command == "reset-password":
        initialize_database(database_path)
        new_password = getpass.getpass("New password (at least 10 characters): ")
        confirmation = getpass.getpass("Confirm new password: ")
        if new_password != confirmation:
            parser.error("The passwords do not match.")
        try:
            reset = reset_user_password(database_path, arguments.email, new_password)
        except ValueError as error:
            parser.error(str(error))
        if not reset:
            print(f"No account was found for {arguments.email}.", file=sys.stderr)
            raise SystemExit(1)
        print("Password updated. Existing sessions for this account have been signed out.")
        return

    initialize_database(database_path)
    host = os.environ.get("APP_HOST", "127.0.0.1")
    port = int(os.environ.get("APP_PORT", os.environ.get("PORT", "8000")))
    cookie_secure = os.environ.get("APP_COOKIE_SECURE", "0").casefold() in ("1", "true", "yes")
    server = ThreadingHTTPServer((host, port), PaymentHandler)
    server.database_path = database_path
    server.cookie_secure = cookie_secure
    print(f"Payment tracker running at http://{host}:{port}/")
    print(f"SQLite data file: {database_path}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping payment tracker.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
