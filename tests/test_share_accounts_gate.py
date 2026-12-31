"""Accounts mode cannot be turned on in a release while registration does not verify email."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.services.support.doctor import run_doctor_checks
from podcast_mcp.util import share_accounts


@pytest.fixture(autouse=True)
def _flag_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_SHARE_ACCOUNTS", "1")
    monkeypatch.delenv("PODCAST_PUBLIC_ORIGIN", raising=False)


def _install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Make the running package look installed: no checkout around it."""
    monkeypatch.setattr(share_accounts, "_PACKAGE_DIR", tmp_path / "site-packages" / "podcast_mcp")


def _doctor_warnings() -> list[str]:
    return [
        c.message
        for c in run_doctor_checks().checks
        if c.status == "warn" and "PODCAST_SHARE_ACCOUNTS" in c.message
    ]


def _assert_refused() -> None:
    assert not share_accounts.share_accounts_enabled()
    with pytest.raises(ValueError, match="not production yet"):
        share_accounts.require_share_accounts_for_restricted(
            general_access="restricted", require_sign_in=False
        )
    assert len(_doctor_warnings()) == 1


def test_registration_does_not_verify_email_yet() -> None:
    # Turn this on only in the change that makes registration verify email.
    assert share_accounts.REGISTRATION_VERIFIES_EMAIL is False


def test_source_checkout_with_no_or_loopback_relay_can_turn_it_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert share_accounts.share_accounts_enabled()
    monkeypatch.setenv("PODCAST_RELAY_URL", "ws://127.0.0.1:8080/tunnel")
    monkeypatch.setenv("PODCAST_PUBLIC_ORIGIN", "http://localhost:8765")
    assert share_accounts.share_accounts_enabled()
    assert _doctor_warnings() == []


def test_installed_build_refuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _install(monkeypatch, tmp_path)
    _assert_refused()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PODCAST_RELAY_URL", "wss://relay.example.test/tunnel"),
        ("PODCAST_PUBLIC_ORIGIN", "https://share.example.test"),
    ],
)
def test_public_facing_source_checkout_refuses(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    _assert_refused()


def test_unreadable_relay_config_refuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "bad-relay.yaml"
    config.write_text("nonsense_key: 1\n", encoding="utf-8")
    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(config))
    _assert_refused()


def test_verified_registration_lets_an_installed_build_turn_it_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install(monkeypatch, tmp_path)
    monkeypatch.setattr(share_accounts, "REGISTRATION_VERIFIES_EMAIL", True)
    assert share_accounts.share_accounts_enabled()
    assert _doctor_warnings() == []


def test_flag_off_stays_off_and_silent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("PODCAST_SHARE_ACCOUNTS")
    _install(monkeypatch, tmp_path)
    assert not share_accounts.share_accounts_enabled()
    assert _doctor_warnings() == []
