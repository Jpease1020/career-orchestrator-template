"""Tests for gmail send_email() — mocked, no real API call."""
import base64
from unittest.mock import MagicMock, patch

import pytest


def test_send_email_builds_correct_mime():
    """send_email() should call users().messages().send() with base64 raw MIME."""
    mock_service = MagicMock()
    mock_send = mock_service.users.return_value.messages.return_value.send
    mock_send.return_value.execute.return_value = {"id": "abc123"}

    with patch("packages.connectors.gmail._get_service", return_value=mock_service):
        from packages.connectors.gmail import send_email
        result = send_email(
            to="justin@example.com",
            subject="Test Subject",
            html_body="<p>Hello</p>",
        )

    assert result is True
    mock_send.assert_called_once()
    call_kwargs = mock_send.call_args[1]
    raw = call_kwargs["body"]["raw"]
    # raw must be valid base64url-encoded bytes
    decoded = base64.urlsafe_b64decode(raw + "==")
    assert b"Subject: Test Subject" in decoded
    assert b"justin@example.com" in decoded


def test_send_email_returns_false_on_error():
    """send_email() should return False (not raise) when Gmail API fails."""
    with patch("packages.connectors.gmail._get_service", side_effect=Exception("no creds")):
        from packages.connectors.gmail import send_email
        result = send_email("a@b.com", "subj", "<p>body</p>")
    assert result is False
