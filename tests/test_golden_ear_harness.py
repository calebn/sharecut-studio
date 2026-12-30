from __future__ import annotations

import json
import shutil
import wave
from pathlib import Path

import numpy as np
import pytest

import join_quality_fixtures
from podcast_mcp.edits.pending_preview import PendingPreviewWindow
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE, TranscriptRefineRequiredError
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    MediaAsset,
    Track,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.store import ProjectStore
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    EditService,
    HistoryService,
    TimelineService,
    score_retake_census,
)
from podcast_mcp.services.document.golden_ear import (
    LISTEN_DIRNAME,
    _equalize_clip_lengths,
    _pair_audio_diagnostics,
    bound_limit,
    build_golden_ear,
    parse_classes,
    resolve_project_file,
    score_golden_ear,
)
from podcast_mcp.services.document.golden_ear_workspace import (
    _reuse_workspace,
    copy_relocated_project,
    source_fingerprint,
)
from podcast_mcp.services.document.play import PlayResult, PlayService
from podcast_mcp.util.hashing import sha256_file
from script_loader import load_script
from sign_off_helpers import drop, keep, saved

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "aligned_dialogue"


def _load_script():
    return load_script("golden_ear_harness")


def _decision(
    *,
    edit_id: str = "e1",
    reason: str = "filler:um",
    applied: bool = False,
    dtype: EditDecisionType = EditDecisionType.REMOVE,
) -> EditDecision:
    return EditDecision(
        id=edit_id,
        track_id="reference",
        type=dtype,
        start=1.0,
        end=1.2,
        reason=reason,
        review_required=False,
        applied=applied,
    )


def _window(*, suggestable: bool = True) -> PendingPreviewWindow:
    return PendingPreviewWindow(
        edit_id="e1",
        timeline_start=1.0,
        timeline_end=1.2,
        play_start=0.0,
        play_end=3.2,
        suggest_reason=None if suggestable else "This cut is not on the current timeline.",
    )


def _fixture_files() -> set[Path]:
    return {p.relative_to(FIXTURE) for p in FIXTURE.rglob("*") if p.is_file()}


def _shorten_wav(src: Path, dest: Path, seconds: float) -> None:
    with wave.open(str(src), "rb") as inn, wave.open(str(dest), "wb") as out:
        params = inn.getparams()
        out.setparams(params)
        out.writeframes(inn.readframes(int(params.framerate * seconds)))


def _wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        return handle.getnframes() / float(handle.getframerate())


def _patch_harness(
    monkeypatch: pytest.MonkeyPatch,
    sample_wav: Path,
    decisions: list[EditDecision],
    *,
    suggestable: bool = True,
    join: dict | Exception | None = None,
    suggested_wav: Path | None = None,
) -> None:
    def propose(self, edit_mode: str | None = None, intensity: str | None = None):
        self.ws.project.edit_decisions = list(decisions)
        return list(decisions)

    def preview(self, edit_id: str, *, mode: str = "suggested", pad_sec: float = 0.5, **kwargs):
        dest = Path(self.project.workspace_dir) / "artifacts" / f"{edit_id}_{mode}.wav"
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = suggested_wav if mode == "suggested" and suggested_wav is not None else sample_wav
        dest.write_bytes(src.read_bytes())
        return PlayResult(
            wav_path=dest,
            player_cmd=None,
            source_label=f"pending:{mode}",
            start_sec=0.0,
            end_sec=pad_sec * 2,
            tier="pending",
        )

    def join_quality(self, **kwargs):
        if isinstance(join, Exception):
            raise join
        return join_quality_fixtures.report(**(join or {"risk": 0.12}))

    def audition_context(self, start, end, *, detail="summary", **kwargs):
        assert detail == "summary"
        assert kwargs["include_dsp"] is False
        return {
            "schema": "audition_context.v2",
            "window": {"timeline_start": start, "timeline_end": end},
        }

    monkeypatch.setattr(EditService, "propose_tighten", propose)
    monkeypatch.setattr(PlayService, "play_pending_preview", preview)
    monkeypatch.setattr(TimelineService, "join_quality", join_quality)
    monkeypatch.setattr(PlayService, "audition_context", audition_context)
    monkeypatch.setattr(
        "podcast_mcp.services.document.golden_ear.FFmpegEngine.astats",
        lambda path: {"peak_level_db": -3.0, "file": Path(path).name},
    )
    monkeypatch.setattr(
        "podcast_mcp.services.document.golden_ear.detect_mains_hum",
        lambda path: {"hum_detected": False},
    )

    def waveform(_self, _input_path, output_path, **_kwargs):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"png")
        return output_path

    monkeypatch.setattr(FFmpegEngine, "render_showwavespic", waveform)
    monkeypatch.setattr(
        "podcast_mcp.services.document.golden_ear.resolve_pending_preview",
        lambda *args, **kwargs: _window(suggestable=suggestable),
    )


def test_parse_and_bound_helpers():
    assert parse_classes(None) == ("filler", "pause", "repetition", "restart")
    assert parse_classes("filler") == ("filler",)
    assert parse_classes(["pause"]) == ("pause",)
    with pytest.raises(ValueError, match="at least one"):
        parse_classes("  , ")
    with pytest.raises(ValueError, match="unsupported"):
        parse_classes("hesitation")
    assert bound_limit(40) == 40
    with pytest.raises(ValueError, match="between"):
        bound_limit(0)
    with pytest.raises(ValueError, match="between"):
        bound_limit(501)
    with pytest.raises(FileNotFoundError):
        resolve_project_file(Path("/tmp/missing-golden-ear-project/episode.sharecut"))


def test_copy_rejects_out_inside_source(tmp_path):
    with pytest.raises(ValueError, match="inside the source"):
        copy_relocated_project(FIXTURE, FIXTURE / "nested-out")
    dest = tmp_path / "ws"
    dest.mkdir()
    with pytest.raises(FileExistsError, match="without project file"):
        copy_relocated_project(FIXTURE, dest)


def test_copy_rejects_samefile_symlink(tmp_path):
    dest = tmp_path / "linked"
    dest.symlink_to(FIXTURE)
    with pytest.raises(ValueError, match="source project"):
        copy_relocated_project(FIXTURE, dest)


