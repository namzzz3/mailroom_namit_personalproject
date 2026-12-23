"""Gmail API helpers for creating drafts and sending mail.

Two modes:
  • new_message      — a fresh email with merged {{variables}}.
  • followup_message — finds the recipient's most recent thread and writes
                       an in-thread reply (correct Subject + In-Reply-To).

Both save a draft, or send at once when *send* is true, and accept cc/bcc, inline images and PDF attachments.
"""

import base64
import io
import re
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.policy import SMTP

from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload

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


# ── Files shared by a batch ──────────────────────────────────

IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
# Gmail rejects messages over 25 MB, and base64 encoding adds about a third.
MAX_FILES_BYTES = 18 * 1024 * 1024


@dataclass
class Files:
    """Decoded files. Images are (cid, name, type, bytes); PDFs are (name, bytes)."""

    images: list[tuple[str, str, str, bytes]] = field(default_factory=list)
    pdfs: list[tuple[str, bytes]] = field(default_factory=list)


def _clean_name(name: str, default: str) -> str:
    return re.sub(r"[\x00-\x1f/\\\\]", "_", name or "").strip() or default


def parse_files(images: list[dict], attachments: list[dict]) -> Files:
    """Decode and check uploads. Raises ValueError with a user-facing message."""
    files = Files()
    total = 0
    for img in images:
        name = _clean_name(img.get("name", ""), "image")
        if img.get("type") not in IMAGE_TYPES:
            raise ValueError(f"{name}: images must be PNG, JPEG, GIF or WebP.")
        if not re.fullmatch(r"\w+", img.get("cid", "")):
            raise ValueError(f"{name}: invalid image reference.")
        data = base64.b64decode(img.get("data", ""))
        total += len(data)
        files.images.append((img["cid"], name, img["type"], data))
    for att in attachments:
        name = _clean_name(att.get("name", ""), "attachment.pdf")
        data = base64.b64decode(att.get("data", ""))
        if b"%PDF-" not in data[:1024]:
            raise ValueError(f"{name} is not a PDF.")
        total += len(data)
        files.pdfs.append((name, data))
    if total > MAX_FILES_BYTES:
        raise ValueError("Images and PDFs together must be under 18 MB.")
    return files


# ── Message building ─────────────────────────────────────────


def _build_message(
    item: dict, subject: str, files: Files, reply_to_id: str = ""
) -> bytes:
    msg = EmailMessage(policy=SMTP)
    msg["To"] = item["to"]
    if item.get("cc"):
        msg["Cc"] = item["cc"]
    if item.get("bcc"):
        msg["Bcc"] = item["bcc"]
    msg["Subject"] = subject
    if reply_to_id:
        msg["In-Reply-To"] = reply_to_id
        msg["References"] = reply_to_id

    body = _render(item.get("body", ""), item.get("variables", {}))
    msg.set_content(body, subtype="html")
    # The body refers to images as <img src="cid:...">.
    for cid, name, mime, data in files.images:
        msg.add_related(
            data, maintype="image", subtype=mime.split("/")[1],
            cid=f"<{cid}>", filename=name, disposition="inline",
        )
    for name, data in files.pdfs:
        msg.add_attachment(
            data, maintype="application", subtype="pdf", filename=name
        )
    return msg.as_bytes()


def _deliver(
    service, raw: bytes, send: bool, thread_id: str | None = None
) -> dict:
    """Send the message, or save it as a draft. Returns the new object's id."""
    # Media upload, because JSON request bodies are too small for attachments.
    media = MediaIoBaseUpload(
        io.BytesIO(raw), mimetype="message/rfc822", resumable=True
    )
    message = {"threadId": thread_id} if thread_id else {}
    if send:
        sent = service.users().messages().send(
            userId="me", body=message, media_body=media
        ).execute()
        return {"messageId": sent["id"]}
    body = {"message": message} if message else {}
    draft = service.users().drafts().create(
        userId="me", body=body, media_body=media
    ).execute()
    return {"draftId": draft["id"]}


def explain_error(e: Exception) -> str:
    """Turn common Google failures into something the user can act on."""
    if isinstance(e, RefreshError):
        return "Your Google sign-in has expired. Sign out, then sign in again."
    if isinstance(e, HttpError):
        text = str(e)
        if "accessNotConfigured" in text or "SERVICE_DISABLED" in text:
            return "The Gmail API is not enabled in your Google Cloud project."
        if "insufficient" in text.lower():
            return (
                "Gmail permission is missing. Sign out, sign in again, "
                "and tick every permission box."
            )
    return str(e) or type(e).__name__


# ── New emails ─────────────────────────────────────────


def new_message(email: str, item: dict, files: Files, send: bool = False) -> dict:
    """Draft or send a fresh email from *email*'s Gmail.

    *item* keys: to, subject, body, cc, bcc, variables (last three optional).
    """
    subject = _render(item["subject"], item.get("variables", {}))
    raw = _build_message(item, subject, files)
    return {"to": item["to"], "ok": True, **_deliver(_get_service(email), raw, send)}


# ── Follow-ups (in-thread) ─────────────────────────────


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


def followup_message(
    email: str, item: dict, files: Files, send: bool = False
) -> dict:
    """Draft or send a reply inside the most recent thread with the recipient.

    *item* keys: to, body, cc, bcc, variables (last three optional).
    """
    service = _get_service(email)
    recipient = item["to"]

    thread = _find_latest_thread(service, recipient)
    if not thread:
        return {"to": recipient, "ok": False, "reason": "No existing thread found"}

    messages = thread.get("messages", [])
    last_msg = messages[-1]

    # Pull Subject and Message-ID from the last message in the thread.
    # Header names vary in case between mail clients ("Message-Id").
    headers = {h["name"].lower(): h["value"] for h in last_msg["payload"]["headers"]}
    subject = " ".join(headers.get("subject", "").split())
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject

    raw = _build_message(item, subject, files, headers.get("message-id", "").strip())
    return {"to": recipient, "ok": True, **_deliver(service, raw, send, thread["id"])}
