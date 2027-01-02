from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pydantic.fields import FieldInfo
from tests.video_fixtures import (
    apply_layout,
    audio_project,
    big_program,
    camera_source,
    stream_info,
    strip_video,
    sync_row,
    video_project,
)

from podcast_mcp.edits.align_reuse import _audio_revisions
from podcast_mcp.engines.ffmpeg import AudioProbe
from podcast_mcp.engines.stale_audio_streams import stale_stream_files
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Director,
    EpisodeProject,
    FrameBox,
    MediaStorage,
    Program,
    ProgramOutput,
    Shot,
    SourceRecording,
    SyncStep,
    TimelineSection,
    VideoStreamInfo,
    load_project,
    save_project,
)
from podcast_mcp.models import project_format as pf
from podcast_mcp.models.project_format import (
    ProjectVersionNewerError,
    migrate_document,
    timeline_json_dict,
)
from podcast_mcp.models.video import MAX_SYNC_STEPS, MIN_SYNC_CONFIDENCE, Overlay, camera_name
from podcast_mcp.project.invariants import (
    ProjectInvariantError,
    project_invariant_violations,
    validate_project_invariants,
)
from podcast_mcp.project.merge import ProjectMergeConflict, merged_project, project_merge_data
from podcast_mcp.project.object_store import MemoryObjects
from podcast_mcp.project.transcript_objects import take_migrated_objects
from podcast_mcp.project.upgrade import upgrade_workspace
from podcast_mcp.services.document_sync.projection_assembler import dump_project_projection

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schemas/episode.project.schema.json").read_text(encoding="utf-8"))
DEVELOP_2_20 = ROOT / "tests/fixtures/project_compat/released/develop-2-20/episode.sharecut"
VIDEO_KEYS = {"cameras", "program", "video", "storage"}


def _saved(tmp_path: Path, project: EpisodeProject) -> Path:
    project.ensure_dirs()
    return save_project(project)


