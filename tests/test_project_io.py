from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.project.io import (
    RETIRED_PROJECT_FILENAME,
    adopt_retired_entry_file,
    copy_relocated_workspace,
    open_project,
    require_episode_project_file,
    resolve_project_path,
    rewrite_workspace_dir,
)
from podcast_mcp.project.snapshot_objects import read_snapshot_file
from podcast_mcp.project.store import ProjectStore
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.util.host_platform import WINDOWS, using


def test_resolve_project_path_dir(tmp_path):
    ws = tmp_path / "ep"
    ws.mkdir()
    (ws / "episode.sharecut").write_text(
        json.dumps(
            {
                "version": "2.1",
                "meta": {
                    "name": "t",
                    "workspace_dir": str(ws),
                    "created_at": "2026-01-01T00:00:00+00:00",
                },
            }
        ),
        encoding="utf-8",
    )
    assert resolve_project_path(ws).name == "episode.sharecut"


def _names(folder):
    return sorted(child.name for child in folder.iterdir())


def test_resolve_project_path_maps_a_retired_file_to_its_sibling_without_renaming(tmp_path):
    retired = tmp_path / RETIRED_PROJECT_FILENAME
    retired.write_bytes(b"{}")
    assert resolve_project_path(retired) == (tmp_path / "episode.sharecut").resolve()
    assert resolve_project_path(tmp_path) == (tmp_path / "episode.sharecut").resolve()
    assert _names(tmp_path) == [RETIRED_PROJECT_FILENAME]


def test_resolve_project_path_maps_a_missing_retired_file_without_error(tmp_path):
    missing = tmp_path / RETIRED_PROJECT_FILENAME
    assert resolve_project_path(missing) == (tmp_path / "episode.sharecut").resolve()
    assert list(tmp_path.iterdir()) == []


def test_resolve_project_path_returns_any_other_path_unchanged(tmp_path):
    other = tmp_path / "notes.json"
    assert resolve_project_path(other) == other.resolve()


def test_adopt_renames_a_folder_holding_only_the_retired_file(tmp_path, caplog):
    (tmp_path / RETIRED_PROJECT_FILENAME).write_bytes(b'{"version": "2.0"}\n')
    with caplog.at_level(logging.INFO, logger="podcast_mcp.project.io"):
        adopted = adopt_retired_entry_file(tmp_path)
    assert adopted == (tmp_path / "episode.sharecut").resolve()
    assert adopted.read_bytes() == b'{"version": "2.0"}\n'
    assert _names(tmp_path) == ["episode.sharecut"]
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.INFO] == [
        f"renamed {tmp_path.resolve() / RETIRED_PROJECT_FILENAME} to {adopted}"
    ]


def test_adopt_renames_the_retired_file_given_directly(tmp_path):
    retired = tmp_path / RETIRED_PROJECT_FILENAME
    retired.write_bytes(b"{}")
    adopted = adopt_retired_entry_file(retired)
    assert adopted == (tmp_path / "episode.sharecut").resolve()
    assert adopted.read_bytes() == b"{}"
    assert _names(tmp_path) == ["episode.sharecut"]


def test_adopt_is_a_silent_no_op_the_second_time(tmp_path, caplog):
    (tmp_path / RETIRED_PROJECT_FILENAME).write_bytes(b"{}")
    first = adopt_retired_entry_file(tmp_path)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="podcast_mcp.project.io"):
        second = adopt_retired_entry_file(first)
    assert first == second == (tmp_path / "episode.sharecut").resolve()
    assert _names(tmp_path) == ["episode.sharecut"]
    assert caplog.records == []


def test_adopt_leaves_a_folder_without_either_file_alone(tmp_path):
    assert adopt_retired_entry_file(tmp_path) == (tmp_path / "episode.sharecut").resolve()
    assert list(tmp_path.iterdir()) == []


def test_adopt_ignores_a_file_that_is_not_an_entry_path(tmp_path):
    (tmp_path / RETIRED_PROJECT_FILENAME).write_bytes(b"{}")
    other = tmp_path / "notes.json"
    assert adopt_retired_entry_file(other) == other.resolve()
    assert _names(tmp_path) == [RETIRED_PROJECT_FILENAME]


