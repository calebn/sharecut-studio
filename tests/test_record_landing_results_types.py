import ast
import io
import tokenize
import typing
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from podcast_mcp.services.collaboration import share_record_mint
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import landing, landing_base, landing_deferred, landing_drift
from podcast_mcp.services.record import landing_results as results
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_deferred import _item_from_deferred
from podcast_mcp.services.record.landing_results import (
    DeferredLandItem,
    DiscardTakeResult,
    LandMutation,
    LandResult,
    RoomToneAsk,
)
from podcast_mcp.services.record.landing_rollback import PriorRegistration, prior_to_json
from podcast_mcp.services.record.track_match import TrackMatch
from podcast_mcp.services.record.upload import RecordUploadService
from test_record_landing import _ack, _cmd, _consent_room, _isolate, _land_session, _seed

FULL_ORDER = [
    "session_id",
    "clips",
    "comments",
    "staged",
    "align_fallback",
    "ingest_suggest",
    "drift_ms",
    "drift",
    "deferred_rollbacks_pending",
    "room_tone_asks",
]
EMPTY_ORDER = [
    "session_id",
    "clips",
    "comments",
    "align_fallback",
    "ingest_suggest",
    "drift_ms",
    "drift",
    "deferred_rollbacks_pending",
    "room_tone_asks",
    "staged",
]
ROWS = list[dict[str, Any]]


