from __future__ import annotations

import io
import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from aligned_share_world import (
    UNCLE,
    AlignedShareWorld,
    build_aligned_share_world,
    render_project_stems,
)
from podcast_mcp.clips import export_social_clips
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import premix_path
from podcast_mcp.export.episode import export_episode_deliverables
from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.models import load_project
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.pipeline.steps import ensure_current_premix
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share_pause
from podcast_mcp.services.collaboration.review_versions import review_artifacts_dir
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.pipeline import ExportTarget, PipelineService
from polling import wait_for
from test_guest_mix_current import (
    _get,
    _loudness,
    _pause,
    _publish,
    _render,
    _tone_in_uncle,
    _undo,
)
from test_share_frozen_timeline import _cut


@pytest.fixture
def world(tmp_path: Path, tmp_workspace: Path) -> AlignedShareWorld:
    return build_aligned_share_world(
        tmp_path,
        {
            "viewer": capabilities_for_role("viewer"),
            "editor": capabilities_for_role("editor"),
            "pinned": capabilities_for_role("viewer"),
        },
        unpinned={"viewer", "editor"},
        before_publish=_tone_in_uncle,
    )


def _word(world: AlignedShareWorld) -> Any:
    return load_project(world.path).transcripts[0].words[UNCLE]


def _built(res: Any, ref: str) -> dict[str, Any] | None:
    entry = res.json()["media"][ref]
    return None if entry["status"] == "generating" else entry


def _status(world: AlignedShareWorld, link: str, ref: str) -> dict[str, Any]:
    entry = wait_for(lambda: _built(_get(world, link, "daw/waveform/status"), ref))
    assert entry["status"] == "ready", entry
    return entry


