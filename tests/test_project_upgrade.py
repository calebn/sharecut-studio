from __future__ import annotations

import json
import shutil
from functools import partial
from pathlib import Path

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.edits.comments import add_comment
from podcast_mcp.models import (
    AnchorBefore,
    EditDecision,
    EditDecisionType,
    load_project,
    save_project,
)
from podcast_mcp.models.project_format import SUPPORTED_PROJECT_VERSION, migrate_document
from podcast_mcp.project import upgrade
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.snapshot_objects import read_snapshot_document, read_snapshot_file
from podcast_mcp.project.store import (
    HistoryMatch,
    ProjectStore,
    WriteGrantKind,
    match_history_to_project,
    read_history_index,
    write_grant,
)
from podcast_mcp.project.transcript_objects import hydrate_section
from podcast_mcp.project.upgrade import upgrade_workspace
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util import workspace_admission
from podcast_mcp.util.coded_error import CodedValueError
from script_loader import load_script

compat = load_script("project_compat", register=True)
ROOT = Path(__file__).resolve().parents[1]
DEVELOPMENT = ROOT / compat.CORPUS / "development"
PROJECT = compat.PROJECT


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def synthetic_old(tmp_path: Path, version: str = "2.0") -> Path:
    source = tmp_path / "old"
    shutil.copytree(DEVELOPMENT, source)
    shutil.rmtree(source / "objects")
    document = json.loads((source / PROJECT).read_text(encoding="utf-8"))
    # An old file holds its words inline; the saved development file holds references.
    document["transcripts"] = load_project(DEVELOPMENT / PROJECT).transcript_data.model_dump(
        mode="json"
    )
    document["version"] = version
    (source / PROJECT).write_text(json.dumps(document, indent=2), encoding="utf-8")
    # Old snapshots are unstamped and hold their words inline too.
    for name in sorted((source / "history" / "snapshots").glob("*.json")):
        snapshot = read_snapshot_file(
            DEVELOPMENT / "history" / "snapshots" / name.name, DEVELOPMENT, name.name
        )
        stored = json.loads(name.read_text(encoding="utf-8"))
        del stored["version"]
        stored["transcripts"] = hydrate_section(
            snapshot.transcripts, snapshot.object_reader()
        ).model_dump(mode="json")
        name.write_text(json.dumps(stored, indent=2), encoding="utf-8")
    return source


def test_the_project_version_is_2_9_everywhere() -> None:
    schema = json.loads((ROOT / "schemas/episode.project.schema.json").read_text(encoding="utf-8"))
    assert SUPPORTED_PROJECT_VERSION == "2.45"
    assert schema["properties"]["version"]["const"] == "2.45"
    fields = schema["$defs"]["TimelineSection"]["properties"]["join_fade_max_ms"]
    assert (fields["minimum"], fields["maximum"]) == (0, 200)
    assert load_project(DEVELOPMENT / PROJECT).version == "2.45"


def test_ordinary_loading_opens_the_old_version_in_memory_and_leaves_the_file(
    tmp_path: Path,
) -> None:
    source = synthetic_old(tmp_path)
    before = (source / PROJECT).read_bytes()
    assert load_project(source / PROJECT).version == "2.45"
    assert (source / PROJECT).read_bytes() == before


def test_ordinary_loading_refuses_a_version_without_a_step_and_says_what_to_do(
    tmp_path: Path,
) -> None:
    source = synthetic_old(tmp_path, "1.0")
    with pytest.raises(CodedValueError, match=r"project format \(1\.0\)") as refusal:
        load_project(source / PROJECT)
    assert refusal.value.code == "project_version_unsupported"
    assert "restore a backup" in str(refusal.value)