def _all_keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value) | set().union(*(_all_keys(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(_all_keys(v) for v in value)) if value else set()
    return set()


def _small(tmp_path: Path) -> EpisodeProject:
    return video_project(str(tmp_path), hours=0.75, cams=2)


def test_shot_and_overlay_need_an_end_after_the_start() -> None:
    with pytest.raises(ValidationError):
        Shot(id="s", start=2.0, end=2.0, cam="c")
    with pytest.raises(ValidationError):
        Overlay(id="o", kind="still", start=3.0, end=1.0, ref="raw/x.png")
    with pytest.raises(ValidationError):
        Shot(id="s", start=0.0, end=float("inf"), cam="c")
    with pytest.raises(ValidationError):
        Shot(id="s", start=float("nan"), end=1.0, cam="c")


def _row(**changes: object) -> CameraSync:
    fields: dict[str, object] = {
        "id": "m:l",
        "lead_source_id": "l",
        "offset_sec": 0.5,
        "method": "audio",
        "confidence": 4.0,
    }
    return CameraSync(**{**fields, **changes})


def test_sync_limits_drift_steps_and_confidence() -> None:
    for bad in ({"drift_ppm": 1000.5}, {"confidence": -1.0}, {"offset_sec": float("nan")}):
        with pytest.raises(ValidationError):
            _row(**bad)
    unsorted = [SyncStep(at_sec=5, delta_sec=0.1), SyncStep(at_sec=2, delta_sec=0.1)]
    twice = [SyncStep(at_sec=2, delta_sec=0.1), SyncStep(at_sec=2, delta_sec=0.2)]
    for steps in (unsorted, twice):
        with pytest.raises(ValidationError):
            _row(steps=steps)
    many = [SyncStep(at_sec=i, delta_sec=0.001) for i in range(MAX_SYNC_STEPS + 1)]
    with pytest.raises(ValidationError):
        _row(steps=many)
    assert len(_row(steps=many[:MAX_SYNC_STEPS]).steps) == MAX_SYNC_STEPS


def test_director_and_framing_bounds() -> None:
    with pytest.raises(ValidationError):
        Director(min_shot_sec=13.0)
    with pytest.raises(ValidationError):
        FrameBox(aspect="4:3")
    with pytest.raises(ValidationError):
        FrameBox(aspect="9:16", zoom=0.5)
    with pytest.raises(ValidationError):
        VideoStreamInfo(codec="h264", width=0, height=1080, fps_num=30, duration_sec=1.0)


def test_a_program_output_loads_at_30_fps_omits_it_and_round_trips_a_stored_rate() -> None:
    plain = ProgramOutput.model_validate({"id": "o", "aspect": "16:9"})
    assert (plain.fps_num, plain.fps_den) == (30, 1)
    assert plain.model_dump(mode="json") == {"id": "o", "aspect": "16:9"}
    ntsc = ProgramOutput(id="o", aspect="16:9", fps_num=30000, fps_den=1001)
    dumped = ntsc.model_dump(mode="json")
    assert (dumped["fps_num"], dumped["fps_den"]) == (30000, 1001)
    assert ProgramOutput.model_validate(dumped) == ntsc
    program = Program(outputs=[ntsc])
    assert Program.model_validate(program.model_dump(mode="json")) == program


@pytest.mark.parametrize(
    ("num", "den"),
    [(0, 1), (-30, 1), (30, 0), (30, -1), (240001, 1001), (30, 1002), (241, 1), (240001, 1000)],
)
def test_a_program_output_rejects_an_absurd_frame_rate(num: int, den: int) -> None:
    with pytest.raises(ValidationError):
        ProgramOutput(id="o", aspect="16:9", fps_num=num, fps_den=den)


def test_a_program_output_accepts_the_highest_frame_rate() -> None:
    assert ProgramOutput(id="o", aspect="16:9", fps_num=240, fps_den=1).fps_num == 240


@pytest.mark.parametrize(
    ("confidence", "confirmed", "method", "usable"),
    [
        (MIN_SYNC_CONFIDENCE, False, "audio", True),
        (MIN_SYNC_CONFIDENCE - 0.1, False, "audio", False),
        (0.0, False, "ledger", False),
        (0.5, True, "clap", True),
        (0.0, False, "manual", True),
    ],
)
def test_unsynced_until_confident_confirmed_or_manual(
    confidence: float, confirmed: bool, method: str, usable: bool
) -> None:
    row = CameraSync(
        id="m:l",
        lead_source_id="l",
        offset_sec=0.0,
        method=method,
        confidence=confidence,
        confirmed=confirmed,
    )
    media = CameraMedia(id="m", source_id="m", sync=[row])
    camera = Camera(id="c", label="C", follows_track_id="t", media=[media])
    assert row.usable is usable
    assert row.unsynced is (not usable)
    assert media.unsynced_for("l") is (not usable)
    assert camera.unsynced_for("l") is (not usable)


def test_a_media_without_a_row_for_the_lead_source_is_unsynced() -> None:
    media = CameraMedia(id="m", source_id="m", sync=[sync_row("m", "lead-0", 0.0, 9.0)])
    assert media.sync_for("lead-1") is None
    assert media.unsynced_for("lead-1")
    assert not media.unsynced_for("lead-0")
    assert Camera(id="c", label="C", follows_track_id="t").unsynced_for("lead-0")


def test_a_camera_with_any_unsynced_media_is_unsynced() -> None:
    good = CameraMedia(id="m0", source_id="m0", sync=[sync_row("m0", "lead-0", 0.0, 9.0)])
    weak = CameraMedia(id="m1", source_id="m1", sync=[sync_row("m1", "lead-0", 0.0, 1.0)])
    camera = Camera(id="c", label="C", follows_track_id="t", media=[good, weak])
    assert camera.unsynced_for("lead-0")
    assert not camera.model_copy(update={"media": [good]}).unsynced_for("lead-0")
    assert camera.model_copy(update={"media": [good]}).unsynced_for("lead-1")


def test_defaults_are_left_out_of_the_json() -> None:
    shot = Shot(id="s", start=0.0, end=2.0, cam="c")
    assert shot.model_dump(mode="json") == {"id": "s", "start": 0.0, "end": 2.0, "cam": "c"}
    assert Program().model_dump(mode="json") == {}
    assert Director().model_dump(mode="json") == {}
    pinned = Shot(id="s", start=0.0, end=2.0, cam="c", source="pinned", reviewed=True)
    assert pinned.model_dump(mode="json")["source"] == "pinned"
    assert TimelineSection().model_dump(mode="json").keys() == {"duration_sec", "tracks", "clips"}
    assert SourceRecording(id="a", path="raw/a.wav").model_dump(mode="json").keys() == {
        "id",
        "path",
        "speaker",
        "label",
        "offset_sec",
        "duration_sec",
        "sample_rate",
        "channels",
        "clipping_regions",
        "clipping_truncated",
    }


def test_saving_many_shots_asks_for_a_default_once_per_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    real = FieldInfo.get_default

    def counted(field: FieldInfo, **options: Any) -> Any:
        asked.append(str(field.annotation))
        return real(field, **options)

    monkeypatch.setattr(FieldInfo, "get_default", counted)
    shots = [Shot(id=f"s{i}", start=i, end=i + 1, cam="cam_a") for i in range(200)]

    dumped = Program(shots=shots).model_dump(mode="json")

    assert len(dumped["shots"]) == 200
    assert len(asked) < 200


def test_a_populated_project_saves_and_loads_unchanged(tmp_path: Path) -> None:
    project = _small(tmp_path)
    path = _saved(tmp_path, project)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == "2.44"
    assert len(raw["timeline"]["cameras"]) == 2
    assert raw["timeline"]["program"]["shots"]
    assert any("video" in source for source in raw["sources"])
    loaded = load_project(path)
    assert loaded.timeline.cameras == project.timeline.cameras
    assert loaded.timeline.program == project.timeline.program
    assert [s.video for s in loaded.sources] == [s.video for s in project.sources]
    assert [s.storage for s in loaded.sources] == [s.storage for s in project.sources]


def test_a_2_20_project_saves_as_2_23_differing_only_in_its_version(tmp_path: Path) -> None:
    original = json.loads(DEVELOP_2_20.read_text(encoding="utf-8"))
    assert original["version"] == "2.20"
    project = load_project(DEVELOP_2_20)
    assert project.version == "2.44"
    saved = json.loads(save_project(project, tmp_path / "episode.sharecut").read_text("utf-8"))
    assert not _all_keys(saved) & VIDEO_KEYS
    original["version"] = "2.44"
    original["meta"]["workspace_dir"] = saved["meta"]["workspace_dir"]
    assert saved == original


def test_an_audio_only_source_dumps_the_keys_it_dumped_before() -> None:
    dumped = SourceRecording(id="a", path="raw/a.wav", channels=1).model_dump(mode="json")
    assert not set(dumped) & {"video", "storage"}
    with_video = SourceRecording(
        id="v", path="raw/v.mp4", video=stream_info(2.0), storage=MediaStorage(mode="clone")
    )
    assert {"video", "storage"} <= set(with_video.model_dump(mode="json"))


def test_the_hand_written_schema_accepts_a_populated_project_and_names_every_field(
    tmp_path: Path,
) -> None:
    project = _small(tmp_path)
    project.timeline.program.shots[0].framing = {"9:16": FrameBox(aspect="9:16", cx=0.3)}
    document = json.loads(
        save_project(project, tmp_path / "episode.sharecut").read_text(encoding="utf-8")
    )
    defs0 = SCHEMA["$defs"]
    for name in ("timeline", "sources"):
        sub = {"$ref": f"#/properties/{name}", "properties": SCHEMA["properties"], "$defs": defs0}
        jsonschema.validate(document[name], sub)
    broken = copy.deepcopy(document["timeline"])
    broken["program"]["shots"][0]["c"] = 5
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            broken,
            {"$ref": "#/properties/timeline", "properties": SCHEMA["properties"], "$defs": defs0},
        )
    defs = SCHEMA["$defs"]
    models = {
        "Camera": Camera,
        "CameraMedia": CameraMedia,
        "CameraSync": CameraSync,
        "Director": Director,
        "FrameBox": FrameBox,
        "MediaStorage": MediaStorage,
        "Overlay": Overlay,
        "Program": Program,
        "Shot": Shot,
        "SyncStep": SyncStep,
        "VideoStreamInfo": VideoStreamInfo,
    }
    renamed = {"Shot": {"start": "s", "end": "e", "cam": "c"}}
    for name, model in models.items():
        rename = renamed.get(name, {})
        written = {rename.get(n, n) for n in model.model_fields}
        assert set(defs[name]["properties"]) == written, name
        required = {rename.get(n, n) for n, f in model.model_fields.items() if f.is_required()}
        required -= {"e"} if name == "Shot" else set()
        assert set(defs[name].get("required", [])) == required, name
    assert {"cameras", "program"} <= set(defs["TimelineSection"]["properties"])
    assert {"video", "storage"} <= set(defs["SourceRecording"]["properties"])


def test_the_json_fast_path_matches_model_dump_and_names_every_timeline_field(
    tmp_path: Path,
) -> None:
    populated = _small(tmp_path).timeline
    assert timeline_json_dict(populated) == populated.model_dump(mode="json")
    empty = EpisodeProject.create("e", str(tmp_path)).timeline
    assert timeline_json_dict(empty) == empty.model_dump(mode="json")
    populated.join_fade_max_ms = 30
    assert set(timeline_json_dict(populated)) == set(TimelineSection.model_fields)


def test_the_snapshot_dump_carries_cameras_and_program(tmp_path: Path) -> None:
    project = _small(tmp_path)
    state, _ = pf.snapshot_editable_state(project)
    assert len(state["timeline"]["cameras"]) == 2
    assert len(state["timeline"]["program"]["shots"]) == len(project.timeline.program.shots)
    plain, _ = pf.snapshot_editable_state(strip_video(project))
    assert not _all_keys(plain) & VIDEO_KEYS


def test_the_snapshot_restore_brings_cameras_and_program_back(tmp_path: Path) -> None:
    project = _small(tmp_path)
    snap, blobs = pf.snapshot_editable_state(project)
    other = strip_video(project)
    pf.apply_editable_snapshot(other, snap, MemoryObjects(blobs))
    assert other.timeline.cameras == project.timeline.cameras
    assert other.timeline.program == project.timeline.program
    assert [s.id for s in other.sources] == [s.id for s in project.sources]
    assert [s.video for s in other.sources] == [s.video for s in project.sources]


def _violations(project: EpisodeProject) -> list[str]:
    return project_invariant_violations(project)


def test_a_valid_video_project_has_no_violations(tmp_path: Path) -> None:
    project = _small(tmp_path)
    assert _violations(project) == []
    validate_project_invariants(project)


def test_invariants_name_each_camera_problem(tmp_path: Path) -> None:
    project = _small(tmp_path)
    cameras = project.timeline.cameras
    cameras[1].id = cameras[0].id
    cameras[0].follows_track_id = "nobody"
    cameras[0].media[0].source_id = "missing"
    cameras[0].media[1].source_id = cameras[0].media[2].source_id
    cameras[0].media[3].id = cameras[0].media[4].id
    cameras[0].media[5].sync[0].lead_source_id = "missing"
    cameras[0].media[6].sync.append(cameras[0].media[6].sync[0].model_copy())
    found = " | ".join(_violations(project))
    for text in (
        "duplicate id",
        "unknown followed track",
        "unknown source 'missing'",
        "used twice",
        "duplicate media id",
        "unknown lead source",
        "second row for lead source",
    ):
        assert text in found, text
    with pytest.raises(ProjectInvariantError):
        validate_project_invariants(project)


def test_invariants_refuse_an_empty_id_unsorted_steps_and_a_non_finite_offset(
    tmp_path: Path,
) -> None:
    project = _small(tmp_path)
    cameras = project.timeline.cameras
    cameras[0].id = ""
    sync = cameras[0].media[0].sync[0]
    sync.steps = [SyncStep(at_sec=5, delta_sec=0.1), SyncStep(at_sec=2, delta_sec=0.1)]
    cameras[0].media[1].sync[0].offset_sec = float("inf")
    found = _violations(project)
    assert "timeline.cameras[0].id must be non-empty" in found
    assert any("media[0].sync[0]: steps must be sorted" in line for line in found)
    assert any("media[1].sync[0]: offset must be finite" in line for line in found)


def test_invariants_name_each_program_problem(tmp_path: Path) -> None:
    project = _small(tmp_path)
    shots = project.timeline.program.shots
    shots[0].cam = "ghost"
    shots[1].also = ["ghost-too"]
    shots[2].end = shots[2].start
    shots[3].id = shots[4].id
    shots[6].start = shots[5].start + 0.5
    project.timeline.program.overlays[0].end = project.timeline.program.overlays[0].start - 1
    found = _violations(project)
    joined = " | ".join(found)
    assert "unknown camera 'ghost'" in joined
    assert "unknown camera 'ghost-too'" in joined
    assert "end > start" in joined
    assert "duplicate id" in joined
    assert "overlaps" in joined
    assert any("overlays[0]" in line for line in found)


def test_shots_in_a_project_without_cameras_are_a_violation(tmp_path: Path) -> None:
    project = audio_project(str(tmp_path))
    project.timeline.program = Program(shots=[Shot(id="s", start=0.0, end=1.0, cam="c")])
    assert _violations(project) == ["timeline.program.shots[0] ('s'): unknown camera 'c'"]


def test_a_silent_camera_file_is_an_ordinary_source_for_the_audio_consumers(
    tmp_path: Path,
) -> None:
    project = audio_project(str(tmp_path), leads=1, duration_sec=60.0)
    layout = big_program(hours=0.05, cams=1)
    apply_layout(project, layout)
    project.meta.analysis_reads_first_audio_stream = False
    silent = project.sources[-1]
    assert silent.channels is None
    for source in project.sources:
        path = tmp_path / source.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"placeholder")
    probed: list[Path] = []

    def probe(path: Path) -> AudioProbe | None:
        probed.append(path)
        return None

    assert stale_stream_files(project, probe=probe) == []
    assert any(p.name == f"{silent.id}.mp4" for p in probed)
    revisions = _audio_revisions(project)
    assert revisions is not None
    assert {rel for rel, _ in revisions} >= {s.path for s in project.sources}