def test_adopt_keeps_the_current_file_and_the_older_retired_file(tmp_path, caplog):
    retired = tmp_path / RETIRED_PROJECT_FILENAME
    retired.write_bytes(b"old")
    current = tmp_path / "episode.sharecut"
    current.write_bytes(b"new")
    os.utime(retired, (1_000, 1_000))
    os.utime(current, (2_000, 2_000))
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.project.io"):
        assert adopt_retired_entry_file(retired) == current.resolve()
    assert retired.read_bytes() == b"old"
    assert current.read_bytes() == b"new"
    assert caplog.records == []


def test_adopt_warns_once_when_the_retired_file_is_newer_than_the_current_one(tmp_path, caplog):
    retired = tmp_path / RETIRED_PROJECT_FILENAME
    retired.write_bytes(b"edited by an older build")
    current = tmp_path / "episode.sharecut"
    current.write_bytes(b"new")
    os.utime(current, (1_000, 1_000))
    os.utime(retired, (2_000, 2_000))
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.project.io"):
        assert adopt_retired_entry_file(tmp_path) == current.resolve()
        assert adopt_retired_entry_file(retired) == current.resolve()
    assert [r.getMessage() for r in caplog.records] == [
        f"{retired.resolve()} is newer than {current.resolve()} and is ignored; "
        "edits saved by an older build are not loaded"
    ]
    assert retired.read_bytes() == b"edited by an older build"
    assert current.read_bytes() == b"new"


def test_adopt_asks_for_a_hand_rename_when_the_rename_fails(tmp_path, monkeypatch):
    (tmp_path / RETIRED_PROJECT_FILENAME).write_bytes(b"{}")

    def refuse(src, dst):
        raise PermissionError("read-only")

    monkeypatch.setattr("podcast_mcp.project.io.os.rename", refuse)
    with pytest.raises(ValueError) as raised:
        adopt_retired_entry_file(tmp_path)
    assert raised.value.code == "project_old_filename"
    assert str(raised.value) == (
        "episode.project.json could not be renamed automatically. "
        "Rename it to episode.sharecut by hand and open it again."
    )
    assert _names(tmp_path) == [RETIRED_PROJECT_FILENAME]


def _sharing_violation(winerror: int) -> PermissionError:
    err = PermissionError(13, "sharing violation")
    err.winerror = winerror  # type: ignore[attr-defined]
    return err


def test_adopt_retries_a_brief_windows_sharing_violation(tmp_path, monkeypatch):
    from podcast_mcp.util.host_platform import WINDOWS, using

    (tmp_path / RETIRED_PROJECT_FILENAME).write_bytes(b"{}")
    real_rename = os.rename
    attempts = []

    def held_open_twice(src, dst):
        attempts.append(dst)
        if len(attempts) <= 2:
            raise _sharing_violation(32 if len(attempts) == 1 else 33)
        real_rename(src, dst)

    monkeypatch.setattr("podcast_mcp.util.atomic_file.time.sleep", lambda _s: None)
    monkeypatch.setattr("podcast_mcp.project.io.os.rename", held_open_twice)
    with using(WINDOWS, real_syscalls=False):
        adopted = adopt_retired_entry_file(tmp_path)
    assert len(attempts) == 3
    assert adopted == (tmp_path / "episode.sharecut").resolve()
    assert _names(tmp_path) == ["episode.sharecut"]


@pytest.mark.parametrize(
    ("winerror", "attempts_expected"),
    [(32, 3), (None, 1), (1224, 1)],
    ids=["held_past_the_deadline", "not_a_windows_error", "other_windows_error"],
)
def test_adopt_asks_for_a_hand_rename_when_windows_keeps_refusing(
    tmp_path, monkeypatch, winerror, attempts_expected
):
    from podcast_mcp.util import atomic_file
    from podcast_mcp.util.host_platform import WINDOWS, using

    (tmp_path / RETIRED_PROJECT_FILENAME).write_bytes(b"{}")
    attempts = []
    clock = iter([0.0, 0.0, 1.0, 3.0])

    def refuse(src, dst):
        attempts.append(dst)
        raise _sharing_violation(winerror)

    fake_time = SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _s: None)
    monkeypatch.setattr(atomic_file, "time", fake_time)
    monkeypatch.setattr("podcast_mcp.project.io.os.rename", refuse)
    with using(WINDOWS, real_syscalls=False), pytest.raises(ValueError) as raised:
        adopt_retired_entry_file(tmp_path)
    assert raised.value.code == "project_old_filename"
    assert len(attempts) == attempts_expected
    assert _names(tmp_path) == [RETIRED_PROJECT_FILENAME]


