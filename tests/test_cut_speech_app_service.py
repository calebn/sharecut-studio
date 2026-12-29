"""Unit tests for cut-speech confirmation and CLI override helpers in ``services.app.cut_speech``."""

from __future__ import annotations

from typing import Any

import pytest
import typer

from podcast_mcp.cli.cut_speech import cli_actor, cli_override, require_cut_applied
from podcast_mcp.edits.audio_check_override import active_override
from podcast_mcp.edits.cut_speech import CutSpeechConfirmation
from podcast_mcp.models.editorial import CutSpeech, CutSpeechTrack, RangeInterval
from podcast_mcp.services.app import (
    cli_actor_label,
    cli_audio_check_override,
    pending_cut_speech_message,
)
from podcast_mcp.services.app import cut_speech as cut_speech_service


def test_pending_cut_speech_message_extracts_model_and_mapping_shapes() -> None:
    confirmation = CutSpeechConfirmation(
        message="Hold: cut lands inside a voiced syllable.",
        speech=CutSpeech(
            spans=[RangeInterval(start=1.0, end=2.0)],
            tracks=[CutSpeechTrack(track_id="t1", speaker="Ana")],
        ),
    )
    assert pending_cut_speech_message(confirmation) == "Hold: cut lands inside a voiced syllable."
    assert pending_cut_speech_message({"needs_confirmation": {"message": "Confirm?"}}) == "Confirm?"
    assert pending_cut_speech_message({"needs_confirmation": None}) is None
    assert pending_cut_speech_message({"applied": True}) is None
    assert pending_cut_speech_message("plain") is None


def test_cli_actor_label_returns_user_and_handles_os_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cut_speech_service.getpass, "getuser", lambda: "ada")
    assert cli_actor_label() == "cli:ada"
    assert cli_actor() == "cli:ada"

    def _missing() -> str:
        raise KeyError("uid not found")

    monkeypatch.setattr(cut_speech_service.getpass, "getuser", _missing)
    assert cli_actor_label() == "cli:unknown"

    def _io_err() -> str:
        raise OSError("no tty")

    monkeypatch.setattr(cut_speech_service.getpass, "getuser", _io_err)
    assert cli_actor_label() == "cli:unknown"


def test_cli_audio_check_override_scopes_active_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cut_speech_service.getpass, "getuser", lambda: "lin")
    assert active_override() is None

    with cli_audio_check_override(enabled=False) as disabled:
        assert disabled is None
        assert active_override() is None

    with cli_override(True) as active:
        assert active is not None
        assert active.record() == {
            "kind": "owner_override",
            "actor": "cli:lin",
            "surface": "cli",
        }
        assert active_override() == active

    assert active_override() is None


def test_require_cut_applied_returns_clean_result_or_exits_on_hold(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ok_payload: dict[str, Any] = {"applied": 1}
    assert require_cut_applied(lambda: ok_payload) is ok_payload

    with pytest.raises(typer.Exit) as exc_info:
        require_cut_applied(
            lambda: {"needs_confirmation": {"message": "Harsh splice"}},
            what="this trim",
        )
    assert exc_info.value.exit_code == 1
    err = capsys.readouterr().err
    assert "Harsh splice" in err
    assert "To apply this trim as is, repeat the command with --override-audio-checks." in err
