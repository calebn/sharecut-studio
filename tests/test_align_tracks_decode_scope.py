"""align_tracks decodes each lane file once for both of its passes (#2890)."""

from __future__ import annotations

import collections
import re
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.engines import ffmpeg
from podcast_mcp.models import Transcript, TranscriptWord
from podcast_mcp.pipeline import steps
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline.service import PipelineService

LATENCY = {"audra": 3.0, "lana": 1.5}
TRIMMED_SEC = {"caleb": 0, "audra": 5, "lana": 9}
_CLOCK = re.compile(rb'"updated_at": "[^"]*"')
BLEED = {"caleb": {"audra": 0.2, "lana": 0.2}, "audra": {"caleb": 0.1}, "lana": {"caleb": 0.15}}


def _words(dry: dict[str, np.ndarray], mic: str) -> list[TranscriptWord]:
    words = []
    for voice, copy_delay in [(mic, 0.0), *BLEED.get(mic, {}).items()]:
        for i, (first, last) in enumerate(bh.spurts(dry[voice])):
            late = copy_delay + LATENCY.get(mic, 0.0)
            words.append(
                TranscriptWord(
                    text=f"{voice[:2]}{i % 50}",
                    start=round(first / bh.RATE + late, 3),
                    end=round(last / bh.RATE + late, 3),
                )
            )
    return sorted(words, key=lambda w: w.start)


def _workspace(path: Path) -> ProjectWorkspace:
    """Three lanes of unequal length: two start late, so the latency stage moves them."""
    audio = bh.tracks(bleed=BLEED, latency=LATENCY, gated=("audra",))
    audio = {k: v[: v.size - TRIMMED_SEC[k] * bh.RATE] for k, v in audio.items()}
    ws = bh.workspace(path, audio)
    for track in ws.project.tracks:
        assert track.media is not None
        track.media.duration_sec = audio[track.id].size / bh.RATE
    for clip in ws.project.clips:
        clip.source_end = audio[clip.track_id].size / bh.RATE
    dry = bh.voices(7)
    for name in audio:
        ws.project.transcripts.append(Transcript(track_id=name, words=_words(dry, name)))
    ws.save()
    return ws


def _align(ws: ProjectWorkspace) -> str:
    result = PipelineService(ws).run(only_step="align_tracks", unattended=True)
    return next(s.message for s in result.steps if s.step == "align_tracks") or ""


def _outcome(ws: ProjectWorkspace) -> dict[str, object]:
    """Everything the step leaves behind, with the workspace path taken out."""
    root = Path(ws.project.meta.workspace_dir)
    project = ws.project
    artifacts = {
        p.relative_to(root).as_posix(): _CLOCK.sub(b'"updated_at": ""', p.read_bytes())
        for p in sorted(root.rglob("*align*.json"))
        if p.is_file()
    }
    return {
        "clips": [c.model_dump(mode="json") for c in project.clips],
        "words": [w.model_dump(mode="json") for t in project.transcripts for w in t.words],
        "comments": [c.model_dump(mode="json") for c in project.comments],
        "ingest_alignment": {
            k: v.model_dump(mode="json") for k, v in (project.meta.ingest_alignment or {}).items()
        },
        "artifacts": artifacts,
    }


@pytest.fixture(autouse=True)
def _dispatcher_grant() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


@pytest.fixture
def decodes(monkeypatch: pytest.MonkeyPatch) -> collections.Counter[tuple[str, int]]:
    seen: collections.Counter[tuple[str, int]] = collections.Counter()
    real = ffmpeg.FFmpegEngine.decode_full_f32

    def counting(self, path: Path, *, sample_rate: int, layout: list[str]) -> np.ndarray:
        seen[(path.name, sample_rate)] += 1
        return real(self, path, sample_rate=sample_rate, layout=layout)

    monkeypatch.setattr(ffmpeg.FFmpegEngine, "decode_full_f32", counting)
    return seen


def test_each_lane_file_is_decoded_once_across_the_latency_stage_and_the_onset_pass(
    tmp_path: Path, decodes: collections.Counter[tuple[str, int]]
) -> None:
    ws = _workspace(tmp_path / "scoped")

    summary = _align(ws)

    assert "moved" in summary
    assert dict(decodes) == {(f"{name}.wav", 8000): 1 for name in bh.SPEAKERS}


def test_the_step_leaves_the_same_project_and_artifact_as_without_the_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decodes: collections.Counter[tuple[str, int]]
) -> None:
    scoped = _workspace(tmp_path / "scoped")
    scoped_summary = _align(scoped)
    scoped_decodes = sum(decodes.values())
    decodes.clear()

    # ``unscoped()`` would not do here: ``align_tracks`` opens its own scope inside it.
    monkeypatch.setattr(steps, "batch_scope", nullcontext)
    plain = _workspace(tmp_path / "plain")
    plain_summary = _align(plain)

    assert (scoped_decodes, sum(decodes.values())) == (3, 6)
    assert scoped_summary == plain_summary
    assert _outcome(scoped)["artifacts"], "the step wrote no artifact to compare"
    assert _outcome(scoped) == _outcome(plain)