def test_copy_reuses_matching_fingerprint_and_refuses_mismatch(tmp_path):
    dest = tmp_path / "ws"
    first = copy_relocated_project(FIXTURE, dest)
    assert first.is_file()
    assert (dest / "artifacts" / "premix.wav").is_file() or not (
        FIXTURE / "artifacts" / "premix.wav"
    ).is_file()
    again = copy_relocated_project(FIXTURE, dest)
    assert again == first
    marker = dest / ".golden_ear_source.json"
    marker.write_text(json.dumps({"path": "other", "mtime_ns": 1, "size": 1}), encoding="utf-8")
    with pytest.raises(FileExistsError, match="different source fingerprint"):
        copy_relocated_project(FIXTURE, dest)
    assert source_fingerprint(FIXTURE / "episode.sharecut")["size"] > 0


def test_build_on_aligned_dialogue_is_blinded_and_does_not_write_fixture(
    tmp_path, sample_wav, monkeypatch
):
    fixture_json = FIXTURE / "episode.sharecut"
    before = fixture_json.read_bytes()
    mtime = fixture_json.stat().st_mtime_ns
    before_files = _fixture_files()
    _patch_harness(
        monkeypatch,
        sample_wav,
        [
            _decision(edit_id="e1", reason="filler:um"),
            _decision(edit_id="e2", reason="pause:1.4s"),
            _decision(edit_id="e3", reason="filler:uh"),
            _decision(edit_id="skip_applied", reason="filler:uh", applied=True),
            _decision(edit_id="skip_mute", reason="filler:um", dtype=EditDecisionType.MUTE),
        ],
    )
    out = tmp_path / "golden"
    result = build_golden_ear(
        FIXTURE,
        out,
        limit=2,
        classes="filler,pause",
        seed=0,
    )
    assert result["pair_count"] == 2
    workspace = Path(result["workspace"]).resolve()
    assert workspace == (out / "workspace").resolve()
    assert workspace != FIXTURE.resolve()
    assert FIXTURE.resolve() not in workspace.parents
    assert fixture_json.read_bytes() == before
    assert fixture_json.stat().st_mtime_ns == mtime
    assert _fixture_files() == before_files
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    manifest = json.loads((out / LISTEN_DIRNAME / "manifest.json").read_text(encoding="utf-8"))
    dumped = json.dumps(manifest)
    assert key["intensity"] == "medium"
    assert "intensity" not in manifest
    assert "edit_file" not in dumped
    assert "verdict" not in dumped
    assert "risk" not in dumped
    files = {row["edit_file"] for row in key["pairs"]}
    assert files <= {"1.wav", "2.wav"}
    listen = out / LISTEN_DIRNAME
    for index, row in enumerate(key["pairs"]):
        assert row["id"] == f"pair_{index:03d}"
        pair = listen / row["id"]
        assert (pair / "1.wav").is_file()
        assert (pair / "2.wav").is_file()
        assert row["edit_file"] != row["leave_file"]
        assert row["gated"] is True
        assert row["audition_context"]["schema"] == "audition_context.v2"
        assert row["audition_context_source"] == "project_timeline_metadata_only"
        assert row["pair_diagnostics"]["source"] == "rendered_pair_wavs"
        for role in ("current", "suggested"):
            image = out / row["pair_diagnostics"][role]["waveform_png"]
            assert image.is_file()
            assert image.parent.parent == out / "diagnostics"
        assert "audition_context" not in json.dumps(manifest)
        assert "pair_diagnostics" not in json.dumps(manifest)
    answers = (listen / "answers.csv").read_text(encoding="utf-8")
    assert answers.splitlines()[0] == "pair_id,prefer,leftover_consonant,notes"
    with pytest.raises(FileExistsError, match="non-empty"):
        build_golden_ear(FIXTURE, out, limit=2, seed=0)
    filled = listen / "answers.csv"
    filled.write_text(
        "pair_id,prefer,leftover_consonant,notes\npair_000,1,no,\n",
        encoding="utf-8",
    )
    with pytest.raises(FileExistsError, match="filled answers"):
        build_golden_ear(FIXTURE, out, limit=2, seed=0)
    again = build_golden_ear(FIXTURE, out, limit=2, seed=0, force=True)
    assert again["pair_count"] == 2
    filler_only = build_golden_ear(
        FIXTURE, tmp_path / "filler-only", limit=8, classes="filler", seed=0
    )
    assert filler_only["pair_count"] == 2


def test_build_skips_unsuggestable_and_records_join_error(tmp_path, sample_wav, monkeypatch):
    _patch_harness(
        monkeypatch,
        sample_wav,
        [_decision(edit_id="skip"), _decision(edit_id="keep")],
        suggestable=False,
        join=ValueError("no stem"),
    )
    out = tmp_path / "skip"
    result = build_golden_ear(FIXTURE, out, limit=1, seed=1)
    assert result["pair_count"] == 0
    assert result["skipped_unsuggestable"] == 2

    def maybe_skip(edit_id: str, **kwargs):
        return _window(suggestable=edit_id != "skip")

    _patch_harness(
        monkeypatch,
        sample_wav,
        [_decision(edit_id="skip"), _decision(edit_id="keep")],
        suggestable=True,
        join=ValueError("no stem"),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.document.golden_ear.resolve_pending_preview",
        lambda _project, edit_id, **kwargs: maybe_skip(edit_id),
    )
    out2 = tmp_path / "joinerr"
    built = build_golden_ear(FIXTURE, out2, limit=1, seed=2)
    assert built["pair_count"] == 1
    key = json.loads((out2 / "key.json").read_text(encoding="utf-8"))
    assert key["pairs"][0]["id"] == "pair_000"
    assert key["pairs"][0]["edit_id"] == "keep"
    assert key["pairs"][0]["join_quality"]["verdict"] == "error"
    assert key["pairs"][0]["gated"] is False


