import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from server import (
    PaymentHandler,
    initialize_database,
    reset_user_password,
    send_password_reset_email,
)


class PaymentServerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "payments.sqlite3"
        initialize_database(self.database_path)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), PaymentHandler)
        self.server.database_path = self.database_path
        self.server.cookie_secure = False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host, self.port = self.server.server_address
        self.cookie = None

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.temp_dir.cleanup()

    def request(self, method, path, body=None):
        connection = http.client.HTTPConnection(self.host, self.port)
        headers = {"Origin": f"http://{self.host}:{self.port}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if self.cookie:
            headers["Cookie"] = self.cookie
        encoded = json.dumps(body) if body is not None else None
        connection.request(method, path, body=encoded, headers=headers)
        response = connection.getresponse()
        payload = response.read()
        set_cookie = response.getheader("Set-Cookie")
        if set_cookie:
            self.cookie = set_cookie.split(";", 1)[0]
        result = json.loads(payload) if payload else None
        connection.close()
        return response.status, result

    def register(self, email="student@example.com", password="correct horse battery"):
        return self.request(
            "POST",
            "/api/register",
            {"email": email, "password": password},
        )

    def test_account_keeps_multiple_tutors_and_separate_payment_history(self):
        status, _ = self.register()
        self.assertEqual(status, 200)

        status, first = self.request("POST", "/api/tutors", {
            "name": "Mr. Rao",
            "fee": 1250.5,
            "startMonth": "2025-09",
        })
        self.assertEqual(status, 201)
        status, second = self.request("POST", "/api/tutors", {
            "name": "Ms. Sen",
            "fee": 900,
            "startMonth": "2026-01",
        })
        self.assertEqual(status, 201)

        status, _ = self.request("POST", f"/api/tutors/{first['id']}/payments/2025-08", {})
        self.assertEqual(status, 400)
        status, _ = self.request("POST", f"/api/tutors/{first['id']}/payments/2025-09", {})
        self.assertEqual(status, 200)

        status, profile = self.request("GET", "/api/me")
        self.assertEqual(status, 200)
        self.assertEqual([tutor["name"] for tutor in profile["tutors"]], ["Mr. Rao", "Ms. Sen"])
        self.assertEqual(profile["tutors"][0]["feePaise"], 125050)
        self.assertEqual(profile["tutors"][0]["payments"][0]["month"], "2025-09")
        self.assertEqual(profile["tutors"][1]["payments"], [])

        self.request("POST", "/api/logout", {})
        status, _ = self.request("POST", "/api/login", {
            "email": "STUDENT@example.com",
            "password": "correct horse battery",
        })
        self.assertEqual(status, 200)
        status, restored = self.request("GET", "/api/me")
        self.assertEqual(status, 200)
        self.assertEqual(len(restored["tutors"]), 2)

    def test_accounts_cannot_access_another_users_tutors(self):
        self.assertEqual(self.register()[0], 200)
        status, tutor = self.request("POST", "/api/tutors", {
            "name": "Private tutor",
            "fee": 1000,
            "startMonth": "2026-01",
        })
        self.assertEqual(status, 201)

        self.request("POST", "/api/logout", {})
        self.assertEqual(self.register("other@example.com")[0], 200)
        status, profile = self.request("GET", "/api/me")
        self.assertEqual(status, 200)
        self.assertEqual(profile["tutors"], [])
        status, _ = self.request("POST", f"/api/tutors/{tutor['id']}/payments/2026-01", {})
        self.assertEqual(status, 404)

    def test_login_rejects_wrong_password(self):
        self.assertEqual(self.register()[0], 200)
        self.request("POST", "/api/logout", {})
        status, payload = self.request("POST", "/api/login", {
            "email": "student@example.com",
            "password": "incorrect password",
        })
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"], "Email or password is incorrect.")

    def test_password_reset_preserves_account_data_and_revokes_existing_sessions(self):
        self.assertEqual(self.register()[0], 200)
        status, tutor = self.request("POST", "/api/tutors", {
            "name": "Ms. Das",
            "fee": 800,
            "startMonth": "2026-02",
        })
        self.assertEqual(status, 201)

        self.assertTrue(reset_user_password(
            self.database_path,
            "STUDENT@example.com",
            "a-new-secure-password",
        ))
        status, _ = self.request("GET", "/api/me")
        self.assertEqual(status, 401)

        self.cookie = None
        status, _ = self.request("POST", "/api/login", {
            "email": "student@example.com",
            "password": "correct horse battery",
        })
        self.assertEqual(status, 401)
        status, _ = self.request("POST", "/api/login", {
            "email": "student@example.com",
            "password": "a-new-secure-password",
        })
        self.assertEqual(status, 200)
        status, profile = self.request("GET", "/api/me")
        self.assertEqual(status, 200)
        self.assertEqual(profile["tutors"][0]["id"], tutor["id"])
        self.assertEqual(profile["tutors"][0]["name"], "Ms. Das")

    def test_password_reset_rejects_unknown_accounts_and_short_passwords(self):
        with self.assertRaises(ValueError):
            reset_user_password(self.database_path, "student@example.com", "short")
        self.assertFalse(reset_user_password(
            self.database_path,
            "missing@example.com",
            "a-new-secure-password",
        ))

    def test_forgot_password_sends_one_time_link_and_preserves_payment_data(self):
        self.assertEqual(self.register()[0], 200)
        status, tutor = self.request("POST", "/api/tutors", {
            "name": "Ms. Ray",
            "fee": 1200,
            "startMonth": "2026-01",
        })
        self.assertEqual(status, 201)

        settings = {
            "host": "smtp.example.com",
            "port": 587,
            "username": "user",
            "password": "secret",
            "sender": "Tutor Tracker <noreply@example.com>",
            "base_url": "https://tracker.example.com",
        }
        with patch("server.password_reset_mail_settings", return_value=settings), \
                patch("server.send_password_reset_email") as send_email:
            status, payload = self.request(
                "POST",
                "/api/forgot-password",
                {"email": "STUDENT@example.com"},
            )
            self.assertEqual(status, 200)
            self.assertIn("If an account exists", payload["message"])
            send_email.assert_called_once()
            token = send_email.call_args.args[1]

        status, _ = self.request("POST", "/api/reset-password", {
            "token": token,
            "password": "a-new-secure-password",
        })
        self.assertEqual(status, 200)
        status, _ = self.request("GET", "/api/me")
        self.assertEqual(status, 401)

        status, _ = self.request("POST", "/api/reset-password", {
            "token": token,
            "password": "another-secure-password",
        })
        self.assertEqual(status, 400)

        self.cookie = None
        status, _ = self.request("POST", "/api/login", {
            "email": "student@example.com",
            "password": "a-new-secure-password",
        })
        self.assertEqual(status, 200)
        status, profile = self.request("GET", "/api/me")
        self.assertEqual(status, 200)
        self.assertEqual(profile["tutors"][0]["id"], tutor["id"])

    def test_forgot_password_requires_email_and_does_not_reveal_unknown_accounts(self):
        status, payload = self.request("POST", "/api/forgot-password", {"email": ""})
        self.assertEqual(status, 400)
        self.assertIn("Enter your email", payload["error"])

        with patch("server.password_reset_mail_settings", return_value={}), \
                patch("server.send_password_reset_email") as send_email:
            status, payload = self.request("POST", "/api/forgot-password", {
                "email": "unknown@example.com",
            })
        self.assertEqual(status, 200)
        self.assertIn("If an account exists", payload["message"])
        send_email.assert_not_called()

    def test_reset_email_contains_fragment_token_and_uses_provider_api(self):
        settings = {
            "api_key": "api-secret",
            "sender_email": "sender@example.com",
            "sender_name": "Tutor Tracker",
            "base_url": "https://tracker.example.com",
        }
        with patch("server.urllib.request.urlopen") as send_request:
            send_request.return_value.__enter__.return_value.status = 201
            send_password_reset_email("student@example.com", "one-time-token", settings)

        request = send_request.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.brevo.com/v3/smtp/email")
        headers = {name.lower(): value for name, value in request.header_items()}
        self.assertEqual(headers["api-key"], "api-secret")
        message = json.loads(request.data)
        self.assertEqual(message["to"][0]["email"], "student@example.com")
        self.assertIn(
            "https://tracker.example.com/#reset=one-time-token",
            message["textContent"],
        )

    def test_forgot_password_requests_are_rate_limited(self):
        self.assertEqual(self.register()[0], 200)
        settings = {"host": "smtp.example.com"}
        with patch("server.password_reset_mail_settings", return_value=settings), \
                patch("server.send_password_reset_email") as send_email:
            for _ in range(3):
                status, _ = self.request("POST", "/api/forgot-password", {
                    "email": "student@example.com",
                })
                self.assertEqual(status, 200)
            status, payload = self.request("POST", "/api/forgot-password", {
                "email": "student@example.com",
            })
        self.assertEqual(status, 429)
        self.assertIn("try again later", payload["error"])
        self.assertEqual(send_email.call_count, 3)


if __name__ == "__main__":
    unittest.main()
