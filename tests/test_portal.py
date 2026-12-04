import asyncio
import json
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi import FastAPI
from pydantic import SecretStr

from app.portal import install_portal, password_hash, settings


async def request(app, path, method="GET", cookie="", fields=None, origin="http://demo", payload=None, include_body=False):
    sent = []
    delivered = False

    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": json.dumps(payload).encode() if payload is not None else urlencode(fields or {}).encode(), "more_body": False}
        await asyncio.Event().wait()

    async def send(value):
        sent.append(value)

    await app({"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
               "path": path, "query_string": b"", "headers": [(b"host", b"demo"),
               (b"origin", origin.encode()), (b"cookie", cookie.encode()),
               (b"content-type", b"application/json" if payload is not None else b"application/x-www-form-urlencoded")],
               "client": ("127.0.0.1", 12345), "server": ("demo", 80)}, receive, send)
    start = sent[0]
    if include_body:
        return start["status"], b"".join(message.get("body", b"") for message in sent)
    return start["status"], dict(start["headers"])


class PortalTests(unittest.IsolatedAsyncioTestCase):
    async def test_role_selector_is_only_rendered_in_local_and_demo(self):
        app = FastAPI()
        install_portal(app)
        with patch.object(settings, "session_secret", SecretStr("x" * 32)):
            for env in ("local", "demo", "production", "staging", ""):
                with self.subTest(env=env), patch.object(settings, "env", env):
                    for method in ("GET", "POST"):
                        status, body = await request(app, "/login", method,
                            fields={"username": "platform"}, include_body=True)
                        self.assertEqual(status, 200 if method == "GET" else 401)
                        self.assertIn(b'name="password"', body)
                        self.assertEqual(b'Demo Role Selector' in body, env in {"local", "demo"})
                        self.assertEqual(b'/static/login.js' in body, env in {"local", "demo"})
                        for role in ("platform", "business", "crm"):
                            self.assertEqual(f'data-demo-user="{role}"'.encode() in body, env in {"local", "demo"})

    async def test_role_login_isolation_and_csrf(self):
        app = FastAPI()
        install_portal(app)

        @app.get("/api/dags")
        def dags():
            return []

        accounts = {role: {"role": role, "salt": "ab" * 16,
                           "hash": password_hash("test-secret", bytes.fromhex("ab" * 16))}
                    for role in ("platform", "business", "crm")}
        with patch.object(settings, "login_users", SecretStr(json.dumps(accounts))), \
             patch.object(settings, "session_secret", SecretStr("x" * 32)):
            self.assertEqual((await request(app, "/api/dags"))[0], 401)
            self.assertEqual((await request(app, "/api/crm"))[0], 401)
            for role, page, allowed in [("platform", "/", "/api/dags"),
                                        ("business", "/management", "/management"),
                                        ("crm", "/crm", "/crm")]:
                status, headers = await request(app, "/login", "POST",
                                                fields={"username": role, "password": "test-secret"})
                self.assertEqual(status, 303)
                self.assertEqual(headers[b"location"].decode(), page)
                self.assertIn(b"HttpOnly", headers[b"set-cookie"])
                self.assertIn(b"Secure", headers[b"set-cookie"])
                cookie = headers[b"set-cookie"].decode().split(";")[0]
                self.assertEqual((await request(app, allowed, cookie=cookie))[0], 200)
                for dashboard in ("/management", "/crm"):
                    page_status, page_body = await request(app, dashboard, cookie=cookie, include_body=True)
                    self.assertEqual(page_status, 200 if dashboard == page else 403)
                    self.assertEqual(b'id="wellness-assistant-open"' in page_body, dashboard == page)
                for denied in {"/api/dags", "/api/management", "/api/crm"} - {
                    {"platform": "/api/dags", "business": "/api/management", "crm": "/api/crm"}[role]
                }:
                    self.assertEqual((await request(app, denied, cookie=cookie))[0], 403)
                self.assertEqual((await request(app, "/logout", "POST", cookie, origin="http://other"))[0], 403)
                self.assertEqual((await request(app, "/api/dags", cookie=cookie + "x"))[0], 401)
                self.assertEqual((await request(app, "/logout", "POST", cookie))[0], 303)
                _, logout_headers = await request(app, "/logout", "POST", cookie)
                self.assertIn(b"Max-Age=0", logout_headers[b"set-cookie"])