def test_a_referenced_camera_file_leaves_the_guest_view_alone(tmp_path: Path) -> None:
    project = _small(tmp_path)
    project.sources[-1].path = "/Volumes/Shoot/private-camera-file.mp4"
    path = _saved(tmp_path, project)
    for audience in ("host", "guest"):
        view = dump_project_projection(path, projection="full", audience=audience)
        text = json.dumps(view)
        assert "private-camera-file" not in text
        assert "Volumes" not in text


def _shot(shot_id: str, start: float, end: float, cam: str = "cam0") -> Shot:
    return Shot(id=shot_id, start=start, end=end, cam=cam)


def _two_shot_base(tmp_path: Path) -> EpisodeProject:
    project = _small(tmp_path)
    project.timeline.program.shots = [_shot("A", 0.0, 10.0), _shot("B", 10.0, 20.0, "cam1")]
    return project


def _edited(base: EpisodeProject, shots: list[Shot]) -> EpisodeProject:
    project = base.model_copy(deep=True)
    project.timeline.program.shots = shots
    return project


def _merged_shots(
    base: EpisodeProject, ours: EpisodeProject, theirs: EpisodeProject
) -> list[tuple[str, float, float]]:
    merged = merged_project(
        project_merge_data(base), project_merge_data(ours), project_merge_data(theirs)
    )
    return [(s.id, s.start, s.end) for s in merged.timeline.program.shots]