def test_the_cli_upgrades_a_2_0_workspace_and_leaves_the_source_alone(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path)
    before = compat.inventory(source)
    output = tmp_path / "new" / "workspace"
    result = CliRunner().invoke(
        app,
        [
            "--no-progress",
            "episode",
            "upgrade",
            "--project",
            str(source / PROJECT),
            "--output",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "project": str(output.resolve() / PROJECT),
        "from_version": "2.0",
        "to_version": "2.45",
    }
    assert compat.inventory(source, ignore_locks=True) == before

    upgraded = load_project(output / PROJECT)
    current = load_project(DEVELOPMENT / PROJECT)
    assert upgraded.version == "2.45"
    assert upgraded.timeline.join_fade_max_ms is None
    assert (
        "join_fade_max_ms"
        not in json.loads((output / PROJECT).read_text(encoding="utf-8"))["timeline"]
    )
    assert upgraded.model_dump(exclude={"meta"}) == current.model_dump(exclude={"meta"})
    assert compat.inventory(output / "raw") == compat.inventory(source / "raw")
    assert (output / "history/index.json").read_bytes() == (
        source / "history/index.json"
    ).read_bytes()
    for name in compat.inventory(source / "history"):
        if name != "index.json":
            assert (
                read_snapshot_file(output / "history" / name, output, name).model_dump()
                == read_snapshot_file(source / "history" / name, source, name).model_dump()
            )
    compat.assert_workspace(output / PROJECT)


def test_the_guard_accepts_the_upgrade_for_an_unsupported_released_fixture(tmp_path: Path) -> None:
    compat.assert_upgrade(synthetic_old(tmp_path))


def test_an_upgrade_rewrites_the_version_and_adds_no_value(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path)
    output = tmp_path / "out"
    upgrade_workspace(source / PROJECT, output)
    written = json.loads((output / PROJECT).read_text(encoding="utf-8"))
    assert written["version"] == "2.45"
    assert "join_fade_max_ms" not in written["timeline"]
    assert json.loads((source / PROJECT).read_text(encoding="utf-8"))["version"] == "2.0"
    assert load_project(output / PROJECT).timeline.join_fade_max_ms is None


def test_the_frozen_v0_1_2_release_upgrades_to_2_7_with_history_and_media_intact(
    tmp_path: Path,
) -> None:
    ledger = {release.id: release for release in compat.read_ledger(ROOT).releases}
    release = ledger["v0-1-2"]
    frozen = tmp_path / "frozen"
    shutil.copytree(release.directory(ROOT), frozen)
    old = json.loads((frozen / PROJECT).read_text(encoding="utf-8"))
    assert old["version"] == "2.0"
    assert "join_fade_max_ms" not in old["timeline"]
    old_history = json.loads((frozen / "history/index.json").read_text(encoding="utf-8"))

    output = tmp_path / "upgraded"
    result = upgrade_workspace(frozen / PROJECT, output)
    assert (result.from_version, result.to_version) == ("2.0", "2.45")

    written = json.loads((output / PROJECT).read_text(encoding="utf-8"))
    assert written["version"] == "2.45"
    assert "join_fade_max_ms" not in written["timeline"]
    assert "retained_bleed_alignments" not in written["editorial"]
    for track in written["timeline"]["tracks"]:
        assert "transcript_gate" not in track
        assert "transcript_gate_scope" not in track
    expected = json.loads(json.dumps(old))
    expected["editorial"].pop("retained_bleed_alignments", None)
    for track in expected["timeline"]["tracks"]:
        track.pop("transcript_gate", None)
        track.pop("transcript_gate_scope", None)
    assert {key: value for key, value in written.items() if key != "version"} == {
        key: value for key, value in expected.items() if key != "version"
    }
    upgraded = load_project(output / PROJECT)
    assert upgraded.timeline.join_fade_max_ms is None
    assert [track.id for track in upgraded.tracks] == ["host", "guest"]
    assert json.loads((output / "history/index.json").read_text(encoding="utf-8")) == old_history
    assert compat.inventory(output / "raw") == compat.inventory(frozen / "raw")
    assert set(compat.inventory(output / "history")) == set(compat.inventory(frozen / "history"))
    compat.assert_workspace(output / PROJECT)
    assert not (release.directory(ROOT) / "artifacts").exists()


def test_the_source_is_read_and_copied_under_the_project_commit_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager

    from podcast_mcp.project import upgrade

    source = synthetic_old(tmp_path)
    events: list[str] = []

    @contextmanager
    def lock(_project):
        events.append("lock")
        yield
        events.append("unlock")

    read, copy = upgrade._read_document, upgrade.shutil.copytree

    def spy_read(path):
        events.append("read")
        return read(path)

    def spy_copy(*args, **kwargs):
        events.append("copy")
        return copy(*args, **kwargs)

    monkeypatch.setattr(upgrade, "project_commit_lock", lock)
    monkeypatch.setattr(upgrade, "_read_document", spy_read)
    monkeypatch.setattr(upgrade.shutil, "copytree", spy_copy)
    upgrade_workspace(source / PROJECT, tmp_path / "out")
    assert events[:2] == ["lock", "read"]
    assert events[-1] == "unlock"
    assert set(events[2:-1]) == {"copy"}
    assert not list((tmp_path / "out").rglob("*.lock"))


def test_an_upgrade_copies_no_export_marker_even_while_an_export_holds_one() -> None:
    from podcast_mcp.project import upgrade

    assert upgrade._skip_lock_files("ws/artifacts", ["render.lock", "tracks"]) == ["render.lock"]
    assert upgrade._skip_lock_files("ws/artifacts/exporting", ["1-a.lock", "2-b.lock"]) == [
        "1-a.lock",
        "2-b.lock",
    ]
    assert upgrade._skip_lock_files("ws/raw/exporting", ["take.lock"]) == []


@pytest.mark.parametrize(
    ("version", "code"),
    [("2.45", "upgrade_not_needed"), ("1.0", "upgrade_unsupported_version")],
)
def test_versions_that_cannot_be_upgraded_publish_nothing(tmp_path: Path, version, code) -> None:
    source = synthetic_old(tmp_path, version)
    output = tmp_path / "out"
    with pytest.raises(CodedValueError) as refusal:
        upgrade_workspace(source / PROJECT, output)
    assert refusal.value.code == code
    assert not output.exists()
    assert [p.name for p in tmp_path.iterdir()] == ["old"]


def test_the_output_must_be_new_and_outside_the_source(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path)
    existing = tmp_path / "exists"
    existing.mkdir()
    for bad in (existing, source / "inside", tmp_path):
        with pytest.raises(CodedValueError) as refusal:
            upgrade_workspace(source / PROJECT, bad)
        assert refusal.value.code == "upgrade_output_invalid"


def test_upgrade_cannot_publish_into_a_closed_destination(tmp_path, monkeypatch):
    source = synthetic_old(tmp_path)
    output = tmp_path / "closed"
    before = compat.inventory(source)
    monkeypatch.setattr(
        upgrade, "creation", partial(workspace_admission.creation, timeout=0), raising=False
    )
    gate = workspace_admission._gate(
        workspace_admission._authority_root(), workspace_admission._location(output), 0
    )
    with gate, pytest.raises(workspace_admission.WorkspaceBusyError):
        upgrade_workspace(source / PROJECT, output)
    assert not output.exists()
    assert not list(tmp_path.glob(".closed.upgrading-*"))
    assert compat.inventory(source, ignore_locks=True) == before


def test_upgrade_keeps_destination_that_appeared_after_staging(tmp_path, monkeypatch):
    source = synthetic_old(tmp_path)
    output = tmp_path / "competing project"
    competing = None
    load = upgrade.load_project

    def load_then_publish(path):
        nonlocal competing
        loaded = load(path)
        competing = ProjectWorkspace.create(output, "Competing project")
        return loaded

    monkeypatch.setattr(upgrade, "load_project", load_then_publish)
    with pytest.raises(CodedValueError) as refusal:
        upgrade_workspace(source / PROJECT, output)
    assert refusal.value.code == "upgrade_output_invalid"
    assert competing is not None
    fresh = ProjectWorkspace.open(output)
    assert fresh.project.name == "Competing project"
    assert fresh.project.workspace_ref == competing.project.workspace_ref


def test_the_source_must_be_a_project_file(tmp_path: Path) -> None:
    (tmp_path / "other.json").write_text("{}", encoding="utf-8")
    with pytest.raises(CodedValueError) as wrong_name:
        upgrade_workspace(tmp_path / "other.json", tmp_path / "out")
    assert wrong_name.value.code == "upgrade_source_invalid"
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / PROJECT).write_text("not json", encoding="utf-8")
    with pytest.raises(CodedValueError) as unreadable:
        upgrade_workspace(broken / PROJECT, tmp_path / "out")
    assert unreadable.value.code == "upgrade_source_invalid"