@pytest.mark.parametrize("lost", [FileNotFoundError, FileExistsError])
def test_adopt_treats_losing_the_rename_race_as_success(tmp_path, monkeypatch, lost):
    (tmp_path / RETIRED_PROJECT_FILENAME).write_bytes(b"{}")

    def another_process_wins(src, dst):
        (tmp_path / "episode.sharecut").write_bytes(b"{}")
        (tmp_path / RETIRED_PROJECT_FILENAME).unlink()
        raise lost(src)

    monkeypatch.setattr("podcast_mcp.project.io.os.rename", another_process_wins)
    assert adopt_retired_entry_file(tmp_path) == (tmp_path / "episode.sharecut").resolve()


def test_workspace_open_adopts_the_retired_file_given_as_a_folder_or_a_file(minimal_project):
    retired = minimal_project.rename(minimal_project.with_name(RETIRED_PROJECT_FILENAME))
    ws = ProjectWorkspace.open(retired.parent)
    assert ws.path == minimal_project.resolve()
    assert minimal_project.is_file()
    assert not retired.exists()


def test_copy_relocated_workspace_adopts_the_source_and_copies_the_new_name(
    minimal_project, tmp_path
):
    retired = minimal_project.rename(minimal_project.with_name(RETIRED_PROJECT_FILENAME))
    dest = tmp_path / "copy"
    copy_relocated_workspace(retired, dest)
    assert minimal_project.is_file()
    assert not retired.exists()
    assert (dest / "episode.sharecut").is_file()
    assert not (dest / RETIRED_PROJECT_FILENAME).exists()


def test_workspace_create_works_beside_a_retired_file(tmp_path):
    (tmp_path / RETIRED_PROJECT_FILENAME).write_text("{}", encoding="utf-8")
    ws = ProjectWorkspace.create(tmp_path, name="fresh")
    assert ws.path == (tmp_path / "episode.sharecut").resolve()
    assert ws.project.name == "fresh"


def test_open_and_persist_roundtrip(minimal_project):
    path, proj = open_project(minimal_project)
    proj.name = "renamed"
    ProjectStore(path).commit(proj)
    _, loaded = open_project(path)
    assert loaded.name == "renamed"


def test_workspace_reload_skips_unchanged_file_and_reads_external_write(
    minimal_project, monkeypatch
):
    ws = ProjectWorkspace.open(minimal_project)
    original_load = ws._store.load
    loads = 0

    def counted_load():
        nonlocal loads
        loads += 1
        return original_load()

    monkeypatch.setattr(ws._store, "load", counted_load)
    original = ws.project
    assert ws.reload() is original
    assert loads == 0

    external = ProjectStore(minimal_project).load()
    external.name = "external update"
    ProjectStore(minimal_project).commit(external)
    assert ws.reload().name == "external update"
    assert loads == 1
    assert ws.reload() is ws.project
    assert loads == 1

    ws.project.name = "workspace update"
    ws.save()
    # save() records the exact committed revision (writers are locked out), so no re-read.
    assert ws.reload().name == "workspace update"
    assert loads == 1

    ws.mutate("before rename", "after rename", lambda project: setattr(project, "name", "mutated"))
    assert ws.reload().name == "mutated"
    assert loads == 1

    external = ProjectStore(minimal_project).load()
    external.name = "later external"
    ProjectStore(minimal_project).commit(external)
    assert ws.reload().name == "later external"
    assert loads == 2