def test_the_merge_input_writes_every_shot_end_out(tmp_path: Path) -> None:
    base = _two_shot_base(tmp_path)
    assert "e" not in base.model_dump(mode="json")["timeline"]["program"]["shots"][0]
    assert project_merge_data(base)["timeline"]["program"]["shots"] == [
        {"id": "A", "start": 0.0, "end": 10.0, "cam": "cam0", "also": []},
        {"id": "B", "start": 10.0, "end": 20.0, "cam": "cam1", "also": []},
    ]


def test_two_jobs_that_each_append_a_shot_merge_and_keep_the_shot_between(
    tmp_path: Path,
) -> None:
    base = _two_shot_base(tmp_path)
    shots = base.timeline.program.shots
    ours = _edited(base, [*shots, _shot("C", 20.0, 23.0)])
    theirs = _edited(base, [*shots, _shot("D", 30.0, 33.0)])
    merged = _merged_shots(base, ours, theirs)
    assert ("B", 10.0, 20.0) in merged
    assert sorted(merged) == [
        ("A", 0.0, 10.0),
        ("B", 10.0, 20.0),
        ("C", 20.0, 23.0),
        ("D", 30.0, 33.0),
    ]


def test_a_split_and_a_delete_of_the_next_shot_merge(tmp_path: Path) -> None:
    base = _two_shot_base(tmp_path)
    ours = _edited(
        base, [_shot("A", 0.0, 5.0), _shot("X", 5.0, 10.0), base.timeline.program.shots[1]]
    )
    theirs = _edited(base, [base.timeline.program.shots[0]])
    assert _merged_shots(base, ours, theirs) == [("A", 0.0, 5.0), ("X", 5.0, 10.0)]


