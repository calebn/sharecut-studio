"""Scoring and answer-rollup helpers for the blind golden-ear A/B harness."""

from __future__ import annotations

import csv
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from podcast_mcp.util.atomic_json import load_json_object

from .golden_ear_results import AcceptanceRollup, PerClassRollups, ScoreReport

DEFAULT_LIMIT = 40
# Repetition/restart proposals use the same pending-preview A/B harness as
# fillers and pauses.  They remain review-required in the tighten path.
ALLOWED_CLASSES = ("filler", "pause", "repetition", "restart")
PREFER_EDIT_GATED_MIN = 0.90
GATED_N_FLOOR = 2
LISTEN_DIRNAME = "listen"
_PREFER_TIE = frozenset({"tie", "same", "either"})
_LEFTOVER_YES = frozenset({"yes", "y", "true", "1"})
_LEFTOVER_NO = frozenset({"no", "n", "false", "0"})


def min_gated_n_for(limit: int) -> int:
    return 1 if int(limit) < GATED_N_FLOOR else GATED_N_FLOOR


def _normalize_prefer(raw: str, meta: Mapping[str, Any]) -> str | None:
    text = raw.strip().lower().replace("_", "-").replace(" ", "")
    if not text:
        return None
    if text in _PREFER_TIE:
        return "tie"
    if text in {"1", "2"}:
        filename = f"{text}.wav"
        if filename == str(meta.get("edit_file") or ""):
            return "edit"
        if filename == str(meta.get("leave_file") or ""):
            return "leave-in"
        return None
    return None


def _normalize_leftover(raw: str) -> bool | None:
    text = raw.strip().lower()
    if text in _LEFTOVER_YES:
        return True
    if text in _LEFTOVER_NO:
        return False
    return None


def _read_answers(answers_path: Path) -> Mapping[str, Mapping[str, str | None]]:
    rows: dict[str, Mapping[str, str | None]] = {}
    with answers_path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            pair_id = (row.get("pair_id") or "").strip()
            if not pair_id or pair_id in rows:
                continue
            rows[pair_id] = row
    return rows


def _resolve_answers_path(root: Path, answers: Path) -> Path:
    answers_path = Path(answers).expanduser()
    if not answers_path.is_absolute():
        answers_path = root / answers_path
    if answers_path.is_file():
        return answers_path
    listen_fallback = root / LISTEN_DIRNAME / "answers.csv"
    if listen_fallback.is_file() and answers_path.name == "answers.csv":
        return listen_fallback
    raise FileNotFoundError(f"answers file not found: {answers_path}")


def _score_answer_rows(
    pairs: Mapping[str, Mapping[str, Any]],
    answer_rows: Mapping[str, Mapping[str, str | None]],
) -> tuple[list[dict[str, Any]], int, int, bool]:
    scored: list[dict[str, Any]] = []
    missing_n = 0
    leftover_fails = 0
    incomplete = False
    for pair_id, meta in pairs.items():
        row = answer_rows.get(pair_id) or {}
        prefer = _normalize_prefer(row.get("prefer") or "", meta)
        leftover = _normalize_leftover(row.get("leftover_consonant") or "")
        missing = prefer is None
        answered = prefer is not None and leftover is not None
        if missing:
            missing_n += 1
            incomplete = True
            prefer = "leave-in"
        if leftover is None:
            leftover = True
            leftover_fails += 1
            incomplete = True
        elif leftover:
            leftover_fails += 1
        scored.append(
            {
                "id": pair_id,
                "prefer": prefer,
                "missing": missing,
                "answered": answered,
                "leftover_consonant": leftover,
                "class": meta.get("class") or "filler",
                "reason": meta.get("reason") or "",
                "track_id": meta.get("track_id") or "",
                "gated": bool(meta.get("gated")),
                "notes": row.get("notes") or "",
            }
        )
    return scored, missing_n, leftover_fails, incomplete


def _prefer_edit_rate(rows: list[dict[str, Any]]) -> float | None:
    if not rows:
        return None
    return sum(1 for r in rows if r["prefer"] == "edit") / len(rows)


def _acceptance_rollup(rows: list[dict[str, Any]]) -> AcceptanceRollup:
    answered = [row for row in rows if row["answered"]]
    return {
        "n": len(rows),
        "answered_n": len(answered),
        "missing_n": len(rows) - len(answered),
        "prefer_edit": _prefer_edit_rate(rows),
        "prefer_edit_answered": _prefer_edit_rate(answered),
        "ties": sum(1 for row in rows if row["prefer"] == "tie"),
        "leftover_consonant_fails": sum(1 for row in rows if row["leftover_consonant"]),
    }


