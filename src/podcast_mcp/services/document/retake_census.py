"""Owner-only census and semantic ratings for existing repetition/restart proposals.

The golden-ear builder still owns proposal generation and pair rendering. This
module records the complete population and never interprets an A/B preference
as a semantic retake label.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import IO, Any, Literal

from podcast_mcp.edits.pending_preview import preview_window_for_edit
from podcast_mcp.edits.tighten_reasons import REPETITION_REASON_PREFIX, RESTART_REASON_PREFIX
from podcast_mcp.models import EditDecisionType, EpisodeProject
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import sha256_file, short_digest

from .golden_ear_results import PairRow
from .retake_census_results import RetakeScoreReport

RETAKE_CLASSES = ("repetition", "restart")
CENSUS_FILENAME = "retake_census.json"
RETAKE_ANSWERS_FILENAME = "retake_answers.csv"
PROPOSED_PRECISION = 0.95
ANSWER_FIELDS = ("census_id", "edit_id", "true_retake", "kept_word_cut")
_RATINGS = frozenset({"yes", "no", "unknown"})
_JOIN_VERDICTS = frozenset({"pass", "review", "fail"})
PreviewStatus = Literal["non_remove", "unavailable", "not_rendered", "render_failed", "rendered"]


@dataclass
class CensusCandidate:
    edit_id: str
    reason: str
    track_id: str
    source_id: str | None
    timebase: str
    start: float
    end: float
    source_timeline_span: dict[str, Any] | None
    edit_type: str
    applied: bool
    review_required: bool
    preview_status: PreviewStatus
    preview_reason: str | None = None
    pair_id: str | None = None
    suggested_file: str | None = None
    suggested_sha256: str | None = None
    join_verdict: str | None = None
    join_reason: str | None = None
    source_specific_join: bool = False


class RetakeCensus:
    """Full saved pending population, collected before any pair-selection filtering."""

    def __init__(self, project: EpisodeProject, *, pad_sec: float) -> None:
        self.rows: dict[str, CensusCandidate] = {}
        source_specific_tracks = {clip.track_id for clip in project.clips if clip.source_id}
        for edit in project.edit_decisions:
            reason = edit.reason or ""
            if (
                edit.applied
                or edit.track_id is None
                or not reason.startswith((REPETITION_REASON_PREFIX, RESTART_REASON_PREFIX))
            ):
                continue
            if edit.id in self.rows:
                raise CodedValueError(
                    "duplicate edit ID in retake census", code="retake_census_duplicate_id"
                )
            row = CensusCandidate(
                edit_id=edit.id,
                reason=reason,
                track_id=edit.track_id,
                source_id=edit.source_id,
                timebase=edit.timebase,
                start=edit.start,
                end=edit.end,
                source_timeline_span=edit.source_timeline_span.model_dump(mode="json")
                if edit.source_timeline_span
                else None,
                edit_type=edit.type.value,
                applied=edit.applied,
                review_required=edit.review_required,
                preview_status="not_rendered",
                # The existing pair join-quality probe addresses track/source time,
                # not a particular source recording. Don't certify ambiguous rows.
                source_specific_join=(
                    edit.source_id is not None
                    or edit.track_id in source_specific_tracks
                    or edit.timebase != "source"
                ),
            )
            if edit.type != EditDecisionType.REMOVE:
                row.preview_status = "non_remove"
                row.preview_reason = "Golden-ear A/B renders remove proposals only"
            else:
                try:
                    window = preview_window_for_edit(project, edit, pad_sec=pad_sec)
                    if window.suggest_reason:
                        row.preview_status = "unavailable"
                        row.preview_reason = window.suggest_reason
                except (OSError, ValueError, KeyError) as exc:
                    row.preview_status = "unavailable"
                    row.preview_reason = f"{type(exc).__name__}: {exc}"
            self.rows[edit.id] = row

    def renderable(self, edit_id: str) -> bool:
        return self.rows[edit_id].preview_status == "not_rendered"

    def render_failed(self, edit_id: str, reason: str) -> None:
        row = self.rows[edit_id]
        row.preview_status = "render_failed"
        row.preview_reason = reason

    def rendered(self, pair: PairRow, pair_dir: Path) -> None:
        row = self.rows[pair["edit_id"]]
        row.preview_status = "rendered"
        row.pair_id = pair["id"]
        row.suggested_file = pair["edit_file"]
        row.suggested_sha256 = sha256_file(pair_dir / row.suggested_file)
        if row.source_specific_join:
            row.join_reason = (
                "Existing join metric cannot bind this candidate to an exact source recording"
            )
        else:
            quality = pair["join_quality"]
            row.join_verdict = quality["verdict"]
            if quality["verdict"] == "error":
                row.join_reason = quality["error"]

    def write(self, root: Path, *, run: dict[str, Any]) -> None:
        # The stable candidate IDs are kept as-is. Bind ratings to this exact
        # census too, since one ID can outlive a boundary move or a new render.
        payload = {"run": run, "rows": [asdict(row) for row in self.rows.values()]}
        census_id = _census_id(payload)
        write_json_atomic(root / CENSUS_FILENAME, {"census_id": census_id, **payload})

        def write_csv(handle: IO[bytes]) -> None:
            wrapper = io.TextIOWrapper(handle, encoding="utf-8", newline="")
            try:
                writer = csv.DictWriter(wrapper, fieldnames=list(ANSWER_FIELDS))
                writer.writeheader()
                writer.writerows(
                    {"census_id": census_id, "edit_id": edit_id} for edit_id in self.rows
                )
                wrapper.flush()
            finally:
                wrapper.detach()

        atomic_write(root / RETAKE_ANSWERS_FILENAME, write_csv)


def _census_id(payload: dict[str, Any]) -> str:
    return short_digest(json.dumps(payload, sort_keys=True, separators=(",", ":")), length=64)


def _load_rows(root: Path) -> tuple[str, dict[str, dict[str, Any]]]:
    census = load_json_object(root / CENSUS_FILENAME)
    if census is None:
        raise FileNotFoundError(f"missing {CENSUS_FILENAME}")
    census_id = census.get("census_id")
    payload = {k: v for k, v in census.items() if k != "census_id"}
    if census_id != _census_id(payload) or not isinstance(payload.get("rows"), list):
        raise CodedValueError("invalid retake census fingerprint", code="retake_census_invalid")
    assert isinstance(census_id, str)
    rows: dict[str, dict[str, Any]] = {}
    pairs: set[str] = set()
    for row in payload["rows"]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("edit_id"), str)
            or not row["edit_id"]
            or row["edit_id"] in rows
        ):
            raise CodedValueError(
                "invalid or duplicate retake census edit ID", code="retake_census_invalid"
            )
        if row.get("preview_status") == "rendered":
            pair = row.get("pair_id")
            if (
                not isinstance(pair, str)
                or not re.fullmatch(r"pair_\d{3}", pair)
                or pair in pairs
                or row.get("suggested_file") not in {"1.wav", "2.wav"}
                or not isinstance(row.get("suggested_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", row["suggested_sha256"])
            ):
                raise CodedValueError(
                    "invalid rendered retake pair association", code="retake_census_invalid"
                )
            pairs.add(pair)
        elif row.get("preview_status") not in {
            "non_remove",
            "unavailable",
            "not_rendered",
            "render_failed",
        }:
            raise CodedValueError("invalid retake preview status", code="retake_census_invalid")
        rows[row["edit_id"]] = row
    return census_id, rows


def _read_ratings(
    path: Path, census_id: str, rows: dict[str, dict[str, Any]]
) -> Mapping[str, tuple[str, str]]:
    answers: dict[str, tuple[str, str]] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != list(ANSWER_FIELDS):
            raise CodedValueError("unexpected retake rating columns", code="retake_answers_invalid")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise CodedValueError("malformed retake rating row", code="retake_answers_invalid")
            edit_id = row["edit_id"]
            if row["census_id"] != census_id or edit_id not in rows or edit_id in answers:
                raise CodedValueError(
                    "wrong census or unknown/duplicate edit ID", code="retake_answers_invalid"
                )
            truth, kept = row["true_retake"], row["kept_word_cut"]
            if truth not in _RATINGS | {""} or kept not in _RATINGS | {""}:
                raise CodedValueError(
                    "retake ratings must be yes, no, unknown or blank",
                    code="retake_answers_invalid",
                )
            if rows[edit_id]["preview_status"] != "rendered" and kept in {"yes", "no"}:
                raise CodedValueError(
                    "kept-word rating requires an actual Suggested WAV",
                    code="retake_answers_invalid",
                )
            answers[edit_id] = truth, kept
    return answers


def _suggested_available(root: Path, row: dict[str, Any]) -> bool:
    if row["preview_status"] != "rendered":
        return False
    listen = (root / "listen").resolve()
    path = (listen / row["pair_id"] / row["suggested_file"]).resolve()
    try:
        return (
            path.is_relative_to(listen)
            and path.is_file()
            and sha256_file(path) == row["suggested_sha256"]
        )
    except OSError:
        return False


def score_retake_census(out_dir: Path, answers: Path) -> RetakeScoreReport:
    """Score explicit owner semantic labels over every candidate, not sampled pairs."""
    root = out_dir.expanduser().resolve()
    census_id, rows = _load_rows(root)
    ratings = _read_ratings(answers if answers.is_absolute() else root / answers, census_id, rows)
    true_n = false_n = kept_n = kept_clear_n = join_pass_n = join_nonpass_n = 0
    unresolved: list[str] = []
    missing: list[str] = []
    kept_unknown: list[str] = []
    join_unknown: list[str] = []
    available_n = 0
    unreviewed = [
        edit_id
        for edit_id, row in rows.items()
        if row.get("applied") is not False or row.get("review_required") is not True
    ]
    for edit_id, row in rows.items():
        truth, kept = ratings.get(edit_id, ("", ""))
        true_n += truth == "yes"
        false_n += truth == "no"
        if truth == "unknown":
            unresolved.append(edit_id)
        if not truth:
            missing.append(edit_id)
        available = _suggested_available(root, row)
        available_n += available
        if not available or kept not in {"yes", "no"}:
            kept_unknown.append(edit_id)
        else:
            kept_n += kept == "yes"
            kept_clear_n += kept == "no"
        verdict = row.get("join_verdict")
        if not available or verdict not in _JOIN_VERDICTS:
            join_unknown.append(edit_id)
        else:
            join_pass_n += verdict == "pass"
            join_nonpass_n += verdict != "pass"
    n = len(rows)
    semantic_complete = n > 0 and true_n + false_n == n
    kept_complete = n > 0 and not kept_unknown
    join_complete = n > 0 and not join_unknown
    precision = true_n / n if semantic_complete else None
    zero_kept = False if kept_n else True if kept_complete else None
    joins_pass = False if join_nonpass_n else True if join_complete else None
    complete = semantic_complete and kept_complete and join_complete
    return {
        "census_id": census_id,
        "candidate_count": n,
        "non_review_pending_ids": unreviewed,
        "all_pending_review_required": n > 0 and not unreviewed,
        "true_retake_n": true_n,
        "not_retake_n": false_n,
        "unresolved_retake_ids": unresolved,
        "missing_retake_ids": missing,
        "precision": precision,
        "true_over_all_lower_bound": true_n / n if n else None,
        "semantic_complete": semantic_complete,
        "suggested_available_n": available_n,
        "known_kept_word_cut_n": kept_n,
        "known_no_kept_word_cut_n": kept_clear_n,
        "unknown_kept_word_ids": kept_unknown,
        "zero_kept_word_cuts": zero_kept,
        "join_pass_n": join_pass_n,
        "join_nonpass_n": join_nonpass_n,
        "unknown_join_ids": join_unknown,
        "join_evidence_complete": join_complete,
        "all_candidate_joins_pass": joins_pass,
        "proposed_precision": PROPOSED_PRECISION,
        "meets_proposed_precision": precision >= PROPOSED_PRECISION
        if precision is not None
        else None,
        "complete": complete,
        "meets_proposed_counts": (
            precision is not None
            and precision >= PROPOSED_PRECISION
            and bool(zero_kept)
            and bool(joins_pass)
            and not unreviewed
        )
        if complete
        else None,
    }
