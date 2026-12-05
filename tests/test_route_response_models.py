"""Shrink-only route response_model ratchet for #3123 item 4.

Classifies every mounted ``APIRoute`` in ``scripts/check_route_inventory.py``'s
``build_app()`` (skipping ``HEAD``/``OPTIONS``, OpenAPI/docs routes, and ``204``
responses) into:

* ``non_json``: explicit non-JSON ``response_class`` (excluding ``JSONResponse``),
  explicit non-JSON ``Response`` return annotation, or listed in ``NON_JSON_ROUTES``.
* ``typed``: concrete Pydantic ``BaseModel`` or ``TypedDict`` (or ``list``/``Sequence``/
  ``tuple``/``Union`` of them) in ``route.response_model``.
* ``untyped``: every remaining JSON route, keyed as ``f"{method} {path}"``.

``tests/route_response_models_baseline.json`` records the remaining untyped JSON routes.
Unlisted untyped routes fail CI; baseline routes that become typed, non-JSON, or removed
fail as stale until ``uv run python tests/test_route_response_models.py --tighten`` runs.
"""

from __future__ import annotations

import argparse
import json
import sys
import types
import typing
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import pytest
from fastapi import FastAPI
from fastapi.datastructures import DefaultPlaceholder
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from starlette.responses import JSONResponse, Response
from typing_extensions import TypedDict as ExtTypedDict
from typing_extensions import is_typeddict

from script_loader import load_script

ROOT = Path(__file__).resolve().parents[1]
PY_SRC = ROOT / "src/podcast_mcp"
BASELINE_PATH = ROOT / "tests/route_response_models_baseline.json"

_BASELINE_COMMENT = (
    "Shrink-only route response_model ratchet (#3123 item 4). Listed untyped JSON routes "
    "may only shrink; new untyped JSON routes are forbidden. Run "
    "`uv run python tests/test_route_response_models.py --tighten` after typing or removing routes."
)
_DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc"})

# Genuinely unannotated binary/HTML/audio/streaming/MCP-transport handlers that do not
# return JSON payloads. Keep this list minimal and audited; prefer annotating handlers
# with an explicit Response subclass where possible.
NON_JSON_ROUTES: dict[str, str] = {
    "GET /": "SPA HTML shell (FileResponse / HTMLResponse / RedirectResponse)",
    "GET /api/audio": "audio WAV stream (pinned_audio_response)",
    "GET /api/pending-preview": "audio WAV stream (pinned_audio_response)",
    "GET /api/review/{token}/audio": "guest review audio stream or redirect",
    "GET /api/review/{token}/daw/audio": "guest DAW audio stream",
    "GET /api/review/{token}/daw/audition-context-image": "audition waveform/spectrogram PNG",
    "GET /api/review/{token}/daw/pending-preview": "pending preview audio WAV stream",
    "GET /api/review/{token}/daw/pending-preview-image": (
        "pending preview waveform/spectrogram PNG"
    ),
    "GET /api/review/{token}/daw/proxy/{track_id}/{proxy_hash}/{chunk_idx}": (
        "proxy audio chunk WAV stream"
    ),
    "GET /api/session-suggestion/hear-wav": "session suggestion audio WAV stream",
    "GET /favicon.ico": "static SVG/ICO asset (FileResponse)",
    "GET /favicon.svg": "static SVG asset (FileResponse)",
    "GET /mcp/{token}/mcp": "Streamable HTTP guest MCP transport",
    "GET /r/{token}": "guest review SPA HTML shell",
    "GET /r/{token}/mcp": "Streamable HTTP guest MCP transport alias",
    "GET /rec/{token}": "guest record SPA HTML shell",
    "POST /api/handoff/run": "SSE stream (StreamingResponse) with JSON error branches",
    "POST /api/range-audio": "selected range audio WAV stream (pinned_audio_response)",
    "POST /api/review/{token}/daw/range-audio": "guest selected range audio WAV stream",
    "POST /mcp/{token}/mcp": "Streamable HTTP guest MCP transport",
    "POST /r/{token}/mcp": "Streamable HTTP guest MCP transport alias",
}


@dataclass(frozen=True)
class RouteClassification:
    typed: tuple[str, ...]
    non_json: tuple[str, ...]
    untyped: tuple[str, ...]


def _unwrap_annotated(tp: Any) -> Any:
    while typing.get_origin(tp) is Annotated:
        args = typing.get_args(tp)
        if not args:
            return tp
        tp = args[0]
    return tp


