from __future__ import annotations

import csv
import json
import wave
from pathlib import Path

import pytest

from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
)
from podcast_mcp.services.document.retake_census import (
    ANSWER_FIELDS,
    CENSUS_FILENAME,
    RETAKE_ANSWERS_FILENAME,
    RetakeCensus,
    score_retake_census,
)


def _decision(edit_id, *, start=1.0, end=1.2, reason="repetition:word:very", **kw):
    return EditDecision(
        id=edit_id,
        track_id="host",
        reason=reason,
        start=start,
        end=end,
        **{"applied": False, "review_required": True, **kw},
    )


def _project(tmp_path, edits):
    project = EpisodeProject.create("Synthetic census controls", str(tmp_path))
    project.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav", duration_sec=4))
    ]
    project.clips = [
        Clip(id="host", track_id="host", source_start=0, source_end=4, timeline_start=0)
    ]
    project.edit_decisions = edits
    return project


def test_capture_full_pending_retakes_before_any_pair_selection(tmp_path):
    edits = [
        _decision("eligible", reason="restart:phrase:we could", start=0.5, end=0.9),
        _decision("not-remove", type=EditDecisionType.MUTE),
        _decision("unmapped", start=10, end=11),
        _decision("already-applied", applied=True),
        _decision("not-retake", reason="filler:um"),
    ]
    census = RetakeCensus(_project(tmp_path, edits), pad_sec=2)
    assert list(census.rows) == ["eligible", "not-remove", "unmapped"]
    assert census.rows["eligible"].start == 0.5
    assert census.rows["eligible"].source_id is None
    assert census.rows["eligible"].review_required and not census.rows["eligible"].applied
    assert census.renderable("eligible")
    assert census.rows["not-remove"].preview_status == "non_remove"
    assert census.rows["unmapped"].preview_status == "unavailable"
    assert census.rows["unmapped"].preview_reason
    with pytest.raises(ValueError, match="duplicate"):
        RetakeCensus(_project(tmp_path, [_decision("same"), _decision("same")]), pad_sec=2)


def _rendered(census, root, edit_id, index=0, verdict="pass"):
    pair_id = f"pair_{index:03d}"
    folder = root / "listen" / pair_id
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / "2.wav"
    with wave.open(str(file), "wb") as handle:
        handle.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        handle.writeframes(b"\0\1" * 80)
    census.rendered(
        {
            "edit_id": edit_id,
            "id": pair_id,
            "edit_file": "2.wav",
            "join_quality": {"verdict": verdict},
        },
        folder,
    )
    return file


def _write(census, root):
    census.write(root, run={"synthetic_unit_controls": True})
    return json.loads((root / CENSUS_FILENAME).read_text())["census_id"]


def _answers(root, census_id, rows):
    path = root / "ratings.csv"
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=ANSWER_FIELDS)
        writer.writeheader()
        for edit_id, truth, kept in rows:
            writer.writerow(
                {
                    "census_id": census_id,
                    "edit_id": edit_id,
                    "true_retake": truth,
                    "kept_word_cut": kept,
                }
            )
    return path


def test_sample_and_non_remove_rows_never_disappear_from_denominator(tmp_path):
    edits = [
        _decision("render"),
        _decision("limited"),
        _decision("mute", type=EditDecisionType.MUTE),
    ]
    census = RetakeCensus(_project(tmp_path, edits), pad_sec=2)
    _rendered(census, tmp_path, "render")
    census_id = _write(census, tmp_path)
    assert not (tmp_path / "listen" / CENSUS_FILENAME).exists()
    assert not (tmp_path / "listen" / RETAKE_ANSWERS_FILENAME).exists()
    answer_file = _answers(
        tmp_path, census_id, [("render", "yes", "no"), ("limited", "unknown", "unknown")]
    )
    report = score_retake_census(tmp_path, answer_file)
    assert report["candidate_count"] == 3
    assert report["precision"] is None
    assert report["true_over_all_lower_bound"] == pytest.approx(1 / 3)
    assert report["unresolved_retake_ids"] == ["limited"]
    assert report["missing_retake_ids"] == ["mute"]
    assert report["unknown_kept_word_ids"] == ["limited", "mute"]
    assert report["unknown_join_ids"] == ["limited", "mute"]
    assert report["zero_kept_word_cuts"] is None
    assert report["meets_proposed_counts"] is None
    assert score_retake_census(
        tmp_path,
        _answers(
            tmp_path,
            census_id,
            [("render", "yes", "no"), ("limited", "no", "unknown"), ("mute", "yes", "unknown")],
        ),
    )["precision"] == pytest.approx(2 / 3)


