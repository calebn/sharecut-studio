"""The track topology report finds combined call recordings and picks a preview (#5693)."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from tests.test_bleed_diagnose import _make_two_track_project
from tests.test_debleed_candidates import SR
from tests.test_track_topology import _delayed, _scene, _voices
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.engines.level_profile import track_profile
from podcast_mcp.engines.topology_preview import (
    FALLBACK_CLIP_SEC,
    PREVIEW_SEC,
    pick_decision_preview,
    voice_masks,
)
from podcast_mcp.engines.track_topology import FRAME_SEC
from podcast_mcp.mcp.server import track_topology_tool
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import track_topology as report_module
from podcast_mcp.services.document.track_topology import TrackTopologyService


def _mask(total_sec: float, *spans: tuple[float, float]) -> np.ndarray:
    mask = np.zeros(round(total_sec / FRAME_SEC), dtype=bool)
    for a, b in spans:
        mask[round(a / FRAME_SEC) : round(b / FRAME_SEC)] = True
    return mask


def _talk_sec(mask: np.ndarray, start: float, end: float) -> float:
    return float(np.count_nonzero(mask[round(start / FRAME_SEC) : round(end / FRAME_SEC)])) * (
        FRAME_SEC
    )


def test_preview_holds_a_turn_handoff_with_both_voices() -> None:
    # The peer talks 1-9 s with short pauses, the track's own speaker answers 9.6-20 s.
    peer = _mask(30.0, (1.0, 3.8), (4.0, 6.0), (6.2, 9.0))
    own = _mask(30.0, (9.6, 20.0))
    (clip,) = pick_decision_preview(peer, own)
    assert clip.voice == "both"
    assert clip.end - clip.start == pytest.approx(PREVIEW_SEC)
    assert clip.start < 9.0 < 9.6 < clip.end
    # The best spot holds about 4.5 s of each voice; the clip may give up half a second of
    # that to start in a pause rather than mid-word.
    assert min(_talk_sec(peer, clip.start, clip.end), _talk_sec(own, clip.start, clip.end)) >= 4.0
    frame = round(clip.start / FRAME_SEC)
    assert not peer[frame] and not own[frame]


def test_preview_is_deterministic_and_takes_the_earliest_of_equal_spots() -> None:
    peer = _mask(60.0, (2.0, 6.0), (32.0, 36.0))
    own = _mask(60.0, (6.5, 10.5), (36.5, 40.5))
    first = pick_decision_preview(peer, own)
    assert first == pick_decision_preview(peer, own)
    assert first[0].voice == "both"
    assert first[0].start < 6.5


def test_monologues_fall_back_to_one_clip_per_voice() -> None:
    peer = _mask(90.0, (0.0, 30.0))
    own = _mask(90.0, (45.0, 80.0))
    clips = pick_decision_preview(peer, own)
    assert [c.voice for c in clips] == ["peer", "own"]
    for clip, mask in zip(clips, (peer, own), strict=True):
        assert clip.end - clip.start == pytest.approx(FALLBACK_CLIP_SEC)
        assert _talk_sec(mask, clip.start, clip.end) >= FALLBACK_CLIP_SEC - 0.5


def test_a_voice_too_short_to_hear_gets_no_clip() -> None:
    peer = _mask(40.0, (0.0, 30.0))
    own = _mask(40.0, (35.0, 35.5))
    assert [c.voice for c in pick_decision_preview(peer, own)] == ["peer"]
    assert pick_decision_preview(_mask(40.0), _mask(40.0)) == ()
    assert pick_decision_preview(np.zeros(0, bool), np.zeros(0, bool)) == ()


def test_a_recording_shorter_than_the_preview_plays_whole() -> None:
    peer = _mask(6.0, (0.5, 3.0))
    own = _mask(6.0, (3.4, 5.8))
    (clip,) = pick_decision_preview(peer, own)
    assert (clip.voice, clip.start, clip.end) == ("both", 0.0, 6.0)


def test_voice_masks_split_a_combined_recording_by_speaker() -> None:
    tracks = _scene("combined", 0.0)
    guest, host = tracks["guest"], tracks["host"]
    peer_on, own_on = voice_masks(
        guest, host, SR, track_profile(guest, SR), track_profile(host, SR), lag_ms=60.0
    )
    # The host talks 0.5-6.5 s and 13-19 s; the guest 6.8-12.8 s and 19.3-25.3 s.
    assert _talk_sec(peer_on, 1.0, 6.0) >= 3.0
    assert _talk_sec(own_on, 1.0, 6.0) <= 0.2
    assert _talk_sec(own_on, 7.2, 12.4) >= 3.0
    assert _talk_sec(peer_on, 7.2, 12.4) <= 0.2


def test_the_owners_voice_echoing_into_the_clean_mic_is_not_the_peer() -> None:
    """Without headphones the clean mic picks up the combined track's owner too."""
    tracks = _scene("combined", 0.0)
    _, guest_voice, _ = _voices()
    host = (tracks["host"] + _delayed(guest_voice, 5.0, -12.0, SR)).astype(np.float32)
    guest = tracks["guest"]
    peer_on, own_on = voice_masks(
        guest, host, SR, track_profile(guest, SR), track_profile(host, SR), lag_ms=60.0
    )
    assert _talk_sec(peer_on, 7.2, 12.4) <= 0.2
    assert _talk_sec(own_on, 7.2, 12.4) >= 3.0
    (clip,) = pick_decision_preview(peer_on, own_on)
    assert clip.voice == "both"


