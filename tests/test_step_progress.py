"""The pipeline job snapshot's ``step_progress``: one running step's own figure (#4712, 2-D)."""

from __future__ import annotations

import time
from typing import Any

import pytest

from podcast_mcp.services.jobs import Job, StepTiming, guest_job_projection
from podcast_mcp.services.jobs.job import step_eta_sec
from podcast_mcp.services.jobs.reporter import JobProgressReporter


def _running(step: str, *, kind: str = "pipeline", ran_for: float = 0.0) -> tuple[Job, Any]:
    job = Job(id="j", project_path="/p.json", kind=kind, status="running")  # type: ignore[arg-type]
    job.started_at = time.monotonic() - ran_for
    reporter = JobProgressReporter(job)
    reporter.start("pipeline", "Pipeline", total=5)
    reporter.message("pipeline", f"Running {step}")
    job.steps[-1].started_at = time.monotonic() - ran_for
    return job, reporter


def test_track_count_from_the_steps_own_task() -> None:
    job, reporter = _running("transcribe_tracks")
    reporter.update("transcribe_tracks", 1, total=2)
    assert job.snapshot()["step_progress"] == {
        "step": "transcribe_tracks",
        "unit": "tracks",
        "current": 1,
        "total": 2,
        "fraction": 0.5,
        "eta_sec": None,
    }


def test_other_counted_steps_are_items() -> None:
    job, reporter = _running("merge_transcript")
    reporter.update("merge_transcript", 1, total=4)
    assert job.snapshot()["step_progress"]["unit"] == "items"


def test_parallel_children_never_feed_a_step_that_counts_its_own_tracks() -> None:
    job, reporter = _running("transcribe_tracks")
    reporter.update("transcribe_tracks", 0, total=2)
    reporter.update("transcribe_audio:a", 10, total=20)
    reporter.update("transcribe_audio:b", 5, total=10)
    assert job.snapshot()["step_progress"]["fraction"] == 0.0
    reporter.update("transcribe_tracks", 1, total=2)
    reporter.end("transcribe_audio:a")
    assert job.snapshot()["step_progress"]["fraction"] == 0.5
    assert job.snapshot()["step_progress"]["current"] == 1


def test_a_total_given_once_holds_for_later_updates() -> None:
    job, reporter = _running("balance_tracks")
    reporter.update("balance_tracks", 0, total=4)
    reporter.update("balance_tracks", 3)
    assert job.snapshot()["step_progress"]["fraction"] == 0.75


def test_a_child_without_a_total_leaves_the_key_out() -> None:
    job, reporter = _running("transcribe_tracks")
    reporter.update("transcribe_audio:a", 0, total=None)
    reporter.update("transcribe_audio:a", 3, total=None)
    assert "step_progress" not in job.snapshot()


def test_the_step_counter_task_is_not_a_step_figure() -> None:
    job, reporter = _running("clean_audio")
    reporter.update("pipeline", 3, total=5)
    assert "step_progress" not in job.snapshot()


def test_seconds_come_from_children_only_when_the_step_counts_nothing() -> None:
    job, reporter = _running("master_loudness")
    reporter.update("master_loudnorm", 10, total=20)
    assert job.snapshot()["step_progress"] == {
        "step": "master_loudness",
        "unit": "seconds",
        "current": 10,
        "total": 20,
        "fraction": 0.5,
        "eta_sec": None,
    }


def test_fraction_is_the_raw_ratio_when_a_later_child_grows_the_total() -> None:
    job, reporter = _running("master_loudness")
    reporter.update("master_loudnorm", 20, total=20)
    reporter.end("master_loudnorm")
    reporter.update("master_qc_measure", 0, total=30)
    snap = job.snapshot()["step_progress"]
    assert (snap["current"], snap["total"]) == (20, 50)
    assert snap["fraction"] == 0.4


def test_fraction_does_not_fall_while_the_total_is_unchanged() -> None:
    job, reporter = _running("master_loudness")
    reporter.update("master_loudnorm", 20, total=40)
    reporter.update("master_loudnorm", 10, total=40)
    assert job.snapshot()["step_progress"]["fraction"] == 0.5


def test_eta_uses_the_fraction_the_bar_shows() -> None:
    job, reporter = _running("master_loudness", ran_for=30.0)
    reporter.update("master_loudnorm", 20, total=40)
    reporter.update("master_loudnorm", 10, total=40)
    snap = job.snapshot()["step_progress"]
    assert (snap["fraction"], snap["eta_sec"]) == (0.5, 30)


@pytest.mark.parametrize("child", ["audibility", "low-audibility", "analyze_silence", "a"])
def test_only_media_seconds_children_feed_the_figure(child: str) -> None:
    job, reporter = _running("reconcile_transcript", ran_for=30.0)
    reporter.update(child, 300, total=1000)
    assert "step_progress" not in job.snapshot()


def test_a_failed_or_cancelled_child_is_not_credited_as_done() -> None:
    job, reporter = _running("master_loudness")
    reporter.update("master_loudnorm", 4, total=40)
    reporter.fail("master_loudnorm", message="x", phase="running")
    assert "step_progress" not in job.snapshot()
    reporter.update("master_qc_measure", 1, total=10)
    reporter.cancel("master_qc_measure")
    assert "step_progress" not in job.snapshot()


