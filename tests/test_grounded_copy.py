"""Unit tests for transcript-grounded show-note bullets and approved-clip copy (#4459)."""

from __future__ import annotations

import math

from podcast_mcp.export.transcript import TimelineUtterance
from podcast_mcp.feed.grounded_copy import (
    check_bullet_grounding,
    check_clip_copy_grounding,
    detect_link_callouts,
    extract_link_callout_bullets,
)


def _sample_utterances() -> list[TimelineUtterance]:
    return [
        TimelineUtterance(
            speaker="Maya",
            text="Welcome back everyone. Today we tested three studio microphones and cut noise by 40 percent.",
            start=5.0,
            end=18.0,
        ),
        TimelineUtterance(
            speaker="Jon",
            text="We also measured latency at 12 milliseconds using WebRTC mix-minus on MacBook Pro.",
            start=65.0,
            end=80.0,
        ),
        TimelineUtterance(
            speaker="Maya",
            text="I'll drop a link in the show notes to the acoustic checklist at sharecut.studio/guide.",
            start=130.0,
            end=142.0,
        ),
        TimelineUtterance(
            speaker="Jon",
            text="Yeah definitely put that in the show notes so listeners can grab it.",
            start=136.0,
            end=145.0,
        ),
        TimelineUtterance(
            speaker="Maya",
            text="Always take notes during your pre-interview so you remember follow-up questions.",
            start=210.0,
            end=220.0,
        ),
    ]


def test_detect_link_callouts_finds_explicit_mentions_dedups_and_ignores_false_positives() -> None:
    hits = detect_link_callouts(_sample_utterances())
    assert len(hits) == 1
    assert hits[0].at_sec == 130.0
    assert hits[0].clock == "2:10"
    assert hits[0].speaker == "Maya"
    assert "sharecut.studio/guide" in hits[0].excerpt

    bullets = extract_link_callout_bullets(_sample_utterances())
    assert len(bullets) == 1
    assert bullets[0]["kind"] == "link_callout"
    assert bullets[0]["at_sec"] == 130.0

    # Already covered within 15s -> skipped.
    assert extract_link_callout_bullets(_sample_utterances(), existing_at_secs=[135.0]) == []


def test_bullet_grounding_accepts_accurate_timestamped_bullets_and_equivalent_numbers() -> None:
    utterances = _sample_utterances()
    issues = check_bullet_grounding(
        "Maya tested 3 studio microphones and cut noise by 40%.",
        at_sec=10.0,
        utterances=utterances,
        duration_sec=240.0,
        allowed_names=["Maya", "Jon"],
    )
    assert issues == []

    # Timestamp cited inside text does not trip number validation.
    issues_with_clock = check_bullet_grounding(
        "At 1:05 Jon measured 12 millisecond latency with WebRTC mix-minus on MacBook Pro.",
        at_sec=65.0,
        utterances=utterances,
        duration_sec=240.0,
        allowed_names=["Maya", "Jon"],
    )
    assert issues_with_clock == []


def test_bullet_grounding_flags_unsupported_numbers_names_and_claims() -> None:
    utterances = _sample_utterances()

    bad_num = check_bullet_grounding(
        "Maya tested 7 microphones and cut noise by 85%.",
        at_sec=10.0,
        utterances=utterances,
        duration_sec=240.0,
    )
    assert {i.kind for i in bad_num} == {"unsupported_number"}
    assert {i.token for i in bad_num} == {"7", "85%"}

    bad_name = check_bullet_grounding(
        "Maya tested studio microphones with Acme Corp and @fakehandle at example.org.",
        at_sec=10.0,
        utterances=utterances,
        duration_sec=240.0,
    )
    name_tokens = {i.token for i in bad_name if i.kind == "unsupported_name"}
    assert "Acme Corp" in name_tokens
    assert "@fakehandle" in name_tokens
    assert "example.org" in name_tokens

    # Wrong timestamp / unrelated claim at t=10s (noise & mics, not tax law / sourdough).
    bad_claim = check_bullet_grounding(
        "Baking sourdough bread requires overnight fermentation.",
        at_sec=10.0,
        utterances=utterances,
        duration_sec=240.0,
    )
    assert any(i.kind == "unsupported_claim" for i in bad_claim)


def test_bullet_grounding_flags_out_of_range_and_missing_evidence() -> None:
    utterances = _sample_utterances()
    assert (
        check_bullet_grounding("Valid text", -1.0, utterances, duration_sec=240.0)[0].kind
        == "timestamp_out_of_range"
    )
    assert (
        check_bullet_grounding("Valid text", math.nan, utterances, duration_sec=240.0)[0].kind
        == "timestamp_out_of_range"
    )
    assert (
        check_bullet_grounding("Valid text", 500.0, utterances, duration_sec=240.0)[0].kind
        == "timestamp_out_of_range"
    )
    assert check_bullet_grounding("   ", 10.0, utterances, duration_sec=240.0)[0].kind == (
        "missing_evidence"
    )
    assert check_bullet_grounding("Valid text", 10.0, [], duration_sec=240.0)[0].kind == (
        "missing_evidence"
    )


def test_clip_copy_grounding_scopes_strictly_to_clip_span() -> None:
    utterances = _sample_utterances()

    ok = check_clip_copy_grounding(
        title="Cutting studio noise by 40%",
        post="Maya breaks down how testing 3 studio microphones cut noise by 40%.",
        start_sec=5.0,
        end_sec=18.0,
        utterances=utterances,
        allowed_names=["Maya", "Jon"],
    )
    assert ok == []

    # 12ms latency was spoken at 65-80s, NOT inside the 5-18s clip -> flagged!
    wrong_span = check_clip_copy_grounding(
        title="12ms WebRTC latency",
        post="How Jon got 12 millisecond latency on MacBook Pro.",
        start_sec=5.0,
        end_sec=18.0,
        utterances=utterances,
        allowed_names=["Maya", "Jon"],
    )
    kinds = {i.kind for i in wrong_span}
    assert "unsupported_number" in kinds
    assert "unsupported_name" in kinds

    # Empty title or post -> missing_evidence.
    assert check_clip_copy_grounding("", "Some post", 5.0, 18.0, utterances)[0].kind == (
        "missing_evidence"
    )
