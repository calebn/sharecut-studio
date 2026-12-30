"""A mistake in a hand-written setting is told before a run, with where it is."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.config.defaults import DefaultsFileError, load_defaults
from podcast_mcp.gui.server import create_app
from podcast_mcp.services.jobs.job import short_fail_message
from podcast_mcp.services.pipeline import config as pc
from podcast_mcp.services.pipeline.run_limits import runnable_config
from podcast_mcp.services.pipeline.settings_text import parse_config_assignments
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dicts import get_by_path


def _own_defaults(folder: Path, monkeypatch: pytest.MonkeyPatch, text: str | bytes) -> Path:
    path = folder / "mine.yaml"
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    monkeypatch.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(path))
    return path


@pytest.mark.parametrize(
    ("text", "told"),
    [
        ("master:\n\tintegrated_lufs: -16\n", "is indented with a tab instead of spaces on line 2"),
        ("master:\n  lra: 7\nmix: [1,\n", "has a mistake on line 4"),
        ("# caf\xe9\nmaster: {}\n".encode("latin-1"), "isn't saved as UTF-8 on line 1"),
        ("- master\n", "has no settings by name, such as `master:`"),
    ],
)
def test_a_mistake_in_your_defaults_file_is_told_with_its_place(tmp_path, monkeypatch, text, told):
    path = _own_defaults(tmp_path, monkeypatch, text)
    with pytest.raises(DefaultsFileError) as raised:
        load_defaults()
    assert str(raised.value).startswith(f'The pipeline defaults file "{path}" {told}.')
    assert raised.value.code == "pipeline_config_value_invalid"


def test_a_defaults_file_that_is_missing_is_told(tmp_path, monkeypatch):
    path = tmp_path / "nope.yaml"
    monkeypatch.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(path))
    with pytest.raises(DefaultsFileError, match=r"nope\.yaml\" doesn't exist"):
        load_defaults()


@pytest.mark.parametrize("text", [None, "master:\n\tlra: 7\n"])
def test_studio_tells_what_is_wrong_with_your_file(tmp_path, monkeypatch, minimal_project, text):
    if text is None:
        monkeypatch.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(tmp_path / "nope.yaml"))
        told = "nope.yaml\" doesn't exist"
    else:
        _own_defaults(tmp_path, monkeypatch, text)
        told = "on line 2"
    studio = TestClient(create_app(), client=("127.0.0.1", 50000))
    path = str(minimal_project)
    for answer in (
        studio.get("/api/document/state", params={"path": path}),
        studio.get("/api/pipeline/config", params={"path": path}),
        studio.post("/api/pipeline/run", json={"path": path}),
    ):
        assert answer.status_code == 500
        assert told in answer.json()["detail"]
        assert answer.headers["X-Sharecut-Error-Code"] == "pipeline_config_value_invalid"


def test_a_job_keeps_what_is_wrong_with_your_file(tmp_path, monkeypatch):
    _own_defaults(tmp_path, monkeypatch, "master:\n\tlra: 7\n")
    with pytest.raises(DefaultsFileError) as raised:
        load_defaults()
    assert "is indented with a tab instead of spaces on line 2" in str(
        short_fail_message(str(raised.value))
    )


def test_studio_opens_and_refuses_the_run_when_your_file_has_a_mistyped_review_mode(
    tmp_path, monkeypatch, minimal_project
):
    _own_defaults(tmp_path, monkeypatch, "align: {accept: {mode: requrie}}\n")
    studio = TestClient(create_app(), client=("127.0.0.1", 50000))
    path = str(minimal_project)
    assert studio.get("/api/pipeline/config", params={"path": path}).status_code == 200
    answer = studio.post("/api/pipeline/run", json={"path": path})
    assert answer.status_code == 400
    assert "align.accept.mode must be one of require" in answer.json()["detail"]
    monkeypatch.setattr(
        "podcast_mcp.services.jobs.setup_runs._needs_transcription", lambda _p: True
    )
    studio.app.state.setup_runs_enabled = True
    later = studio.post("/api/pipeline/setup-run", json={"path": path})
    assert (later.status_code, later.json()["detail"]) == (400, answer.json()["detail"])


def test_what_yaml_reads_differently_means_what_was_written(tmp_path, monkeypatch):
    _own_defaults(
        tmp_path,
        monkeypatch,
        "gate_fill:\n  mode: off\ntranscribe:\n  language: no\nmix:\n"
        "tighten:\n  filler_words: um\n  backchannels: [no, uh]\n",
    )
    found = load_defaults()
    assert found["gate_fill"]["mode"] == "off"
    assert found["transcribe"]["language"] == "no"
    assert found["tighten"]["filler_words"] == ["um"]
    assert found["tighten"]["backchannels"] == ["no", "uh"]
    assert found["mix"] == {}


def _to_run(assignments: list[str], only_step: str | None = None) -> dict:
    merged = pc.merge_pipeline_config(parse_config_assignments(assignments))
    return runnable_config(merged, from_step=None, only_step=only_step, skip_steps=None)


@pytest.mark.parametrize(
    ("assignment", "path", "value"),
    [
        ("gate_fill.mode=off", "gate_fill.mode", "off"),
        ("transcribe.language=no", "transcribe.language", "no"),
        ("analysis.transcript_refine.mode=off", "analysis.transcript_refine.mode", "off"),
        ("tighten.filler_words=um", "tighten.filler_words", ["um"]),
        ("mix.duck_db='-9.5'", "mix.duck_db", -9.5),
        ("export.formats=mp3", "export.formats", [{"ext": "mp3"}]),
        (
            "export.formats=[{ext: m4b, codec: aac, bitrate_kbps: '96'}]",
            "export.formats",
            [{"ext": "m4b", "codec": "aac", "bitrate_kbps": 96}],
        ),
        ("export.formats=[mp3, flac]", "export.formats", [{"ext": "mp3"}, {"ext": "flac"}]),
    ],
)
def test_a_setting_typed_short_is_what_it_means(assignment, path, value):
    merged = _to_run([assignment])
    assert get_by_path(merged, path) == value


@pytest.mark.parametrize(
    ("assignment", "told"),
    [
        ("mix.duck_db=loud", "mix.duck_db must be a number, not 'loud'"),
        ("mix.duck_db=true", "mix.duck_db must be a number, not True"),
        ("tighten.enabled=maybe", "tighten.enabled must be true or false, not 'maybe'"),
        ("social_clips.platforms.tiktok.aspect=9:16", 'must be text, in quotes, such as "9:16"'),
        (
            "analysis.transcript_refine.mode=requrie",
            "must be one of require, waive_unattended, off",
        ),
        ("align.accept.mode=strict", "must be one of require, waive_unattended, off"),
        ("export.formats=[{ext: xyz}]", "needs an ext that is one of mp3, m4a"),
        ("export.formats=[{codec: flac}]", "needs an ext that is one of mp3, m4a"),
        ("export.formats=[{ext: mp3, bitrate_kbps: 128k}]", "must be a whole number, not '128k'"),
        ("export.formats=[{ext: mp3, bitrate: 192}]", "has no setting 'bitrate'"),
        ("export.captions.max_lines=0", "export.captions.max_lines must be >= 1, got 0"),
    ],
)
def test_a_setting_that_would_stop_or_change_a_run_is_refused_before_it(assignment, told):
    with pytest.raises(CodedValueError) as raised:
        _to_run([assignment])
    assert told in str(raised.value)
    assert raised.value.code == "pipeline_config_value_invalid"


def test_a_mistake_in_your_file_stops_a_run_that_would_use_it(tmp_path, monkeypatch):
    _own_defaults(tmp_path, monkeypatch, "mix:\n  duck_db: loud\n")
    assert load_defaults()["mix"]["duck_db"] == "loud"
    with pytest.raises(CodedValueError, match=r"mix\.duck_db must be a number, not 'loud'"):
        _to_run([])


def test_export_settings_matter_only_to_a_run_that_exports():
    wrong = ["export.formats=[{ext: xyz}]"]
    with pytest.raises(CodedValueError):
        _to_run(wrong)
    _to_run(wrong, only_step="tighten_from_transcript")


def test_studio_follows_defaults_that_change_and_keeps_what_you_set(tmp_path, monkeypatch):
    project = tmp_path / "ep.project.json"
    project.write_text("{}", encoding="utf-8")
    path = _own_defaults(tmp_path, monkeypatch, "master: {integrated_lufs: -16, lra: 7}\n")
    store = pc.PipelineConfigStore()
    assert store.get(project).config["master"]["integrated_lufs"] == -16

    path.write_text("master: {integrated_lufs: -19, lra: 7}\n", encoding="utf-8")
    assert store.get(project).config["master"]["integrated_lufs"] == -19
    assert not store.get(project).edited

    store.put(project, config={"master": {"lra": 9}}, enabled_steps=["ingest_tracks"])
    path.write_text("master: {integrated_lufs: -23, lra: 8}\n", encoding="utf-8")
    now = store.get(project)
    assert now.config["master"] == {"integrated_lufs": -23, "lra": 9}
    assert (now.enabled_steps, now.edited) == (["ingest_tracks"], True)


def test_the_steps_follow_a_switch_that_changes_in_the_defaults(tmp_path, monkeypatch):
    project = tmp_path / "ep.project.json"
    project.write_text("{}", encoding="utf-8")
    path = _own_defaults(tmp_path, monkeypatch, "tighten: {enabled: false}\n")
    store = pc.PipelineConfigStore()
    store.put(project, config={"master": {"lra": 9}})
    assert "tighten_from_transcript" not in store.get(project).enabled_steps
    path.write_text("tighten: {enabled: true}\n", encoding="utf-8")
    assert "tighten_from_transcript" in store.get(project).enabled_steps