def test_module_shape():
    source = Path(results.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert "__future__" not in {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert ast.get_docstring(tree) is None
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            assert ast.get_docstring(node) is None
    assert not [
        t
        for t in tokenize.generate_tokens(io.StringIO(source).readline)
        if t.type == tokenize.COMMENT
    ]
    assert "from typing_extensions import TypedDict" in source


def test_module_defines_only_the_five_types():
    tree = ast.parse(Path(results.__file__).read_text(encoding="utf-8"))
    assert [type(n) for n in tree.body] == [
        ast.ImportFrom,
        ast.ImportFrom,
        ast.ImportFrom,
        ast.ClassDef,
        ast.ClassDef,
        ast.ClassDef,
        ast.ClassDef,
        ast.ClassDef,
    ]
    imports = [
        (n.module, [(a.name, a.asname) for a in n.names])
        for n in tree.body
        if isinstance(n, ast.ImportFrom)
    ]
    assert imports == [
        ("typing", [("Any", None), ("NotRequired", None)]),
        ("typing_extensions", [("TypedDict", None)]),
        ("podcast_mcp.services.record.landing_rollback", [("PriorRegistration", None)]),
    ]
    names = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
    assert names == [
        "RoomToneAsk",
        "LandResult",
        "DiscardTakeResult",
        "LandMutation",
        "DeferredLandItem",
    ]


def _annotations(module, wanted):
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign):
            continue
        target = ast.unparse(node.target)
        if target in wanted:
            found.append((target, ast.unparse(node.annotation)))
    return found


def test_local_and_attribute_annotations_are_pinned():
    assert _annotations(landing_base, {"self._plan"}) == [
        ("self._plan", "Mapping[str, TrackMatch] | None")
    ]
    assert _annotations(landing_deferred, {"due", "drop"}) == [
        ("due", "list[DeferredLandItem]"),
        ("drop", "list[DeferredLandItem]"),
    ]
    assert _annotations(share_record_mint, {"landed"}) == [("landed", "Mapping[str, Any] | None")]


def test_keys_are_required_except_staged_comments():
    for td in (LandResult, DiscardTakeResult, DeferredLandItem):
        assert td.__required_keys__ == set(td.__annotations__)
        assert td.__optional_keys__ == frozenset()
    assert LandMutation.__optional_keys__ == {"staged_comments"}
    assert LandMutation.__required_keys__ == {"clips", "comments", "accepted", "staged"}


def test_hints_are_pinned():
    hints = typing.get_type_hints
    assert hints(LandResult) == {
        "session_id": str,
        "clips": ROWS,
        "comments": ROWS,
        "staged": ROWS,
        "align_fallback": bool,
        "ingest_suggest": bool,
        "drift_ms": float | None,
        "drift": ROWS,
        "deferred_rollbacks_pending": int | None,
        "room_tone_asks": list[RoomToneAsk],
    }
    assert list(LandResult.__annotations__) == FULL_ORDER
    assert list(DiscardTakeResult.__annotations__) == [*FULL_ORDER, "discarded_take"]
    assert hints(DiscardTakeResult) == {**hints(LandResult), "discarded_take": int}
    assert hints(LandMutation) == {
        "clips": ROWS,
        "comments": ROWS,
        "accepted": ROWS,
        "staged": ROWS,
        "staged_comments": ROWS,
    }
    assert hints(DeferredLandItem) == {
        "take_index": int,
        "participant_id": str,
        "segment_index": int,
        "file_sha256": str,
        "rel": str,
        "raw_revision": tuple[int, ...] | None,
        "prior": PriorRegistration,
        "attempts": int,
    }


def test_return_hints():
    hints = typing.get_type_hints
    svc = RecordLandingService
    assert hints(svc.land)["return"] is LandResult
    assert hints(svc._land_locked)["return"] is LandResult
    assert hints(svc._land_planned)["return"] is LandResult
    assert hints(svc.delete_take)["return"] is DiscardTakeResult
    assert hints(svc._delete_take_locked)["return"] is DiscardTakeResult
    assert hints(svc._track_matches)["return"] == Mapping[str, TrackMatch]
    assert (
        hints(landing_drift._acked_recorded_by_take)["return"]
        == Mapping[int, Mapping[str, list[dict[str, Any]]]]
    )
    assert hints(_item_from_deferred)["return"] is DeferredLandItem
    assert hints(svc._rollback_stale)["stale"] == Sequence[Mapping[str, Any]]
    for method in (
        svc._moot_reason,
        svc._rollback_applies,
        svc._ack_generation_current,
        svc._copied_raw_matches,
    ):
        assert hints(method)["item"] == Mapping[str, Any]


def test_mutate_closure_returns_land_mutation():
    tree = ast.parse(Path(landing.__file__).read_text(encoding="utf-8"))
    planned = next(
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_land_planned"
    )
    closures = [
        n for n in ast.walk(planned) if isinstance(n, ast.FunctionDef) and n.name == "mutate"
    ]
    assert [ast.unparse(n.returns) for n in closures] == ["LandMutation"]


def test_land_keeps_the_full_order_and_is_strict(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    _room, out = _land_session(ws)
    assert type(out) is dict
    assert out["clips"]
    assert list(out) == FULL_ORDER
    assert [list(c) for c in out["clips"]] == [
        [
            "clip_id",
            "track_id",
            "source_id",
            "participant_id",
            "take_index",
            "segment_index",
            "timeline_start",
            "duration_s",
            "raw_path",
        ]
    ]
    TypeAdapter(LandResult).validate_python(out, strict=True)


def test_nothing_to_land_keeps_its_own_order(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    ShareService(ws).create_record_room()
    out = RecordLandingService(ws).land(align=lambda _p: None)
    assert list(out) == EMPTY_ORDER
    assert set(out) == set(LandResult.__annotations__)
    assert out["clips"] == out["comments"] == out["staged"] == []
    TypeAdapter(LandResult).validate_python(out, strict=True)


def test_delete_take_puts_discarded_take_last(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    svc.submit(_cmd("Start"), now_wall_ms=2_000)
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    uploader = RecordUploadService(ws.project)
    for take in (0, 1):
        _ack(
            uploader,
            session_id=room["session_id"],
            take=take,
            pid=guest,
            segment=0,
            join_offset_ms=0,
        )
    RecordLandingService(ws).land(align=lambda _p: None)
    inner: list[dict[str, Any]] = []
    real = RecordLandingService._land_locked

    def spy(self, **kw):
        inner.append(real(self, **kw))
        return inner[-1]

    monkeypatch.setattr(RecordLandingService, "_land_locked", spy)
    out = RecordLandingService(ws).delete_take(0)
    assert len(inner) == 1
    assert out is not inner[0]
    assert "discarded_take" not in inner[0]
    assert list(inner[0]) == EMPTY_ORDER  # The take that stays isn't landed again.
    assert {k: v for k, v in out.items() if k != "discarded_take"} == inner[0]
    assert list(out) == [*EMPTY_ORDER, "discarded_take"]
    assert set(out) == set(DiscardTakeResult.__annotations__)
    assert out["discarded_take"] == 0
    TypeAdapter(DiscardTakeResult).validate_python(out, strict=True)


def test_delete_last_take_keeps_the_empty_order(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Stop"), now_wall_ms=1_000)
    _ack(
        RecordUploadService(ws.project),
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
    )
    RecordLandingService(ws).land(align=lambda _p: None)
    inner: list[dict[str, Any]] = []
    real = RecordLandingService._land_locked

    def spy(self, **kw):
        inner.append(real(self, **kw))
        return inner[-1]

    monkeypatch.setattr(RecordLandingService, "_land_locked", spy)
    out = RecordLandingService(ws).delete_take(0)
    assert out is not inner[0]
    assert "discarded_take" not in inner[0]
    assert list(out) == [*EMPTY_ORDER, "discarded_take"]
    assert set(out) == set(DiscardTakeResult.__annotations__)
    assert out["clips"] == out["comments"] == out["staged"] == []
    TypeAdapter(DiscardTakeResult).validate_python(out, strict=True)


def test_land_passes_a_float_drift_through(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    ShareService(ws).create_record_room()
    out = RecordLandingService(ws).land(align=lambda _p: None, drift_ms=12.5)
    assert out["drift_ms"] == 12.5
    TypeAdapter(LandResult).validate_python(out, strict=True)


def test_item_from_deferred_is_strict_and_ordered():
    prior = PriorRegistration("t1", "src", "raw/a.wav", False, True, None, (), None)
    row = {
        "take_index": 2,
        "participant_id": "p_aa",
        "segment_index": 1,
        "file_sha256": "f" * 64,
        "raw_rel": "raw/a.wav",
        "raw_revision": "[1, 2, 3, 4]",
        "prior_json": prior_to_json(prior),
        "deferred_ns": 5,
        "attempts": 1,
        "retry_after_ns": 0,
    }
    item = _item_from_deferred(row)
    assert list(item) == list(DeferredLandItem.__annotations__)
    assert item["raw_revision"] == (1, 2, 3, 4)
    assert item["prior"] == prior
    TypeAdapter(DeferredLandItem).validate_python(item, strict=True)
    empty = _item_from_deferred({**row, "raw_revision": "[]", "attempts": None})
    assert empty["raw_revision"] is None
    assert empty["attempts"] == 0
    TypeAdapter(DeferredLandItem).validate_python(empty, strict=True)
    stringy = _item_from_deferred({**row, "take_index": "2", "segment_index": "1", "attempts": "1"})
    assert stringy["take_index"] == 2
    assert stringy["segment_index"] == 1
    assert stringy["attempts"] == 1
    TypeAdapter(DeferredLandItem).validate_python(stringy, strict=True)