def test_a_trim_and_a_delete_of_the_next_shot_merge(tmp_path: Path) -> None:
    base = _two_shot_base(tmp_path)
    ours = _edited(base, [_shot("A", 0.0, 8.0), base.timeline.program.shots[1]])
    theirs = _edited(base, [base.timeline.program.shots[0]])
    assert _merged_shots(base, ours, theirs) == [("A", 0.0, 8.0)]


def test_disjoint_shot_edits_and_a_camera_rename_merge_cleanly(tmp_path: Path) -> None:
    base = _two_shot_base(tmp_path)
    ours = _edited(base, [_shot("A", 0.0, 8.0), base.timeline.program.shots[1]])
    theirs = _edited(base, [base.timeline.program.shots[0], _shot("B", 10.0, 18.0, "cam1")])
    theirs.timeline.cameras[0].label = "Renamed"
    merged = merged_project(
        project_merge_data(base), project_merge_data(ours), project_merge_data(theirs)
    )
    assert [(s.id, s.end) for s in merged.timeline.program.shots] == [("A", 8.0), ("B", 18.0)]
    assert merged.timeline.cameras[0].label == "Renamed"


def test_both_jobs_changing_the_same_shot_end_is_a_merge_conflict(tmp_path: Path) -> None:
    base = _two_shot_base(tmp_path)
    ours = _edited(base, [_shot("A", 0.0, 8.0), base.timeline.program.shots[1]])
    theirs = _edited(base, [_shot("A", 0.0, 9.0), base.timeline.program.shots[1]])
    with pytest.raises(ProjectMergeConflict) as conflict:
        merged_project(
            project_merge_data(base), project_merge_data(ours), project_merge_data(theirs)
        )
    assert conflict.value.paths == ["timeline.program.shots[A].end"]


