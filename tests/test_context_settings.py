"""The transcript settings the app keeps in the project, over the episode's YAML."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from podcast_mcp.edits.verdict_cache import _disk_stamps
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.models.episode_setup import (
    ContextLeaf,
    SignOff,
    take_source_setup,
    without_align_sign_off,
)
from podcast_mcp.models.history import RUN_REVIEW_OPERATION, ProjectStateSnapshot
from podcast_mcp.models.project_format import snapshot_editable_state
from podcast_mcp.project.history.diff import diff_snapshots
from podcast_mcp.project.history.summary import summarize_diff
from podcast_mcp.project.merge import ProjectMergeConflict, merged_project, project_merge_data
from podcast_mcp.project.transcript_context import (
    LearnedReplacement,
    ReplacementRule,
    WordListFileError,
    load_transcript_context,
    store_context,
)

OLDER = Path(__file__).parent / "fixtures" / "context_2_41"


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    episode = EpisodeProject.create("settings", str(tmp_path))
    episode.ensure_dirs()
    return episode


def _write(project: EpisodeProject, data: dict, name: str = "transcript_context.yaml") -> None:
    (project.workspace_path() / name).write_text(yaml.safe_dump(data), encoding="utf-8")


def _set(project: EpisodeProject, **changes: object) -> bool:
    ctx = load_transcript_context(project)
    for name, value in changes.items():
        setattr(ctx, name, value)
    return store_context(project, ctx)


def _set_count(project: EpisodeProject, count: int) -> bool:
    ctx = load_transcript_context(project)
    ctx.speaker_id = replace(
        ctx.speaker_id, expected_speaker_count=count, speaker_count_source="user"
    )
    return store_context(project, ctx)


def test_an_older_episode_reads_its_settings_from_its_file(tmp_path: Path) -> None:
    shutil.copytree(OLDER, tmp_path / "ep")
    (tmp_path / "ep" / "project.sharecut").rename(tmp_path / "ep" / "episode.sharecut")
    project = load_project(tmp_path / "ep" / "episode.sharecut")

    ctx = load_transcript_context(project)

    assert (ctx.terms, ctx.guest_names) == (["Alpha"], ["Nadia"])
    assert [(r.match, r.replace) for r in ctx.learned_replacements] == [("wazoo", "Wazzu")]
    assert ctx.speaker_id.expected_speaker_count == 3
    assert project.setup.is_empty()


def test_a_stored_setting_is_read_and_the_file_is_not_written(project: EpisodeProject) -> None:
    _write(project, {"terms": ["Alpha"]})
    before = (project.workspace_path() / "transcript_context.yaml").read_bytes()

    assert _set(project, terms=["Alpha", "Beta"]) is True

    assert load_transcript_context(project).terms == ["Alpha", "Beta"]
    assert (project.workspace_path() / "transcript_context.yaml").read_bytes() == before


def test_a_prompt_setting_left_out_goes_back(project: EpisodeProject) -> None:
    _write(project, {"transcribe": {"initial_prompt": False, "initial_prompt_max_chars": 120}})

    assert _set(project, transcribe={"initial_prompt": True})

    ctx = load_transcript_context(project)
    assert ctx.initial_prompt_enabled() and ctx.initial_prompt_limit() == 400


@pytest.mark.parametrize("held", [{"transcribe": {1: "x"}}, {"terms": [{1: "a", "b": "c"}]}])
def test_an_odd_key_in_the_file_does_not_stop_a_save(held: dict, project: EpisodeProject) -> None:
    _write(project, held)

    assert _set(project, terms=["Zeb"])

    assert load_transcript_context(project).terms == ["Zeb"]


def test_an_added_word_stays_listed_when_an_unreadable_file_is_deleted(
    project: EpisodeProject,
) -> None:
    path = project.workspace_path() / "transcript_context.yaml"
    rule = LearnedReplacement("r1", "wazoo", "Wazzu", "word", "2026-12-30T00:00:00Z")
    _set(project, learned_replacements=[rule])
    path.write_bytes(b"terms: [foo\n  bar: {")
    with pytest.raises(WordListFileError):
        load_transcript_context(project)

    path.unlink()

    listed = load_transcript_context(project).learned_replacements
    assert [(r.match, r.replace) for r in listed] == [("wazoo", "Wazzu")]


def test_storing_what_is_already_read_changes_nothing(project: EpisodeProject) -> None:
    _write(project, {"terms": ["Alpha"]})
    held = project.setup

    assert _set(project, terms=["Alpha"]) is False

    assert project.setup is held


def test_a_hand_edit_replaces_what_the_app_set_and_putting_it_back_restores_it(
    project: EpisodeProject,
) -> None:
    _write(project, {"terms": ["Alpha"]})
    _set(project, terms=["Alpha", "Beta"])

    _write(project, {"terms": ["Alpha", "Gamma"]})
    assert load_transcript_context(project).terms == ["Alpha", "Gamma"]

    _write(project, {"terms": ["Alpha"]})
    assert load_transcript_context(project).terms == ["Alpha", "Beta"]


def test_an_emptied_list_stays_empty_over_the_file(project: EpisodeProject) -> None:
    _write(project, {"terms": ["Alpha"]})

    _set(project, terms=[])

    assert load_transcript_context(project).terms == []


def test_the_word_list_stays_what_the_app_set_whatever_the_file_holds(
    project: EpisodeProject,
) -> None:
    project.setup = project.setup.model_copy(
        update={
            "context": {
                "learned_replacements": ContextLeaf(value=[], over="stale"),
                "vocabulary_revision": ContextLeaf(value="app", over="stale"),
                "terms": ContextLeaf(value=["App"], over="stale"),
            }
        }
    )
    _write(
        project,
        {
            "terms": ["File"],
            "vocabulary_revision": "file",
            "learned_replacements": [{"match": "a b", "replace": "c d", "match_type": "word"}],
        },
    )

    ctx = load_transcript_context(project)

    assert (ctx.learned_replacements, ctx.vocabulary_revision, ctx.terms) == ([], "app", ["File"])


def test_the_speaker_count_and_who_set_it_are_live_only_together(project: EpisodeProject) -> None:
    _set_count(project, 2)
    assert set(project.setup.context) == {
        "analysis.speaker_id.expected_speaker_count",
        "analysis.speaker_id.speaker_count_source",
    }

    _write(project, {"analysis": {"speaker_id": {"speaker_count_source": "agent"}}})

    speaker = load_transcript_context(project).speaker_id
    assert (speaker.expected_speaker_count, speaker.speaker_count_source) == (None, "agent")


@pytest.mark.parametrize("name", ["transcript_context.yaml", "show_glossary.yaml"])
def test_the_apps_count_beats_a_top_level_speaker_block_written_by_hand(
    name: str, project: EpisodeProject
) -> None:
    _write(project, {"speaker_id": {"expected_speaker_count": 7}}, name)
    assert load_transcript_context(project).speaker_id.expected_speaker_count == 7

    _set_count(project, 2)

    assert load_transcript_context(project).speaker_id.expected_speaker_count == 2


def test_a_lower_layers_edit_keeps_flowing_until_the_app_sets_that_setting(
    project: EpisodeProject,
) -> None:
    _write(project, {"terms": ["Show"], "guest_names": ["Ada"]}, "show_glossary.yaml")
    _set(project, terms=["Show", "Mine"])

    _write(project, {"terms": ["Other"], "guest_names": ["Grace"]}, "show_glossary.yaml")

    ctx = load_transcript_context(project)
    assert (ctx.terms, ctx.guest_names) == (["Show", "Mine"], ["Grace"])


def test_only_rules_a_lower_file_does_not_give_are_stored(project: EpisodeProject) -> None:
    ctx = load_transcript_context(project)
    lower = list(ctx.replacements)
    ctx.replacements = [*lower, ReplacementRule("pod cast", "podcast")]

    store_context(project, ctx)

    assert project.setup.context["replacements"].value == [
        {"match": "pod cast", "replace": "podcast", "match_type": "phrase"}
    ]
    assert len(load_transcript_context(project).replacements) == len(lower) + 1


def test_empty_settings_are_left_out_of_the_project_and_snapshots(
    project: EpisodeProject,
) -> None:
    assert snapshot_editable_state(project)[0]["setup"] == {"sign_offs": {}}
    assert "setup" not in project.model_dump(mode="json")


def test_a_copy_keeps_the_settings_when_it_drops_the_alignment_sign_off() -> None:
    record = {"status": "done"}
    data = {"setup": {"sign_offs": {"align": record}, "context": {"terms": {}}}}

    without_align_sign_off(data)

    assert data == {"setup": {"sign_offs": {}, "context": {"terms": {}}}}


def test_taking_a_sources_setup_takes_its_check_and_settings() -> None:
    data = {"setup": {"sign_offs": {"refine": {"status": "done"}}, "context": {"old": {}}}}

    take_source_setup(data, {"setup": {"context": {"terms": {}}}})
    assert data == {"setup": {"sign_offs": {}, "context": {"terms": {}}}}

    take_source_setup(data, {})
    assert data == {}


def test_both_sides_of_a_save_keep_their_settings_and_one_setting_twice_conflicts(
    project: EpisodeProject,
) -> None:
    base = project_merge_data(project)
    ours = project.model_copy()
    theirs = project.model_copy()
    _set(ours, terms=["Ours"])
    _set(theirs, guest_names=["Theirs"])

    merged = merged_project(base, project_merge_data(ours), project_merge_data(theirs))

    assert set(merged.setup.context) == {"terms", "guest_names"}
    _set(theirs, terms=["Theirs"])
    with pytest.raises(ProjectMergeConflict):
        merged_project(base, project_merge_data(ours), project_merge_data(theirs))


def _state(project: EpisodeProject) -> ProjectStateSnapshot:
    return ProjectStateSnapshot.model_validate(snapshot_editable_state(project)[0])


def test_the_preview_names_the_kinds_of_setting_that_changed(project: EpisodeProject) -> None:
    before = _state(project)
    _set(project, terms=["Zebra"], vocabulary_revision="r1")
    _set_count(project, 4)

    lines = summarize_diff(diff_snapshots(before, _state(project)))

    assert lines == ["Names and terms changed", "Speaker count changed"]


def test_a_settings_change_moves_the_speaker_check_cache_key(project: EpisodeProject) -> None:
    before = _disk_stamps(project)

    _set_count(project, 4)

    assert _disk_stamps(project) != before


def test_a_settings_change_is_never_a_runs_own_step(tmp_path: Path) -> None:
    from actors import HOST_PERSON
    from podcast_mcp.models import save_project
    from podcast_mcp.models.actor import acting_as
    from podcast_mcp.project.store import WriteGrantKind, write_grant
    from podcast_mcp.services.app import ProjectWorkspace

    episode = EpisodeProject.create("settings", str(tmp_path))
    episode.ensure_dirs()
    path = save_project(episode)
    with acting_as(HOST_PERSON), write_grant(WriteGrantKind.DISPATCHER):
        ProjectWorkspace.open(path).mutate(
            "before x", "after x", lambda p: _set(p, terms=["Zebra"])
        )

    head = load_project(path).history
    assert head.entries[head.cursor].operation != RUN_REVIEW_OPERATION
    assert head.edit_head_id() == head.entries[0].id


def test_a_sign_off_still_reads(project: EpisodeProject) -> None:
    record = SignOff(status="done", updated_at="t", source="user", fingerprint="f")
    project.setup = project.setup.model_copy(update={"sign_offs": {"refine": record}})

    _set(project, terms=["Zebra"])

    assert project.setup.sign_offs["refine"] == record
