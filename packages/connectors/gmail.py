"""
gmail.py — fetch emails via Gmail API (read-only).

Usage:
    from packages.connectors.gmail import fetch_emails
    emails = fetch_emails("is:unread newer_than:2d", max_results=20)

Each email dict: {id, subject, sender, date, snippet, body}

Run standalone to test:
    python packages/connectors/gmail.py
"""

import base64
import os
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from packages.common.config import config
from packages.common.logger import get_logger

log = get_logger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
]


def _get_service():
    """Authenticate and return Gmail API service. Runs OAuth flow on first use."""
    creds = None
    token_path = config.google_token_path
    creds_path = config.google_credentials_path

    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            log.info("Refreshing Google token")
            creds.refresh(Request())
        else:
            if not creds_path.exists():
                raise FileNotFoundError(
                    f"Google credentials not found at {creds_path}. "
                    "Download credentials.json from Google Cloud Console → "
                    "APIs & Services → Credentials and save to data/credentials.json"
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
            creds = flow.run_local_server(port=0)

        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json())
        log.info("Google token saved to %s", token_path)

    return build("gmail", "v1", credentials=creds)


def _decode_body(payload: dict) -> str:
    """Extract plain text body from Gmail message payload."""
    body = ""
    mime_type = payload.get("mimeType", "")

    if mime_type == "text/plain":
        data = payload.get("body", {}).get("data", "")
        if data:
            body = base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")

    elif mime_type.startswith("multipart/"):
        for part in payload.get("parts", []):
            part_body = _decode_body(part)
            if part_body:
                body = part_body
                break  # take first text/plain part

    return body.strip()


def fetch_emails(query: str, max_results: int = 20) -> list[dict]:
    """
    Fetch emails matching Gmail query string.

    Args:
        query: Gmail search query (e.g. "is:unread newer_than:2d")
        max_results: Max number of emails to return

    Returns:
        List of dicts: {id, subject, sender, date, snippet, body}
    """
    try:
        service = _get_service()
        results = (
            service.users()
            .messages()
            .list(userId="me", q=query, maxResults=max_results)
            .execute()
        )
        messages = results.get("messages", [])
        log.info("Gmail query=%r returned %d messages", query, len(messages))

        emails = []
        for msg in messages:
            try:
                full = (
                    service.users()
                    .messages()
                    .get(userId="me", id=msg["id"], format="full")
                    .execute()
                )
                headers = {
                    h["name"].lower(): h["value"]
                    for h in full.get("payload", {}).get("headers", [])
                }
                emails.append(
                    {
                        "id": msg["id"],
                        "subject": headers.get("subject", "(no subject)"),
                        "sender": headers.get("from", ""),
                        "date": headers.get("date", ""),
                        "snippet": full.get("snippet", ""),
                        "body": _decode_body(full.get("payload", {})),
                    }
                )
            except HttpError as e:
                log.warning("Failed to fetch message %s: %s", msg["id"], e)

        return emails

    except HttpError as e:
        log.error("Gmail API error: %s", e)
        return []
    except Exception as e:
        log.error("Unexpected Gmail error: %s", e)
        return []



def send_email(to: str, subject: str, html_body: str) -> bool:
    """
    Send an HTML email via Gmail API (as the authenticated user).

    Args:
        to: Recipient address (use your own Gmail for digest)
        subject: Email subject line
        html_body: HTML string for the email body

    Returns:
        True on success, False on failure (never raises).
    """
    try:
        service = _get_service()

        msg = MIMEMultipart("alternative")
        msg["To"] = to
        msg["Subject"] = subject
        msg.attach(MIMEText(html_body, "html"))

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        service.users().messages().send(
            userId="me", body={"raw": raw}
        ).execute()
        log.info("Email sent to %s: %s", to, subject)
        return True

    except Exception as e:
        log.error("Failed to send email: %s", e)
        return False

if __name__ == "__main__":
    # Standalone test — prints first 3 emails from priority inbox
    import json
    print("Testing Gmail connector...")
    emails = fetch_emails("is:unread -category:promotions newer_than:2d", max_results=3)
    print(f"Fetched {len(emails)} emails")
    for e in emails:
        print(f"  [{e['date']}] {e['sender'][:40]:<40} | {e['subject'][:60]}")