def _bins(world: AlignedShareWorld, link: str, ref: str, level: int = 0) -> tuple[str, np.ndarray]:
    entry = _status(world, link, ref)
    per_tile = entry["bins_per_tile"]
    total = entry["levels"][level]["bins"]
    data = b""
    for start in range(0, -(-total // per_tile)):
        res = _get(
            world,
            link,
            f"daw/waveform/tiles/{entry['key']}?ref={ref}&level={level}&start={start}&count=1",
        )
        assert res.status_code == 200, res.text
        data += res.content
    return entry["key"], np.frombuffer(data, "<i2").reshape(-1, 3)


def _peak_in_word(world: AlignedShareWorld, link: str, level: int = 0) -> int:
    entry = _status(world, link, "track:reference")
    word = _word(world)
    spp = entry["levels"][level]["spp"]
    rate = entry["sample_rate"]
    _, bins = _bins(world, link, "track:reference", level)
    part = bins[int((word.start + 0.05) * rate) // spp : int((word.end - 0.05) * rate) // spp]
    assert part.size
    return int(np.abs(part[:, :2].astype(np.int32)).max())


@pytest.mark.parametrize("link", ["viewer", "editor"])
def test_live_waveform_tiles_hold_no_cut_audio_until_undo(
    world: AlignedShareWorld, link: str
) -> None:
    old_key, before = _bins(world, link, "track:reference")
    top = len(_status(world, link, "track:reference")["levels"]) - 1
    assert top > 1
    for level in (0, 1, top):
        assert _peak_in_word(world, link, level) > 5000

    _cut(world)
    for level in (0, 1, top):
        assert _peak_in_word(world, link, level) == 0
    new_key, after = _bins(world, link, "track:reference")
    assert new_key != old_key
    assert after.shape == before.shape
    stale = _get(
        world, link, f"daw/waveform/tiles/{old_key}?ref=track:reference&level=0&start=0&count=1"
    )
    assert stale.status_code == 404, stale.status_code

    _undo(world)
    assert _peak_in_word(world, link) > 5000


def test_host_waveform_keeps_cut_audio(world: AlignedShareWorld) -> None:
    _cut(world)
    entry = wait_for(
        lambda: _built(
            world.client.get(f"/api/waveform/status?path={world.path}"), "track:reference"
        )
    )
    word = _word(world)
    tile = world.client.get(
        f"/api/waveform/tiles/{entry['key']}?path={world.path}&ref=track:reference"
        "&level=0&start=0&count=1"
    )
    assert tile.status_code == 200, tile.text
    bins = np.frombuffer(tile.content, "<i2").reshape(-1, 3)
    at = int((word.start + 0.05) * entry["sample_rate"]) // 64
    assert int(np.abs(bins[at : at + 20, :2].astype(np.int32)).max()) > 5000


def test_muted_track_waveform_is_flat(world: AlignedShareWorld) -> None:
    res = world.host("SetTrackMute", {"track_id": "reference", "muted": True})
    assert res.status_code == 200, res.text
    _, bins = _bins(world, "viewer", "track:reference")
    assert int(np.abs(bins.astype(np.int32)).max()) == 0


def test_pinned_and_paused_waveforms_follow_their_own_timeline(world: AlignedShareWorld) -> None:
    _publish(world)
    _pause(world, "viewer")
    _cut(world)
    assert _peak_in_word(world, "viewer") > 5000
    assert _peak_in_word(world, "pinned") > 5000
    assert _peak_in_word(world, "editor") == 0


def test_link_paused_after_a_cut_shows_a_flat_waveform_there(world: AlignedShareWorld) -> None:
    _cut(world)
    _pause(world, "viewer")
    _undo(world)
    assert _peak_in_word(world, "viewer") == 0


def _drawn_pixels(png: bytes, tmp_path: Path) -> int:
    path = tmp_path / "image.png"
    path.write_bytes(png)
    command = [FFmpegEngine().ffmpeg, "-v", "error", "-i", str(path)]
    raw = subprocess.run(
        [*command, "-f", "rawvideo", "-pix_fmt", "rgba", "-"], check=True, capture_output=True
    ).stdout
    return int((np.frombuffer(raw, np.uint8).reshape(-1, 4)[:, 3] > 0).sum())


def _wave_image(world: AlignedShareWorld, tmp_path: Path, start: float, end: float) -> int:
    res = _get(
        world,
        "editor",
        f"daw/audition-context-image?start={start}&end={end}&track_id=reference&kind=wave",
    )
    assert res.status_code == 200, res.text
    return _drawn_pixels(res.content, tmp_path)


def _drop_stems(world: AlignedShareWorld) -> None:
    artifacts = load_project(world.path).artifacts_dir()
    for stem in artifacts.rglob("*.wav"):
        if stem.name != "premix.wav":
            stem.unlink()


@pytest.mark.parametrize("stems", [_render, _drop_stems], ids=["fresh_stems", "no_stems"])
def test_audition_image_draws_the_timeline_and_not_the_recording(
    world: AlignedShareWorld, tmp_path: Path, stems: Any
) -> None:
    word = _word(world)
    start, end = round(word.start + 0.02, 3), round(word.end - 0.02, 3)
    with_tone = _wave_image(world, tmp_path, start, end)

    _cut(world)
    stems(world)

    assert _wave_image(world, tmp_path, start, end) < with_tone / 3


def test_audition_image_of_a_muted_track_is_flat(world: AlignedShareWorld, tmp_path: Path) -> None:
    word = _word(world)
    start, end = round(word.start + 0.02, 3), round(word.end - 0.02, 3)
    with_tone = _wave_image(world, tmp_path, start, end)
    res = world.host("SetTrackMute", {"track_id": "reference", "muted": True})
    assert res.status_code == 200, res.text
    assert _wave_image(world, tmp_path, start, end) < with_tone / 3


def test_premix_replaced_while_pausing_is_not_saved(
    world: AlignedShareWorld, tmp_path: Path
) -> None:
    _publish(world)
    _cut(world)
    render_project_stems(world.path)
    _render(world)
    copy = share_pause._copy_snapshot_file
    swapped: list[bool] = []

    def restore_then_copy(src: Path, dst: Path) -> None:
        if dst.name == share_pause.PAUSED_PREMIX_NAME and not swapped:
            swapped.append(True)
            _undo(world)
            _render(world)
        copy(src, dst)

    with patch.object(share_pause, "_copy_snapshot_file", restore_then_copy):
        _pause(world, "viewer")

    assert swapped
    res = _get(world, "viewer", "daw/audio?kind=premix")
    assert (
        res.status_code == 409
        or _loudness(world, "viewer", "daw/audio?kind=premix", tmp_path) < 3000
    )


def _export_dir(world: AlignedShareWorld) -> Path:
    directory = load_project(world.path).export_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _listed(world: AlignedShareWorld) -> dict[str, Any]:
    res = _get(world, "editor", "daw/export/files")
    assert res.status_code == 200, res.text
    return res.json()


def _current(world: AlignedShareWorld, file_id: str) -> bool:
    [row] = [row for row in _listed(world)["files"] if row["id"] == file_id]
    return row["current"]


def _download(world: AlignedShareWorld, file_id: str) -> Any:
    return _get(world, "editor", f"daw/export/files/{file_id}")


def _assert_refused(world: AlignedShareWorld, file_id: str) -> None:
    res = _download(world, file_id)
    assert res.status_code == 409, (res.status_code, res.content[:60])
    assert res.headers["X-Sharecut-Error-Code"] == "export_out_of_date"


def _export_master(world: AlignedShareWorld) -> str:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        _export_dir(world)
        export_episode_deliverables(
            ws.project,
            FFmpegEngine(),
            ws.project.artifacts_dir() / "premix.wav",
            ws.effective_config(),
        )
    return f"{sanitize_export_stem(load_project(world.path).name)}.wav"


def _downloadable(world: AlignedShareWorld, file_id: str) -> bool:
    [row] = [row for row in _listed(world)["files"] if row["id"] == file_id]
    return row["downloadable"]


def test_editor_cannot_download_an_export_older_than_a_cut(world: AlignedShareWorld) -> None:
    name = _export_master(world)
    assert _download(world, name).status_code == 200

    _cut(world)

    assert _current(world, name) is False
    assert _downloadable(world, name) is False
    _assert_refused(world, name)
    host = world.client.get(f"/api/export/files/{name}?path={world.path}")
    assert host.status_code == 200
    _undo(world)
    assert _download(world, name).status_code == 200


def test_editor_cannot_download_an_export_that_cannot_be_checked(world: AlignedShareWorld) -> None:
    name = f"{sanitize_export_stem(load_project(world.path).name)}.mp3"
    (_export_dir(world) / name).write_bytes(b"ID3 older export")

    assert _current(world, name) is True
    assert _downloadable(world, name) is False
    _assert_refused(world, name)
    assert _listed(world)["archive"] is None or name not in _archived(world)
    assert world.client.get(f"/api/export/files/{name}?path={world.path}").status_code == 200


def _archived(world: AlignedShareWorld) -> list[str]:
    res = _get(world, "editor", "daw/export/archive")
    assert res.status_code == 200, res.text
    with zipfile.ZipFile(io.BytesIO(res.content)) as packed:
        return packed.namelist()


def _export_clip(
    world: AlignedShareWorld, start: float = 0.0, end: float = 5.0, clip_id: str = "clip-a"
) -> str:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        source = ws.project.artifacts_dir() / "premix.wav"

        with ws.transaction() as project:
            project.social_clip_candidates.append(
                SocialClipCandidate(
                    id=clip_id, track_id="reference", start=start, end=end, approved=True
                )
            )
            export_social_clips(project, ws.effective_config(), source, ids=[clip_id])
            ws.save()
    [path] = (_export_dir(world) / "clips").glob(f"*_{clip_id}.wav")
    return f"clips/{path.name}"


def test_editor_cannot_download_a_clip_holding_audio_muted_since(world: AlignedShareWorld) -> None:
    clip = _export_clip(world)
    assert _current(world, clip) is True
    assert _download(world, clip).status_code == 200

    res = world.host("SetTrackMute", {"track_id": "reference", "muted": True})
    assert res.status_code == 200, res.text

    assert _downloadable(world, clip) is False
    _assert_refused(world, clip)
    assert clip not in [f"clips/{name}" for name in _archived_or_none(world)]


def _archived_or_none(world: AlignedShareWorld) -> list[str]:
    return [] if _listed(world)["archive"] is None else _archived(world)


@pytest.mark.parametrize(
    ("command", "payload"),
    [
        ("DeleteSocialClip", {"id": "clip-a"}),
        ("UpdateSocialClip", {"id": "clip-a", "start": 1.0, "end": 4.0}),
        ("AddComment", {"author": "Host", "body": "Tighten this.", "timeline_start": 1.0}),
        ("UpdateSocialClipDetails", {"id": "clip-a", "title": "Cold open"}),
        ("SetTrackMeta", {"track_id": "reference", "label": "Uncle"}),
        ("RenameProject", {"name": "Another name"}),
    ],
    ids=[
        "clip_removed",
        "clip_retimed",
        "comment",
        "clip_retitled",
        "track_renamed",
        "project_renamed",
    ],
)
def test_editor_keeps_a_clip_whose_audio_is_all_still_shared(
    world: AlignedShareWorld, command: str, payload: dict[str, Any]
) -> None:
    clip = _export_clip(world)
    before = _download(world, clip)
    assert before.status_code == 200

    res = world.host(command, payload)
    assert res.status_code == 200, res.text

    after = _download(world, clip)
    assert after.status_code == 200, after.text
    assert after.content == before.content
    assert _downloadable(world, clip) is True


def test_a_cut_refuses_only_the_files_that_hold_the_cut_audio(world: AlignedShareWorld) -> None:
    word = _word(world)
    holding = _export_clip(world, round(word.start - 0.2, 3), round(word.end + 0.2, 3), "holding")
    later = _export_clip(world, word.end + 1.0, word.end + 3.0, "later")
    master = _export_master(world)

    _cut(world)

    _assert_refused(world, holding)
    _assert_refused(world, master)
    assert _download(world, later).status_code == 200
    assert _downloadable(world, later) is True


def test_editor_cannot_download_an_export_of_a_mix_that_missed_the_edit(
    world: AlignedShareWorld,
) -> None:
    _cut(world)

    clip = _export_clip(world)
    master = _export_master(world)

    for name in (clip, master):
        assert _downloadable(world, name) is False
        _assert_refused(world, name)


def test_editor_downloads_a_loudness_variant_until_its_audio_is_cut(
    world: AlignedShareWorld,
) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        premix_path(ws.project).unlink()
        ensure_current_premix(ws.project, ws.effective_config())
        ws.save()
        [name, *_] = PipelineService(ws).export_variant(ExportTarget.PODCAST).file_ids
    assert _download(world, name).status_code == 200

    _cut(world)

    _assert_refused(world, name)


def test_editor_downloads_the_exported_master_until_its_audio_is_cut(
    world: AlignedShareWorld,
) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        premix_path(ws.project).unlink()
        PipelineService(ws).export_audio()
    name = f"{sanitize_export_stem(ws.project.name)}.mp3"
    assert _download(world, name).status_code == 200

    _cut(world)

    _assert_refused(world, name)


def test_editor_cannot_download_a_file_rewritten_after_it_was_recorded(
    world: AlignedShareWorld,
) -> None:
    clip = _export_clip(world)
    path = _export_dir(world) / clip
    path.write_bytes(path.read_bytes() + b"\0\0")

    assert _downloadable(world, clip) is False
    _assert_refused(world, clip)


@pytest.mark.parametrize(
    ("command", "payload"),
    [
        ("EditSelectedRange", {"action": "mute"}),
        (
            "SetTranscriptWordsIgnored",
            {
                "track_id": "reference",
                "start_word_index": UNCLE,
                "end_word_index": UNCLE,
                "ignored": True,
            },
        ),
    ],
    ids=["full_mute", "ignored_word"],
)
def test_muted_words_leave_the_waveform_and_the_audition_image(
    world: AlignedShareWorld, tmp_path: Path, command: str, payload: dict[str, Any]
) -> None:
    word = _word(world)
    start, end = round(word.start + 0.05, 3), round(word.end - 0.05, 3)
    with_tone = _wave_image(world, tmp_path, start, end)
    assert _peak_in_word(world, "viewer") > 5000
    if command == "EditSelectedRange":
        payload = {**payload, "targets": [world.target(UNCLE)]}

    res = world.host(command, payload)
    assert res.status_code == 200, res.text

    assert _peak_in_word(world, "viewer") == 0
    assert _wave_image(world, tmp_path, start, end) < with_tone / 3


def test_pinned_link_published_without_spans_draws_no_waveform(world: AlignedShareWorld) -> None:
    project = load_project(world.path)
    version = project.review.versions[0].id
    _forget(review_artifacts_dir(project) / version, "heard", "drawn")

    entry = wait_for(
        lambda: _built(_get(world, "pinned", "daw/waveform/status"), "track:reference")
    )

    assert entry["status"] == "unavailable", entry


def _forget(snapshot_dir: Path, *keys: str) -> None:
    path = snapshot_dir / "timeline.json"
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    for key in keys:
        snapshot.pop(key, None)
    path.write_text(json.dumps(snapshot), encoding="utf-8")
