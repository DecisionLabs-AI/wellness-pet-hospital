"""Authentication and role-specific views in the existing FastAPI application."""
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from typing import Literal

from .config import settings
from .db import connection

ROLES = {"platform": "/", "business": "/management", "crm": "/crm"}
DEMO_PASSWORDS = {role: f"wph-demo-{role}" for role in ROLES}
LOCAL_DEMO_PASSWORDS = {role: secrets.token_urlsafe(24) for role in ROLES}
COOKIE = "wph_session"
TTL = 8 * 3600
STATIC = Path(__file__).parent / "static"
FORM = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Wellness Pet · Sign in</title><link rel="stylesheet" href="/static/login.css?v=20261126-login1">
<link rel="icon" type="image/svg+xml" href="/static/favicon-ops.svg?v=paw1"><link rel="icon" type="image/png" sizes="32x32" href="/static/favicon-ops-32.png?v=paw1"><link rel="apple-touch-icon" href="/static/apple-touch-icon-ops.png?v=paw1"></head>
<body class="login-page"><main class="login">
<div class="login-brand"><svg class="login-paw" width="30" height="30" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="4" r="2"/><circle cx="18" cy="8" r="2"/><circle cx="20" cy="16" r="2"/><path d="M9 10a5 5 0 0 1 5 5v3.5a3.5 3.5 0 0 1-6.84 1.045Q6.52 17.48 4.46 16.84A3.5 3.5 0 0 1 5.5 10Z"/></svg><p>WELLNESS PET HOSPITAL</p></div>
<h1>Sign in</h1><div class="login-alert" role="alert">{error}</div>{selector}
<form method="post" action="/login"><label><span class="login-label"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>Username</span><input name="username" autocomplete="username" required></label>
<label><span class="login-label"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>Password</span><span class="login-password"><input type="password" name="password" autocomplete="current-password" required><button type="button" class="login-reveal" aria-label="Show password" aria-pressed="false" title="Show password"><svg class="eye-open" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/></svg><svg class="eye-closed" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49"/><path d="M14.084 14.158a3 3 0 0 1-4.242-4.242"/><path d="M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143"/><path d="m2 2 20 20"/></svg></button></span></label>
<button type="submit" class="login-submit">Sign in<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14"/><path d="m12 5 7 7-7 7"/></svg></button></form></main>
<script src="/static/login-form.js?v=20261126-login1" defer></script></body></html>"""

ROLE_ICONS = {
    "platform": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5V19A9 3 0 0 0 21 19V5"/><path d="M3 12A9 3 0 0 0 21 12"/></svg>',
    "business": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 3v16a2 2 0 0 0 2 2h16"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/></svg>',
    "crm": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
}


def _role_card(role, title, detail):
    return (f'<button type="button" class="role-card" data-demo-user="{role}" aria-pressed="false">'
            f'<span class="role-icon">{ROLE_ICONS[role]}</span><span class="role-text"><strong>{title}</strong>'
            f'<small>{detail}</small></span><span class="role-radio" aria-hidden="true"></span></button>')


DEMO_SELECTOR = ("""<section class="demo-roles" aria-labelledby="demo-roles-title">
<h2 id="demo-roles-title">Demo Role Selector</h2>
<p>Choose a role to fill in the username and its default demo password, if configured.</p>"""
                 + _role_card("platform", "Data Platform", "DAGs · Monitoring · ML Observability")
                 + _role_card("business", "Business", "Management Dashboard")
                 + _role_card("crm", "OPS/CRM", "CRM Operations Dashboard")
                 + """</section><script src="/static/login.js?v=20261126-login1" defer></script>""")


def local_demo_passwords(request):
    if (request is None or os.getenv("WPH_LOCAL_ROLE_AUTOFILL") != "1"
            or settings.env.strip().lower() != "demo"
            or request.url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or not request.client or request.client.host not in {"127.0.0.1", "::1"}
            or "forwarded" in request.headers
            or any(name.startswith("x-forwarded-") for name in request.headers)):
        return {}
    accounts = users()
    return {role: password for role, password in LOCAL_DEMO_PASSWORDS.items()
            if isinstance(accounts.get(role), dict) and accounts[role].get("role") == role}


def login_response(error="", status_code=200, headers=None, request=None):
    selector = DEMO_SELECTOR if settings.env.strip().lower() in {"local", "demo"} else ""
    if selector:
        for role, password in local_demo_passwords(request).items():
            selector = selector.replace(f'data-demo-user="{role}"',
                                        f'data-demo-user="{role}" data-demo-password="{password}"')
    return HTMLResponse(FORM.format(error=error, selector=selector), status_code=status_code,
                        headers={"Cache-Control": "no-store", **(headers or {})})


def users():
    try:
        config = json.loads(settings.login_users.get_secret_value() or "{}")
        return config if isinstance(config, dict) else {}
    except ValueError:
        return {}


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()


def authenticate(username, password):
    if (settings.env.strip().lower() not in {"local", "demo"}
            and password in DEMO_PASSWORDS.values()):
        return None
    entry = users().get(username, {})
    try:
        salt = bytes.fromhex(entry.get("salt", "00" * 16))
        valid = hmac.compare_digest(password_hash(password, salt), entry.get("hash", "0" * 128))
        return entry.get("role") if valid and entry.get("role") in ROLES else None
    except (AttributeError, TypeError, ValueError):
        return None


def sign(payload):
    key = settings.session_secret.get_secret_value()
    return hmac.new(key.encode(), payload.encode(), "sha256").hexdigest()


def session(request):
    if len(settings.session_secret.get_secret_value()) < 32:
        return None
    token = request.cookies.get(COOKIE, "")
    try:
        username, expires, nonce, signature = token.split(".")
        payload = ".".join((username, expires, nonce))
        if not hmac.compare_digest(signature, sign(payload)) or int(expires) <= time.time():
            return None
        role = users().get(username, {}).get("role")
        return (username, role) if role in ROLES else None
    except (ValueError, AttributeError):
        return None


class Review(BaseModel):
    status: Literal["Pending", "Investigating", "Reviewed", "No action"]
    note: str = ""
    run_id: str


def crm_data():
    from dashboard.data_loader import load_published_snapshot
    from .pipeline.tasks.dwh_to_crm import crm_root
    try:
        frame, segments, manifest = load_published_snapshot(crm_root())
        if manifest.get("source_destination") != "postgres" or not any(
            name in manifest["branch_name"].casefold() for name in ("สุขุมวิท", "sukhumvit")
        ):
            raise ValueError("A PostgreSQL snapshot is required")
        return frame, segments, manifest
    except (OSError, ValueError, KeyError):
        raise HTTPException(503, "Run wph_pet_model_score to publish a verified score snapshot.") from None


def score_metadata(manifest, queue):
    return {**{key: manifest[key] for key in ("score_as_of_date", "scored_at", "snapshot_id", "model_version")},
            "queue_updated_at": queue["queue_updated_at"] if queue else None,
            "queue_as_of_date": queue["queue_as_of_date"] if queue else None}


def pet_profiles(pet_keys):
    """Pet name and birth date from the warehouse (dim_pet, SCD Type 1, read-only) for the snapshot's pets.
    Optional enrichment: returns ({}, False) when PostgreSQL is unavailable; values are never invented."""
    from .pipeline.postgres_dwh import PostgresWarehouse, connect
    keys = sorted({int(key) for key in pet_keys})
    try:
        with connect(readonly=True) as conn:
            conn.execute("SET LOCAL statement_timeout = '10s'")
            found = conn.execute(
                f"SELECT pet_id, pet_name, birth_date FROM {PostgresWarehouse().table('dim_pet')} WHERE pet_id = ANY(%s)",
                (keys,)).fetchall()
    except Exception:
        return {}, False
    return {int(r["pet_id"]): {"pet_name": r["pet_name"] or None,
                               "birth_date": r["birth_date"].isoformat() if hasattr(r["birth_date"], "isoformat") else r["birth_date"]}
            for r in found}, True


def review_connection():
    # Operational workflow state only; analytical facts remain in PostgreSQL.
    return connection()


def install_portal(app):
    from collections import OrderedDict
    attempts = OrderedDict()

    @app.middleware("http")
    async def authorize(request, call_next):
        path = request.url.path
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if request.headers.get("origin") != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "Same-origin request required"}, status_code=403)
        if path == "/login" or path.startswith("/static/"):
            if path in {"/static/index.html", "/static/portal.html"}:
                return RedirectResponse("/", status_code=303)
            return await call_next(request)
        identity = session(request)
        if not identity:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Sign in required"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
        request.state.identity = identity
        role = identity[1]
        if path in {"/logout", "/dashboard"}:
            pass
        elif path in {"/management", "/api/management"}:
            if role != "business":
                return JSONResponse({"detail": "Business role required"}, status_code=403)
        elif path == "/crm" or path == "/api/crm" or path.startswith("/api/crm/"):
            if role != "crm":
                return JSONResponse({"detail": "OPS/CRM role required"}, status_code=403)
        elif role != "platform":
            if path == "/":
                return RedirectResponse(ROLES[role], status_code=303)
            return JSONResponse({"detail": "Data Platform role required"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        return login_response(request=request)

    @app.post("/login")
    async def login(request: Request):
        from starlette.concurrency import run_in_threadpool
        from starlette.responses import Response
        if len(settings.session_secret.get_secret_value()) < 32:
            return login_response("<p>Login is not configured.</p>", status_code=503)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                return Response(status_code=413)
            body.extend(chunk)
        fields = parse_qs(body.decode("utf-8", errors="replace"), max_num_fields=8) if body.count(b"&") < 8 else {}
        username = fields.get("username", [""])[0]
        password = fields.get("password", [""])[0]
        client = request.client.host if request.client else "unknown"
        now = time.monotonic()
        start, number = attempts.get(client, (now, 0))
        if now - start >= 60:
            start, number = now, 0
        if number >= 10:
            return login_response("<p>Too many attempts. Try again in a minute.</p>",
                                  status_code=429, headers={"Retry-After": "60"})
        attempts[client] = (start, number + 1)
        attempts.move_to_end(client)
        if len(attempts) > 2048:
            attempts.popitem(last=False)
        import re
        role = await run_in_threadpool(authenticate, username, password) if re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", username) else None
        demo_password = local_demo_passwords(request).get(username)
        if not role and demo_password and hmac.compare_digest(password.encode(), demo_password.encode()):
            role = username
        if not role:
            return login_response("<p>Invalid username or password.</p>", status_code=401, request=request)
        attempts.pop(client, None)
        payload = f"{username}.{int(time.time()) + TTL}.{secrets.token_hex(16)}"
        response = RedirectResponse(ROLES[role], status_code=303)
        response.set_cookie(COOKIE, payload + "." + sign(payload), max_age=TTL,
                            httponly=True, secure=settings.secure_cookies, samesite="strict")
        return response

    @app.post("/logout")
    def logout():
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE)
        return response

    @app.get("/dashboard")
    def dashboard(request: Request):
        return RedirectResponse(ROLES[request.state.identity[1]], status_code=303)

    @app.get("/management")
    @app.get("/crm")
    def page():
        return FileResponse(STATIC / "portal.html")

    @app.get("/api/management")
    def management(branch_id: int | None = None, all_branches: bool = False):
        from .management import metrics
        from .pipeline.tasks.crm_daily_ops import queue_for
        result = metrics(branch_id, all_branches=all_branches)
        result["crm_scoring"] = None
        try:
            frame, _, manifest = crm_data()
        except HTTPException as exc:
            if exc.status_code != 503:
                raise
            return result
        if (result.get("selected_branch") or {}).get("branch_id") != manifest["branch_id"]:
            return result
        queue = queue_for(manifest)
        def summary(pets):
            return {"pets": len(pets), "high_risk": int(pets.is_high_risk.sum()),
                    "priorities": {p: int(pets.priority_group.eq(p).sum()) for p in ("P1", "P2", "P3", "P4")},
                    "historical_value": float(pets.total_historical_revenue.sum())}
        result["crm_scoring"] = {
            **score_metadata(manifest, queue), "original": summary(frame),
            "actionable": summary(frame[~frame.anonymous_pet_id.isin(queue["returned"])]) if queue else None,
            "returned": len(queue["returned"]) if queue else None,
        }
        return result

    @app.get("/api/crm")
    def read_crm(branch_id: int | None = None):
        from .pipeline.tasks.crm_daily_ops import queue_for
        frame, segments, manifest = crm_data()
        published = {"branch_id": manifest["branch_id"], "branch_name": manifest["branch_name"]}
        if branch_id is not None and branch_id != published["branch_id"]:
            raise HTTPException(404, "Only Sukhumvit is available.")
        scope = {"branch": published["branch_name"], "selected_branch_id": published["branch_id"],
                 "branch_options": [published], "snapshot_available": True}
        queue = queue_for(manifest)
        frame = frame.assign(returned_on=frame.anonymous_pet_id.map((queue or {}).get("returned", {})).fillna(""))
        frame["is_actionable"] = frame.returned_on.eq("") & bool(queue)
        pet_ids = set(frame["anonymous_pet_id"])
        with review_connection() as conn:
            conn.execute(REVIEW_DDL)
            reviews = {r["pet_id"]: dict(r) for r in conn.execute(
                "SELECT pet_id,status,note,reviewed_by,reviewed_at FROM crm_review") if r["pet_id"] in pet_ids}
        cols = ["anonymous_pet_id", "priority_group", "predicted_personalized_nonreturn_risk",
                "total_historical_revenue", "last_qualifying_visit_date", "personalized_threshold_days",
                "days_since_last_visit_at_anchor", "is_high_risk", "is_high_value", "returned_on", "is_actionable"]
        # Verified-snapshot fields used by the Pet Overview recommendation (present in model-published snapshots).
        cols += [c for c in ("recommended_review_action", "service_history_latest_5_catalog_items_asof_anchor") if c in frame.columns]
        keys = frame["pet_key"].tolist() if "pet_key" in frame.columns else []
        profiles, profiles_available = pet_profiles(keys) if keys else ({}, False)
        frame["pet_name"] = [profiles.get(int(k), {}).get("pet_name") for k in keys] if keys else None
        frame["birth_date"] = [profiles.get(int(k), {}).get("birth_date") for k in keys] if keys else None
        cols += ["pet_name", "birth_date"]
        return {**scope, **score_metadata(manifest, queue), "run_id": manifest["run_id"], "as_of": manifest["as_of_date"],
                "pet_profiles_available": profiles_available,
                "segments": segments.to_dict("records"), "pets": frame[cols].to_dict("records"), "reviews": reviews}

    @app.put("/api/crm/reviews/{pet_id}")
    def save_review(pet_id: str, review: Review, request: Request):
        from .db import utc_now
        frame, _, manifest = crm_data()
        if review.run_id != manifest["run_id"]:
            raise HTTPException(409, "Scores changed. Refresh the queue before reviewing.")
        if not frame.anonymous_pet_id.eq(pet_id).any():
            raise HTTPException(404, "Pet is not in the verified queue")
        if len(review.note) > 500:
            raise HTTPException(422, "Note exceeds 500 characters")
        with review_connection() as conn:
            conn.execute(REVIEW_DDL)
            conn.execute("""INSERT INTO crm_review VALUES (?,?,?,?,?,?) ON CONFLICT(pet_id)
                DO UPDATE SET status=excluded.status,note=excluded.note,run_id=excluded.run_id,
                reviewed_by=excluded.reviewed_by,reviewed_at=excluded.reviewed_at""",
                (pet_id, review.status, review.note, review.run_id, request.state.identity[0], utc_now()))
        return {"saved": True}


REVIEW_DDL = """CREATE TABLE IF NOT EXISTS crm_review (
    pet_id TEXT PRIMARY KEY, status TEXT NOT NULL, note TEXT NOT NULL, run_id TEXT NOT NULL,
    reviewed_by TEXT NOT NULL, reviewed_at TEXT NOT NULL)"""