def test_build_records_audition_context_failure_owner_only(tmp_path, sample_wav, monkeypatch):
    _patch_harness(monkeypatch, sample_wav, [_decision()])

    def fail_context(*args, **kwargs):
        raise ValueError("diagnostics unavailable")

    monkeypatch.setattr(PlayService, "audition_context", fail_context)
    out = tmp_path / "context-error"
    assert build_golden_ear(FIXTURE, out, limit=1, seed=0)["pair_count"] == 1
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    manifest = json.loads((out / LISTEN_DIRNAME / "manifest.json").read_text(encoding="utf-8"))
    assert key["pairs"][0]["audition_context"] is None
    assert "diagnostics unavailable" in key["pairs"][0]["audition_context_error"]
    assert "audition_context_error" not in json.dumps(manifest)


def test_pair_diagnostics_analyze_current_and_suggested_rendered_wavs(
    tmp_path, sample_wav, monkeypatch
):
    _patch_harness(monkeypatch, sample_wav, [_decision()])
    analyzed: list[Path] = []

    def astats(path):
        analyzed.append(Path(path))
        return {"peak_level_db": -6.0}

    monkeypatch.setattr("podcast_mcp.services.document.golden_ear.FFmpegEngine.astats", astats)
    out = tmp_path / "pair-diagnostics"
    build_golden_ear(FIXTURE, out, limit=1, seed=0)
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    row = key["pairs"][0]
    pair = out / LISTEN_DIRNAME / row["id"]
    assert {path.name for path in analyzed} == {row["leave_file"], row["edit_file"]}
    assert all(path.parent.name == row["id"] for path in analyzed)
    assert row["pair_diagnostics"]["current"]["file"] == row["leave_file"]
    assert row["pair_diagnostics"]["suggested"]["file"] == row["edit_file"]
    assert (pair / row["leave_file"]).is_file()


def test_pair_diagnostics_generate_waveforms_from_rendered_files(tmp_path, sample_wav):
    pair = tmp_path / "listen" / "pair_000"
    pair.mkdir(parents=True)
    shutil.copy2(sample_wav, pair / "1.wav")
    shutil.copy2(sample_wav, pair / "2.wav")
    report = _pair_audio_diagnostics(
        pair,
        {"leave_file": "1.wav", "edit_file": "2.wav"},
        tmp_path / "diagnostics" / "pair_000",
        "pair_000",
    )
    for role, filename in (("current", "1.wav"), ("suggested", "2.wav")):
        entry = report[role]
        assert entry["file"] == filename
        assert entry["astats"]["peak_level_db"] is not None
        assert (tmp_path / entry["waveform_png"]).is_file()


def test_pair_diagnostics_reports_missing_astats_without_losing_waveforms(
    tmp_path, sample_wav, monkeypatch
):
    _patch_harness(monkeypatch, sample_wav, [_decision()])
    monkeypatch.setattr(
        "podcast_mcp.services.document.golden_ear.FFmpegEngine.astats",
        lambda _path: {"peak_level_db": None, "rms_level_db": None},
    )
    out = tmp_path / "missing-astats"
    assert build_golden_ear(FIXTURE, out, limit=1, seed=0)["pair_count"] == 1
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    for role in ("current", "suggested"):
        entry = key["pairs"][0]["pair_diagnostics"][role]
        assert entry["error"] == "astats unavailable: no metrics"
        assert entry["hum"] == {"hum_detected": False}
        assert (out / entry["waveform_png"]).is_file()


def test_pair_diagnostics_failure_is_recorded_without_publishing_image(
    tmp_path, sample_wav, monkeypatch
):
    _patch_harness(monkeypatch, sample_wav, [_decision()])

    def fail_waveform(_self, _input_path, _output_path, **_kwargs):
        raise OSError("waveform unavailable")

    monkeypatch.setattr(FFmpegEngine, "render_showwavespic", fail_waveform)
    out = tmp_path / "pair-diagnostics-error"
    assert build_golden_ear(FIXTURE, out, limit=1, seed=0)["pair_count"] == 1
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    for role in ("current", "suggested"):
        entry = key["pairs"][0]["pair_diagnostics"][role]
        assert "waveform unavailable" in entry["error"]
        assert "waveform_png" not in entry
    assert not (out / "diagnostics").exists()


def test_build_pads_suggested_to_current_duration(tmp_path, sample_wav, monkeypatch):
    short = tmp_path / "short.wav"
    _shorten_wav(sample_wav, short, 0.4)
    _patch_harness(
        monkeypatch,
        sample_wav,
        [_decision()],
        suggested_wav=short,
    )
    out = tmp_path / "pad"
    result = build_golden_ear(FIXTURE, out, limit=1, seed=0)
    assert result["pair_count"] == 1
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    pair = out / LISTEN_DIRNAME / key["pairs"][0]["id"]
    leave = pair / key["pairs"][0]["leave_file"]
    edited = pair / key["pairs"][0]["edit_file"]
    assert abs(_wav_duration(leave) - _wav_duration(edited)) < 0.05


