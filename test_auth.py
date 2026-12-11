import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import auth
from atlas import app


class AuthTests(unittest.TestCase):
    def test_protected_dashboard_account_setup_login_and_logout(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            auth, "ACCOUNT", Path(directory) / "account.sqlite3"
        ), patch.object(auth, "sessions", {}), patch("auth.time.monotonic", return_value=100):
            app.state.next_auth_attempt = 0
            app.state.feeds = {}
            client = TestClient(app, base_url="http://127.0.0.1:130", follow_redirects=False)
            origin = {"Origin": "http://127.0.0.1:130"}
            self.assertEqual(client.get("/").headers["location"], "/login")
            self.assertEqual(client.get("/api/market").status_code, 401)
            self.assertIn("创建本机账户", client.get("/login").text)
            data = {"username": "atlas-test", "password": "test-password-123", "mode": "setup"}
            self.assertEqual(client.post("/login", data=data).status_code, 403)
            created = client.post("/login", data=data, headers=origin)
            self.assertEqual(created.status_code, 303)
            self.assertIn("HttpOnly", created.headers["set-cookie"])
            self.assertNotIn(data["password"].encode(), auth.ACCOUNT.read_bytes())
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(client.get("/api/market").status_code, 200)
            self.assertEqual(client.post("/logout", headers=origin).status_code, 303)
            self.assertEqual(client.get("/api/market").status_code, 401)
            self.assertIn("登录仪表盘", client.get("/login").text)
            data["mode"] = "login"
            app.state.next_auth_attempt = 0
            self.assertEqual(client.post("/login", data={**data, "password": "bad"}, headers=origin).status_code, 401)
            app.state.next_auth_attempt = 0
            self.assertEqual(client.post("/login", data=data, headers=origin).status_code, 303)
