"""The configured upload service origin: a bare browser origin, or off."""

from __future__ import annotations

import pytest

from podcast_mcp.services.record.inbox.config import guest_inbox_origin
from podcast_mcp.services.support.doctor import run_doctor_checks

VARIABLE = "PODCAST_GUEST_INBOX_ORIGIN"


@pytest.mark.parametrize(
    ("value", "origin"),
    [
        ("https://upload.example.com", "https://upload.example.com"),
        ("https://upload.example.com/", "https://upload.example.com"),
        ("  https://upload.example.com\n", "https://upload.example.com"),
        ("https://upload.example.com:8443", "https://upload.example.com:8443"),
        ("https://upload.example.com:443", "https://upload.example.com"),
        ("HTTPS://Upload.Example.COM", "https://upload.example.com"),
        ("https://192.0.2.7", "https://192.0.2.7"),
        ("http://localhost:8787", "http://localhost:8787"),
        ("http://127.0.0.1:80", "http://127.0.0.1"),
        ("http://[::1]:8787", "http://[::1]:8787"),
    ],
)
def test_a_bare_origin_is_returned_as_a_browser_writes_it(
    monkeypatch: pytest.MonkeyPatch, value: str, origin: str
) -> None:
    monkeypatch.setenv(VARIABLE, value)
    assert guest_inbox_origin() == origin


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "upload.example.com",
        "ftp://upload.example.com",
        "wss://upload.example.com",
        "http://upload.example.com",
        "http://192.168.1.20:8787",
        "http://127.0.0.2",
        "https://upload.example.com/inbox",
        "https://upload.example.com?a=1",
        "https://upload.example.com?",
        "https://upload.example.com#",
        "https://upload.example.com#ib=x",
        "https://user:pass@upload.example.com",
        "https://@upload.example.com",
        "https://*.example.com",
        "https://upload .example.com",
        "https://upload.example.com\\inbox",
        "https://upl%6fad.example.com",
        "https://üpload.example.com",
        "https://upload.example.com:99999",
        "https://127.1",
        "https://[0:0:0:0:0:0:0:1]",
        "https://[upload",
        "https://upload.example.com/;a",
        "https://[v1.upload.example.com]",
    ],
)
def test_anything_else_is_off(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(VARIABLE, value)
    assert guest_inbox_origin() is None


def test_unset_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(VARIABLE, raising=False)
    assert guest_inbox_origin() is None


def _doctor_lines() -> list[tuple[str, str]]:
    return [(c.status, c.message) for c in run_doctor_checks().checks if VARIABLE in c.message]


def test_doctor_warns_about_a_value_it_cannot_use_without_repeating_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(VARIABLE, "http://private-name.example.com/path")
    ((status, message),) = _doctor_lines()
    assert status == "warn"
    assert "private-name" not in message


@pytest.mark.parametrize("value", [None, "", "https://upload.example.com"])
def test_doctor_is_silent_when_off_or_usable(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(VARIABLE, raising=False)
    else:
        monkeypatch.setenv(VARIABLE, value)
    assert _doctor_lines() == []
