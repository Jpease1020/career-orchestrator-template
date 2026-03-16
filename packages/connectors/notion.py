"""
notion.py — read tasks from Notion databases and push pages (read + limited write).

Usage:
    from packages.connectors.notion import fetch_tasks, push_daily_plan_page

    tasks = fetch_tasks(db_id="your-db-id")
    push_daily_plan_page(parent_page_id="your-page-id", title="2026-02-24", content="# Plan...")

Each task dict: {id, title, status, due_date, priority, tags, url}

Run standalone to test:
    python packages/connectors/notion.py
"""

from datetime import date, datetime
from notion_client import Client
from notion_client.errors import APIResponseError

from packages.common.config import config
from packages.common.logger import get_logger

log = get_logger(__name__)


def _get_client() -> Client:
    if not config.notion_api_key:
        raise EnvironmentError(
            "NOTION_API_KEY not set. Get an integration token from notion.so/my-integrations"
        )
    return Client(auth=config.notion_api_key)


def _extract_title(properties: dict) -> str:
    """Extract page title from any title-type property."""
    for prop in properties.values():
        if prop.get("type") == "title":
            rich_text = prop.get("title", [])
            return "".join(t.get("plain_text", "") for t in rich_text)
    return "(untitled)"


def _extract_status(properties: dict) -> str:
    """Extract status string from status or select property."""
    for name, prop in properties.items():
        if prop.get("type") == "status":
            status = prop.get("status") or {}
            return status.get("name", "")
        if name.lower() in ("status", "state") and prop.get("type") == "select":
            select = prop.get("select") or {}
            return select.get("name", "")
    return ""


def _extract_date(properties: dict) -> str:
    """Extract due date string (YYYY-MM-DD) from date properties."""
    for name, prop in properties.items():
        if name.lower() in ("due", "due date", "deadline", "date") and prop.get("type") == "date":
            date_val = prop.get("date") or {}
            return date_val.get("start", "")
    return ""


def _extract_priority(properties: dict) -> str:
    for name, prop in properties.items():
        if name.lower() == "priority" and prop.get("type") == "select":
            select = prop.get("select") or {}
            return select.get("name", "")
    return ""


def _extract_tags(properties: dict) -> list[str]:
    for name, prop in properties.items():
        if name.lower() in ("tags", "labels") and prop.get("type") == "multi_select":
            return [opt.get("name", "") for opt in prop.get("multi_select", [])]
    return []


def fetch_tasks(
    db_id: str,
    filter_done: bool = True,
    max_results: int = 50,
) -> list[dict]:
    """
    Fetch tasks from a Notion database.

    Args:
        db_id: Notion database ID
        filter_done: If True, exclude tasks with status containing "done"/"complete"
        max_results: Max tasks to return

    Returns:
        List of dicts: {id, title, status, due_date, priority, tags, url}
    """
    if not db_id:
        log.warning("fetch_tasks called with empty db_id — skipping")
        return []

    try:
        client = _get_client()
        results = client.databases.query(
            database_id=db_id,
            page_size=max_results,
        )

        tasks = []
        for page in results.get("results", []):
            props = page.get("properties", {})
            title = _extract_title(props)
            status = _extract_status(props)

            if filter_done and status.lower() in ("done", "complete", "completed", "closed"):
                continue

            tasks.append(
                {
                    "id": page["id"],
                    "title": title,
                    "status": status,
                    "due_date": _extract_date(props),
                    "priority": _extract_priority(props),
                    "tags": _extract_tags(props),
                    "url": page.get("url", ""),
                }
            )

        log.info("Notion db=%s returned %d tasks (filter_done=%s)", db_id[:8], len(tasks), filter_done)
        return tasks

    except APIResponseError as e:
        log.error("Notion API error for db=%s: %s", db_id[:8], e)
        return []
    except Exception as e:
        log.error("Unexpected Notion error: %s", e)
        return []


