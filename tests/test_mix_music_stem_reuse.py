"""#2361 item 2: an unchanged Refresh reuses music stems and the premix instead of rendering them.

Real short audio, real ffmpeg. Render calls are counted by wrapping
``FFmpegEngine.render_dialogue_track`` (the method ``mix_with_music`` calls through
``pipeline.helpers.ffmpeg()``); nothing sleeps. Every case also compares the stems and the
premix, byte for byte, with a forced full re-render of the same project.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from conftest import _lavfi_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import (
    premix_hash_path,
    premix_path,
    read_premix_hash,
    read_stem_hash,
    stem_hash_path,
)
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole
from podcast_mcp.pipeline import steps
from podcast_mcp.project.store import WriteGrantKind, save_project, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService, HistoryService
from podcast_mcp.services.pipeline import PipelineService, rerender_preview
from podcast_mcp.util.tracks import stem_path

SEC = 8
MUSIC = ("m0", "m1")
ALL = ("host", *MUSIC)
COLD = {"host": 1, "m0": 2, "m1": 2}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Env:
    """A dialogue track plus two music beds, with a render counter and snapshot helpers."""

    def __init__(self, root: Path, ws: ProjectWorkspace, defaults: dict[str, Any]) -> None:
        self.root = root
        self.ws = ws
        self.defaults = defaults
        self.calls: Counter[str] = Counter()

    @property
    def project(self) -> EpisodeProject:
        return self.ws.project

    def refresh(self) -> Counter[str]:
        """One Refresh (``rerender_preview``); returns the render calls it made."""
        self.calls.clear()
        info = rerender_preview(self.project, defaults=self.defaults, reconcile=False)
        assert info["ok"]
        self.ws.save()
        return Counter(self.calls)

    def stem(self, tid: str) -> Path:
        return stem_path(self.project, tid)

    def snap(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for tid in ALL:
            path = self.stem(tid)
            out[tid] = (_sha(path), path.stat().st_mtime_ns) if path.is_file() else None
        prem = premix_path(self.project)
        out["premix"] = (_sha(prem), prem.stat().st_mtime_ns)
        out["premix.hash"] = premix_hash_path(self.project).read_text(encoding="utf-8")
        return out

    def shas(self) -> dict[str, str]:
        snap = self.snap()
        return {k: snap[k][0] for k in (*ALL, "premix")}

    def forced_full_rerender_shas(self) -> dict[str, str]:
        """Drop every stem, sidecar and the premix, re-run, and return the new shas."""
        for tid in ALL:
            self.stem(tid).unlink(missing_ok=True)
            stem_hash_path(self.project, tid).unlink(missing_ok=True)
        premix_path(self.project).unlink(missing_ok=True)
        premix_hash_path(self.project).unlink(missing_ok=True)
        self.refresh()
        return self.shas()

    def assert_matches_forced_rerender(self) -> None:
        """Stems and premix are what a forced full re-render makes."""
        incremental = self.shas()
        assert self.forced_full_rerender_shas() == incremental


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")
    calls: Counter[str] = Counter()
    original = FFmpegEngine.render_dialogue_track

    def counting(self, project, track, *args, **kwargs):
        calls[track.id] += 1
        return original(self, project, track, *args, **kwargs)

    monkeypatch.setattr(FFmpegEngine, "render_dialogue_track", counting)
    return calls


@pytest.fixture
def env(tmp_path: Path, counted: Counter[str]) -> Iterator[Env]:
    root = tmp_path / "ep"
    project = EpisodeProject.create("ep", str(root))
    project.ensure_dirs()
    tones = {"host": 220, "m0": 330, "m1": 440}
    for tid, freq in tones.items():
        wav = _lavfi_wav(tmp_path / f"{tid}.wav", f"sine=frequency={freq}:duration={SEC}")
        shutil.copy(wav, root / "raw" / f"{tid}.wav")
        role = TrackRole.DIALOGUE if tid == "host" else TrackRole.MUSIC
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=role,
                speaker="Host" if tid == "host" else None,
                media=MediaAsset(
                    path=f"raw/{tid}.wav", duration_sec=float(SEC), sample_rate=48000, channels=1
                ),
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"c-{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=float(SEC),
                timeline_start=0.0,
            )
        )
    project.timeline.duration_sec = float(SEC)
    ws = ProjectWorkspace.open(save_project(project))
    built = Env(root, ws, load_defaults())
    built.calls = counted
    with write_grant(WriteGrantKind.DISPATCHER):
        yield built


@pytest.fixture
def warm(env: Env) -> Env:
    """Past the cold run: the second Refresh has already settled the stems."""
    env.refresh()
    env.refresh()
    return env


def _music_renders(calls: Counter[str]) -> dict[str, int]:
    return {tid: n for tid, n in calls.items() if tid in MUSIC}


# --- 1. unchanged Refresh ------------------------------------------------------------------


def test_unchanged_refresh_renders_no_music_stem(warm: Env) -> None:
    for _ in range(2):
        calls = warm.refresh()
        assert _music_renders(calls) == {}
        assert "host" not in calls
    warm.assert_matches_forced_rerender()


def test_unchanged_refresh_leaves_stem_files_untouched(warm: Env) -> None:
    before = warm.snap()
    warm.refresh()
    after = warm.snap()
    for tid in ALL:
        assert after[tid] == before[tid], f"{tid}: bytes or mtime changed"


def test_unchanged_refresh_keeps_stem_bytes(warm: Env) -> None:
    """Guard: bytes alone are stable on develop too."""
    before = warm.shas()
    warm.refresh()
    assert warm.shas() == before


def test_unchanged_refresh_keeps_premix_file_and_hash(warm: Env) -> None:
    before = warm.snap()
    warm.refresh()
    after = warm.snap()
    assert after["premix"] == before["premix"], "premix bytes or mtime changed"
    assert after["premix.hash"] == before["premix.hash"]


def test_unchanged_refresh_keeps_premix_bytes(warm: Env) -> None:
    """Guard: the premix bytes are stable on develop too."""
    before = warm.snap()["premix"][0]
    warm.refresh()
    assert warm.snap()["premix"][0] == before


# --- 2. cold run ---------------------------------------------------------------------------


def test_cold_run_still_renders_each_music_stem_twice(env: Env) -> None:
    """Guard: assemble renders with the pre-fade hash, mix renders after the fades merge."""
    assert env.refresh() == Counter(COLD)
    env.assert_matches_forced_rerender()


# --- 3. re-render exactly when needed ------------------------------------------------------


def _fade_in(env: Env) -> None:
    env.defaults["mix"]["fade_in_sec"] = 0.5


def _fade_out(env: Env) -> None:
    env.defaults["mix"]["fade_out_sec"] = 1.0


def _volume_point(env: Env) -> None:
    PipelineService(env.ws).set_envelope(
        "m0",
        [{"time": 0.0, "value": 0.0}, {"time": 3.0, "value": 0.6}, {"time": 6.0, "value": 1.0}],
    )


def _duck_point(env: Env) -> None:
    PipelineService(env.ws).set_envelopes({"m0": [{"id": "duck:g:red", "time": 4.0, "value": 0.2}]})


def _music_replaced(env: Env) -> None:
    new = _lavfi_wav(env.root.parent / "replacement.wav", f"sine=frequency=660:duration={SEC}")
    shutil.copy(new, env.root / "raw" / "m0.wav")


def _gain(env: Env) -> None:
    env.ws.mutate(
        "before gain",
        "after gain",
        lambda p: setattr(p.track_by_id("m0"), "gain_db", -6.0),
        operation="set_track_gain",
        params={"track_id": "m0"},
    )


# change, tracks whose stem must change and so be rendered
RENDER_CASES = {
    "fade_in_sec": (_fade_in, {"m0", "m1"}),
    "fade_out_sec": (_fade_out, {"m0", "m1"}),
    "volume_envelope_edit": (_volume_point, {"m0"}),
    "ducking_point_edit": (_duck_point, {"m0"}),
    "music_file_replaced": (_music_replaced, {"m0"}),
    "track_gain": (_gain, {"m0"}),
}
# gain_db is in the stem hash but is applied at the mix, so the stem bytes stay the same
BYTES_UNCHANGED = {"track_gain"}


@pytest.mark.parametrize("case", RENDER_CASES)
def test_only_the_affected_music_stem_rerenders(warm: Env, case: str) -> None:
    change, affected = RENDER_CASES[case]
    before = warm.shas()
    hashes = {tid: read_stem_hash(warm.project, tid) for tid in MUSIC}
    change(warm)
    calls = warm.refresh()
    for tid in affected:
        assert calls[tid] >= 1, f"{tid} is stale and must render"
    for tid in set(MUSIC) - affected:
        assert calls[tid] == 0, f"{tid} did not change and must not render"
    after = warm.shas()
    for tid in affected:
        assert read_stem_hash(warm.project, tid) != hashes[tid]
        if case not in BYTES_UNCHANGED:
            assert after[tid] != before[tid], f"{tid} bytes should differ after {case}"
    assert after["premix"] != before["premix"]
    # and the new state settles: the next Refresh renders nothing and keeps the files
    settled = warm.snap()
    assert _music_renders(warm.refresh()) == {}
    again = warm.snap()
    assert again["premix"] == settled["premix"]
    assert all(again[tid] == settled[tid] for tid in ALL)
    warm.assert_matches_forced_rerender()


# --- 4. fader and mute remix without rendering ---------------------------------------------


def _fader(env: Env) -> None:
    EpisodeService(env.ws).set_track_volume("m0", -6.0)


def _mute(env: Env) -> None:
    EpisodeService(env.ws).set_track_mute("m1", True)


@pytest.mark.parametrize("change", [_fader, _mute], ids=["fader", "mute"])
def test_fader_and_mute_remix_the_premix_without_a_stem_render(warm: Env, change) -> None:
    before = warm.snap()
    change(warm)
    calls = warm.refresh()
    assert dict(calls) == {}
    after = warm.snap()
    assert all(after[tid] == before[tid] for tid in ALL), "stems must not be touched"
    assert after["premix"][0] != before["premix"][0], "premix must be remixed"
    assert after["premix.hash"] != before["premix.hash"]
    warm.assert_matches_forced_rerender()


# --- 5. missing or stale artifacts ---------------------------------------------------------


def test_a_missing_stem_wav_rerenders_that_stem(warm: Env) -> None:
    before = warm.shas()
    warm.stem("m0").unlink()
    calls = warm.refresh()
    assert calls["m0"] >= 1
    assert calls["m1"] == 0
    assert warm.shas() == before
    warm.assert_matches_forced_rerender()


def test_a_missing_stem_sidecar_rerenders_that_stem(warm: Env) -> None:
    before = warm.shas()
    stem_hash_path(warm.project, "m0").unlink()
    calls = warm.refresh()
    assert calls["m0"] >= 1
    assert calls["m1"] == 0
    assert stem_hash_path(warm.project, "m0").is_file()
    assert warm.shas() == before
    warm.assert_matches_forced_rerender()


def test_a_missing_premix_hash_remixes_without_a_stem_render(warm: Env) -> None:
    before = warm.snap()
    premix_hash_path(warm.project).unlink()
    calls = warm.refresh()
    assert _music_renders(calls) == {}
    after = warm.snap()
    assert read_premix_hash(warm.project) is not None
    assert after["premix"][0] == before["premix"][0]
    assert after["premix"][1] != before["premix"][1], "premix must be rewritten"
    warm.assert_matches_forced_rerender()


def test_a_deleted_premix_remixes_without_a_stem_render(warm: Env) -> None:
    before = warm.snap()
    premix_path(warm.project).unlink()
    calls = warm.refresh()
    assert _music_renders(calls) == {}
    after = warm.snap()
    assert after["premix"][0] == before["premix"][0]
    assert after["premix.hash"] == before["premix.hash"]
    warm.assert_matches_forced_rerender()


def test_a_dialogue_stem_newer_than_the_premix_remixes(warm: Env) -> None:
    before = warm.snap()
    newer = before["premix"][1] + 5_000_000_000
    os.utime(warm.stem("host"), ns=(newer, newer))
    calls = warm.refresh()
    assert _music_renders(calls) == {}
    assert "host" not in calls
    after = warm.snap()
    assert after["premix"][1] != before["premix"][1], "premix must be rewritten"
    assert after["premix"][0] == before["premix"][0]
    warm.assert_matches_forced_rerender()


# --- 6. rendered[] and the summary ---------------------------------------------------------


def _rendered(env: Env) -> dict[str, str]:
    import json

    return json.loads((env.project.artifacts_dir() / "track_outputs.json").read_text("utf-8"))


def test_skipped_stems_stay_in_rendered_and_the_summary_is_unchanged(warm: Env) -> None:
    EpisodeService(warm.ws).set_track_volume("m0", -6.0)  # remix needed, no stem is stale
    warm.calls.clear()
    summary = steps.mix_with_music(warm.project, warm.defaults)
    assert _music_renders(warm.calls) == {}
    assert summary == "3 tracks mixed, 2 music envelopes"
    rendered = _rendered(warm)
    for tid in ALL:
        assert rendered[tid] == str(stem_path(warm.project, tid))
        assert Path(rendered[tid]).is_file()


def test_an_unchanged_mix_step_reports_a_summary_and_keeps_rendered(warm: Env) -> None:
    warm.calls.clear()
    summary = steps.mix_with_music(warm.project, warm.defaults)
    assert _music_renders(warm.calls) == {}
    assert summary == "reused premix.wav"
    rendered = _rendered(warm)
    assert {tid: rendered[tid] for tid in ALL} == {
        tid: str(stem_path(warm.project, tid)) for tid in ALL
    }


# --- 7. undo / redo through the public history path ----------------------------------------


def test_undo_then_redo_then_refresh_matches_a_forced_rerender(warm: Env) -> None:
    original = warm.shas()
    _gain(warm)
    warm.refresh()
    edited = warm.shas()
    assert edited["premix"] != original["premix"]

    HistoryService(warm.ws).undo()
    calls = warm.refresh()
    assert calls["m0"] >= 1
    assert calls["m1"] == 0, "m1 is not part of the undone edit"
    assert warm.shas() == original
    warm.assert_matches_forced_rerender()

    HistoryService(warm.ws).redo()
    calls = warm.refresh()
    assert calls["m0"] >= 1
    assert calls["m1"] == 0
    assert warm.shas() == edited
    warm.assert_matches_forced_rerender()


def test_undo_of_an_envelope_edit_then_refresh_matches_a_forced_rerender(warm: Env) -> None:
    original = warm.shas()
    _duck_point(warm)
    warm.refresh()
    HistoryService(warm.ws).undo()
    calls = warm.refresh()
    assert calls["m1"] == 0
    assert warm.shas()["m1"] == original["m1"]
    warm.assert_matches_forced_rerender()


def test_bare_mix_clears_invalidations_when_music_stem_rerenders(warm: Env) -> None:
    from podcast_mcp.engines.render_invalidations import record_invalidation

    _duck_point(warm)
    if not warm.project.render.invalidations:
        record_invalidation(warm.project, track_ids=["m0"], reason="envelope")
    assert any("m0" in inv.track_ids for inv in warm.project.render.invalidations)

    steps.mix_with_music(warm.project, warm.defaults)

    assert not any("m0" in inv.track_ids for inv in warm.project.render.invalidations)