@pytest.mark.parametrize("version", ["2.46", "3.0"])
def test_upgrading_a_newer_project_says_to_update_the_app(tmp_path: Path, version) -> None:
    source = synthetic_old(tmp_path, version)
    with pytest.raises(CodedValueError, match="Update the app") as refusal:
        upgrade_workspace(source / PROJECT, tmp_path / "new")
    assert refusal.value.code == "upgrade_unsupported_version"
    assert not (tmp_path / "new").exists()


def test_upgrading_a_number_version_does_not_read_as_an_upgradable_2_0(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path, 2.0)
    with pytest.raises(CodedValueError, match="not text") as refusal:
        upgrade_workspace(source / PROJECT, tmp_path / "new")
    assert refusal.value.code == "upgrade_unsupported_version"


def test_a_2_1_project_upgrades_to_2_5_and_a_transcript_records_no_language(
    tmp_path: Path,
) -> None:
    source = synthetic_old(tmp_path, "2.1")
    document = json.loads((source / PROJECT).read_text(encoding="utf-8"))
    document["transcripts"]["per_track"] = [
        {"track_id": "host", "language": "en", "words": [{"text": "hi", "start": 0, "end": 0.5}]}
    ]
    (source / PROJECT).write_text(json.dumps(document, indent=2), encoding="utf-8")
    output = tmp_path / "out"
    result = upgrade_workspace(source / PROJECT, output)
    assert (result.from_version, result.to_version) == ("2.1", "2.45")
    upgraded = load_project(output / PROJECT)
    assert [(t.track_id, t.asr_language, t.words[0].text) for t in upgraded.transcripts] == [
        ("host", None, "hi")
    ]