def test_the_2_21_to_2_22_step_changes_only_the_version() -> None:
    document = json.loads(DEVELOP_2_20.read_text(encoding="utf-8"))
    document["version"] = "2.21"
    before = copy.deepcopy(document)
    assert migrate_document(document) == "2.21"
    take_migrated_objects(document)
    assert document["version"] == "2.44"
    before["version"] = "2.44"
    # The 2.30 step moves the transcripts out of the document; nothing else changes.
    assert {k: v for k, v in document.items() if k != "transcripts"} == {
        k: v for k, v in before.items() if k != "transcripts"
    }
    assert pf.STEPS["2.21"][0] == "2.22"


def test_episode_upgrade_moves_a_2_20_workspace_to_2_23(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "episode.sharecut").write_bytes(DEVELOP_2_20.read_bytes())
    result = upgrade_workspace(source / "episode.sharecut", tmp_path / "out")
    assert (result.from_version, result.to_version) == ("2.20", "2.44")
    written = json.loads((tmp_path / "out" / "episode.sharecut").read_text(encoding="utf-8"))
    assert written["version"] == "2.44"
    assert not _all_keys(written) & VIDEO_KEYS


@pytest.fixture
def previous_build(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pf, "SUPPORTED_PROJECT_VERSION", "2.21")
    monkeypatch.delitem(pf.STEPS, "2.21")


def test_a_2_21_build_refuses_a_2_22_file_as_newer(
    tmp_path: Path, previous_build: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = json.loads(DEVELOP_2_20.read_text(encoding="utf-8"))
    document["version"] = "2.22"
    path = tmp_path / "episode.sharecut"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ProjectVersionNewerError) as refusal:
        load_project(path)
    assert refusal.value.code == "project_version_newer"


def test_a_2_21_build_answers_the_http_open_route_with_project_version_newer(
    tmp_path: Path, previous_build: None
) -> None:
    document = json.loads(DEVELOP_2_20.read_text(encoding="utf-8"))
    document["version"] = "2.22"
    document["meta"]["workspace_dir"] = str(tmp_path)
    (tmp_path / "episode.sharecut").write_text(json.dumps(document), encoding="utf-8")
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    response = client.post("/api/project/open", json={"path": str(tmp_path)})
    assert response.status_code == 400
    assert response.headers["X-Sharecut-Error-Code"] == "project_version_newer"
    assert "Update the app" in response.json()["detail"]
    assert str(tmp_path) not in response.json()["detail"]


def test_camera_names_follow_the_rule_of_the_web_app() -> None:
    """The cases of ``cameraNames.test.ts``."""
    cameras = [
        Camera(id=f"cam{n}", label=label, follows_track_id="host")
        for n, label in enumerate(("Ann", " ", "Ann ", "Wide"), 1)
    ]
    names = [camera_name(camera, cameras) for camera in cameras]
    assert names == ["Ann (camera 1)", "Camera 2", "Ann (camera 3)", "Wide"]


def test_camera_source_builders_are_valid_models() -> None:
    source = camera_source("cam-x", 12.0)
    assert source.video is not None and source.storage is not None
    assert source.channels is None