def _evaluate_score_bars(
    *,
    scored_count: int,
    pair_count: int,
    gated_n: int,
    gated_in_key: int,
    min_gated_n: int,
    prefer_edit_gated: float | None,
    leftover_fails: int,
    missing_n: int,
    incomplete: bool,
) -> tuple[bool, list[str]]:
    gated_bar = (
        prefer_edit_gated is not None
        and prefer_edit_gated >= PREFER_EDIT_GATED_MIN
        and gated_n >= min_gated_n
        and gated_in_key >= min_gated_n
    )
    leftover_bar = leftover_fails == 0
    complete_bar = missing_n == 0 and not incomplete
    passed = gated_bar and leftover_bar and complete_bar
    fail_reasons: list[str] = []
    if not gated_bar:
        if prefer_edit_gated is None:
            fail_reasons.append("no gated answers")
        elif gated_n < min_gated_n or gated_in_key < min_gated_n:
            fail_reasons.append(
                f"gated_n={gated_n} gated_in_key={gated_in_key} below min_gated_n={min_gated_n}"
            )
        else:
            fail_reasons.append("gated prefer-edit below 90%")
    if not leftover_bar:
        fail_reasons.append(f"{leftover_fails} leftover-consonant fail(s)")
    if missing_n:
        fail_reasons.append(f"missing_n={missing_n} pair_count={pair_count}")
    elif incomplete:
        fail_reasons.append("incomplete leftover_consonant answers")
    if not passed:
        fail_reasons.append(
            f"pair_count={pair_count} gated_n={gated_n} n_answers={scored_count - missing_n}"
        )
    return passed, fail_reasons


def score_golden_ear(out_dir: Path, answers: Path) -> ScoreReport:
    """Score a filled answers CSV against ``key.json`` in ``out_dir``."""
    root = Path(out_dir).expanduser().resolve()
    key = load_json_object(root / "key.json")
    if key is None:
        raise FileNotFoundError(f"missing key.json in {root}")
    pair_list = list(key.get("pairs") or [])
    pairs = {str(row["id"]): row for row in pair_list}
    pair_count = int(key.get("pair_count") or len(pair_list))
    limit = int(key.get("limit") or DEFAULT_LIMIT)
    min_gated_n = int(key.get("min_gated_n") or min_gated_n_for(limit))
    answers_path = _resolve_answers_path(root, answers)
    answer_rows = _read_answers(answers_path)
    scored, missing_n, leftover_fails, incomplete = _score_answer_rows(pairs, answer_rows)
    gated_rows = [r for r in scored if r["gated"]]
    per_class: dict[str, AcceptanceRollup] = {
        name: {**_acceptance_rollup([r for r in scored if r["class"] == name])}
        for name in ALLOWED_CLASSES
    }
    per_reason = {
        reason: _acceptance_rollup([row for row in scored if row["reason"] == reason])
        for reason in sorted({row["reason"] for row in scored})
    }
    per_track = {
        track_id: _acceptance_rollup([row for row in scored if row["track_id"] == track_id])
        for track_id in sorted({row["track_id"] for row in scored})
    }
    prefer_edit_gated = _prefer_edit_rate(gated_rows)
    prefer_edit_all = _prefer_edit_rate(scored)
    gated_n = len(gated_rows)
    passed, fail_reasons = _evaluate_score_bars(
        scored_count=len(scored),
        pair_count=pair_count,
        gated_n=gated_n,
        gated_in_key=sum(1 for row in pair_list if row.get("gated")),
        min_gated_n=min_gated_n,
        prefer_edit_gated=prefer_edit_gated,
        leftover_fails=leftover_fails,
        missing_n=missing_n,
        incomplete=incomplete,
    )
    return {
        "n_answers": len(scored) - missing_n,
        "gated_n": gated_n,
        "all_n": len(scored),
        "pair_count": pair_count,
        "missing_n": missing_n,
        "min_gated_n": min_gated_n,
        "prefer_edit_all": prefer_edit_all,
        "prefer_edit_gated": prefer_edit_gated,
        "per_class": cast(PerClassRollups, per_class),
        "per_reason": per_reason,
        "per_track": per_track,
        "leftover_consonant_fails": leftover_fails,
        "bar": (
            f"prefer-edit on gated cuts >= {PREFER_EDIT_GATED_MIN:.0%} "
            f"with gated_n >= {min_gated_n} and zero leftover-consonant fails"
        ),
        "pass": passed,
        "fail_reasons": fail_reasons,
    }