def test_workspace_mutation_records_its_own_revision_and_sees_later_writers(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.mutate("before rename", "after rename", lambda project: setattr(project, "name", "first"))
    assert ws.reload().name == "first"

    external = ProjectStore(minimal_project).load()
    external.name = "later writer"
    ProjectStore(minimal_project).commit(external)
    assert ws.reload().name == "later writer"


def test_a_failed_save_doesnt_leave_its_change_for_the_next_reload(minimal_project, monkeypatch):
    import podcast_mcp.services.app.workspace as workspace_module

    ws = ProjectWorkspace.open(minimal_project)
    saved_name = ws.project.name

    def change_then_fail(path, project, *args, **kwargs):
        project.name = "never saved"
        raise OSError("disk full")

    monkeypatch.setattr(workspace_module, "run_mutation", change_then_fail)
    with pytest.raises(OSError, match="disk full"):
        ws.mutate("before", "after", lambda project: None)
    assert ws.project.name == "never saved"
    assert ws.reload().name == saved_name


def test_require_episode_project_file_basename(tmp_path):
    junk = tmp_path / "other.json"
    junk.write_text("{}", encoding="utf-8")
    try:
        require_episode_project_file(junk)
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "episode.sharecut" in str(exc)


def test_require_episode_project_file_codes_a_missing_folder(tmp_path):
    with pytest.raises(ValueError, match=r"expected episode\.sharecut, got 'nope'") as raised:
        require_episode_project_file(tmp_path / "nope")
    assert raised.value.code == "project_folder_missing"
    assert str(tmp_path) not in str(raised.value)


def test_require_episode_project_file_codes_a_path_that_is_a_file(tmp_path):
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    with pytest.raises(ValueError, match=r"expected episode\.sharecut, got 'clip\.wav'") as raised:
        require_episode_project_file(clip)
    assert raised.value.code == "project_not_a_folder"


def test_require_episode_project_file_codes_another_version_of_the_episode(tmp_path):
    other = tmp_path / "episode (Ana's conflicted copy).sharecut"
    other.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="expected episode") as alone:
        require_episode_project_file(other)
    assert alone.value.code == "project_not_a_folder"
    (tmp_path / "episode.sharecut").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="expected episode") as raised:
        require_episode_project_file(other)
    assert raised.value.code == "project_other_version"
    same = tmp_path / "Episode.sharecut"  # as a disk that ignores letter case can name it
    same.hardlink_to(tmp_path / "episode.sharecut")
    with pytest.raises(ValueError, match="expected episode") as itself:
        require_episode_project_file(same)
    assert itself.value.code == "project_not_a_folder"


def test_require_episode_project_file_renames_the_retired_name(tmp_path):
    retired = tmp_path / RETIRED_PROJECT_FILENAME
    retired.write_text("{}", encoding="utf-8")
    assert require_episode_project_file(retired) == (tmp_path / "episode.sharecut").resolve()
    assert not retired.exists()


def test_require_episode_project_file_dir(tmp_path):
    target = tmp_path / "episode.sharecut"
    target.write_text("{}", encoding="utf-8")
    assert require_episode_project_file(tmp_path) == target.resolve()


def test_require_episode_project_file_empty_dir(tmp_path):
    try:
        require_episode_project_file(tmp_path)
        raise AssertionError("expected FileNotFoundError")
    except FileNotFoundError as exc:
        assert "episode.sharecut" in str(exc)
        assert str(tmp_path.resolve()) in str(exc)


def test_require_episode_project_file_missing(tmp_path):
    try:
        require_episode_project_file(tmp_path / "episode.sharecut")
        raise AssertionError("expected FileNotFoundError")
    except FileNotFoundError:
        pass


def test_copy_relocated_workspace_rewrites_dir_and_rejects_source(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "episode.sharecut").write_text(
        json.dumps(
            {
                "version": "2.1",
                "meta": {
                    "name": "t",
                    "workspace_dir": str(src),
                    "created_at": "2026-01-01T00:00:00+00:00",
                },
            }
        ),
        encoding="utf-8",
    )
    (src / "keep.txt").write_text("ok", encoding="utf-8")
    (src / "episode [conflict].sharecut").write_text("{}", encoding="utf-8")
    (src / "old").mkdir()
    (src / "old" / "episode [conflict].sharecut").write_text("{}", encoding="utf-8")
    dest = tmp_path / "dest"
    copied = copy_relocated_workspace(src, dest)
    assert copied == dest / "episode.sharecut"
    assert [path.name for path in dest.glob("*.sharecut")] == ["episode.sharecut"]
    assert (dest / "old" / "episode [conflict].sharecut").is_file()
    data = json.loads(copied.read_text(encoding="utf-8"))
    assert data["meta"]["workspace_dir"] == str(dest.resolve())
    assert (dest / "keep.txt").read_text(encoding="utf-8") == "ok"
    rewrite_workspace_dir(copied)
    try:
        copy_relocated_workspace(src, src)
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "source project" in str(exc)
    try:
        copy_relocated_workspace(src, src / "nested")
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "inside the source" in str(exc)
    try:
        copy_relocated_workspace(src, dest)
        raise AssertionError("expected FileExistsError")
    except FileExistsError:
        pass


def test_rewrite_workspace_dir_rejects_non_object(tmp_path):
    path = tmp_path / "episode.sharecut"
    path.write_text("[1]", encoding="utf-8")
    try:
        rewrite_workspace_dir(path)
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "JSON object" in str(exc)