def test_score_math_pass_fail_and_script(tmp_path):
    harness = _load_script()

    key = {
        "limit": 2,
        "min_gated_n": 2,
        "pair_count": 3,
        "pairs": [
            {
                "id": "pair_000",
                "class": "filler",
                "gated": True,
                "edit_file": "1.wav",
                "leave_file": "2.wav",
                "reason": "filler:um",
                "track_id": "reference",
            },
            {
                "id": "pair_001",
                "class": "filler",
                "gated": True,
                "edit_file": "2.wav",
                "leave_file": "1.wav",
                "reason": "filler:um",
                "track_id": "reference",
            },
            {
                "id": "pair_002",
                "class": "pause",
                "gated": False,
                "edit_file": "1.wav",
                "leave_file": "2.wav",
                "reason": "pause:1.4s",
                "track_id": "guest",
            },
        ],
    }
    (tmp_path / "key.json").write_text(json.dumps(key), encoding="utf-8")
    answers = tmp_path / "answers.csv"
    answers.write_text(
        "\ufeffpair_id,prefer,leftover_consonant,notes\n"
        "pair_000,1,no,\n"
        "pair_000,2,yes,dup\n"
        "pair_001,2,no,\n"
        "pair_002,2,no,\n"
        "unknown,1,no,\n"
        ",1,no,\n",
        encoding="utf-8",
    )
    report = score_golden_ear(tmp_path, Path("answers.csv"))
    assert report["pass"] is True
    assert report["missing_n"] == 0
    assert report["pair_count"] == 3
    assert report["prefer_edit_gated"] == pytest.approx(1.0)
    assert report["per_class"]["filler"]["n"] == 2
    assert report["per_class"]["pause"]["prefer_edit"] == pytest.approx(0.0)
    assert report["per_reason"]["filler:um"]["ties"] == 0
    assert report["per_reason"]["pause:1.4s"]["prefer_edit"] == pytest.approx(0.0)
    assert report["per_track"]["reference"]["n"] == 2

    answers.write_text(
        "pair_id,prefer,leftover_consonant,notes\n"
        "pair_000,1,yes,click\n"
        "pair_001,tie,no,\n"
        "pair_002,1,no,\n",
        encoding="utf-8",
    )
    failed = score_golden_ear(tmp_path, answers)
    assert failed["pass"] is False
    assert failed["leftover_consonant_fails"] == 1
    assert failed["prefer_edit_gated"] == pytest.approx(0.5)
    assert harness.main(["score", "--dir", str(tmp_path), "--answers", str(answers)]) == 1

    answers.write_text(
        "pair_id,prefer,leftover_consonant,notes\n"
        "pair_000,1,no,\n"
        "pair_001,,no,\n"
        "pair_002,edit,no,\n",
        encoding="utf-8",
    )
    incomplete = score_golden_ear(tmp_path, answers)
    assert incomplete["pass"] is False
    assert incomplete["missing_n"] == 2
    assert any("missing_n=" in reason for reason in incomplete["fail_reasons"])
    assert incomplete["per_reason"]["filler:um"]["missing_n"] == 1

    answers.write_text(
        "pair_id,prefer,leftover_consonant,notes\n"
        "pair_000,1,,\n"
        "pair_001,2,maybe,\n"
        "pair_002,2,no,\n",
        encoding="utf-8",
    )
    blank_leftover = score_golden_ear(tmp_path, answers)
    assert blank_leftover["pass"] is False
    assert blank_leftover["leftover_consonant_fails"] == 2
    assert blank_leftover["per_class"]["filler"]["answered_n"] == 0
    assert blank_leftover["per_class"]["filler"]["missing_n"] == 2
    assert blank_leftover["per_reason"]["filler:um"]["answered_n"] == 0
    assert blank_leftover["per_reason"]["filler:um"]["missing_n"] == 2
    assert blank_leftover["per_track"]["reference"]["answered_n"] == 0
    assert blank_leftover["per_track"]["reference"]["missing_n"] == 2

    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "key.json").write_text(
        json.dumps({"pairs": [], "limit": 2, "min_gated_n": 2, "pair_count": 0}),
        encoding="utf-8",
    )
    (empty / "answers.csv").write_text(
        "pair_id,prefer,leftover_consonant,notes\n", encoding="utf-8"
    )
    none = score_golden_ear(empty, empty / "answers.csv")
    assert none["pass"] is False
    assert "no gated answers" in none["fail_reasons"]
    with pytest.raises(FileNotFoundError):
        score_golden_ear(tmp_path / "missing", answers)


