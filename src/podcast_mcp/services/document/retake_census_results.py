"""Wire shape of the owner retake census score report."""

from typing_extensions import TypedDict


class RetakeScoreReport(TypedDict):
    census_id: str
    candidate_count: int
    non_review_pending_ids: list[str]
    all_pending_review_required: bool
    true_retake_n: int
    not_retake_n: int
    unresolved_retake_ids: list[str]
    missing_retake_ids: list[str]
    precision: float | None
    true_over_all_lower_bound: float | None
    semantic_complete: bool
    suggested_available_n: int
    known_kept_word_cut_n: int
    known_no_kept_word_cut_n: int
    unknown_kept_word_ids: list[str]
    zero_kept_word_cuts: bool | None
    join_pass_n: int
    join_nonpass_n: int
    unknown_join_ids: list[str]
    join_evidence_complete: bool
    all_candidate_joins_pass: bool | None
    proposed_precision: float
    meets_proposed_precision: bool | None
    complete: bool
    meets_proposed_counts: bool | None