def _rich_serialization_project(tmp_path: Path) -> EpisodeProject:
    from podcast_mcp.models.clip_timing import ClipTiming, QuietSpan, TimingStep
    from podcast_mcp.models.timeline import (
        Clip,
        ClipBleedRestore,
        ClipJoinMode,
        ClipMuteRegion,
        FadeCurve,
        MediaAsset,
        SegmentRef,
        SourceSpan,
        Track,
    )
    from podcast_mcp.models.transcript import (
        ArchivedTranscriptWord,
        CombinedTranscript,
        CombinedUtterance,
        Transcript,
        TranscriptWord,
    )

    project = EpisodeProject.create("Café — 日本語 🎙️", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="Host Café",
            speaker="Host Café",
            media=MediaAsset(path="raw/host.wav", duration_sec=60.0),
        )
    ]
    explicit_empty = Clip.model_validate(
        {
            "id": "c_explicit_empty",
            "track_id": "host",
            "source_start": 5.0,
            "source_end": 10.0,
            "timeline_start": 5.0,
            "bleed_restore": None,
        }
    )
    non_default = Clip(
        id="c_full",
        track_id="host",
        source_start=10.0,
        source_end=20.0,
        timeline_start=10.0,
        fade_in_ms=15,
        fade_out_ms=25,
        fade_in_curve=FadeCurve.EQUAL_POWER,
        fade_out_curve=FadeCurve.S,
        gain_db=-3.5,
        join_in_mode=ClipJoinMode.CROSSFADE,
        mute_regions=[ClipMuteRegion(start_s=11.0, end_s=11.5, gain_db=-12.0)],
        bleed_restore=ClipBleedRestore(
            source_sha256="b" * 64, regions=[SourceSpan(start_s=12.0, end_s=12.5)]
        ),
        timing=ClipTiming(
            steps=[
                TimingStep(
                    at=15.0,
                    delta_sec=-0.25,
                    quiet=QuietSpan(start_s=14.8, end_s=15.5),
                )
            ]
        ),
        segment_ref=SegmentRef(segment_id="intro", version=2, content_sha256="c" * 64),
    )
    project.clips = [
        Clip(id="c_default", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        explicit_empty,
        non_default,
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            language="en",
            asr_language="en",
            vocabulary_revision="v1",
            audio_sha256="a" * 64,
            audio_size=1024,
            audio_mtime_ns=123456789,
            words=[
                TranscriptWord(
                    text='café\n"quoted"\\日本語 🎙️',
                    start=0.0,
                    end=0.5,
                    confidence=0.91,
                    trimmed_from=(0.0, 0.6),
                ),
                TranscriptWord(text="world", start=0.6, end=1.0, suppressed=True),
            ],
            archived_words=[
                ArchivedTranscriptWord(
                    ordinal=1,
                    word=TranscriptWord(text="archived", start=0.5, end=0.6),
                )
            ],
        )
    ]
    project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host Café",
                start=0.0,
                end=1.0,
                text="café world 🎙️",
            )
        ]
    )
    return project


def _assert_saved_matches_pydantic(project: EpisodeProject, out: Path) -> dict[str, object]:
    """The file is compact, holds every section a model dump holds, and loads to the same words."""
    save_project(project, out)
    actual = out.read_bytes()
    assert b"\n" not in actual
    saved = json.loads(actual)
    portable = project.model_copy(
        update={"meta": project.meta.model_copy(update={"workspace_dir": "."})}
    )
    expected = json.loads(portable.model_dump_json(by_alias=True))
    assert {k: v for k, v in saved.items() if k != "transcripts"} == {
        k: v for k, v in expected.items() if k != "transcripts"
    }
    assert '"words"' not in json.dumps(saved["transcripts"])
    loaded = load_project(out)
    assert loaded.transcript_data.model_dump(mode="json") == project.transcript_data.model_dump(
        mode="json"
    )
    return loaded.model_dump(mode="json", by_alias=True)


def test_save_project_matches_pydantic_model_dump_json_bit_for_bit(tmp_path):
    project = _rich_serialization_project(tmp_path)
    for join_fade_max_ms in (None, 40):
        project.timeline.join_fade_max_ms = join_fade_max_ms
        out = tmp_path / "episode.sharecut"
        _assert_saved_matches_pydantic(project, out)
        first = out.read_bytes()
        # A second warm save reuses the memoized words and writes the same bytes.
        save_project(project, out)
        assert out.read_bytes() == first