def _is_non_json_response_type(tp: Any) -> bool:
    tp = _unwrap_annotated(tp)
    if tp is None or tp is type(None):
        return False
    origin = typing.get_origin(tp)
    if origin in (types.UnionType, typing.Union):
        arms = typing.get_args(tp)
        return bool(arms) and all(_is_non_json_response_type(arm) for arm in arms)
    return isinstance(tp, type) and issubclass(tp, Response) and not issubclass(tp, JSONResponse)


def is_concrete_model_type(tp: Any) -> bool:
    """Return True when ``tp`` resolves to a concrete Pydantic ``BaseModel`` or ``TypedDict``."""
    tp = _unwrap_annotated(tp)
    if tp is None or tp is type(None):
        return False
    origin = typing.get_origin(tp)
    if origin in (types.UnionType, typing.Union):
        arms = [arg for arg in typing.get_args(tp) if arg is not type(None)]
        return bool(arms) and all(is_concrete_model_type(arg) for arg in arms)
    if origin in (list, Sequence, set, frozenset):
        args = typing.get_args(tp)
        return len(args) == 1 and is_concrete_model_type(args[0])
    if origin is tuple:
        args = typing.get_args(tp)
        if len(args) == 2 and args[1] is Ellipsis:
            return is_concrete_model_type(args[0])
        return bool(args) and all(is_concrete_model_type(arg) for arg in args)
    return isinstance(tp, type) and (issubclass(tp, BaseModel) or is_typeddict(tp))


def _return_annotation(endpoint: Any) -> Any:
    try:
        return typing.get_type_hints(endpoint).get("return")
    except Exception:
        return None


def classify_route(
    route: APIRoute,
    method: str,
    path: str,
    *,
    non_json_routes: dict[str, str] | None = None,
) -> str:
    """Classify one ``(method, path)`` of ``route`` as ``non_json``, ``typed``, or ``untyped``."""
    non_json_map = NON_JSON_ROUTES if non_json_routes is None else non_json_routes
    key = f"{method} {path}"
    if route.status_code == 204:
        return "non_json"
    response_class = route.response_class
    if isinstance(response_class, DefaultPlaceholder):
        response_class = response_class.value
    if (
        isinstance(response_class, type)
        and issubclass(response_class, Response)
        and not issubclass(response_class, JSONResponse)
    ):
        return "non_json"
    if _is_non_json_response_type(_return_annotation(route.endpoint)):
        return "non_json"
    if key in non_json_map:
        return "non_json"
    if is_concrete_model_type(route.response_model):
        return "typed"
    return "untyped"


def classify_app(
    app: FastAPI,
    *,
    non_json_routes: dict[str, str] | None = None,
    walk: Iterable[tuple[Any, str, tuple[Any, ...]]] | None = None,
    methods_fn: Any = None,
) -> RouteClassification:
    """Classify every mounted ``APIRoute`` in ``app``."""
    if walk is None or methods_fn is None:
        inventory = load_script("check_route_inventory", register=True)
        walk = inventory._walk(list(app.routes)) if walk is None else walk
        methods_fn = inventory._methods if methods_fn is None else methods_fn

    seen: set[str] = set()
    typed: list[str] = []
    non_json: list[str] = []
    untyped: list[str] = []
    for route, path, _gates in walk:
        if not isinstance(route, APIRoute) or path in _DOCS_PATHS:
            continue
        for method in methods_fn(route):
            if method in {"HEAD", "OPTIONS"}:
                continue
            key = f"{method} {path}"
            if key in seen:
                continue
            seen.add(key)
            bucket = classify_route(route, method, path, non_json_routes=non_json_routes)
            if bucket == "typed":
                typed.append(key)
            elif bucket == "non_json":
                non_json.append(key)
            else:
                untyped.append(key)
    return RouteClassification(
        typed=tuple(sorted(typed)),
        non_json=tuple(sorted(non_json)),
        untyped=tuple(sorted(untyped)),
    )


def _live_classification() -> RouteClassification:
    inventory = load_script("check_route_inventory", register=True)
    app = inventory.build_app()
    return classify_app(
        app,
        walk=inventory._walk(list(app.routes)),
        methods_fn=inventory._methods,
    )


def _load_baseline(path: Path = BASELINE_PATH) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: baseline root must be a JSON object")
    return data


def _validate_baseline_schema(data: object) -> list[str]:
    if not isinstance(data, dict):
        return ["baseline root must be a JSON object"]
    errors: list[str] = []
    api_version = data.get("api_version")
    if isinstance(api_version, bool) or api_version != 1:
        errors.append(f"api_version must be integer 1, got {api_version!r}")
    comment = data.get("comment")
    if not isinstance(comment, str) or not comment.strip():
        errors.append("comment must be a non-empty string")
    routes = data.get("untyped_routes")
    if not isinstance(routes, list) or not all(isinstance(r, str) and r for r in routes):
        errors.append("untyped_routes must be a list of non-empty strings")
    else:
        if len(set(routes)) != len(routes):
            errors.append("untyped_routes must not contain duplicates")
        if routes != sorted(routes):
            errors.append("untyped_routes must be sorted")
    return errors