def test_semantic_precision_and_kept_word_violations_are_separate(tmp_path):
    edits = [_decision(f"edit-{i}") for i in range(20)]
    census = RetakeCensus(_project(tmp_path, edits), pad_sec=2)
    for index, edit in enumerate(edits):
        _rendered(census, tmp_path, edit.id, index)
    census_id = _write(census, tmp_path)
    rows = [(edit.id, "yes" if index < 19 else "no", "no") for index, edit in enumerate(edits)]
    report = score_retake_census(tmp_path, _answers(tmp_path, census_id, rows))
    assert report["precision"] == pytest.approx(0.95)
    assert report["meets_proposed_precision"] is True
    assert report["zero_kept_word_cuts"] is True
    assert report["join_evidence_complete"] and report["all_candidate_joins_pass"]
    assert report["meets_proposed_counts"] is True
    rows[0] = (edits[0].id, "yes", "yes")
    report = score_retake_census(tmp_path, _answers(tmp_path, census_id, rows))
    assert report["meets_proposed_precision"] is True
    assert report["known_kept_word_cut_n"] == 1
    assert report["zero_kept_word_cuts"] is False
    assert report["meets_proposed_counts"] is False


@pytest.mark.parametrize(
    "defect", ["wrong-census", "duplicate", "unexpected-id", "invalid-label", "unrendered-kept"]
)
def test_owner_rating_strict_validation(tmp_path, defect):
    census = RetakeCensus(
        _project(tmp_path, [_decision("render"), _decision("limited")]), pad_sec=2
    )
    _rendered(census, tmp_path, "render")
    census_id = _write(census, tmp_path)
    rows = [("render", "yes", "no")]
    if defect == "wrong-census":
        census_id = "older-run"
    elif defect == "duplicate":
        rows += rows
    elif defect == "unexpected-id":
        rows = [("not-this-census", "yes", "no")]
    elif defect == "invalid-label":
        rows = [("render", "tie", "no")]
    else:
        rows = [("limited", "yes", "no")]
    with pytest.raises(ValueError):
        score_retake_census(tmp_path, _answers(tmp_path, census_id, rows))


def test_missing_or_changed_suggested_file_cannot_certify_kept_word_or_join(tmp_path):
    census = RetakeCensus(_project(tmp_path, [_decision("render")]), pad_sec=2)
    wav = _rendered(census, tmp_path, "render")
    census_id = _write(census, tmp_path)
    ratings = _answers(tmp_path, census_id, [("render", "yes", "no")])
    wav.write_bytes(b"changed")
    report = score_retake_census(tmp_path, ratings)
    assert report["precision"] == 1
    assert report["suggested_available_n"] == 0
    assert report["zero_kept_word_cuts"] is None
    assert report["all_candidate_joins_pass"] is None
    assert report["meets_proposed_counts"] is None


def test_source_specific_join_not_certified_by_track_clock_probe(tmp_path):
    census = RetakeCensus(_project(tmp_path, [_decision("source", source_id="take2")]), pad_sec=2)
    _rendered(census, tmp_path, "source")
    assert census.rows["source"].source_id == "take2"
    assert census.rows["source"].join_verdict is None
    census_id = _write(census, tmp_path)
    result = score_retake_census(tmp_path, _answers(tmp_path, census_id, [("source", "yes", "no")]))
    assert result["unknown_join_ids"] == ["source"]
    assert result["all_candidate_joins_pass"] is None
    assert result["meets_proposed_counts"] is None