def test_a_2_2_project_upgrades_to_2_5_and_its_history_entries_have_no_author(
    tmp_path: Path,
) -> None:
    source = synthetic_old(tmp_path, "2.2")
    output = tmp_path / "out"
    result = upgrade_workspace(source / PROJECT, output)
    assert (result.from_version, result.to_version) == ("2.2", "2.45")
    assert json.loads((output / PROJECT).read_text(encoding="utf-8"))["version"] == "2.45"
    index = read_history_index(output / "history" / "index.json")
    assert index is not None
    assert [(e.label, e.author, e.undone_by) for e in index.entries] == [
        ("Development state 0", None, None),
        ("Development state 1", None, None),
        ("Development state 2", None, None),
    ]


def test_the_frozen_v0_1_2_history_opens_through_the_loader_without_authors(
    tmp_path: Path,
) -> None:
    release = {r.id: r for r in compat.read_ledger(ROOT).releases}["v0-1-2"]
    frozen = tmp_path / "frozen"
    shutil.copytree(release.directory(ROOT), frozen)
    project = load_project(frozen / PROJECT)
    assert project.version == "2.45"
    index = read_history_index(frozen / "history" / "index.json")
    assert index is not None
    assert len(index.entries) == 6
    assert {(e.author, e.undone_by) for e in index.entries} == {(None, None)}


def test_a_2_2_project_opens_through_plain_load_at_2_5_with_authorless_history(
    tmp_path: Path,
) -> None:
    source = synthetic_old(tmp_path, "2.2")
    before = (source / PROJECT).read_bytes()
    project = load_project(source / PROJECT)
    assert project.version == "2.45"
    assert (source / PROJECT).read_bytes() == before
    assert [(e.label, e.author, e.undone_by) for e in project.history.entries] == [
        ("Development state 0", None, None),
        ("Development state 1", None, None),
        ("Development state 2", None, None),
    ]


def _frozen_with_a_pending_padded_cut(tmp_path: Path) -> Path:
    release = {r.id: r for r in compat.read_ledger(ROOT).releases}["v0-1-2"]
    frozen = tmp_path / "frozen"
    shutil.copytree(release.directory(ROOT), frozen)
    document = json.loads((frozen / PROJECT).read_text(encoding="utf-8"))
    assert document["version"] == "2.0"
    cut = EditDecision(
        id="um",
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=1.0,
        end=1.3,
        applied=False,
        review_required=False,
        boundary_mode="exact",
        replace_gap_sec=0.2,
        reason="filler:um",
    ).model_dump(mode="json")
    del cut["bound_pad"]
    assert "bound_pad" not in cut
    document["editorial"]["edit_decisions"] = [cut]
    (frozen / PROJECT).write_text(json.dumps(document, indent=2), encoding="utf-8")
    return frozen / PROJECT


def test_a_v0_1_2_pending_padded_cut_opens_unbound_and_is_written_at_the_new_version(
    tmp_path: Path,
) -> None:
    path = _frozen_with_a_pending_padded_cut(tmp_path)
    before = path.read_bytes()

    project = load_project(path)

    assert path.read_bytes() == before
    assert project.version == "2.45"
    (cut,) = project.edit_decisions
    assert (cut.id, cut.replace_gap_sec, cut.bound_pad) == ("um", 0.2, None)
    save_project(project)
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["version"] == "2.45"
    assert written["editorial"]["edit_decisions"][0]["bound_pad"] is None
    assert load_project(path).edit_decisions[0].bound_pad is None


