"""The de-bleed, handoff cut and reconcile TypedDicts match the pinned wire output."""

import ast
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from podcast_mcp.services.document import (
    DebleedTracksResult,
    ReconcileTranscriptPreview,
    ReconcileTranscriptResult,
    SetTrackDebleedResult,
    SuggestHandoffCut,
)
from podcast_mcp.services.document import analysis_edit_results as results
from podcast_mcp.services.document.analysis_edit_results import (
    DebleedTrackOutcomeWire,
    ReconcileReattributeRow,
    ReconcileSuppressRow,
    ReconcileWordRow,
)
from test_analysis_handoff_cut_wire import _HANDOFF_CASES
from test_analysis_reconcile_wire import _CASES as _RECONCILE_CASES

pytestmark = pytest.mark.unscoped_ok

_RECONCILE_FIELDS = {
    "suppress",
    "suppress_count",
    "unsuppress",
    "unsuppress_count",
    "reattribute",
    "reattribute_count",
    "status_updates",
    "reconciliation",
}
_WORD_ROW = {
    "track_id",
    "source_id",
    "word_index",
    "text",
    "start",
    "end",
    "audibility_status",
}


def _shape(td: type) -> tuple[set[str], set[str]]:
    return set(td.__required_keys__), set(td.__optional_keys__)


@pytest.mark.parametrize(
    ("td", "required", "optional"),
    [
        (
            DebleedTrackOutcomeWire,
            {
                "track_id",
                "status",
                "reason",
                "reduction_db",
                "bleed_before_db",
                "bleed_after_db",
                "span_count",
            },
            set(),
        ),
        (
            DebleedTracksResult,
            {"applied_count", "cached_count", "unchanged_count", "skipped_count", "tracks"},
            set(),
        ),
        (SetTrackDebleedResult, {"track_id", "enabled", "debleed_disabled"}, set()),
        (ReconcileWordRow, _WORD_ROW, set()),
        (ReconcileSuppressRow, {*_WORD_ROW, "dominant_track", "reason"}, set()),
        (
            ReconcileReattributeRow,
            {*_WORD_ROW, "dominant_track", "reason", "attributed_to_track"},
            set(),
        ),
        (ReconcileTranscriptPreview, {*_RECONCILE_FIELDS, "applied"}, set()),
        (ReconcileTranscriptResult, {*_RECONCILE_FIELDS, "applied"}, set()),
        (
            SuggestHandoffCut,
            {
                "track_id",
                "track_ids",
                "timebase",
                "keep_left_end",
                "keep_right_start",
                "islands",
                "out_island",
                "in_island",
                "cut_start",
                "cut_end",
                "retained_air_after_left_sec",
                "retained_air_before_right_sec",
                "use_inaudible_opt",
                "ok",
                "warnings",
                "hint",
            },
            set(),
        ),
    ],
)
def test_required_and_optional_keys(td, required, optional):
    assert _shape(td) == (required, optional)


def test_module_has_no_future_import():
    tree = ast.parse(Path(results.__file__).read_text(encoding="utf-8"))
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert "__future__" not in {n.module for n in imports}


def test_typed_dicts_come_from_typing_extensions():
    source = Path(results.__file__).read_text(encoding="utf-8")
    assert "from typing_extensions import TypedDict" in source


@pytest.mark.parametrize("name", list(_RECONCILE_CASES))
def test_reconcile_pins_validate(name):
    expected = _RECONCILE_CASES[name][3]
    adapter = TypeAdapter(ReconcileTranscriptPreview | ReconcileTranscriptResult)
    validated = adapter.validate_python(expected)
    assert adapter.dump_python(validated, mode="json") == expected


@pytest.mark.parametrize("name", list(_HANDOFF_CASES))
def test_handoff_cut_pins_validate(name):
    expected = _HANDOFF_CASES[name][-1]
    adapter = TypeAdapter(SuggestHandoffCut)
    validated = adapter.validate_python(expected)
    assert adapter.dump_python(validated, mode="json") == expected