def test_empty_population_or_unreviewed_pending_never_passes(tmp_path):
    empty = RetakeCensus(_project(tmp_path, []), pad_sec=2)
    _write(empty, tmp_path)
    report = score_retake_census(tmp_path, Path(RETAKE_ANSWERS_FILENAME))
    assert report["candidate_count"] == 0
    assert report["precision"] is None
    assert report["zero_kept_word_cuts"] is None
    assert report["meets_proposed_counts"] is None
    census = RetakeCensus(
        _project(tmp_path, [_decision("unreviewed", review_required=False)]), pad_sec=2
    )
    _rendered(census, tmp_path, "unreviewed")
    census_id = _write(census, tmp_path)
    report = score_retake_census(
        tmp_path, _answers(tmp_path, census_id, [("unreviewed", "yes", "no")])
    )
    assert not report["all_pending_review_required"]
    assert report["meets_proposed_counts"] is False


def test_bad_census_fingerprint_and_render_failure_stay_fail_closed(tmp_path):
    census = RetakeCensus(_project(tmp_path, [_decision("bad")]), pad_sec=2)
    census.render_failed("bad", "Preview unavailable")
    census_id = _write(census, tmp_path)
    report = score_retake_census(
        tmp_path, _answers(tmp_path, census_id, [("bad", "yes", "unknown")])
    )
    assert report["precision"] == 1
    assert report["suggested_available_n"] == 0
    assert report["zero_kept_word_cuts"] is None
    assert report["meets_proposed_counts"] is None
    path = tmp_path / CENSUS_FILENAME
    payload = json.loads(path.read_text())
    payload["rows"][0]["start"] += 0.01
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="fingerprint"):
        score_retake_census(tmp_path, Path(RETAKE_ANSWERS_FILENAME))


def test_score_retakes_cli_uses_separate_owner_rubric(tmp_path, capsys):
    from script_loader import load_script

    harness = load_script("retake_census_harness")
    census = RetakeCensus(_project(tmp_path, [_decision("render")]), pad_sec=2)
    _rendered(census, tmp_path, "render")
    census_id = _write(census, tmp_path)
    assert harness.main(["score", "--dir", str(tmp_path)]) == 1
    assert json.loads(capsys.readouterr().out)["precision"] is None
    ratings = _answers(tmp_path, census_id, [("render", "yes", "no")])
    assert harness.main(["score", "--dir", str(tmp_path), "--answers", str(ratings)]) == 0
    assert json.loads(capsys.readouterr().out)["meets_proposed_counts"] is True


def test_retake_cli_build_selects_only_both_retake_classes(tmp_path, monkeypatch):
    from script_loader import load_script

    harness = load_script("retake_census_harness")
    calls = []

    def fake_build(project, out, **kwargs):
        calls.append((project, out, kwargs))
        return {"pair_count": 0}

    monkeypatch.setattr(harness, "build_golden_ear", fake_build)
    source, out = tmp_path / "source", tmp_path / "out"
    assert (
        harness.main(
            ["build", "--project", str(source), "--out", str(out), "--limit", "2", "--seed", "3"]
        )
        == 0
    )
    assert calls == [
        (
            source,
            out,
            {
                "classes": ("repetition", "restart"),
                "retake_census": True,
                "limit": 2,
                "seed": 3,
                "force": False,
                "intensity": None,
            },
        )
    ]


def test_retake_score_report_matches_typed_wire_order(tmp_path):
    from podcast_mcp.services.document.retake_census_results import RetakeScoreReport

    census = RetakeCensus(_project(tmp_path, [_decision("pending")]), pad_sec=2)
    _write(census, tmp_path)
    report = score_retake_census(tmp_path, Path(RETAKE_ANSWERS_FILENAME))
    assert list(report) == list(RetakeScoreReport.__annotations__)