def test_clip_and_timeline_fast_json_cover_all_model_fields():
    from podcast_mcp.models.timeline import Clip, TimelineSection

    assert set(Clip.model_fields) == {
        "id",
        "track_id",
        "source_start",
        "source_end",
        "timeline_start",
        "source_id",
        "fade_in_ms",
        "fade_out_ms",
        "fade_in_curve",
        "fade_out_curve",
        "gain_db",
        "join_in_mode",
        "mute_regions",
        "auto_reduction",
        "bleed_restore",
        "timing",
        "segment_ref",
    }
    assert set(TimelineSection.model_fields) == {
        "duration_sec",
        "tracks",
        "clips",
        "cameras",
        "program",
        "join_fade_max_ms",
    }


def test_transcript_serialization_cache_invalidates_on_word_scalar_and_archive_edits(tmp_path):
    from podcast_mcp.models.transcript import ArchivedTranscriptWord, Transcript, TranscriptWord

    project = _rich_serialization_project(tmp_path)
    out = tmp_path / "episode.sharecut"

    def assert_matches_pydantic() -> dict[str, object]:
        return _assert_saved_matches_pydantic(project, out)

    assert_matches_pydantic()
    tr = project.transcripts[0]

    # Scalar metadata mutations invalidate cached bytes immediately.
    tr.language = "fr"
    assert assert_matches_pydantic()["transcripts"]["per_track"][0]["language"] == "fr"
    tr.vocabulary_revision = "v2"
    assert assert_matches_pydantic()["transcripts"]["per_track"][0]["vocabulary_revision"] == "v2"
    tr.audio_sha256 = "f" * 64
    tr.audio_size = 2048
    tr.audio_mtime_ns = 999999
    tr.user_edited = True
    assert assert_matches_pydantic()["transcripts"]["per_track"][0]["audio_sha256"] == "f" * 64

    # Word attribute and list mutations invalidate cached bytes immediately.
    tr.words[0].text = "updated café"
    assert (
        assert_matches_pydantic()["transcripts"]["per_track"][0]["words"][0]["text"]
        == "updated café"
    )
    tr.words.append(TranscriptWord(text="extra", start=1.1, end=1.4))
    assert len(assert_matches_pydantic()["transcripts"]["per_track"][0]["words"]) == 3

    # Archived word list and ordinal/word mutations invalidate cached bytes immediately.
    tr.archived_words[0].ordinal = 7
    assert (
        assert_matches_pydantic()["transcripts"]["per_track"][0]["archived_words"][0]["ordinal"]
        == 7
    )
    tr.archived_words[0].word.text = "archived-updated"
    assert (
        assert_matches_pydantic()["transcripts"]["per_track"][0]["archived_words"][0]["word"][
            "text"
        ]
        == "archived-updated"
    )
    tr.archived_words.append(
        ArchivedTranscriptWord(ordinal=8, word=TranscriptWord(text="more", start=2.0, end=2.2))
    )
    assert len(assert_matches_pydantic()["transcripts"]["per_track"][0]["archived_words"]) == 2

    # Shallow copy sharing TranscriptWords with changed scalar metadata never returns stale bytes.
    copied = tr.model_copy(update={"language": "de"})
    project.transcripts = [copied]
    assert assert_matches_pydantic()["transcripts"]["per_track"][0]["language"] == "de"

    # Untracked plain list constructed via model_construct bypasses cache safely.
    untracked = Transcript.model_construct(
        track_id="host",
        language="es",
        words=[TranscriptWord(text="uno", start=0.0, end=0.5)],
        archived_words=[],
    )
    project.transcripts = [untracked]
    assert assert_matches_pydantic()["transcripts"]["per_track"][0]["words"][0]["text"] == "uno"
    untracked.words[0].text = "dos"
    assert assert_matches_pydantic()["transcripts"]["per_track"][0]["words"][0]["text"] == "dos"