def test_clips_that_land_on_one_span_become_one() -> None:
    peer = _mask(2.4, (0.0, 1.2))
    own = _mask(2.4, (1.25, 2.4))
    assert pick_decision_preview(peer, own) == pick_decision_preview(peer, own)
    (clip,) = pick_decision_preview(peer, own)
    assert (clip.voice, clip.start, clip.end) == ("both", 0.0, 2.4)


def test_a_single_track_has_nothing_to_pair(tmp_path: Path) -> None:
    path = _project(tmp_path, "combined")
    ws = ProjectWorkspace.open(path)
    ws.project.timeline.tracks = ws.project.timeline.tracks[:1]
    report = TrackTopologyService(ws).report()
    assert report["pairs"] == [] and report["findings"] == []
    assert report["summary"] == {"pair_count": 0, "finding_count": 0}


def _project(tmp_path: Path, kind: str, level_db: float = 0.0) -> Path:
    tracks = _scene(kind, level_db)
    return _make_two_track_project(tmp_path, tracks["guest"], tracks["host"], sample_rate=SR)


def test_report_turns_a_combined_call_recording_into_a_finding(tmp_path: Path) -> None:
    report = TrackTopologyService(ProjectWorkspace.open(_project(tmp_path, "combined"))).report()
    assert report["schema"] == "track_topology.v1"
    assert report["window"]["clock"] == "timeline"
    assert report["window"]["truncated"] is False
    kinds = {(p["track_id"], p["peer_id"]): p["kind"] for p in report["pairs"]}
    assert kinds == {("peer", "victim"): "independent", ("victim", "peer"): "contains_peer"}
    assert report["summary"] == {"pair_count": 1, "finding_count": 1}

    (finding,) = report["findings"]
    assert finding["kind"] == "combined_call_recording"
    assert (finding["track_id"], finding["peer_id"]) == ("victim", "peer")
    assert finding["message"] == (
        "“Victim” also carries Peer's voice at full level, like a combined call recording."
    )
    actions = [(a["id"], a["tool"], a["recommended"]) for a in finding["actions"]]
    assert actions == [
        ("replace_with_solo_file", "track_set_media_tool", True),
        ("extract_with_peer", "debleed_tracks_tool", False),
    ]
    assert finding["preview"]["track_id"] == "victim"
    (clip,) = finding["preview"]["clips"]
    assert clip["voice"] == "both"
    assert clip["end"] - clip["start"] == pytest.approx(PREVIEW_SEC)
    # A handoff between the two voices sits inside the preview.
    assert any(clip["start"] < t < clip["end"] for t in (6.65, 12.9, 19.15))