def test_a_v0_1_2_pending_padded_cut_still_applies_and_binds_fresh(tmp_path: Path) -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.cut_application import approve_edits
    from podcast_mcp.edits.pad_binder import bind_pending_pad_picks
    from podcast_mcp.models import CutIntent

    project = load_project(_frozen_with_a_pending_padded_cut(tmp_path))
    defaults = load_defaults()

    bind_pending_pad_picks(project, defaults=defaults)
    applied = approve_edits(
        project, ["um"], defaults=defaults, application_intent=CutIntent.HUMAN_BOUNDARIES
    )

    assert applied == 1
    assert project.edit_decisions == []
    assert project.editorial.edit_log[-1].params["replace_gap_sec"] == 0.2


def test_a_2_5_project_opens_at_2_8_and_accepts_new_auto_edit_inverses(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path, "2.5")
    before = (source / PROJECT).read_bytes()
    project = load_project(source / PROJECT)
    assert project.version == "2.45"
    assert (source / PROJECT).read_bytes() == before
    save_project(project)
    assert json.loads((source / PROJECT).read_text(encoding="utf-8"))["version"] == "2.45"


def test_a_2_6_project_opens_at_2_8_and_accepts_rejoin_split_inverses(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path, "2.6")
    before = (source / PROJECT).read_bytes()
    project = load_project(source / PROJECT)
    assert project.version == "2.45"
    assert (source / PROJECT).read_bytes() == before
    save_project(project)
    assert json.loads((source / PROJECT).read_text(encoding="utf-8"))["version"] == "2.45"


def test_a_2_7_project_opens_at_2_8_and_accepts_pending_op_proposals(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path, "2.7")
    before = (source / PROJECT).read_bytes()
    project = load_project(source / PROJECT)
    assert project.version == "2.45"
    assert (source / PROJECT).read_bytes() == before
    save_project(project)
    assert json.loads((source / PROJECT).read_text(encoding="utf-8"))["version"] == "2.45"


def test_2_8_tracks_and_history_open_with_automatic_extraction_enabled(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path, "2.8")
    path = source / PROJECT
    before = path.read_bytes()
    project = load_project(path)
    assert project.version == "2.45"
    assert all(not track.room_tone_auto_extract_disabled for track in project.tracks)
    assert path.read_bytes() == before
    save_project(project)
    payload = json.loads(path.read_text())
    assert payload["version"] == "2.45"
    assert all("room_tone_auto_extract_disabled" not in t for t in payload["timeline"]["tracks"])


def test_2_9_words_open_at_2_10_without_segment_confidence_bloat(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path, "2.9")
    path = source / PROJECT
    before = path.read_bytes()
    project = load_project(path)
    assert project.version == "2.45"
    assert path.read_bytes() == before
    save_project(project)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == "2.45"


def test_2_10_edits_open_at_2_11_without_triage_metadata_bloat(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path, "2.10")
    path = source / PROJECT
    before = path.read_bytes()
    project = load_project(path)
    assert project.version == "2.45"
    assert all(
        e.triage_rationale is None and e.triage_source is None for e in project.edit_decisions
    )
    assert path.read_bytes() == before
    save_project(project)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == "2.45"
    assert all(
        "triage_rationale" not in e and "triage_source" not in e
        for e in payload["editorial"]["edit_decisions"]
    )
    assert all(
        "triage_rationale" not in r and "triage_source" not in r
        for r in payload["editorial"]["edit_log"]
    )


def test_2_11_projects_open_at_2_12_and_old_anchors_have_no_audio(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path, "2.11")
    path = source / PROJECT
    before = path.read_bytes()
    assert load_project(path).version == "2.45"
    assert path.read_bytes() == before
    old = AnchorBefore.model_validate({"kind": "chapter", "index": 0, "start": -0.6})
    assert (old.track_id, old.source) == (None, None)


