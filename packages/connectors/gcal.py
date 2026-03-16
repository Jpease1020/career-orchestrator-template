"""
gcal.py — fetch Google Calendar events (read-only).

Usage:
    from packages.connectors.gcal import fetch_events
    events = fetch_events(days_ahead=1)

Each event dict: {id, title, start, end, location, description, attendees, is_all_day}

Run standalone to test:
    python packages/connectors/gcal.py
"""

from datetime import datetime, timedelta, timezone

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from packages.common.config import config
from packages.common.logger import get_logger

log = get_logger(__name__)

SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]


def _get_service():
    """Authenticate and return Calendar API service. Shares token file with Gmail."""
    creds = None
    token_path = config.google_token_path
    creds_path = config.google_credentials_path

    # Use combined scopes if token already exists with gmail scope
    all_scopes = [
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/calendar.readonly",
    ]

    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), all_scopes)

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
            flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), all_scopes)
            creds = flow.run_local_server(port=0)

        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json())

    return build("calendar", "v3", credentials=creds)


def fetch_events(days_ahead: int = 1, calendar_id: str = "primary") -> list[dict]:
    """
    Fetch calendar events from now through N days ahead.

    Args:
        days_ahead: How many days forward to fetch (default: 1 = today)
        calendar_id: Calendar to query (default: "primary")

    Returns:
        List of dicts: {id, title, start, end, location, description, attendees, is_all_day}
        Sorted by start time ascending.
    """
    try:
        service = _get_service()
        now = datetime.now(timezone.utc)
        time_min = now.isoformat()
        time_max = (now + timedelta(days=days_ahead)).isoformat()

        result = (
            service.events()
            .list(
                calendarId=calendar_id,
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=True,
                orderBy="startTime",
                maxResults=50,
            )
            .execute()
        )

        items = result.get("items", [])
        log.info("GCal fetched %d events for next %d day(s)", len(items), days_ahead)

        events = []
        for item in items:
            start = item.get("start", {})
            end = item.get("end", {})
            is_all_day = "date" in start and "dateTime" not in start

            attendees = [
                a.get("email", "") for a in item.get("attendees", [])
                if not a.get("self", False)
            ]

            events.append(
                {
                    "id": item.get("id", ""),
                    "title": item.get("summary", "(no title)"),
                    "start": start.get("dateTime") or start.get("date", ""),
                    "end": end.get("dateTime") or end.get("date", ""),
                    "location": item.get("location", ""),
                    "description": item.get("description", ""),
                    "attendees": attendees,
                    "is_all_day": is_all_day,
                    "meeting_link": _extract_meeting_link(item),
                }
            )

        return events

    except HttpError as e:
        log.error("Calendar API error: %s", e)
        return []
    except Exception as e:
        log.error("Unexpected Calendar error: %s", e)
        return []


def _extract_meeting_link(event: dict) -> str:
    """Try to extract a video call link from event data."""
    # Check conferenceData first
    conf = event.get("conferenceData", {})
    for ep in conf.get("entryPoints", []):
        if ep.get("entryPointType") == "video":
            return ep.get("uri", "")

    # Fall back to scanning description for common patterns
    desc = event.get("description", "") or ""
    for line in desc.splitlines():
        line = line.strip()
        if any(kw in line.lower() for kw in ["zoom.us", "meet.google", "teams.microsoft", "webex"]):
            # Extract URL-like substring
            words = line.split()
            for word in words:
                if word.startswith("http"):
                    return word

    return ""


if __name__ == "__main__":
    print("Testing GCal connector...")
    events = fetch_events(days_ahead=1)
    print(f"Fetched {len(events)} events today")
    for e in events:
        tag = "[ALL DAY]" if e["is_all_day"] else f"[{e['start'][11:16]}]"
        print(f"  {tag} {e['title'][:60]}")
        if e["meeting_link"]:
            print(f"         → {e['meeting_link'][:60]}")
