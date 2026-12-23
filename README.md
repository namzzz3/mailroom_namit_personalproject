# Mailroom

I created this tool that lets me create personalised Gmail drafts at scale — new emails with merge fields or threaded follow-ups — and send them when I choose to.

Each team member signs in with their own Google account. Drafts land in *their* Gmail, ready for a human to review and hit Send. **Send now** skips the draft step, after a confirmation.

## Why

Mass-email tools send on your behalf and land in spam. Mailroom takes a different approach: it writes drafts into your real inbox so every message goes out from *you*, threaded correctly, with your signature. Nothing is sent until you click Send in Gmail, or confirm **Send now** in Mailroom.

## Features

- **Google OAuth per user** — each person signs in once; tokens are stored server-side.
- **New-email mode** — compose a template with `{{firstName}}`, `{{company}}`, etc., add recipients (type or paste CSV), and create one draft per person.
- **Follow-up mode** — finds each recipient's latest thread and drafts an in-thread reply with the correct `Subject`, `In-Reply-To`, and `References` headers.
- **Cc and Bcc** — added to every draft in the batch.
- **Inline images** — embedded in every draft; place them with `{{image1}}` or let them go at the end.
- **PDF attachments** — attached to every draft (images and PDFs together up to 18 MB).
- **Live preview** — step through each personalised draft before creating anything.
- **Minimal permissions** — only `gmail.compose` (create drafts and send) and `gmail.readonly` (find threads for follow-ups). The app never deletes mail.

## Architecture

```
┌───────────────────────────────────────┐
│  Browser (SPA — vanilla JS)          │
│  index.html                          │
└──────────────┬────────────────────────┘
               │  JSON API
┌──────────────▼────────────────────────┐
│  FastAPI                              │
│  ├── /auth/login, /auth/callback      │  ← Google OAuth
│  ├── /api/me, /api/logout             │
│  ├── /api/create-drafts               │  ← batch draft creation
│  └── /api/send                        │  ← batch sending
├───────────────────────────────────────┤
│  gmail.py          store.py           │
│  Gmail API         file-backed tokens │
│  (compose/read)    (one JSON per user)│
└───────────────────────────────────────┘
```

## Quick start

### 1. Google Cloud setup (one-time, ~10 min)

1. Create a project at [console.cloud.google.com](https://console.cloud.google.com).
2. Enable the **Gmail API** (APIs & Services → Library).
3. Configure the **OAuth consent screen** — choose *Internal* for a Workspace domain (no verification needed) or *External* + add test users.
4. Create an **OAuth client ID** (Web application). Set the authorised redirect URI to `http://localhost:8000/auth/callback` for local dev.
5. Copy the Client ID and Client Secret.

### 2. Configure

```bash
cp .env.example .env
# fill in GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, and generate a secret key:
python -c "import secrets; print(secrets.token_hex(32))"
```

### 3. Run locally

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
# open http://localhost:8000
```

### 4. Production (Docker)

```bash
docker compose up -d --build
```

The included `docker-compose.yml` runs the app on port 8000 with an optional Cloudflare Tunnel sidecar — no inbound firewall ports needed. Set `TUNNEL_TOKEN` in `.env` to enable it, or swap in your own reverse proxy.

### 5. Production (Render)

1. In Render, choose **New → Blueprint** and select this repo (it reads `render.yaml`).
2. Enter `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `MAILROOM_ALLOWED_DOMAIN`. The secret key is generated.
3. Add `https://<your-service>.onrender.com/auth/callback` to the OAuth client's authorised redirect URIs.

On the free plan the service sleeps when idle and sign-ins are lost on restart. See the comment in `render.yaml` to add a disk on a paid plan.

## Project structure

```
mailroom/
├── app/
│   ├── __init__.py
│   ├── config.py       # env-var configuration
│   ├── store.py        # per-user token storage (file-backed, 0600)
│   ├── gmail.py        # Gmail API helpers (new drafts + follow-ups)
│   ├── main.py         # FastAPI routes
│   └── static/
│       └── index.html  # SPA frontend
├── .env.example
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── LICENSE
```

## Security notes

- Tokens are stored as individual files in `./data/` with `0600` permissions.
- The app sends mail only when a signed-in user confirms **Send now**. Revoke access anytime at [myaccount.google.com/permissions](https://myaccount.google.com/permissions).
- Session cookies are `HttpOnly`, `SameSite=Lax`, and `Secure` when served over HTTPS.
- Set `MAILROOM_ALLOWED_DOMAIN` to restrict sign-in to your team's domain.

## Tech stack

- **Backend:** Python 3.12, FastAPI, Google API Python Client
- **Frontend:** Vanilla JavaScript (single HTML file, no build step)
- **Auth:** Google OAuth 2.0 with offline refresh tokens
- **Deployment:** Docker, Cloudflare Tunnel (optional)

## License

MIT