@pytest.mark.parametrize("total", [1, 0])
def test_a_single_unit_step_has_no_figure(total: int) -> None:
    job, reporter = _running("transcribe_tracks")
    reporter.update("transcribe_tracks", 0, total=total)
    assert "step_progress" not in job.snapshot()


def test_current_is_never_negative() -> None:
    job, reporter = _running("transcribe_tracks")
    reporter.update("transcribe_tracks", -1, total=3)
    assert job.snapshot()["step_progress"]["current"] == 0


def test_a_cancel_request_hides_the_figure() -> None:
    job, reporter = _running("transcribe_tracks")
    reporter.update("transcribe_tracks", 1, total=2)
    job.cancel_requested = True
    assert "step_progress" not in job.snapshot()


@pytest.mark.parametrize("how", ["fail", "cancel"])
def test_the_steps_own_task_failing_or_cancelling_drops_its_figure(how: str) -> None:
    job, reporter = _running("transcribe_tracks")
    reporter.update("transcribe_tracks", 1, total=2)
    if how == "fail":
        reporter.fail("transcribe_tracks", message="x", phase="running")
    else:
        reporter.cancel("transcribe_tracks")
    assert job._step_own is None


def test_eta_after_enough_seconds_of_one_child() -> None:
    job, reporter = _running("master_loudness", ran_for=30.0)
    reporter.update("master_loudnorm", 10, total=40)
    assert job.snapshot()["step_progress"]["eta_sec"] == 90


def test_no_eta_while_two_children_run_side_by_side() -> None:
    job, reporter = _running("master_loudness", ran_for=30.0)
    reporter.update("master_loudnorm", 10, total=40)
    reporter.update("master_qc_measure", 10, total=40)
    assert job.snapshot()["step_progress"]["eta_sec"] is None


@pytest.mark.parametrize(
    ("unit", "fraction", "elapsed", "expected"),
    [
        ("seconds", 0.5, 20.0, 20),
        ("seconds", 0.25, 12.0, 36),
        ("seconds", 0.149, 60.0, None),
        ("seconds", 0.15, 8.0, 45),
        ("seconds", 0.5, 7.9, None),
        ("seconds", 1.0, 30.0, None),
        ("tracks", 0.5, 60.0, None),
        ("items", 0.5, 60.0, None),
    ],
)
def test_eta_only_for_seconds_past_both_thresholds(
    unit: str, fraction: float, elapsed: float, expected: int | None
) -> None:
    assert step_eta_sec(unit, fraction, elapsed) == expected


@pytest.mark.parametrize("way", ["running", "completed", "fail", "cancel", "terminal"])
def test_cleared_when_the_step_ends_or_the_job_does(way: str) -> None:
    job, reporter = _running("transcribe_tracks")
    reporter.update("transcribe_tracks", 1, total=2)
    reporter.update("master_loudnorm", 5, total=10)
    assert "step_progress" in job.snapshot()
    if way == "running":
        reporter.message("pipeline", "Running align_tracks")
    elif way == "completed":
        reporter.update("pipeline", 1, total=5, message="Completed transcribe_tracks: 2 tracks")
    elif way == "fail":
        reporter.fail("pipeline", message="boom", phase="running")
    elif way == "cancel":
        reporter.cancel("pipeline", message="stopped")
    else:
        job.status = "ok"
        job.snapshot()
    assert job._step_own is None
    assert job._step_live == {}
    assert job._step_settled == (0, 0)
    assert "step_progress" not in job.snapshot()


def test_the_next_step_starts_from_nothing() -> None:
    job, reporter = _running("transcribe_tracks")
    reporter.update("transcribe_tracks", 2, total=2)
    reporter.update("pipeline", 1, total=5, message="Completed transcribe_tracks: 2 tracks")
    reporter.message("pipeline", "Running balance_tracks")
    reporter.update("balance_tracks", 1, total=4)
    assert job.snapshot()["step_progress"]["fraction"] == 0.25


def test_a_step_that_already_ended_reports_nothing_late() -> None:
    job, reporter = _running("transcribe_tracks")
    job.steps[-1].status = "ok"
    reporter.update("transcribe_tracks", 1, total=2)
    assert "step_progress" not in job.snapshot()


@pytest.mark.parametrize("kind", ["render_preview", "export", "split_speakers", "agent"])
def test_other_job_kinds_never_carry_it(kind: str) -> None:
    job = Job(id="k", kind=kind, status="running", tool_id="t")  # type: ignore[arg-type]
    job.started_at = time.monotonic()
    job.steps.append(StepTiming(name="x", started_at=job.started_at))
    JobProgressReporter(job).update("x", 1, total=2)
    assert "step_progress" not in job.snapshot()


def test_the_guest_projection_stays_a_fixed_whitelist() -> None:
    job, reporter = _running("transcribe_tracks")
    reporter.update("transcribe_tracks", 1, total=2)
    assert set(guest_job_projection(job)) == {
        "id",
        "status",
        "current",
        "total",
        "message",
        "error",
    }


def test_the_running_and_completed_wire_strings_are_unchanged() -> None:
    job, reporter = _running("transcribe_tracks")
    assert job.message == "Running transcribe_tracks"
    reporter.update("pipeline", 1, total=5, message="Completed transcribe_tracks: 2 tracks")
    assert job.message == "Completed transcribe_tracks: 2 tracks"
