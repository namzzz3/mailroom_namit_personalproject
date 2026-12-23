"""Centralised configuration — all values come from environment variables."""

import os
import secrets
from dotenv import load_dotenv

load_dotenv()

GOOGLE_CLIENT_ID: str = os.environ["GOOGLE_CLIENT_ID"]
GOOGLE_CLIENT_SECRET: str = os.environ["GOOGLE_CLIENT_SECRET"]

# Render sets RENDER_EXTERNAL_URL to the service's public https:// address.
BASE_URL: str = (
    os.getenv("MAILROOM_BASE_URL")
    or os.getenv("RENDER_EXTERNAL_URL")
    or "http://localhost:8000"
)
# The local default is public, so it must never sign sessions on a live site.
# A random key is safe there, but signs everyone out on restart.
SECRET_KEY: str = os.getenv("MAILROOM_SECRET_KEY") or (
    secrets.token_hex(32) if BASE_URL.startswith("https://") else "local-dev-only"
)
ALLOWED_DOMAIN: str = os.getenv("MAILROOM_ALLOWED_DOMAIN", "")

REDIRECT_URI: str = BASE_URL.rstrip("/") + "/auth/callback"

SCOPES: list[str] = [
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
    "openid",
]
