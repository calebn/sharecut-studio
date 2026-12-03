import ast
import typing
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import TypeAdapter

from podcast_mcp.gui.routes import record_host
from podcast_mcp.gui.routes.record_host import get_record_state
from podcast_mcp.services.record import preflight
from podcast_mcp.services.record import preflight_results as results
from podcast_mcp.services.record.preflight import Unsaved, unsaved_fields, with_unsaved_takes
from podcast_mcp.services.record.preflight_results import UnsavedFields

FIELDS = [
    "unlanded_take",
    "unlanded_takes",
    "unlanded_saving",
    "unlanded_stalled",
    "land_first_possible",
]
SENT = {"state": "lobby", "participants": []}


class _FakeRoom:
    def __init__(self, *_a, **_k):
        pass

    @staticmethod
    def active_session_id(_project):
        return "s"

    def snapshot(self):
        return {"state": "lobby"}


class _FakeWorkspace:
    @staticmethod
    def open(_path):
        return SimpleNamespace(project=object())


def test_module_has_no_future_import():
    tree = ast.parse(Path(results.__file__).read_text(encoding="utf-8"))
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert "__future__" not in {n.module for n in imports}


def test_typed_dicts_come_from_typing_extensions():
    source = Path(results.__file__).read_text(encoding="utf-8")
    assert "from typing_extensions import TypedDict" in source


def test_module_defines_only_the_closed_type():
    defined = {
        name
        for name, value in vars(results).items()
        if isinstance(value, type) and value.__module__ == results.__name__
    }
    assert defined == {"UnsavedFields"}


def test_unsaved_fields_is_closed():
    assert list(UnsavedFields.__annotations__) == FIELDS
    assert UnsavedFields.__required_keys__ == frozenset(FIELDS)
    assert UnsavedFields.__optional_keys__ == frozenset()
    assert typing.get_type_hints(UnsavedFields) == {
        "unlanded_take": bool,
        "unlanded_takes": int,
        "unlanded_saving": int,
        "unlanded_stalled": int,
        "land_first_possible": bool,
    }


def test_return_hints():
    assert typing.get_type_hints(unsaved_fields)["return"] is UnsavedFields
    hints = typing.get_type_hints(with_unsaved_takes)
    assert hints["return"] == Mapping[str, Any]
    assert hints["snapshot"] == Mapping[str, Any]


@pytest.mark.parametrize(
    "unsaved",
    [Unsaved(), Unsaved(takes=1, landable=1), Unsaved(takes=3, landable=1, saving=1, stalled=2)],
)
def test_unsaved_fields_runtime_matches_the_closed_type(unsaved):
    out = unsaved_fields(unsaved)
    assert type(out) is dict
    assert list(out) == FIELDS
    assert TypeAdapter(UnsavedFields).validate_python(out, strict=True) == out


@pytest.mark.parametrize(
    ("unsaved", "expected"),
    [
        (Unsaved(), [False, 0, 0, 0, False]),
        (Unsaved(takes=1, landable=1), [True, 1, 0, 0, True]),
        (Unsaved(takes=3, landable=1, saving=1, stalled=2), [True, 3, 1, 2, False]),
        (Unsaved(takes=5, landable=2, saving=0, stalled=4), [True, 5, 0, 4, True]),
        (Unsaved(takes=2, landable=1, closed=True), [True, 2, 0, 0, False]),
    ],
)
def test_unsaved_fields_values(unsaved, expected):
    assert list(unsaved_fields(unsaved).values()) == expected


def test_with_unsaved_takes_wire_is_unchanged(monkeypatch):
    monkeypatch.setattr(preflight, "unsaved_takes", lambda _p: Unsaved(takes=2, landable=2))
    snap = {"state": "stopped", "session_id": "s"}
    out = with_unsaved_takes(object(), snap)
    assert type(out) is dict
    assert out is not snap
    assert snap == {"state": "stopped", "session_id": "s"}
    assert list(out) == ["state", "session_id", *FIELDS]
    assert out == {
        "state": "stopped",
        "session_id": "s",
        "unlanded_take": True,
        "unlanded_takes": 2,
        "unlanded_saving": 0,
        "unlanded_stalled": 0,
        "land_first_possible": True,
    }


def test_record_state_route_copies(monkeypatch):
    monkeypatch.setattr(record_host, "resolve_project", lambda p, r=None: Path(p))
    monkeypatch.setattr(record_host, "ProjectWorkspace", _FakeWorkspace)
    monkeypatch.setattr(record_host, "RecordSessionService", _FakeRoom)
    monkeypatch.setattr(record_host, "with_unsaved_takes", lambda _p, _s: SENT)
    out = get_record_state(None, path="x")
    assert type(out) is dict
    assert out == SENT
    assert out is not SENT