def push_daily_plan_page(parent_page_id: str, title: str, content: str) -> str | None:
    """
    Create a new Notion page under parent_page_id with the given title and markdown content.

    Args:
        parent_page_id: ID of the parent page (e.g. your daily plans page)
        title: Page title (e.g. "2026-02-24 Daily Plan")
        content: Markdown content (converted to Notion blocks)

    Returns:
        URL of created page, or None on failure
    """
    if not parent_page_id:
        log.warning("push_daily_plan_page called with empty parent_page_id — skipping")
        return None

    try:
        client = _get_client()

        # Convert markdown to simple Notion paragraph blocks
        # (Full markdown parsing is overkill — just split on newlines)
        blocks = _markdown_to_blocks(content)

        page = client.pages.create(
            parent={"page_id": parent_page_id},
            properties={
                "title": {
                    "title": [{"text": {"content": title}}]
                }
            },
            children=blocks[:100],  # Notion API limit per request
        )

        url = page.get("url", "")
        log.info("Created Notion page: %s", url)
        return url

    except APIResponseError as e:
        log.error("Notion API error creating page: %s", e)
        return None
    except Exception as e:
        log.error("Unexpected error creating Notion page: %s", e)
        return None


def _markdown_to_blocks(text: str) -> list[dict]:
    """Convert simple markdown text to Notion block objects."""
    blocks = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        if stripped.startswith("# "):
            blocks.append(_heading_block(stripped[2:], level=1))
        elif stripped.startswith("## "):
            blocks.append(_heading_block(stripped[3:], level=2))
        elif stripped.startswith("### "):
            blocks.append(_heading_block(stripped[4:], level=3))
        elif stripped.startswith("- ") or stripped.startswith("* "):
            blocks.append(_bullet_block(stripped[2:]))
        elif stripped.startswith("[ ] ") or stripped.startswith("[x] "):
            checked = stripped.startswith("[x]")
            blocks.append(_todo_block(stripped[4:], checked=checked))
        else:
            blocks.append(_paragraph_block(stripped))

    return blocks


def _heading_block(text: str, level: int) -> dict:
    key = f"heading_{level}"
    return {
        "object": "block",
        "type": key,
        key: {"rich_text": [{"type": "text", "text": {"content": text[:2000]}}]},
    }


def _bullet_block(text: str) -> dict:
    return {
        "object": "block",
        "type": "bulleted_list_item",
        "bulleted_list_item": {
            "rich_text": [{"type": "text", "text": {"content": text[:2000]}}]
        },
    }


def _todo_block(text: str, checked: bool = False) -> dict:
    return {
        "object": "block",
        "type": "to_do",
        "to_do": {
            "rich_text": [{"type": "text", "text": {"content": text[:2000]}}],
            "checked": checked,
        },
    }


def _paragraph_block(text: str) -> dict:
    return {
        "object": "block",
        "type": "paragraph",
        "paragraph": {
            "rich_text": [{"type": "text", "text": {"content": text[:2000]}}]
        },
    }


def _bookmark_block(url: str, caption: str = "") -> dict:
    """Create a Notion bookmark block (renders as a clickable link card)."""
    block = {"object": "block", "type": "bookmark", "bookmark": {"url": url}}
    if caption:
        block["bookmark"]["caption"] = [{"type": "text", "text": {"content": caption}}]
    return block


if __name__ == "__main__":
    print("Testing Notion connector...")
    db_id = config.notion_personal_tasks_db
    if not db_id:
        print("  NOTION_PERSONAL_TASKS_DB not set in .env — skipping task fetch")
    else:
        tasks = fetch_tasks(db_id)
        print(f"  Personal tasks: {len(tasks)}")
        for t in tasks[:5]:
            due = f" (due {t['due_date']})" if t["due_date"] else ""
            print(f"    [{t['status']:12}] {t['title'][:60]}{due}")

    family_db_id = config.notion_family_tasks_db
    if family_db_id:
        tasks = fetch_tasks(family_db_id)
        print(f"  Family tasks: {len(tasks)}")
