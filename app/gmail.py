"""Gmail API helpers for creating drafts.

Two modes:
  • create_new_draft   — a fresh email with merged {{variables}} and an optional image.
  • create_followup_draft — finds the recipient's most recent thread and drafts
                            an in-thread reply (correct Subject + In-Reply-To).
"""

import base64
import re
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from . import store


# ── Credentials ──────────────────────────────────────────────


def _creds_to_dict(creds: Credentials) -> dict:
    return {
        "token": creds.token,
        "refresh_token": creds.refresh_token,
        "token_uri": creds.token_uri,
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "scopes": list(creds.scopes or []),
    }


def _get_service(email: str):
    token = store.load_token(email)
    if not token:
        raise RuntimeError("No stored credentials for " + email)
    creds = Credentials(**token)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


# ── Template rendering ───────────────────────────────────────

_VAR_RE = re.compile(r"\{\{(\w+)\}\}")


def _render(template: str, variables: dict) -> str:
    """Replace {{key}} placeholders with values from *variables*."""
    def _sub(m):
        return variables.get(m.group(1), m.group(0))
    return _VAR_RE.sub(_sub, template)


# ── New-email drafts ─────────────────────────────────────────


def _build_new_message(
    to: str,
    subject: str,
    body_html: str,
    image_bytes: bytes | None = None,
) -> str:
    if image_bytes:
        msg = MIMEMultipart("related")
        msg.attach(MIMEText(body_html, "html"))
        img = MIMEImage(image_bytes, _subtype="png")
        img.add_header("Content-ID", "<shared_image>")
        img.add_header("Content-Disposition", "inline")
        msg.attach(img)
    else:
        msg = MIMEText(body_html, "html")

    msg["To"] = to
    msg["Subject"] = subject
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def create_new_draft(email: str, item: dict, shared_image: str | None = None) -> dict:
    """Create a fresh draft in *email*'s Gmail.

    *item* keys: to, subject, body, variables (optional dict).
    *shared_image*: optional base64-encoded PNG shared across the batch.
    """
    service = _get_service(email)
    variables = item.get("variables", {})
    subject = _render(item["subject"], variables)
    body = _render(item["body"], variables)

    image_bytes = base64.b64decode(shared_image) if shared_image else None
    raw = _build_new_message(item["to"], subject, body, image_bytes)

    draft = service.users().drafts().create(
        userId="me", body={"message": {"raw": raw}}
    ).execute()

    return {"to": item["to"], "ok": True, "draftId": draft["id"]}


# ── Follow-up (in-thread) drafts ─────────────────────────────


def _find_latest_thread(service, recipient: str) -> dict | None:
    """Return the latest thread with *recipient* or None."""
    query = f"to:{recipient} OR from:{recipient}"
    resp = service.users().threads().list(
        userId="me", q=query, maxResults=1
    ).execute()
    threads = resp.get("threads", [])
    if not threads:
        return None
    return service.users().threads().get(
        userId="me", id=threads[0]["id"], format="metadata",
        metadataHeaders=["Subject", "Message-ID"],
    ).execute()


def create_followup_draft(email: str, item: dict) -> dict:
    """Draft a reply inside the most recent thread with the recipient.

    *item* keys: to, body, variables (optional dict).
    """
    service = _get_service(email)
    recipient = item["to"]

    thread = _find_latest_thread(service, recipient)
    if not thread:
        return {"to": recipient, "ok": False, "reason": "No existing thread found"}

    messages = thread.get("messages", [])
    last_msg = messages[-1]

    # Pull Subject and Message-ID from the last message in the thread.
    headers = {h["name"]: h["value"] for h in last_msg["payload"]["headers"]}
    subject = headers.get("Subject", "")
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    message_id = headers.get("Message-ID", "")

    variables = item.get("variables", {})
    body = _render(item.get("body", ""), variables)

    reply = MIMEText(body, "html")
    reply["To"] = recipient
    reply["Subject"] = subject
    if message_id:
        reply["In-Reply-To"] = message_id
        reply["References"] = message_id

    raw = base64.urlsafe_b64encode(reply.as_bytes()).decode()
    draft = service.users().drafts().create(
        userId="me",
        body={
            "message": {"raw": raw, "threadId": thread["id"]},
        },
    ).execute()

    return {"to": recipient, "ok": True, "draftId": draft["id"]}