def test_score_gated_floor(tmp_path):
    (tmp_path / "key.json").write_text(
        json.dumps(
            {
                "limit": 40,
                "min_gated_n": 2,
                "pair_count": 1,
                "pairs": [
                    {
                        "id": "pair_000",
                        "class": "filler",
                        "gated": True,
                        "edit_file": "1.wav",
                        "leave_file": "2.wav",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    answers = tmp_path / "answers.csv"
    answers.write_text(
        "pair_id,prefer,leftover_consonant,notes\npair_000,1,no,\n",
        encoding="utf-8",
    )
    report = score_golden_ear(tmp_path, answers)
    assert report["pass"] is False
    assert report["prefer_edit_gated"] == pytest.approx(1.0)
    assert any("min_gated_n" in reason for reason in report["fail_reasons"])


def test_script_build_invokes_service(tmp_path, monkeypatch):
    harness = _load_script()

    called: dict = {}

    def fake_build(project, out, **kwargs):
        called["project"] = Path(project)
        called["out"] = Path(out)
        called["limit"] = kwargs["limit"]
        called["classes"] = kwargs["classes"]
        called["seed"] = kwargs["seed"]
        called["force"] = kwargs["force"]
        called["intensity"] = kwargs["intensity"]
        return {"out_dir": str(out), "pair_count": 0, "skipped_unsuggestable": 0}

    monkeypatch.setattr(harness, "build_golden_ear", fake_build)
    dest = tmp_path / "out"
    code = harness.main(
        [
            "build",
            "--project",
            str(FIXTURE),
            "--out",
            str(dest),
            "--limit",
            "3",
            "--classes",
            "filler",
            "--seed",
            "9",
            "--force",
            "--intensity",
            "aggressive",
        ]
    )
    assert code == 0
    assert called["limit"] == 3
    assert called["classes"] == "filler"
    assert called["seed"] == 9
    assert called["project"] == FIXTURE
    assert called["out"] == dest
    assert called["force"] is True
    assert called["intensity"] == "aggressive"


def test_script_build_uses_service_default_classes(tmp_path, monkeypatch):
    harness = _load_script()
    called: dict = {}

    def fake_build(project, out, **kwargs):
        called["classes"] = kwargs["classes"]
        called["intensity"] = kwargs.get("intensity")
        return {"out_dir": str(out), "pair_count": 0, "skipped_unsuggestable": 0}

    monkeypatch.setattr(harness, "build_golden_ear", fake_build)
    assert harness.main(["build", "--project", str(FIXTURE), "--out", str(tmp_path / "out")]) == 0
    assert called["classes"] is None
    assert called["intensity"] is None
    assert parse_classes(called["classes"]) == ("filler", "pause", "repetition", "restart")


def test_build_rejects_unknown_intensity(tmp_path):
    out = tmp_path / "o"
    with pytest.raises(ValueError):
        build_golden_ear(FIXTURE, out, intensity="extreme")
    assert not (out / "key.json").exists()


def test_build_real_aligned_dialogue_smoke(tmp_path, monkeypatch):
    eng = FFmpegEngine()
    ok, _ = eng.check_available()
    if not ok:
        pytest.skip("ffmpeg not available")
    before_files = _fixture_files()
    before_fingerprint = source_fingerprint(FIXTURE)
    out = tmp_path / "golden-real"
    source = copy_relocated_project(FIXTURE, tmp_path / "source")
    source_store = ProjectStore(source)
    source_project = source_store.load()
    real_pause = EditDecision(
        id="real-pause",
        track_id="reference",
        type=EditDecisionType.REMOVE,
        start=14.0,
        end=34.0,
        reason="pause:20.00s",
        review_required=True,
        applied=False,
    )

    # Find hits regenerates pending hits (#995), so the pause comes from the stubbed
    # proposal rather than a pre-seeded pending decision; the pair render stays real.
    def propose(self, *_args, **_kwargs):
        self.ws.project.edit_decisions = [real_pause.model_copy()]
        self.ws.save()

    monkeypatch.setattr(EditService, "propose_tighten", propose)
    for track in ("reference", "guest"):
        with wave.open(str(source.parent / "raw" / f"{track}.wav"), "rb") as handle:
            handle.setpos(round(14.0 * handle.getframerate()))
            silence = handle.readframes(round(20.0 * handle.getframerate()))
        assert not any(silence)
    source_store.commit(source_project)
    result = build_golden_ear(source, out, limit=1, seed=0, classes="pause")
    workspace = Path(result["workspace"]).resolve()
    assert workspace == (out / "workspace").resolve()
    assert workspace != FIXTURE.resolve()
    assert _fixture_files() == before_files
    assert source_fingerprint(FIXTURE) == before_fingerprint
    assert result["pair_count"] == 1
    pair = out / LISTEN_DIRNAME / "pair_000"
    assert (pair / "1.wav").is_file()
    assert (pair / "2.wav").is_file()
    pcm = []
    for name in ("1.wav", "2.wav"):
        with wave.open(str(pair / name), "rb") as handle:
            pcm.append(handle.readframes(handle.getnframes()))
    assert all(any(samples) for samples in pcm)
    assert pcm[0] != pcm[1]
    assert abs(_wav_duration(pair / "1.wav") - _wav_duration(pair / "2.wav")) < 0.08
    assert (out / "key.json").is_file()
    assert not (out / LISTEN_DIRNAME / "key.json").exists()


def _wav_pcm(path: Path) -> tuple[int, int, bytes]:
    with wave.open(str(path), "rb") as handle:
        return (
            handle.getnframes(),
            handle.getsampwidth() * handle.getnchannels(),
            handle.readframes(handle.getnframes()),
        )


@pytest.mark.parametrize(
    ("cut_sec", "pad_sec"),
    [(0.4, 0.6), (2.0, None)],
    ids=["pad-longer-than-cut", "cut-longer-than-pad"],
)
def test_build_serves_equal_length_clips_whichever_side_is_longer(
    tmp_path, monkeypatch, cut_sec, pad_sec
):
    eng = FFmpegEngine()
    ok, _ = eng.check_available()
    if not ok:
        pytest.skip("ffmpeg not available")
    source = copy_relocated_project(FIXTURE, tmp_path / "source")
    store = ProjectStore(source)
    project = store.load()
    project.edit_decisions = [
        EditDecision(
            id="padded-filler",
            track_id="reference",
            type=EditDecisionType.REMOVE,
            start=14.0,
            end=14.0 + cut_sec,
            reason="filler:um",
            review_required=True,
            applied=False,
            replace_gap_sec=pad_sec,
        )
    ]
    store.commit(project)
    previews: dict[str, tuple[int, int, bytes]] = {}
    real_preview = PlayService.play_pending_preview

    def spy(self, edit_id, *, mode="suggested", **kwargs):
        result = real_preview(self, edit_id, mode=mode, **kwargs)
        previews[mode] = _wav_pcm(result.wav_path)
        return result

    monkeypatch.setattr(PlayService, "play_pending_preview", spy)
    monkeypatch.setattr(EditService, "propose_tighten", lambda self, **kwargs: [])
    out = tmp_path / "golden-equal"
    result = build_golden_ear(source, out, limit=1, seed=0, classes="filler")
    assert result["pair_count"] == 1
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    pair = out / LISTEN_DIRNAME / key["pairs"][0]["id"]
    served = {
        "current": _wav_pcm(pair / key["pairs"][0]["leave_file"]),
        "suggested": _wav_pcm(pair / key["pairs"][0]["edit_file"]),
    }
    shorter, longer = sorted(previews, key=lambda mode: previews[mode][0])
    assert previews[shorter][0] < previews[longer][0]
    assert served["current"][0] == served["suggested"][0] == previews[longer][0]
    for mode, (frames, width, pcm) in served.items():
        preview_frames, _, preview_pcm = previews[mode]
        assert pcm[: preview_frames * width] == preview_pcm
        assert not any(pcm[preview_frames * width :])
        assert frames == previews[longer][0]


def test_copy_premix_partial_and_project_symlink(tmp_path, sample_wav):
    src = tmp_path / "src"
    src.mkdir()
    shutil.copytree(FIXTURE, src, dirs_exist_ok=True)
    premix = src / "artifacts" / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    (premix.parent / "premix.hash").write_text("abc123\n", encoding="utf-8")
    dest = tmp_path / "ws"
    partial = dest.with_name(dest.name + ".partial")
    partial.mkdir()
    (partial / "stale.txt").write_text("x", encoding="utf-8")
    copied = copy_relocated_project(src, dest)
    assert copied.is_file()
    assert (dest / "artifacts" / "premix.wav").is_file()
    assert (dest / "artifacts" / "premix.hash").read_text(encoding="utf-8") == "abc123\n"
    linked = tmp_path / "linked-file"
    linked.mkdir()
    (linked / "episode.sharecut").symlink_to(src / "episode.sharecut")
    with pytest.raises(ValueError, match="source project"):
        copy_relocated_project(src, linked)


def test_pad_and_workspace_helpers(tmp_path, sample_wav, monkeypatch):
    from podcast_mcp.services.document.golden_ear import (
        _normalize_prefer,
        _out_has_content,
        _publish_pair_dir,
        _wav_frames_and_rate,
        answers_have_preferences,
        min_gated_n_for,
    )

    assert _wav_frames_and_rate(tmp_path / "missing.wav") is None
    junk = tmp_path / "junk.wav"
    junk.write_text("not a wav", encoding="utf-8")
    assert _wav_frames_and_rate(junk) is None

    class _ZeroRate:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def getframerate(self):
            return 0

        def getnframes(self):
            return 10

    monkeypatch.setattr(
        "podcast_mcp.services.document.golden_ear.open_wav", lambda *a, **k: _ZeroRate()
    )
    assert _wav_frames_and_rate(sample_wav) is None
    monkeypatch.undo()
    assert _wav_frames_and_rate(sample_wav)[1] > 0
    assert min_gated_n_for(1) == 1
    assert answers_have_preferences(tmp_path / "nope.csv") is False
    empty = tmp_path / "empty-out"
    empty.mkdir()
    assert _out_has_content(empty) is False
    assert _out_has_content(tmp_path / "missing-out") is False
    assert _equalize_clip_lengths(junk, sample_wav) is True
    monkeypatch.setattr(FFmpegEngine, "check_available", lambda self: (False, "missing"))
    short = tmp_path / "short.wav"
    _shorten_wav(sample_wav, short, 0.3)
    assert _equalize_clip_lengths(sample_wav, short) is False
    monkeypatch.setattr(FFmpegEngine, "check_available", lambda self: (True, "ok"))

    def boom(self, *args, **kwargs):
        raise ValueError("pad fail")

    monkeypatch.setattr(FFmpegEngine, "pad_end_silence", boom)
    assert _equalize_clip_lengths(sample_wav, short) is False
    assert _equalize_clip_lengths(short, sample_wav) is False
    staging = tmp_path / "pair.partial"
    staging.mkdir()
    (staging / "1.wav").write_bytes(b"a")
    dest = tmp_path / "pair"
    dest.mkdir()
    (dest / "old.wav").write_bytes(b"b")
    _publish_pair_dir(staging, dest)
    assert (dest / "1.wav").is_file()
    assert not dest.joinpath("old.wav").exists()
    src_file = FIXTURE / "episode.sharecut"
    assert _reuse_workspace(src_file, tmp_path / "no-ws", tmp_path / "dest-a") is None
    linked_ws = tmp_path / "sym-ws"
    linked_ws.symlink_to(FIXTURE)
    assert _reuse_workspace(src_file, linked_ws, tmp_path / "dest-b") is None
    alias = tmp_path / "alias-ws"
    alias.mkdir()
    (alias / "episode.sharecut").symlink_to(src_file)
    assert _reuse_workspace(src_file, alias, tmp_path / "dest-alias") is None
    other = tmp_path / "other-ws"
    copy_relocated_project(FIXTURE, other)
    (other / ".golden_ear_source.json").write_text(
        json.dumps({"path": "nope", "mtime_ns": 1, "size": 1}), encoding="utf-8"
    )
    assert _reuse_workspace(src_file, other, tmp_path / "dest-c") is None
    good = tmp_path / "good-ws"
    copy_relocated_project(FIXTURE, good)
    existing_dest = tmp_path / "dest-d"
    existing_dest.mkdir()
    reused = _reuse_workspace(src_file, good, existing_dest)
    assert reused is not None
    assert reused.is_file()
    assert _normalize_prefer("1", {"edit_file": "x.wav", "leave_file": "y.wav"}) is None


def test_score_listens_for_answers_csv(tmp_path):
    (tmp_path / "key.json").write_text(
        json.dumps(
            {
                "limit": 2,
                "min_gated_n": 2,
                "pair_count": 2,
                "pairs": [
                    {
                        "id": "pair_000",
                        "class": "filler",
                        "gated": True,
                        "edit_file": "1.wav",
                        "leave_file": "2.wav",
                    },
                    {
                        "id": "pair_001",
                        "class": "filler",
                        "gated": True,
                        "edit_file": "1.wav",
                        "leave_file": "2.wav",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    listen = tmp_path / LISTEN_DIRNAME
    listen.mkdir()
    (listen / "answers.csv").write_text(
        "pair_id,prefer,leftover_consonant,notes\npair_000,1,no,\npair_001,1,no,\n",
        encoding="utf-8",
    )
    report = score_golden_ear(tmp_path, Path("answers.csv"))
    assert report["pass"] is True
    with pytest.raises(FileNotFoundError, match="answers file"):
        score_golden_ear(tmp_path, Path("missing.csv"))


def test_build_clears_leftover_staging(tmp_path, sample_wav, monkeypatch):
    _patch_harness(monkeypatch, sample_wav, [_decision()])
    out = tmp_path / "golden-stale"
    stale = tmp_path / ".golden-stale.staging"
    stale.mkdir()
    (stale / "junk").write_text("x", encoding="utf-8")
    old = tmp_path / ".golden-stale.old"
    old.mkdir()
    (old / "junk").write_text("y", encoding="utf-8")
    out.mkdir()
    (out / "stale.txt").write_text("z", encoding="utf-8")
    result = build_golden_ear(FIXTURE, out, limit=1, seed=0, force=True)
    assert result["pair_count"] == 1
    assert not stale.exists()
    assert not old.exists()


def test_render_clears_partial_and_skips_pad_failure(tmp_path, sample_wav, monkeypatch):
    import random

    from podcast_mcp.services.document.golden_ear import _render_pair_wavs

    class _Play:
        project = object()

        def play_pending_preview(self, *args, **kwargs):
            return PlayResult(
                wav_path=sample_wav,
                player_cmd=None,
                source_label="pending",
                start_sec=0.0,
                end_sec=1.0,
                tier="pending",
            )

    monkeypatch.setattr(
        "podcast_mcp.services.document.golden_ear.resolve_pending_preview",
        lambda *args, **kwargs: _window(),
    )
    pair_dir = tmp_path / "pair_000"
    partial = tmp_path / "pair_000.partial"
    partial.mkdir()
    (partial / "stale").write_text("x", encoding="utf-8")
    rendered = _render_pair_wavs(_Play(), _decision(), pair_dir, pad_sec=0.5, rng=random.Random(0))
    assert rendered is not None
    assert not partial.exists()
    monkeypatch.setattr(
        "podcast_mcp.services.document.golden_ear._equalize_clip_lengths",
        lambda *args, **kwargs: False,
    )
    skipped_dir = tmp_path / "pair_001"
    skipped = _render_pair_wavs(
        _Play(), _decision(), skipped_dir, pad_sec=0.5, rng=random.Random(1)
    )
    assert skipped is None
    assert not skipped_dir.exists()


def _public_retake_control(root: Path) -> ProjectWorkspace:
    """Construct repeated speech slices from the public LibriSpeech fixture.

    This is an engineering control, not owner-judged natural language truth.
    """
    fixture = ROOT / "tests" / "fixtures" / "word_boundary"
    tag = "1988-147956-0023"
    gold = json.loads((fixture / f"{tag}.gold.json").read_text())["words"]
    with wave.open(str(fixture / f"{tag}.wav"), "rb") as handle:
        rate = handle.getframerate()
        pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2").astype(float)
    by_text = {word["text"]: word for word in gold}
    sequence = (
        "antonia",
        "pointed",
        "antonia",
        "pointed",
        "up",
        "to",
        "the",
        "sky",
        "sky",
        "and",
        "questioned",
        "me",
    )
    chunks = [np.zeros(round(rate * 0.5))]
    cursor = len(chunks[0])
    words = []
    for text in sequence:
        source = by_text[text]
        fragment = pcm[round(source["start"] * rate) : round(source["end"] * rate)].copy()
        fade = min(round(0.015 * rate), len(fragment) // 2)
        fragment[:fade] *= np.linspace(0, 1, fade)
        fragment[-fade:] *= np.linspace(1, 0, fade)
        words.append(
            TranscriptWord(
                text=text, start=cursor / rate, end=(cursor + len(fragment)) / rate, confidence=0.99
            )
        )
        gap = np.zeros(round(0.2 * rate))
        chunks.extend((fragment, gap))
        cursor += len(fragment) + len(gap)
    chunks.append(np.zeros(round(rate * 0.5)))
    samples = np.round(np.concatenate(chunks)).astype("<i2")
    duration = len(samples) / rate
    workspace = ProjectWorkspace.create(root, "Public synthetic retake control")
    raw = workspace.project.raw_dir() / "host.wav"
    with wave.open(str(raw), "wb") as handle:
        handle.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        handle.writeframes(samples.tobytes())

    def setup(project):
        project.tracks = [
            Track(
                id="host",
                label="Host",
                media=MediaAsset(
                    path="raw/host.wav", duration_sec=duration, sample_rate=rate, channels=1
                ),
            )
        ]
        project.clips = [
            Clip(
                id="host-full",
                track_id="host",
                source_start=0,
                source_end=duration,
                timeline_start=0,
            )
        ]
        project.transcripts = [Transcript(track_id="host", words=words)]

    workspace.mutate("before fixture", "after fixture", setup)
    return workspace


def test_real_history_bearing_source_and_full_retake_census(tmp_path):
    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")
    workspace = _public_retake_control(tmp_path / "source")
    clips = [clip.model_dump() for clip in workspace.project.clips]
    transcript = [item.model_dump() for item in workspace.project.transcripts]
    cursor = HistoryService(workspace).status().cursor
    proposal = EditService(workspace).propose_tighten(intensity="medium")
    assert len(proposal.decisions) == 2
    first, second = proposal.decisions
    assert [edit.reason for edit in proposal.decisions] == [
        "restart:phrase:antonia pointed",
        "repetition:word:sky",
    ]
    assert all(edit.review_required and not edit.applied for edit in proposal.decisions)
    assert [clip.model_dump() for clip in workspace.project.clips] == clips
    assert [item.model_dump() for item in workspace.project.transcripts] == transcript
    assert HistoryService(workspace).status().cursor == cursor + 1
    updated = EditService(workspace).update_pending(
        first.id, start=first.start + 0.02, end=first.end, snap=False
    )
    assert updated.start == pytest.approx(first.start + 0.02)
    assert (
        next(edit for edit in workspace.project.edit_decisions if edit.id == second.id).model_dump()
        == second.model_dump()
    )
    HistoryService(workspace).undo(rerender=False)
    assert (
        next(edit for edit in workspace.project.edit_decisions if edit.id == first.id).model_dump()
        == first.model_dump()
    )
    HistoryService(workspace).undo(rerender=False)
    assert not workspace.project.edit_decisions
    assert HistoryService(workspace).status().cursor == cursor
    source_files = {
        file.relative_to(workspace.path.parent): sha256_file(file)
        for file in workspace.path.parent.rglob("*")
        if file.is_file()
        and (
            file == workspace.path
            or "history" in file.parts
            or file == workspace.project.raw_dir() / "host.wav"
        )
    }
    # The default builder used to fail here because relocation excluded history
    # snapshots but kept the source's embedded cursor.
    default = tmp_path / "legacy"
    result = build_golden_ear(
        workspace.path, default, limit=1, classes="repetition,restart", seed=0
    )
    assert result["pair_count"] == 1
    assert not (default / "retake_census.json").exists()
    for limit in (1, 2):
        out = tmp_path / f"census-{limit}"
        result = build_golden_ear(
            workspace.path,
            out,
            limit=limit,
            classes="repetition,restart",
            seed=0,
            retake_census=True,
        )
        assert result["pair_count"] == limit
        census = json.loads((out / "retake_census.json").read_text())
        assert [row["edit_id"] for row in census["rows"]] == [first.id, second.id]
        assert sum(row["preview_status"] == "rendered" for row in census["rows"]) == limit
        assert not (out / LISTEN_DIRNAME / "retake_census.json").exists()
        assert not (out / LISTEN_DIRNAME / "retake_answers.csv").exists()
        listener_manifest = json.loads((out / LISTEN_DIRNAME / "manifest.json").read_text())
        assert listener_manifest["pairs"] == [{"id": f"pair_{index:03d}"} for index in range(limit)]
        report = score_retake_census(out, Path("retake_answers.csv"))
        assert report["candidate_count"] == 2
        assert report["suggested_available_n"] == limit
        assert report["precision"] is None
        assert report["zero_kept_word_cuts"] is None
        assert report["meets_proposed_counts"] is None
    assert source_files == {
        file: sha256_file(workspace.path.parent / file) for file in source_files
    }


def test_retake_census_argument_requires_both_classes(tmp_path):
    for classes in (None, "repetition", "filler,repetition,restart"):
        with pytest.raises(ValueError, match="both repetition and restart"):
            build_golden_ear(FIXTURE, tmp_path / "out", classes=classes, retake_census=True)
    assert not (tmp_path / "out").exists()


def test_census_includes_non_remove_and_unavailable_before_limit(tmp_path, monkeypatch, sample_wav):
    edits = [
        _decision(edit_id="good", reason="repetition:word:very"),
        _decision(edit_id="mute", reason="restart:partial:we", dtype=EditDecisionType.MUTE),
        _decision(edit_id="unmapped", reason="restart:partial:out").model_copy(
            update={"start": 10000.0, "end": 10001.0}
        ),
        _decision(edit_id="good2", reason="restart:phrase:we should"),
    ]
    _patch_harness(monkeypatch, sample_wav, edits)
    out = tmp_path / "census"
    result = build_golden_ear(
        FIXTURE, out, limit=1, classes="repetition,restart", seed=0, retake_census=True
    )
    assert result["pair_count"] == 1
    rows = {
        row["edit_id"]: row for row in json.loads((out / "retake_census.json").read_text())["rows"]
    }
    assert set(rows) == {"good", "mute", "unmapped", "good2"}
    assert rows["mute"]["preview_status"] == "non_remove"
    assert rows["unmapped"]["preview_status"] == "unavailable"
    assert {rows["good"]["preview_status"], rows["good2"]["preview_status"]} == {
        "not_rendered",
        "rendered",
    }


@pytest.mark.parametrize(
    ("census_enabled", "cleanup_fails"), [(True, False), (False, False), (True, True)]
)
def test_census_discards_partial_listener_pair_on_second_copy_failure(
    tmp_path, monkeypatch, sample_wav, census_enabled, cleanup_fails
):
    from podcast_mcp.services.document import golden_ear

    _patch_harness(monkeypatch, sample_wav, [_decision(reason="repetition:word:very")])
    copy_file = golden_ear.copy_file_atomic
    copied = []

    def fail_second_copy(source, destination):
        if copied:
            assert copied[0].is_file()
            raise OSError("second audio copy failed")
        copy_file(source, destination)
        copied.append(destination)

    monkeypatch.setattr(golden_ear, "copy_file_atomic", fail_second_copy)
    out = tmp_path / "census"
    if cleanup_fails:
        rmtree = shutil.rmtree

        def fail_partial_cleanup(path, *args, **kwargs):
            if Path(path).name == "pair_000.partial":
                raise OSError("listener cleanup failed")
            rmtree(path, *args, **kwargs)

        monkeypatch.setattr(shutil, "rmtree", fail_partial_cleanup)
    if not census_enabled or cleanup_fails:
        error = RuntimeError if cleanup_fails else OSError
        message = (
            "Could not discard incomplete listener pair"
            if cleanup_fails
            else "second audio copy failed"
        )
        with pytest.raises(error, match=message):
            build_golden_ear(
                FIXTURE,
                out,
                limit=1,
                classes="repetition,restart",
                seed=0,
                retake_census=census_enabled,
            )
        assert not out.exists()
        if not cleanup_fails:
            assert not copied[0].exists()
        return
    result = build_golden_ear(
        FIXTURE, out, limit=1, classes="repetition,restart", seed=0, retake_census=True
    )
    assert result["pair_count"] == 0
    (row,) = json.loads((out / "retake_census.json").read_text())["rows"]
    assert row["preview_status"] == "render_failed"
    assert row["preview_reason"] == "OSError: second audio copy failed"
    listen = out / LISTEN_DIRNAME
    assert {path.name for path in listen.iterdir()} == {"manifest.json", "answers.csv"}
    assert json.loads((listen / "manifest.json").read_text())["pairs"] == []


@pytest.mark.refine_gate
def test_golden_ear_copy_preserves_valid_refine_evidence_and_blocks_stale_or_missing(tmp_path):
    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")
    source = _public_retake_control(tmp_path / "source")
    assert saved(source.path) is None
    with pytest.raises(TranscriptRefineRequiredError):
        build_golden_ear(source.path, tmp_path / "missing", limit=1)
    # Simulate an already-reviewed source with a valid gate fingerprint using
    # the real gate writer; the harness itself never creates a review decision.
    REFINE_GATE.mark_done(source.project, source="agent", notes="Synthetic fixture review control")
    keep(source.project)
    receipt = saved(source.path)
    out = tmp_path / "valid"
    assert build_golden_ear(source.path, out, limit=1)["pair_count"] == 1
    relocated = ProjectWorkspace.open(out / "workspace" / source.path.name)
    assert REFINE_GATE.is_clear(relocated.project)
    assert saved(relocated.path) == receipt
    assert saved(source.path) == receipt
    # A source with no sign-off must not inherit the previous scratch clearance
    # when a deliberate force rebuild reuses its workspace.
    drop(source.path)
    source.reload()
    with pytest.raises(TranscriptRefineRequiredError):
        build_golden_ear(source.path, out, limit=1, force=True)
    REFINE_GATE.mark_done(source.project, source="agent", notes="Synthetic fixture review control")
    keep(source.project)
    source.mutate(
        "before transcript change",
        "after transcript change",
        lambda project: setattr(project.transcripts[0].words[0], "text", "changed"),
    )
    assert not REFINE_GATE.is_clear(source.project)
    with pytest.raises(TranscriptRefineRequiredError):
        build_golden_ear(source.path, tmp_path / "stale", limit=1)