def _check_baseline(
    baseline: dict[str, Any],
    classification: RouteClassification,
    *,
    non_json_routes: dict[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    listed = set(baseline["untyped_routes"])
    actual_untyped = set(classification.untyped)
    new_untyped = sorted(actual_untyped - listed)
    stale = sorted(listed - actual_untyped)
    non_json_map = NON_JSON_ROUTES if non_json_routes is None else non_json_routes
    all_mounted = set(classification.typed) | set(classification.non_json) | actual_untyped
    stale_non_json = sorted(set(non_json_map) - all_mounted)
    stale_msgs = [
        *[f"{route}: no longer untyped JSON (stale; run --tighten)" for route in stale],
        *[f"NON_JSON_ROUTES[{route!r}]: route not mounted (stale)" for route in stale_non_json],
    ]
    return new_untyped, stale_msgs


def _tighten_baseline(
    baseline: dict[str, Any],
    classification: RouteClassification,
) -> dict[str, Any]:
    schema_errors = _validate_baseline_schema(baseline)
    if schema_errors:
        raise ValueError("Invalid baseline schema:\n" + "\n".join(schema_errors))
    listed = set(baseline["untyped_routes"])
    actual_untyped = set(classification.untyped)
    new_untyped = sorted(actual_untyped - listed)
    if new_untyped:
        raise ValueError(
            "Cannot tighten baseline with unlisted untyped JSON routes:\n" + "\n".join(new_untyped)
        )
    comment = baseline.get("comment")
    return {
        "api_version": 1,
        "comment": comment if isinstance(comment, str) and comment.strip() else _BASELINE_COMMENT,
        "untyped_routes": sorted(listed & actual_untyped),
    }


def test_gui_route_sources_exist() -> None:
    route_files = sorted((PY_SRC / "gui" / "routes").rglob("*.py"))
    assert route_files, "expected GUI route modules under src/podcast_mcp/gui/routes"


def test_no_unlisted_untyped_json_routes() -> None:
    baseline = _load_baseline()
    classification = _live_classification()
    new_untyped, _ = _check_baseline(baseline, classification)
    assert not new_untyped, (
        "New untyped JSON routes found (add response_model=... on the route):\n"
        + "\n".join(new_untyped)
    )


def test_route_response_baseline_schema_and_no_stale_entries() -> None:
    baseline = _load_baseline()
    schema_errors = _validate_baseline_schema(baseline)
    assert not schema_errors, "\n".join(schema_errors)
    classification = _live_classification()
    _, stale = _check_baseline(baseline, classification)
    assert not stale, (
        "Stale route_response_models_baseline.json entries found; run "
        "`uv run python tests/test_route_response_models.py --tighten`:\n" + "\n".join(stale)
    )


def test_classify_route_handles_models_typeddicts_containers_and_responses() -> None:
    class ItemModel(BaseModel):
        id: str

    class AltModel(BaseModel):
        ok: bool

    class TypedDictResp(ExtTypedDict):
        count: int

    app = FastAPI()

    @app.get("/pydantic", response_model=ItemModel)
    def r_pydantic() -> dict[str, Any]:
        return {}

    @app.get("/typed-dict", response_model=TypedDictResp)
    def r_typed_dict() -> dict[str, Any]:
        return {}

    @app.get("/list-model", response_model=list[ItemModel])
    def r_list_model() -> list[dict[str, Any]]:
        return []

    @app.get("/union-model", response_model=ItemModel | AltModel)
    def r_union_model() -> dict[str, Any]:
        return {}

    @app.get("/untyped-dict")
    def r_untyped_dict() -> dict[str, Any]:
        return {}

    @app.get("/untyped-json-response")
    def r_json_response() -> JSONResponse:
        return JSONResponse({})

    @app.get("/file-ret")
    def r_file_ret() -> FileResponse:
        return FileResponse(__file__)

    @app.get("/html-cls", response_class=HTMLResponse)
    def r_html_cls() -> str:
        return "<p>hi</p>"

    @app.delete("/no-content", status_code=204)
    def r_no_content() -> None:
        return None

    @app.get("/manual-non-json")
    def r_manual_non_json() -> Any:
        return None

    result = classify_app(
        app,
        non_json_routes={"GET /manual-non-json": "custom stream"},
        walk=[(r, r.path, ()) for r in app.routes],
        methods_fn=lambda r: sorted(m for m in getattr(r, "methods", set())),
    )
    assert result.typed == (
        "GET /list-model",
        "GET /pydantic",
        "GET /typed-dict",
        "GET /union-model",
    )
    assert result.non_json == (
        "DELETE /no-content",
        "GET /file-ret",
        "GET /html-cls",
        "GET /manual-non-json",
    )
    assert result.untyped == (
        "GET /untyped-dict",
        "GET /untyped-json-response",
    )

    class StdTypedDict(typing.TypedDict):
        ok: bool

    assert is_concrete_model_type(StdTypedDict) is True
    assert is_concrete_model_type(dict[str, Any]) is False
    assert is_concrete_model_type(Any) is False
    assert is_concrete_model_type(object) is False


def test_check_and_tighten_enforce_shrink_only_and_detect_stale() -> None:
    classification = RouteClassification(
        typed=("GET /typed",),
        non_json=("GET /raw",),
        untyped=("GET /still-untyped", "GET /brand-new"),
    )
    baseline = {
        "api_version": 1,
        "comment": "test",
        "untyped_routes": ["GET /removed", "GET /still-untyped", "GET /typed"],
    }
    new_untyped, stale = _check_baseline(baseline, classification, non_json_routes={})
    assert new_untyped == ["GET /brand-new"]
    assert len(stale) == 2
    assert any("GET /removed" in msg for msg in stale)
    assert any("GET /typed" in msg for msg in stale)

    with pytest.raises(ValueError, match="GET /brand-new"):
        _tighten_baseline(baseline, classification)

    shrunk = RouteClassification(
        typed=("GET /typed",),
        non_json=("GET /raw",),
        untyped=("GET /still-untyped",),
    )
    tightened = _tighten_baseline(baseline, shrunk)
    assert tightened["untyped_routes"] == ["GET /still-untyped"]


def test_cli_check_and_tighten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline_file = tmp_path / "baseline.json"
    baseline_file.write_text(
        json.dumps(
            {
                "api_version": 1,
                "comment": "test",
                "untyped_routes": ["GET /a", "GET /b"],
            }
        ),
        encoding="utf-8",
    )
    current = RouteClassification(typed=("GET /a",), non_json=(), untyped=("GET /b",))
    monkeypatch.setattr(f"{__name__}.BASELINE_PATH", baseline_file)
    monkeypatch.setattr(f"{__name__}.NON_JSON_ROUTES", {})
    monkeypatch.setattr(f"{__name__}._live_classification", lambda: current)

    assert main(["--check"]) == 1
    assert main(["--tighten"]) == 0
    assert _load_baseline(baseline_file)["untyped_routes"] == ["GET /b"]
    assert main(["--check"]) == 0
    assert "Route response_model ratchet OK" in capsys.readouterr().out

    grown = RouteClassification(typed=("GET /a",), non_json=(), untyped=("GET /b", "GET /c"))
    monkeypatch.setattr(f"{__name__}._live_classification", lambda: grown)
    assert main(["--check"]) == 1
    assert main(["--tighten"]) == 1
    assert _load_baseline(baseline_file)["untyped_routes"] == ["GET /b"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check or tighten the shrink-only route response_model ratchet."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="Verify baseline (default).")
    group.add_argument(
        "--tighten",
        action="store_true",
        help="Remove newly typed/non-JSON/removed routes from baseline.",
    )
    args = parser.parse_args(argv)

    try:
        baseline = _load_baseline(BASELINE_PATH)
        classification = _live_classification()
        if args.tighten:
            updated = _tighten_baseline(baseline, classification)
            BASELINE_PATH.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
            print(
                f"Tightened {BASELINE_PATH.name} "
                f"(typed={len(classification.typed)}, non_json={len(classification.non_json)}, "
                f"untyped={len(updated['untyped_routes'])})."
            )
            return 0

        schema_errors = _validate_baseline_schema(baseline)
        if schema_errors:
            for err in schema_errors:
                print(err, file=sys.stderr)
            return 1
        new_untyped, stale = _check_baseline(baseline, classification)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if new_untyped or stale:
        for route in new_untyped:
            print(f"unlisted untyped JSON route: {route}", file=sys.stderr)
        for msg in stale:
            print(msg, file=sys.stderr)
        return 1

    print(
        f"Route response_model ratchet OK "
        f"(typed={len(classification.typed)}, non_json={len(classification.non_json)}, "
        f"untyped={len(classification.untyped)})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
