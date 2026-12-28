"""contracts/ripple-scope.json: the DAW ripple preview matches what a trim saves.

The DAW draws a ripple trim on every track ``ripple_track_ids`` names before it
saves (gui/web/src/utils/ripplePreview.ts). These cases pin that scope rule and
each lane after ``plan_trim`` + ``apply_trim_geometry``; the Vitest suite reads
the same cases against the preview.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from contract_project_helpers import contract_project, contract_timing
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.program_remap import (
    remap_program_for_cut,
    remap_program_for_replace,
    shift_program_for_insert,
)
from podcast_mcp.edits.ripple import apply_trim_geometry, plan_trim, ripple_track_ids
from podcast_mcp.models import Clip, EditMode, Overlay, Program, Shot
from podcast_mcp.util.coded_error import CodedValueError

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "ripple-scope.json"
DATA = json.loads(CONTRACT.read_text(encoding="utf-8"))
SCOPE_CASES = DATA["scope_cases"]
TRIM_CASES = DATA["trim_cases"]
PROGRAM_CASES = DATA["program_cases"]


@pytest.mark.parametrize("case", SCOPE_CASES, ids=[c["name"] for c in SCOPE_CASES])
def test_ripple_scope(case: dict) -> None:
    clips = [
        Clip(
            id=cid,
            track_id=tid,
            source_id=source[0] if source else None,
            timeline_start=start,
            source_start=0.0,
            source_end=end - start,
        )
        for tid, rows in case.get("clips", {}).items()
        for cid, start, end, *source in rows
    ]
    project = contract_project(case["tracks"], clips=clips)
    assert ripple_track_ids(project, case["edited"]) == case["scope"]


@pytest.mark.parametrize("case", TRIM_CASES, ids=[c["name"] for c in TRIM_CASES])
def test_trim_lanes(case: dict) -> None:
    p = contract_project(
        DATA["trim_tracks"],
        DATA["trim_sources"],
        [
            Clip(
                id=cid,
                track_id=tid,
                source_id=rest[0] if rest else None,
                timeline_start=ts,
                source_start=ss,
                source_end=se,
                timing=contract_timing(*rest[1:]) if len(rest) > 1 else None,
            )
            for tid, rows in case["clips"].items()
            for cid, ts, ss, se, *rest in rows
        ],
    )
    trim = case["trim"]
    plan = plan_trim(p, trim["clip_id"], trim["edge"], trim["source_sec"], EditMode(trim["mode"]))
    if "error" in case:
        before = p.model_dump()
        with pytest.raises(CodedValueError) as caught:
            apply_trim_geometry(p, plan, defaults=load_defaults())
        assert caught.value.code == case["error"]
        assert p.model_dump() == before
        return
    apply_trim_geometry(p, plan, defaults=load_defaults())
    lanes = {
        tid: [
            [c.timeline_start, c.timeline_end, c.source_start, c.source_end]
            for c in sorted(
                (c for c in p.clips if c.track_id == tid), key=lambda c: c.timeline_start
            )
        ]
        for tid in case["lanes"]
    }
    assert lanes.keys() == case["lanes"].keys()
    for tid, rows in case["lanes"].items():
        assert len(lanes[tid]) == len(rows), tid
        for got, want in zip(lanes[tid], rows, strict=True):
            assert got == pytest.approx(want, abs=1e-9), tid
    for tid, ids in case.get("clip_ids", {}).items():
        output = sorted((c for c in p.clips if c.track_id == tid), key=lambda c: c.timeline_start)
        assert [c.id for c in output] == ids
        assert [c.source_id for c in output] == case["source_ids"][tid]


def contract_program(rows: dict) -> Program:
    return Program(
        shots=[
            Shot(
                id=sid,
                start=start,
                end=end,
                cam=cam,
                source=source,
                reviewed=bool(rest and rest[0]),
            )
            for sid, start, end, cam, source, *rest in rows["shots"]
        ],
        overlays=[
            Overlay(id=oid, kind=kind, start=start, end=end, ref=ref)
            for oid, kind, start, end, ref in rows["overlays"]
        ],
    )


def program_rows(program: Program) -> dict:
    return {
        "shots": [
            [s.id, s.start, s.end, s.cam, s.source, *([True] if s.reviewed else [])]
            for s in program.shots
        ],
        "overlays": [[o.id, o.kind, o.start, o.end, o.ref] for o in program.overlays],
    }


def assert_rows_close(got: list, want: list) -> None:
    assert len(got) == len(want)
    for have, expected in zip(got, want, strict=True):
        assert [v for v in have if isinstance(v, str | bool)] == [
            v for v in expected if isinstance(v, str | bool)
        ]
        assert [v for v in have if isinstance(v, float | int) and not isinstance(v, bool)] == (
            pytest.approx(
                [v for v in expected if isinstance(v, float | int) and not isinstance(v, bool)],
                abs=1e-9,
            )
        )


@pytest.mark.parametrize("case", PROGRAM_CASES, ids=[c["name"] for c in PROGRAM_CASES])
def test_program_cases(case: dict) -> None:
    program = contract_program(case["program"])
    op = case["op"]
    if op["kind"] == "cut":
        result = remap_program_for_cut(program, op["start"], op["end"])
    elif op["kind"] == "insert":
        result = shift_program_for_insert(program, op["at"], op["duration"])
    elif op["kind"] == "replace":
        result = remap_program_for_replace(program, op["from"], op["to"], op["length"])
    else:
        assert op["kind"] == "none"
        result = None
    got = program if result is None else result.program
    rows = program_rows(got)
    assert_rows_close(rows["shots"], case["expect"]["shots"])
    assert_rows_close(rows["overlays"], case["expect"]["overlays"])
    if result is not None:
        dropped = case.get("dropped", {"shots": [], "overlays": []})
        assert list(result.dropped_shots) == dropped["shots"]
        assert list(result.dropped_overlays) == dropped["overlays"]


def test_program_cases_cover_every_op_and_the_vitest_twin_reads_them() -> None:
    assert {c["op"]["kind"] for c in PROGRAM_CASES} == {"cut", "insert", "replace", "none"}
    assert len({c["name"] for c in PROGRAM_CASES}) == len(PROGRAM_CASES)
    twin = CONTRACT.parents[1] / "gui/web/src/utils/programRemap.test.ts"
    text = twin.read_text(encoding="utf-8")
    assert "contracts/ripple-scope.json" in text
    assert "program_cases" in text
