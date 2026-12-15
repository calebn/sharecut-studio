"""The opt-in per-Approve window log writes one line per call and changes nothing else (#2884)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from podcast_mcp.edits import approve_window_log, cut_proof, cut_safety, verdict_cache
from podcast_mcp.util.hashing import short_digest
from test_windowed_approve import CUTS, _approve, _approve_with_fade, _project


@pytest.fixture(autouse=True)
def _no_verdict_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")


@pytest.fixture
def log_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "logs" / approve_window_log.LOG_FILE_NAME
    monkeypatch.setattr(approve_window_log, "log_path", lambda: path)
    return path


@pytest.fixture
def log_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(approve_window_log.FLAG, "1")


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_log_is_off_unless_the_flag_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(approve_window_log.FLAG, raising=False)
    assert not approve_window_log.enabled()
    monkeypatch.setenv(approve_window_log.FLAG, "1")
    assert approve_window_log.enabled()


@pytest.mark.usefixtures("log_on")
def test_one_approve_writes_one_line_with_the_totals_and_each_cuts_routes(
    tmp_path: Path, log_file: Path
) -> None:
    _approve(_project(tmp_path / "project"))

    [line] = _lines(log_file)
    assert line["totals"] == {
        "cuts": len(CUTS),
        "applied": len(CUTS),
        "held": 0,
        "asked": 0,
        "demoted": 0,
        "passes": 1,
        "windowed_checks": 3,
        "carried": 1,
        "rebuilt": 1,
        "whole": 0,
    }
    assert line["held_rate"] == 0.0 and "error" not in line
    by_edit = {cut["edit"]: cut for cut in line["cuts"]}
    assert [r["route"] for r in by_edit["c4"]["routes"]] == ["rebuilt"]
    assert [r["route"] for r in by_edit["c3"]["routes"]] == ["carried"]
    for edit_id in ("c2", "c1", "c0"):
        [route] = by_edit[edit_id]["routes"]
        lo, hi = route["window"]
        assert route["route"] == "windowed" and 0.0 <= lo < hi
        assert route["reach"] > 0 and isinstance(route["key"], str) and route["key"]
        assert by_edit[edit_id]["outcome"] == "applied" and by_edit[edit_id][
            "track"
        ] == short_digest("host", 8)


@pytest.mark.usefixtures("log_on")
def test_a_second_approve_appends_a_second_line(tmp_path: Path, log_file: Path) -> None:
    _approve(_project(tmp_path / "one"))
    _approve(_project(tmp_path / "two"))

    assert len(_lines(log_file)) == 2


@pytest.mark.usefixtures("log_on")
def test_the_line_carries_no_path_transcript_text_or_track_label(
    tmp_path: Path, log_file: Path
) -> None:
    project = _project(tmp_path / "private-episode")
    project.tracks[0].label = "Secret Host Name"

    _approve(project)

    text = log_file.read_text(encoding="utf-8")
    assert "private-episode" not in text and str(tmp_path) not in text
    assert "Secret Host Name" not in text and "filler:um" not in text
    assert '"track":"host"' not in text


def test_with_the_flag_off_nothing_is_written_and_no_key_is_computed(
    tmp_path: Path, log_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(approve_window_log.FLAG, raising=False)
    keys: list[object] = []
    real = cut_proof.render_state_digest
    monkeypatch.setattr(
        cut_proof, "render_state_digest", lambda *a, **k: keys.append(a) or real(*a, **k)
    )

    outcome = _approve(_project(tmp_path / "project"))

    assert outcome["count"] == len(CUTS)
    assert not log_file.exists() and not log_file.parent.exists()
    assert keys == []


def test_with_the_flag_on_the_key_is_computed_once_per_windowed_check(
    tmp_path: Path, log_file: Path, log_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys: list[object] = []
    real = cut_proof.render_state_digest
    monkeypatch.setattr(
        cut_proof, "render_state_digest", lambda *a, **k: keys.append(a) or real(*a, **k)
    )

    _approve(_project(tmp_path / "project"))

    assert len(keys) == 3


def test_the_approve_decides_and_produces_the_same_with_the_log_on_and_off(
    tmp_path: Path, log_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(approve_window_log.FLAG, raising=False)
    off = _approve(_project(tmp_path / "off"))
    monkeypatch.setenv(approve_window_log.FLAG, "1")
    on = _approve(_project(tmp_path / "on"))

    assert on == off and log_file.exists()


@pytest.mark.usefixtures("log_on")
def test_a_held_cut_shows_in_the_held_rate(tmp_path: Path, log_file: Path) -> None:
    result, _ = _approve_with_fade(tmp_path / "held", 1000, edits=((45.1, 45.25),))

    [line] = _lines(log_file)
    assert result["held"] and result["count"] == 0
    assert line["totals"]["cuts"] == 1 and line["totals"]["held"] == 1
    assert line["held_rate"] == 1.0
    assert [cut["outcome"] for cut in line["cuts"]] == ["held"]


@pytest.mark.usefixtures("log_on")
def test_a_mixed_batch_reports_the_share_it_held(tmp_path: Path, log_file: Path) -> None:
    result, _ = _approve_with_fade(
        tmp_path / "mixed", 1000, edits=((45.1, 45.25), (43.0, 43.35), (44.5, 44.85))
    )

    [line] = _lines(log_file)
    outcomes = {cut["edit"]: cut["outcome"] for cut in line["cuts"]}
    assert outcomes["x0"] == "held" and result["held"]
    assert line["held_rate"] == round(line["totals"]["held"] / 3, 4) > 0


@pytest.mark.usefixtures("log_on")
def test_a_failed_write_is_logged_and_approve_still_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the log directory should be", encoding="utf-8")
    monkeypatch.setattr(approve_window_log, "log_path", lambda: blocker / "approve.jsonl")

    with caplog.at_level(logging.WARNING, logger=approve_window_log.__name__):
        outcome = _approve(_project(tmp_path / "project"))

    assert outcome["count"] == len(CUTS)
    assert "Could not write the approve window log" in caplog.text


@pytest.mark.usefixtures("log_on")
def test_a_call_that_raises_still_writes_its_line(
    tmp_path: Path, log_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("observe failed")

    monkeypatch.setattr(cut_safety, "observe_source_cut", boom)

    with pytest.raises(RuntimeError, match="observe failed"):
        _approve(_project(tmp_path / "project"))

    [line] = _lines(log_file)
    assert line["error"] == "RuntimeError"
    assert line["totals"]["cuts"] == 1 and line["totals"]["rebuilt"] == 1
    assert line["cuts"][0]["outcome"] == "unresolved"


@pytest.mark.usefixtures("log_on")
def test_a_state_key_that_cannot_be_built_leaves_the_key_empty_and_approve_succeeds(
    tmp_path: Path, log_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> str:
        raise RuntimeError("probe failed")

    monkeypatch.setattr(cut_proof, "render_state_digest", boom)

    outcome = _approve(_project(tmp_path / "project"))

    assert outcome["count"] == len(CUTS)
    [line] = _lines(log_file)
    windowed = [r for cut in line["cuts"] for r in cut["routes"] if r["route"] == "windowed"]
    assert windowed and all(r["key"] is None for r in windowed)


@pytest.mark.usefixtures("log_on")
def test_a_line_that_cannot_be_built_never_masks_the_approve_error(
    tmp_path: Path, log_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("observe failed")

    def broken(self: object, **kwargs: object) -> dict[str, object]:
        raise ValueError("cannot build the line")

    monkeypatch.setattr(cut_safety, "observe_source_cut", boom)
    monkeypatch.setattr(approve_window_log.ApproveTrace, "line", broken)

    with pytest.raises(RuntimeError, match="observe failed"):
        _approve(_project(tmp_path / "project"))

    assert not log_file.exists()
