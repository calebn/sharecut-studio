from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from podcast_mcp.models import EpisodeProject, Track, TrackRole, load_project, save_project
from podcast_mcp.models.episode_setup import SignOff
from podcast_mcp.util.coded_error import CodedValueError


def test_v2_round_trip(tmp_path: Path):
    project = EpisodeProject.create("roundtrip", str(tmp_path))
    project.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    path = save_project(project)
    loaded = load_project(path)
    assert loaded.version == "2.45"
    assert loaded.meta.name == "roundtrip"
    assert loaded.tracks[0].id == "host"


def test_rejects_v1_project_file(tmp_path: Path):
    v1_path = tmp_path / "episode.sharecut"
    v1_path.write_text(
        json.dumps(
            {
                "version": "1.0",
                "name": "legacy",
                "workspace_dir": str(tmp_path),
                "tracks": [],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(CodedValueError, match=r"can't open") as refusal:
        load_project(v1_path)
    assert refusal.value.code == "project_version_unsupported"


def test_track_room_tone_round_trip(tmp_path: Path):
    from podcast_mcp.models import MediaAsset

    project = EpisodeProject.create("room-tone", str(tmp_path))
    project.timeline.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            room_tone=MediaAsset(
                path="raw/room-tone/p_host.wav",
                duration_sec=3.0,
                sample_rate=48000,
                channels=1,
            ),
        )
    )
    path = save_project(project)
    loaded = load_project(path)
    bed = loaded.tracks[0].room_tone
    assert bed is not None
    assert bed.path == "raw/room-tone/p_host.wav"
    assert bed.duration_sec == 3.0


V20 = Path(__file__).parent / "fixtures" / "project_compat" / "format_2_0" / "episode.sharecut"


def test_a_2_0_document_opens_in_memory_and_is_written_as_2_1_only_by_a_save(tmp_path: Path):
    shutil.copy(V20, tmp_path / "episode.sharecut")
    path = tmp_path / "episode.sharecut"
    before = path.read_bytes()
    project = load_project(path)
    assert project.version == "2.45"
    assert project.timeline.join_fade_max_ms is None
    assert path.read_bytes() == before
    assert json.loads(before)["version"] == "2.0"
    save_project(project)
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == "2.45"


@pytest.mark.parametrize(
    ("version", "code", "advice"),
    [
        ("3.0", "project_version_newer", "Update the app"),
        ("2.46", "project_version_newer", "Update the app"),
        ("1.0", "project_version_unsupported", "restore a backup"),
        ("two", "project_version_unsupported", "restore a backup"),
        (None, "project_version_unsupported", "restore a backup"),
        (["2.0"], "project_version_unsupported", "restore a backup"),
    ],
)
def test_a_newer_or_unknown_version_is_a_coded_refusal_with_a_fix(
    tmp_path: Path, version, code, advice
):
    document = json.loads(V20.read_text(encoding="utf-8"))
    document["version"] = version
    path = tmp_path / "episode.sharecut"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(CodedValueError) as refusal:
        load_project(path)
    assert refusal.value.code == code
    assert advice in str(refusal.value)
    assert str(tmp_path) not in str(refusal.value)


@pytest.mark.parametrize("code", ["project_version_newer", "project_version_unsupported"])
def test_version_refusals_have_plain_guest_copy(code: str):
    from podcast_mcp.util.coded_error import GENERIC_GUEST_MESSAGE, guest_message_for_code

    message = guest_message_for_code(code)
    assert message != GENERIC_GUEST_MESSAGE
    assert "/" not in message


def _open_with_version(tmp_path: Path, version):
    document = json.loads(V20.read_text(encoding="utf-8"))
    document["version"] = version
    path = tmp_path / "episode.sharecut"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_a_huge_digit_version_is_a_coded_newer_refusal_not_an_int_error(tmp_path: Path):
    path = _open_with_version(tmp_path, "9" * 5000)
    with pytest.raises(CodedValueError) as refusal:
        load_project(path)
    assert refusal.value.code == "project_version_newer"
    assert "Update the app" in str(refusal.value)


def test_a_long_newer_version_keeps_the_message_short_and_the_hint(tmp_path: Path):
    path = _open_with_version(tmp_path, "9" * 300)
    with pytest.raises(CodedValueError) as refusal:
        load_project(path)
    assert len(str(refusal.value)) < 200
    assert str(refusal.value).endswith("Update the app, then open it again.")


@pytest.mark.parametrize(("version", "named"), [(2.0, "2.0"), (2, "2"), (None, "no version")])
def test_a_non_text_version_is_named_in_the_refusal(tmp_path: Path, version, named):
    path = _open_with_version(tmp_path, version)
    with pytest.raises(CodedValueError) as refusal:
        load_project(path)
    assert refusal.value.code == "project_version_unsupported"
    assert named in str(refusal.value)


def test_agent_review_defaults_to_off_and_is_left_out_of_the_file(tmp_path: Path):
    project = EpisodeProject.create("review-default", str(tmp_path))
    assert project.meta.agent_review == "off"
    path = save_project(project)
    assert "agent_review" not in json.loads(path.read_text(encoding="utf-8"))["meta"]
    assert load_project(path).meta.agent_review == "off"


def test_agent_review_required_round_trips(tmp_path: Path):
    project = EpisodeProject.create("review-required", str(tmp_path))
    project.meta.agent_review = "required"
    path = save_project(project)
    assert json.loads(path.read_text(encoding="utf-8"))["meta"]["agent_review"] == "required"
    assert load_project(path).meta.agent_review == "required"


def test_agent_review_with_an_unknown_value_is_refused_not_read_as_off(tmp_path: Path):
    path = save_project(EpisodeProject.create("review-bad", str(tmp_path)))
    document = json.loads(path.read_text(encoding="utf-8"))
    document["meta"]["agent_review"] = "maybe"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="agent_review"):
        load_project(path)


@pytest.mark.parametrize("model", [EpisodeProject, SignOff])
def test_the_saved_shape_of_a_model_names_its_fields(model: type[EpisodeProject | SignOff]):
    """The shape lock reads this schema, so a bare object would hide a saved field."""
    schema = model.model_json_schema(mode="serialization")

    saved = {field.serialization_alias or name for name, field in model.model_fields.items()}
    assert saved <= set(schema.get("properties", {}))
