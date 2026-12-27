"""The coded-error lint flags bare refusals and leaves pydantic validators and the tree clean."""

from __future__ import annotations

import ast

from script_loader import load_script

lint = load_script("check_coded_errors")


def _flagged(source: str) -> list[tuple[str, str]]:
    return [
        (lint._raised_name(node.exc), scope) for node, scope in lint.violations(ast.parse(source))
    ]


def test_bare_refusals_are_flagged_and_validators_are_not():
    source = (
        "from pydantic import field_validator\n"
        "def a():\n    raise PermissionError('no')\n"
        "def b():\n    raise ValueError\n"
        "def c():\n    raise CodedValueError('x', code='x')\n"
        "class M:\n"
        "    @field_validator('x')\n"
        "    def v(cls, x):\n        raise ValueError('bad')\n"
    )
    assert _flagged(source) == [("PermissionError", "a"), ("ValueError", "b")]


def test_services_and_registry_raise_only_coded_refusals():
    scoped = lint.scoped_files()
    packages = {path.relative_to(lint.PACKAGE).parts[0] for path in scoped}
    assert {
        "clips",
        "edits",
        "engines",
        "feed",
        "ingest",
        "pipeline",
        "segments",
        "services",
        "util",
    } <= packages
    assert lint.check(scoped) == []


def test_extended_packages_raise_coded_value_errors(tmp_path):
    import pytest

    from podcast_mcp.clips.social import add_manual_social_clip
    from podcast_mcp.feed.urls import check_https_url
    from podcast_mcp.ingest.import_folder import scan_recorder_folder
    from podcast_mcp.models import EpisodeProject
    from podcast_mcp.pipeline.runner import select_pipeline_steps
    from podcast_mcp.segments.import_staging import SEGMENT_KIND, ImportStaging
    from podcast_mcp.segments.store import SegmentStore
    from podcast_mcp.util.coded_error import CodedValueError

    proj = EpisodeProject.create("ep", str(tmp_path))
    with pytest.raises(CodedValueError) as bad_clip:
        add_manual_social_clip(proj, track_id="host", start=2.0, end=2.0)
    assert bad_clip.value.code == "range_end_before_start"

    with pytest.raises(CodedValueError) as bad_track:
        add_manual_social_clip(proj, track_id="missing", start=1.0, end=2.0)
    assert bad_track.value.code == "track_not_found"

    with pytest.raises(CodedValueError) as bad_step:
        select_pipeline_steps(None, "nope", set())
    assert bad_step.value.code == "pipeline_only_step_unknown"

    with pytest.raises(CodedValueError) as bad_url:
        check_https_url("http://example.test/x.mp3")
    assert bad_url.value.code == "feed_value_invalid"

    empty_dir = tmp_path / "empty_rec"
    empty_dir.mkdir()
    with pytest.raises(CodedValueError) as bad_scan:
        scan_recorder_folder(empty_dir)
    assert bad_scan.value.code == "ingest_no_audio_files"

    with pytest.raises(CodedValueError) as bad_stage:
        ImportStaging(SegmentStore(tmp_path / "segs"), SEGMENT_KIND).begin(None, max_bytes=0)
    assert bad_stage.value.code == "out_of_range"


def _http_flagged(source: str) -> list[str]:
    return [scope for _node, scope in lint.http_violations(ast.parse(source))]


def test_bare_http_exceptions_are_flagged_and_coded_ones_are_not():
    source = (
        "from fastapi import HTTPException\n"
        "def a():\n    raise HTTPException(status_code=404, detail='x')\n"
        "def b():\n    raise coded_http_error(404, 'x', code='x_missing')\n"
        "def c():\n    return fastapi.HTTPException(400, 'y')\n"
        "from starlette.exceptions import HTTPException as HE\n"
        "def d():\n    raise HE(status_code=400, detail='z')\n"
    )
    assert _http_flagged(source) == ["a", "c", "d"]


def test_gui_host_routes_build_http_errors_only_through_coded_http_error():
    assert lint.check_http(lint.http_scoped_files()) == []
