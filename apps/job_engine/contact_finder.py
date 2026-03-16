"""
contact_finder.py — Generate LinkedIn people-search URLs for networking.

For each APPLY/SELECTIVE job, generates clickable LinkedIn search links
to find hiring managers, recruiters, and team members at the company.
"""

from urllib.parse import quote_plus


def generate_contact_search_urls(company: str) -> dict:
    """Return LinkedIn people-search URLs for a company.

    Returns dict with keys:
        hiring_manager_url: Search for engineering leadership
        recruiter_url: Search for recruiters / talent acquisition
        team_url: Search for engineers (potential peers)
    """
    base = "https://www.linkedin.com/search/results/people/"

    return {
        "hiring_manager_url": (
            f"{base}?keywords={quote_plus(company + ' engineering manager OR VP engineering OR director engineering OR head of AI')}"
        ),
        "recruiter_url": (
            f"{base}?keywords={quote_plus(company + ' recruiter OR talent acquisition')}"
        ),
        "team_url": (
            f"{base}?keywords={quote_plus(company + ' software engineer OR AI engineer')}"
        ),
    }