def test_2_15_clips_open_at_2_16_with_auto_reduction_enabled_without_bloat(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path, "2.15")
    path = source / PROJECT
    before = path.read_bytes()
    project = load_project(path)
    assert project.version == "2.45"
    assert all(clip.auto_reduction is True for clip in project.clips)
    assert path.read_bytes() == before
    save_project(project)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == "2.45"
    assert all("auto_reduction" not in c for c in payload["timeline"]["clips"])


def test_2_16_projects_open_at_2_17_without_deliver_skip_bloat_and_drop_unknowns(
    tmp_path: Path,
) -> None:
    source = synthetic_old(tmp_path, "2.16")
    path = source / PROJECT
    before = path.read_bytes()
    project = load_project(path)
    assert project.version == "2.45"
    assert project.editorial.deliver_skip == []
    assert path.read_bytes() == before
    save_project(project)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == "2.45"
    assert "deliver_skip" not in payload["editorial"]

    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["editorial"]["deliver_skip"] = ["chapters", "bogus", "chapters", "episode", "feed"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    cleaned = load_project(path)
    assert cleaned.editorial.deliver_skip == ["chapters", "feed"]


def test_2_17_comments_open_at_2_18_without_source_anchor_bloat(tmp_path: Path) -> None:
    source = synthetic_old(tmp_path, "2.17")
    path = source / PROJECT
    before = path.read_bytes()
    project = load_project(path)
    assert project.version == "2.45"
    assert all(
        c.source_anchors == [] and c.anchored_revision is None and c.audio_removed is False
        for c in project.comments
    )
    assert path.read_bytes() == before
    save_project(project)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == "2.45"
    for comment in payload["review"]["comments"]:
        assert "source_anchors" not in comment
        assert "anchored_revision" not in comment
        assert "audio_removed" not in comment


def test_2_19_files_open_at_2_20_without_command_proposals_and_stay_byte_identical(
    tmp_path: Path,
) -> None:
    source = synthetic_old(tmp_path, "2.19")
    path = source / PROJECT
    before = path.read_bytes()
    project = load_project(path)
    assert project.version == "2.45"
    assert all(e.command_proposal is None for e in project.edit_decisions)
    assert path.read_bytes() == before
    save_project(project)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == "2.45"
    assert "command_proposal" not in path.read_text(encoding="utf-8")


DEVELOP_2_23 = ROOT / compat.CORPUS / "released" / "develop-2-23"


def test_a_2_23_project_moves_only_agent_guest_suggest_reasons_to_agent_suggest(
    tmp_path: Path,
) -> None:
    source = tmp_path / "old"
    shutil.copytree(DEVELOP_2_23, source)
    before = json.loads((source / PROJECT).read_text(encoding="utf-8"))
    assert before["version"] == "2.23"
    assert {d["id"]: (d["author"], d["reason"]) for d in before["editorial"]["edit_decisions"]} == {
        "pend0": ("agent:claude-code", "guest:suggest"),
        "pend1": ("share:abc123", "guest:suggest"),
        "pend2": ("agent:claude-code", "nl:manual"),
    }
    project = load_project(source / PROJECT)
    assert project.version == "2.45"
    assert {d.id: d.reason for d in project.edit_decisions} == {
        "pend0": "agent:suggest",
        "pend1": "guest:suggest",
        "pend2": "nl:manual",
    }
    save_project(project)
    written = json.loads((source / PROJECT).read_text(encoding="utf-8"))
    assert written["version"] == "2.45"
    assert "agent_review" not in written["meta"]


@pytest.mark.parametrize(
    ("author", "reason", "expected"),
    [
        ("agent:cursor", "guest:suggest", "agent:suggest"),
        ("agent", "guest:suggest", "agent:suggest"),
        ("agent:cursor", "guest:suggest_split", "guest:suggest_split"),
        ("agent:cursor", None, None),
        ("share:abc", "guest:suggest", "guest:suggest"),
        ("host", "guest:suggest", "guest:suggest"),
        (None, "guest:suggest", "guest:suggest"),
    ],
)
def test_the_2_24_step_reads_the_author_and_the_reason_of_each_decision(
    author: str | None, reason: str | None, expected: str | None
) -> None:
    decision = {"id": "d", "author": author, "reason": reason}
    document = {"version": "2.23", "editorial": {"edit_decisions": [decision]}}
    migrate_document(document, Path("."))
    assert document["version"] == "2.45"
    assert decision["reason"] == expected


@pytest.mark.parametrize(
    "editorial", [None, {}, {"edit_decisions": None}, {"edit_decisions": ["x", 3]}]
)
def test_the_2_24_step_tolerates_a_document_without_decisions(editorial: object) -> None:
    document: dict[str, object] = {"version": "2.23"}
    if editorial is not None:
        document["editorial"] = editorial
    migrate_document(document, Path("."))
    assert document["version"] == "2.45"


def _held_crop(payload: dict[str, object]) -> dict[str, object]:
    return {"command_proposal": {"command_type": "SetCameraFraming", "payload": payload}}


def test_the_2_35_step_puts_a_camera_crop_under_its_aspect() -> None:
    crop = {"aspect": "9:16", "cx": 0.4, "zoom": 1.5}
    cameras = [{"id": "a", "framing_default": dict(crop)}, {"id": "b", "framing_default": None}]
    held = [
        _held_crop({"camera_id": "a", "framing": crop, "clear": False}),
        _held_crop({"camera_id": "a", "framing": None, "clear": True}),
        {"id": "cut", "command_proposal": None},
    ]
    document: dict[str, object] = {
        "version": "2.34",
        "timeline": {"cameras": cameras},
        "editorial": {"edit_decisions": held},
    }
    migrate_document(document, Path("."))
    assert document["version"] == "2.45"
    assert cameras == [{"id": "a", "framing": {"9:16": crop}}, {"id": "b"}]
    # The host can still approve what an agent asked for before the update.
    assert held == [
        _held_crop({"camera_id": "a", "framing": crop}),
        _held_crop({"camera_id": "a", "framing": None, "clear": "9:16"}),
        {"id": "cut", "command_proposal": None},
    ]
    empty: dict[str, object] = {"version": "2.34", "timeline": None}
    migrate_document(empty, Path("."))
    assert empty["version"] == "2.45"


def _with_hosts_only_comments(document: dict, version: str) -> int:
    document["version"] = version
    rows = list(document.get("review", {}).get("comments", []))
    for suggestion in document.get("editorial", {}).get("session_suggestions", []):
        for take in suggestion["takes"]:
            rows += take["comments"]
    for row in rows:
        row["visibility"] = "hosts"
    return len(rows)


@pytest.mark.parametrize("version", ["2.40", "2.41", "2.42"])
def test_hosts_only_comments_open_as_comments_everyone_sees(
    version: str,
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch,
    tmp_path: Path,
) -> None:
    from test_record_landing_pause_trim import _Room
    from test_record_live_comments import _cmd, _comment_payload, _isolate

    _isolate()
    room = _Room(minimal_project, sample_wav, target={"kind": "insert", "at_sec": 0.0})
    room.cmd("Start", 0)
    room.svc.submit(
        _cmd("Comment", payload=_comment_payload("staged", body="staged", ago=500)),
        now_wall_ms=1_500,
    )
    room.cmd("Stop", 2_000)
    room.ack(0, 0, 2.0)
    room.land()
    path = Path(room.ws.path)
    for body in ("first", "second"):
        room.ws.mutate(
            f"before {body}",
            f"after {body}",
            lambda p, body=body: add_comment(p, body=body, timeline_start=0.0, author="p_host"),
        )
    workspace = path.parent
    document = json.loads(path.read_text(encoding="utf-8"))
    assert _with_hosts_only_comments(document, version) == 3
    path.write_text(json.dumps(document), encoding="utf-8")
    stamped = 0
    for name in (workspace / "history" / "snapshots").glob("*.json"):
        snapshot = read_snapshot_document(name)
        stamped += _with_hosts_only_comments(snapshot, version)
        name.write_text(json.dumps(snapshot), encoding="utf-8")
    assert stamped > 0

    opened = load_project(path)
    assert opened.version == "2.45"
    history = read_history_index(workspace / "history" / "index.json")
    assert history is not None
    assert match_history_to_project(opened, history) is HistoryMatch.MATCHES

    upgrade_workspace(path, tmp_path / "copy")
    copied = (tmp_path / "copy" / path.name).read_text(encoding="utf-8")
    assert '"2.45"' in copied and "visibility" not in copied

    ws = ProjectWorkspace.open(path)
    HistoryManager(ProjectStore(path)).apply_undo(ws.project)
    assert [c.body for c in ws.project.comments] == ["first"]
    save_project(ws.project, path)
    saved = path.read_text(encoding="utf-8")
    assert json.loads(saved)["version"] == "2.45"
    assert "visibility" not in saved
