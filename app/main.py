"""Mailroom — FastAPI application entry point.

Routes:
  /auth/login       → redirect to Google OAuth consent screen
  /auth/callback    → exchange code for token, store it, set session cookie
  /api/me           → current user info
  /api/logout       → clear session
  /api/create-drafts → batch-create Gmail drafts (new or follow-up)
  /api/send         → send the same batch straight away
  /                 → SPA frontend
"""

import os

from fastapi import FastAPI, Request, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import URLSafeSerializer, BadSignature
from google_auth_oauthlib.flow import Flow

from . import store, gmail
from .config import (
    GOOGLE_CLIENT_ID,
    GOOGLE_CLIENT_SECRET,
    REDIRECT_URI,
    SCOPES,
    SECRET_KEY,
    BASE_URL,
    ALLOWED_DOMAIN,
)

# Allow plain-HTTP redirect URIs in local development.
if BASE_URL.startswith("http://"):
    os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"

app = FastAPI(title="Mailroom")
signer = URLSafeSerializer(SECRET_KEY, salt="session")
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


# ── Helpers ──────────────────────────────────────────────────


def _client_config() -> dict:
    return {
        "web": {
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [REDIRECT_URI],
        }
    }


def _current_user(request: Request) -> str | None:
    cookie = request.cookies.get("mr_session")
    if not cookie:
        return None
    try:
        return signer.loads(cookie).get("email")
    except BadSignature:
        return None


def _set_session(resp, email: str):
    resp.set_cookie(
        "mr_session",
        signer.dumps({"email": email}),
        httponly=True,
        samesite="lax",
        secure=BASE_URL.startswith("https://"),
        max_age=60 * 60 * 24 * 30,
    )


def _redirect_uri(request: Request) -> str:
    """Build the OAuth redirect URI, respecting reverse-proxy headers."""
    host = request.headers.get("x-forwarded-host", request.url.netloc)
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
    local_hints = ("localhost", "127.0.0.1", "trycloudflare.com", "onrender.com")
    if any(h in host or h in BASE_URL for h in local_hints):
        clean_host = host.replace("127.0.0.1", "localhost")
        return f"{scheme}://{clean_host}/auth/callback"
    return REDIRECT_URI


# ── Auth routes ──────────────────────────────────────────────


@app.get("/auth/login")
def login(request: Request):
    r_uri = _redirect_uri(request)
    cfg = _client_config()
    cfg["web"]["redirect_uris"] = [r_uri]
    flow = Flow.from_client_config(cfg, scopes=SCOPES, redirect_uri=r_uri)
    url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    return RedirectResponse(url)


@app.get("/auth/callback")
def callback(request: Request):
    r_uri = _redirect_uri(request)
    cfg = _client_config()
    cfg["web"]["redirect_uris"] = [r_uri]
    flow = Flow.from_client_config(cfg, scopes=SCOPES, redirect_uri=r_uri)

    # Correct the scheme when running behind an HTTPS proxy/tunnel.
    auth_resp = str(request.url)
    if request.headers.get("x-forwarded-proto") == "https":
        auth_resp = auth_resp.replace("http://", "https://", 1)

    flow.fetch_token(authorization_response=auth_resp)
    creds = flow.credentials

    from googleapiclient.discovery import build

    info = (
        build("oauth2", "v2", credentials=creds, cache_discovery=False)
        .userinfo()
        .get()
        .execute()
    )
    email = info["email"]

    if ALLOWED_DOMAIN and not email.endswith("@" + ALLOWED_DOMAIN):
        raise HTTPException(403, f"Only @{ALLOWED_DOMAIN} accounts are allowed.")

    store.save_token(email, gmail._creds_to_dict(creds))
    resp = RedirectResponse("/")
    _set_session(resp, email)
    return resp


# ── API routes ───────────────────────────────────────────────


@app.get("/api/me")
def me(request: Request):
    email = _current_user(request)
    if not email or not store.has_token(email):
        return {"connected": False}
    return {"connected": True, "email": email}


@app.post("/api/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("mr_session")
    return resp


@app.post("/api/create-drafts")
async def create_drafts(request: Request):
    return await _handle_batch(request, send=False)


@app.post("/api/send")
async def send_emails(request: Request):
    return await _handle_batch(request, send=True)


async def _handle_batch(request: Request, send: bool) -> dict:
    email = _current_user(request)
    if not email or not store.has_token(email):
        raise HTTPException(401, "not_connected")

    payload = await request.json()
    # Gmail calls block, so keep them off the event loop (health checks run there).
    return await run_in_threadpool(_process_batch, email, payload, send)


def _process_batch(email: str, payload: dict, send: bool) -> dict:
    items = payload.get("drafts", [])
    try:
        files = gmail.parse_files(
            payload.get("images") or [], payload.get("attachments") or []
        )
    except ValueError as e:
        raise HTTPException(400, str(e))

    followup = payload.get("campaign") == "followup"
    deliver = gmail.followup_message if followup else gmail.new_message
    results = []
    for item in items:
        try:
            results.append(deliver(email, item, files, send))
        except Exception as e:
            results.append(
                {"to": item.get("to"), "ok": False, "reason": gmail.explain_error(e)}
            )

    ok_count = sum(1 for r in results if r.get("ok"))
    return {"created": ok_count, "total": len(items), "results": results}


# ── Frontend ─────────────────────────────────────────────────


@app.get("/")
def index():
    return FileResponse(
        os.path.join(STATIC_DIR, "index.html"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


app.mount("/", StaticFiles(directory=STATIC_DIR), name="static")