@pytest.mark.parametrize(("kind", "level_db"), [("clean", 0.0), ("bleed", -12.0)])
def test_clean_mics_and_bleed_need_no_finding(tmp_path: Path, kind: str, level_db: float) -> None:
    report = TrackTopologyService(
        ProjectWorkspace.open(_project(tmp_path, kind, level_db))
    ).report()
    assert report["findings"] == []
    assert report["summary"] == {"pair_count": 1, "finding_count": 0}
    if kind == "bleed":
        bleed_pairs = [p for p in report["pairs"] if p["kind"] == "bleed"]
        assert len(bleed_pairs) == 1
        assert bleed_pairs[0]["preview"]["track_id"] == bleed_pairs[0]["track_id"]
        assert bleed_pairs[0]["preview"]["clips"][0]["voice"] == "both"
    else:
        assert all("preview" not in p for p in report["pairs"])


def test_report_reads_active_debleed_so_extracted_track_clears_and_undo_restores(
    tmp_path: Path,
) -> None:
    path = _project(tmp_path, "combined")
    ws = ProjectWorkspace.open(path)
    assert len(TrackTopologyService(ws).report()["findings"]) == 1

    # Simulate an active de-bled WAV (only the track's clean own voice remains) and verify
    # disabling or removing track.debleed restores the finding.
    clean_victim = _scene("clean")["guest"]
    debleed_dir = ws.project.artifacts_dir() / "debleed"
    debleed_dir.mkdir(parents=True, exist_ok=True)
    debleed_wav = debleed_dir / "victim.wav"
    import hashlib
    import wave

    from podcast_mcp.models import TrackDebleed
    from podcast_mcp.util.tracks import track_audio_path

    raw_victim = track_audio_path(ws.project, "victim")
    with wave.open(str(debleed_wav), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SR)
        wav.writeframes(np.clip(clean_victim * 32767.0, -32768, 32767).astype("<i2").tobytes())
    victim = ws.project.track_by_id("victim")
    assert victim is not None
    victim.debleed = TrackDebleed(
        path="artifacts/debleed/victim.wav",
        source_sha256=hashlib.sha256(raw_victim.read_bytes()).hexdigest(),
        config_hash="test",
        regime="debleed",
    )
    assert TrackTopologyService(ws).report()["findings"] == []

    victim.debleed = None
    assert len(TrackTopologyService(ws).report()["findings"]) == 1


def test_duplicate_mixdown_is_one_finding_with_a_talking_preview(tmp_path: Path) -> None:
    report = TrackTopologyService(ProjectWorkspace.open(_project(tmp_path, "duplicate"))).report()
    assert {p["kind"] for p in report["pairs"]} == {"duplicate"}
    (finding,) = report["findings"]
    assert finding["kind"] == "duplicate"
    assert [a["id"] for a in finding["actions"]] == ["replace_with_solo_file", "mute_one_copy"]
    (clip,) = finding["preview"]["clips"]
    assert clip["voice"] == "both"


def test_long_episodes_read_only_the_first_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _project(tmp_path, "combined")
    monkeypatch.setattr(report_module, "MAX_ANALYSIS_SEC", 20.0)
    report = TrackTopologyService(ProjectWorkspace.open(path)).report()
    assert report["window"] == {"clock": "timeline", "start": 0.0, "end": 20.0, "truncated": True}
    # An explicit window is read as asked.
    report = TrackTopologyService(ProjectWorkspace.open(path)).report(start=0.0, end=26.0)
    assert report["window"]["truncated"] is False


