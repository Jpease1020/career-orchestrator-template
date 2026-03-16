"""
gdrive.py — Upload files to Google Drive (Drive API v3).

Follows the same auth pattern as gmail.py and gcal.py, sharing the same
google_token.json. Adds the drive.file scope on first use (browser re-auth
required once; subsequent runs are silent).

Usage:
    from packages.connectors.gdrive import upload_job_documents
    urls = upload_job_documents(resume_path, cover_letter_text, "Acme Corp", "Staff SWE")
    print(urls["resume_url"], urls["cover_letter_url"])
"""

import io
import json
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaIoBaseUpload

from packages.common.config import config
from packages.common.logger import get_logger

log = get_logger(__name__)

# ── Scopes ────────────────────────────────────────────────────────────────────

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"

# Combined with existing Gmail + Calendar scopes so the shared token stays valid
_ALL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.readonly",
    DRIVE_SCOPE,
]

# ── Auth ──────────────────────────────────────────────────────────────────────


def _get_service():
    """
    Authenticate and return a Drive API v3 service.

    Reuses the shared google_token.json used by gmail.py and gcal.py.
    If the token doesn't yet have the drive.file scope, runs the browser
    OAuth flow once to add it (all scopes re-granted together).
    """
    token_path = config.google_token_path
    creds_path = config.google_credentials_path

    creds = None
    if token_path.exists():
        # Check the actual granted scopes stored in the token file BEFORE loading,
        # because creds.scopes reflects requested scopes (the parameter), not granted ones.
        try:
            token_data = json.loads(token_path.read_text())
            granted_scopes = token_data.get("scopes", [])
        except Exception:
            granted_scopes = []

        if DRIVE_SCOPE not in granted_scopes:
            log.info("Drive scope not in existing token — re-authenticating to add it")
            # Don't load — fall through to the full browser auth flow below
        else:
            creds = Credentials.from_authorized_user_file(str(token_path), _ALL_SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            log.info("Refreshing Google token")
            creds.refresh(Request())
        else:
            if not creds_path.exists():
                raise FileNotFoundError(
                    f"Google credentials not found at {creds_path}. "
                    "Download credentials.json from Google Cloud Console."
                )
            log.info("Opening browser for Google OAuth (one-time for Drive access)...")
            flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), _ALL_SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json())
        log.info("Google token saved to %s", token_path)

    return build("drive", "v3", credentials=creds)


# ── Folder helpers ─────────────────────────────────────────────────────────────


def get_or_create_folder(service, name: str, parent_id: str | None = None) -> str:
    """
    Return the Drive folder ID for `name`, creating it if it doesn't exist.

    Searches within `parent_id` if given; otherwise searches at the root.
    Idempotent — running it twice returns the same folder ID.
    """
    # Build query
    q = f"mimeType='application/vnd.google-apps.folder' and name='{name}' and trashed=false"
    if parent_id:
        q += f" and '{parent_id}' in parents"

    results = service.files().list(
        q=q,
        spaces="drive",
        fields="files(id, name)",
        pageSize=1,
    ).execute()

    files = results.get("files", [])
    if files:
        return files[0]["id"]

    # Create the folder
    metadata = {
        "name": name,
        "mimeType": "application/vnd.google-apps.folder",
    }
    if parent_id:
        metadata["parents"] = [parent_id]

    folder = service.files().create(body=metadata, fields="id").execute()
    folder_id = folder["id"]
    log.debug("Created Drive folder '%s' (id=%s)", name, folder_id[:8])
    return folder_id


# ── File upload helpers ────────────────────────────────────────────────────────


def upload_docx_as_doc(
    service, local_path: Path, title: str, folder_id: str
) -> str:
    """
    Upload a .docx file to Drive, converting it to a Google Doc.

    Returns the webViewLink (https://docs.google.com/document/d/.../edit).
    """
    media = MediaFileUpload(
        str(local_path),
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        resumable=False,
    )
    metadata = {
        "name": title,
        "mimeType": "application/vnd.google-apps.document",
        "parents": [folder_id],
    }
    file = service.files().create(
        body=metadata,
        media_body=media,
        fields="id,webViewLink",
    ).execute()
    url = file.get("webViewLink", "")
    log.debug("Uploaded resume doc '%s' → %s", title, url)
    return url


def create_text_doc(
    service, title: str, content: str, folder_id: str
) -> str:
    """
    Create a Google Doc from plain text content.

    Returns the webViewLink (https://docs.google.com/document/d/.../edit).
    """
    media = MediaIoBaseUpload(
        io.BytesIO(content.encode("utf-8")),
        mimetype="text/plain",
        resumable=False,
    )
    metadata = {
        "name": title,
        "mimeType": "application/vnd.google-apps.document",
        "parents": [folder_id],
    }
    file = service.files().create(
        body=metadata,
        media_body=media,
        fields="id,webViewLink",
    ).execute()
    url = file.get("webViewLink", "")
    log.debug("Created cover letter doc '%s' → %s", title, url)
    return url


# ── Main entry point ───────────────────────────────────────────────────────────


def upload_job_documents(
    resume_path: Path,
    cover_letter: str,
    company: str,
    title: str,
) -> dict[str, str]:
    """
    Upload both the resume and cover letter to Google Drive.

    Creates the folder structure:
        My Drive / Job Applications / {company} /
            Resume – {title}.docx  (converted to Google Doc)
            Cover Letter – {title} (Google Doc from text)

    Args:
        resume_path: Local path to the tailored .docx file.
        cover_letter: Plain text cover letter content.
        company: Company name (used as sub-folder name).
        title: Job title (used in document names).

    Returns:
        {"resume_url": "...", "cover_letter_url": "..."} with Drive web links.
        Values are empty strings if upload failed for that document.
    """
    service = _get_service()

    # Ensure folder hierarchy exists
    root_id = get_or_create_folder(service, "Job Applications")
    company_id = get_or_create_folder(service, company, parent_id=root_id)

    urls: dict[str, str] = {"resume_url": "", "cover_letter_url": ""}

    # Upload resume .docx → Google Doc
    try:
        urls["resume_url"] = upload_docx_as_doc(
            service, resume_path, f"Resume – {title}", company_id
        )
    except HttpError as e:
        log.warning("Drive resume upload failed: %s", e)

    # Upload cover letter text → Google Doc
    if cover_letter:
        try:
            urls["cover_letter_url"] = create_text_doc(
                service, f"Cover Letter – {title}", cover_letter, company_id
            )
        except HttpError as e:
            log.warning("Drive cover letter upload failed: %s", e)
    else:
        log.debug("No cover letter text — skipping Drive cover letter upload")

    return urls