def test_combined_serialization_cache_invalidates_on_utterance_and_list_edits(tmp_path):
    from podcast_mcp.models.transcript import CombinedTranscript, CombinedUtterance

    project = _rich_serialization_project(tmp_path)
    out = tmp_path / "episode.sharecut"

    def assert_matches_pydantic() -> dict[str, object]:
        return _assert_saved_matches_pydantic(project, out)

    assert_matches_pydantic()
    combined = project.combined_transcript
    assert combined is not None

    # Utterance field mutations invalidate cached bytes immediately.
    combined.utterances[0].text = "updated café utterance"
    assert (
        assert_matches_pydantic()["transcripts"]["combined"]["utterances"][0]["text"]
        == "updated café utterance"
    )
    combined.utterances[0].start = 0.25
    assert assert_matches_pydantic()["transcripts"]["combined"]["utterances"][0]["start"] == 0.25

    # List mutations invalidate cached bytes immediately.
    combined.utterances.append(
        CombinedUtterance(track_id="host", speaker="Host Café", start=1.5, end=2.0, text="next")
    )
    assert len(assert_matches_pydantic()["transcripts"]["combined"]["utterances"]) == 2

    combined.utterances = [
        CombinedUtterance(track_id="host", speaker="Host", start=0.0, end=0.5, text="replaced")
    ]
    assert (
        assert_matches_pydantic()["transcripts"]["combined"]["utterances"][0]["text"] == "replaced"
    )

    # Untracked plain list constructed via model_construct bypasses cache safely.
    untracked = CombinedTranscript.model_construct(
        utterances=[
            CombinedUtterance(track_id="host", speaker="Host", start=0.0, end=0.5, text="uno")
        ]
    )
    project.combined_transcript = untracked
    assert assert_matches_pydantic()["transcripts"]["combined"]["utterances"][0]["text"] == "uno"
    untracked.utterances[0].text = "dos"
    assert assert_matches_pydantic()["transcripts"]["combined"]["utterances"][0]["text"] == "dos"


@pytest.mark.parametrize("reader", ["project", "snapshot", "scratch"])
def test_a_project_file_being_replaced_on_windows_is_read_a_moment_later(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    ws.history().record(ws.project, "start")
    snapshot = next((minimal_project.parent / "history" / "snapshots").glob("*.json"))
    held = snapshot if reader == "snapshot" else minimal_project
    read = {
        "project": lambda: load_project(held),
        "snapshot": lambda: read_snapshot_file(held, minimal_project.parent, held.name),
        "scratch": lambda: rewrite_workspace_dir(held),
    }[reader]
    method = "read_bytes" if reader == "snapshot" else "read_text"
    real_read = getattr(Path, method)
    refusals = [PermissionError(13, "Permission denied", str(held))] * 3

    def held_read(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == held and refusals:
            raise refusals.pop()
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, held_read)
    monkeypatch.setattr("podcast_mcp.util.atomic_file.time.sleep", lambda _s: None)
    with using(WINDOWS, real_syscalls=False):
        read()
    assert refusals == []


def test_parse_project_skips_transcripts_revalidation_with_exact_parity(tmp_path: Path) -> None:
    from podcast_mcp.models.episode import ProjectUnreadableError, _parse_project
    from podcast_mcp.models.transcript import TranscriptsSection

    rich = _rich_serialization_project(tmp_path)
    out = tmp_path / "episode.sharecut"
    save_project(rich, out)
    text = out.read_text(encoding="utf-8")

    parsed = _parse_project(out, text)
    raw = json.loads(text)
    from podcast_mcp.project.transcript_objects import hydrate_document

    hydrate_document(raw, out.parent)
    hydrated_ts = raw["transcripts"]
    assert isinstance(hydrated_ts, TranscriptsSection)
    baseline = EpisodeProject.model_validate(raw)
    baseline.meta.workspace_dir = str(out.parent.resolve())

    assert parsed == baseline
    assert parsed.model_fields_set == baseline.model_fields_set
    assert parsed.model_dump(by_alias=True) == baseline.model_dump(by_alias=True)
    assert "transcript_data" in parsed.model_fields_set

    # Absent transcripts keeps transcript_data unset in model_fields_set.
    no_ts_raw = json.loads(text)
    no_ts_raw.pop("transcripts", None)
    parsed_no_ts = _parse_project(out, json.dumps(no_ts_raw))
    assert "transcript_data" not in parsed_no_ts.model_fields_set

    # Corrupt transcripts still fails cleanly with ProjectUnreadableError.
    bad_ts_raw = json.loads(text)
    bad_ts_raw["transcripts"] = {"per_track": "not-a-list"}
    with pytest.raises(ProjectUnreadableError):
        _parse_project(out, json.dumps(bad_ts_raw))