def test_mcp_and_cli_return_the_same_report(tmp_path: Path) -> None:
    path = _project(tmp_path, "combined")
    payload = json.loads(track_topology_tool(str(path)))
    assert payload["findings"][0]["kind"] == "combined_call_recording"

    result = CliRunner().invoke(cli_app, ["bleed", "topology", str(path), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == payload

    text = CliRunner().invoke(cli_app, ["bleed", "topology", str(path)])
    assert text.exit_code == 0, text.output
    assert "victim vs peer: contains_peer" in text.output
    assert "like a combined call recording" in text.output
    assert "Replace with solo file (recommended)" in text.output
    assert "Listen: victim at" in text.output


def _count_classified(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    real = report_module.classify_pair_topology

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(f"{kwargs['track_id']}-{kwargs['peer_id']}")
        return real(*args, **kwargs)

    monkeypatch.setattr(report_module, "classify_pair_topology", spy)
    return seen


def test_an_edit_the_classifier_cannot_hear_reuses_the_pairs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _project(tmp_path, "combined")
    classified = _count_classified(monkeypatch)
    before = TrackTopologyService(ProjectWorkspace.open(path)).report()
    ws = ProjectWorkspace.open(path)
    victim = ws.project.track_by_id("victim")
    assert victim is not None
    victim.label, victim.muted = "Renamed", True
    after = TrackTopologyService(ws).report()
    assert len(classified) == 1
    assert after["pairs"] == before["pairs"]
    assert after["findings"][0]["message"].startswith("“Renamed” also carries")


def test_replaced_audio_is_classified_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _project(tmp_path, "combined")
    classified = _count_classified(monkeypatch)
    assert TrackTopologyService(ProjectWorkspace.open(path)).report()["findings"]
    assert _project(tmp_path, "clean") == path
    assert TrackTopologyService(ProjectWorkspace.open(path)).report()["findings"] == []
    assert len(classified) == 2


def test_reports_run_one_at_a_time_and_share_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _project(tmp_path, "combined")
    classified = _count_classified(monkeypatch)
    running, most = 0, 0
    guard = threading.Lock()
    # One permit for each caller that queues for the report lock or starts a read.
    arrived = threading.Semaphore(0)
    real = report_module.raw_timeline_window

    class ReportLock:
        def __init__(self) -> None:
            self._lock = threading.RLock()

        def __enter__(self) -> None:
            if not self._lock.acquire(blocking=False):
                arrived.release()
                self._lock.acquire()

        def __exit__(self, *exc: object) -> None:
            self._lock.release()

    def read(*args: Any, **kwargs: Any) -> np.ndarray:
        nonlocal running, most
        with guard:
            first = most == 0
            running += 1
            most = max(most, running)
        try:
            if first:
                # Hold the first read until the other three reports have shown themselves.
                for _ in range(3):
                    assert arrived.acquire(timeout=30)
            else:
                arrived.release()
            return real(*args, **kwargs)
        finally:
            with guard:
                running -= 1

    monkeypatch.setattr(report_module._PAIRS, "lock", ReportLock())
    monkeypatch.setattr(report_module, "raw_timeline_window", read)
    with ThreadPoolExecutor(4) as pool:
        reports = list(
            pool.map(lambda _: TrackTopologyService(ProjectWorkspace.open(path)).report(), range(4))
        )
    assert most == 1
    assert len(classified) == 1
    assert all(report == reports[0] for report in reports)


def test_a_report_does_not_wait_for_an_edit_in_progress(tmp_path: Path) -> None:
    ws = ProjectWorkspace.open(_project(tmp_path, "combined"))
    editing, finish = threading.Event(), threading.Event()

    def edit() -> None:
        with ProjectWorkspace.open(ws.path).transaction():
            editing.set()
            finish.wait(30)

    with ThreadPoolExecutor(2) as pool:
        held = pool.submit(edit)
        try:
            assert editing.wait(10)
            assert pool.submit(TrackTopologyService(ws).report).result(timeout=20)["findings"]
        finally:
            finish.set()
        held.result()
