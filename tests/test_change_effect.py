"""One effect of a chain is changed, moved or removed, and no other."""

from __future__ import annotations

import json
import uuid
import wave
from typing import Any

import pytest

from actors import HOST_AGENT, HOST_PERSON
from late_view import Show
from podcast_mcp.effects.presets import list_track_effects
from podcast_mcp.mcp.tools.timeline import change_effect_tool, remove_effect_tool
from podcast_mcp.models import ProcessingChain, ProcessingEffect
from podcast_mcp.models.actor import SubmitActor, acting_as
from podcast_mcp.models.episode import load_project
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.held import HeldForHost
from podcast_mcp.util.coded_error import CodedValueError

pytestmark = pytest.mark.agent_review_required

COMPRESSOR = {"threshold_db": -18, "ratio": 3}


class _Chain:
    def __init__(self, show: Show) -> None:
        self.show = show
        self.path = str(show.sync.ws.path)

    def send(self, kind: str, actor: SubmitActor = HOST_PERSON, **payload: Any) -> dict[str, Any]:
        command = DocumentCommand(
            type=kind,
            payload=payload,
            client_id="fx",
            client_seq=None,
            command_id=uuid.uuid4().hex,
            role="viewer",
        )
        return dict(self.show.sync.submit(command, actor=actor))

    def change(self, index: int, effect: str, was: dict[str, Any], **change: Any) -> dict[str, Any]:
        picked = {"effect_index": index, "effect": effect, "effect_params": was}
        reply = self.send("ChangeEffect", track_id="host", **picked, **change)
        return dict(reply["command"]["payload"]["result"])

    def approve(self, item: str) -> dict[str, str]:
        payload = {"ids": [item], "hold_blocked": True}
        held = self.send("ApproveEdits", **payload)["review_result"]["held"]
        return {row["id"]: row["code"] for row in held}

    def rows(self) -> list[tuple[str, dict[str, Any]]]:
        self.show.sync.ws.reload()
        chains = self.show.sync.ws.project.processing_chains
        return [(e.effect, e.params) for c in chains if c.track_id == "host" for e in c.effects]

    def names(self) -> list[str]:
        return [name for name, _ in self.rows()]

    def steps(self) -> int:
        self.show.sync.ws.reload()
        return len(self.show.sync.ws.project.history.entries)

    def travel(self, kind: str) -> None:
        self.show.sync.ws.reload()
        self.send(kind, expected_head_id=self.show.sync.ws.project.history.head_id())

    def held(self, call) -> str:
        with acting_as(HOST_AGENT), pytest.raises(HeldForHost):
            call()
        self.show.sync.ws.reload()
        return str(self.show.sync.ws.project.edit_decisions[-1].id)


@pytest.fixture
def chain(minimal_project) -> _Chain:
    made = _Chain(Show(minimal_project))
    made.send("AddEffect", track_id="host", effect="equalizer", params={"f": 250, "g": -3})
    made.send("AddEffect", track_id="host", effect="acompressor", params=COMPRESSOR)
    made.send("AddEffect", track_id="host", effect="equalizer", params={"f": 3000, "g": 2})
    made.send("AddEffect", track_id="host", effect="loudnorm")
    return made


def test_settings_change_in_place_as_one_step(chain: _Chain) -> None:
    before, steps = chain.rows(), chain.steps()
    result = chain.change(1, "acompressor", COMPRESSOR, params={"threshold_db": -30})
    assert (result["effect_index"], result["unchanged"]) == (1, False)
    after = [*before]
    after[1] = ("acompressor", {"threshold_db": -30, "ratio": 3})
    assert chain.rows() == after
    assert chain.steps() == steps + 1
    chain.travel("UndoHistory")
    assert chain.rows() == before
    chain.travel("RedoHistory")
    assert chain.rows() == after


def test_null_puts_one_setting_back_to_its_default(chain: _Chain) -> None:
    chain.change(1, "acompressor", COMPRESSOR, params={"ratio": None})
    assert chain.rows()[1] == ("acompressor", {"threshold_db": -18})


def test_an_effect_moves_and_stays_off(chain: _Chain) -> None:
    chain.send("SetEffectBypass", track_id="host", effect_index=1, bypass=True)
    chain.change(1, "acompressor", COMPRESSOR, to_index=3)
    assert chain.names() == ["equalizer", "equalizer", "loudnorm", "acompressor"]
    [saved] = chain.show.sync.ws.project.processing_chains
    assert [row.bypass for row in saved.effects] == [False, False, False, True]


@pytest.mark.parametrize("change", [{}, {"params": {"ratio": 3.0}}, {"to_index": 1}])
def test_a_change_to_what_it_already_is_makes_no_step(chain: _Chain, change) -> None:
    steps = chain.steps()
    assert chain.change(1, "acompressor", COMPRESSOR, **change)["unchanged"] is True
    assert chain.steps() == steps


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"to_index": 4}, "effect_index_out_of_range"),
        ({"to_index": -1}, "effect_index_out_of_range"),
        ({"params": {"ratio": 99}}, "invalid_effect_params"),
        ({"params": {"speed": 1}}, "invalid_effect_params"),
    ],
)
def test_a_bad_change_is_refused_and_changes_nothing(chain: _Chain, change, code: str) -> None:
    before, steps = chain.rows(), chain.steps()
    with pytest.raises(ValueError) as refused:
        chain.change(1, "acompressor", COMPRESSOR, **change)
    assert refused.value.code == code  # type: ignore[attr-defined]
    assert (chain.rows(), chain.steps()) == (before, steps)


def test_a_change_picked_before_someone_elses_is_refused(chain: _Chain) -> None:
    chain.change(1, "acompressor", COMPRESSOR, params={"ratio": 4})
    with pytest.raises(DocumentConflictError) as stale:
        chain.change(1, "acompressor", COMPRESSOR, params={"ratio": 8})
    assert stale.value.code == "effect_changed"
    assert chain.rows()[1][1]["ratio"] == 4


def test_a_held_change_finds_its_effect_after_the_chain_changed(chain: _Chain) -> None:
    item = chain.held(
        lambda: change_effect_tool(chain.path, 2, params={"g": 4}, to_index=0, track_id="host")
    )
    [waiting] = chain.show.sync.ws.project.edit_decisions
    said = "Change equalizer on track host: g 2 to 4, place 1 in the chain"
    assert said in json.dumps(waiting.model_dump(mode="json"))
    chain.send("RemoveEffect", track_id="host", effect="acompressor")
    assert chain.approve(item) == {}
    assert chain.rows()[:2] == [
        ("equalizer", {"f": 3000, "g": 4}),
        ("equalizer", {"f": 250, "g": -3}),
    ]


def test_removing_one_of_two_by_index_leaves_the_other(chain: _Chain) -> None:
    out = json.loads(remove_effect_tool(chain.path, track_id="host", effect_index=2))
    gone = [{"effect_index": 2, "effect": "equalizer"}]
    assert out == {"track_id": "host", "removed": 1, "removed_effects": gone}
    assert chain.names() == ["equalizer", "acompressor", "loudnorm"]
    assert chain.rows()[0][1]["f"] == 250


def test_a_call_that_names_no_effect_or_another_one_is_refused_at_once(chain: _Chain) -> None:
    before, steps = chain.rows(), chain.steps()
    calls = [
        (lambda: remove_effect_tool(chain.path, "host", effect=""), "missing_argument"),
        (
            lambda: remove_effect_tool(chain.path, "host", effect="loudnorm", effect_index=1),
            "effect_changed",
        ),
        (lambda: change_effect_tool(chain.path, 1, track_id="host"), "missing_argument"),
        (lambda: change_effect_tool(chain.path, 1, {}, track_id="host"), "missing_argument"),
    ]
    for call, code in calls:
        with acting_as(HOST_AGENT), pytest.raises(CodedValueError) as refused:
            call()
        assert refused.value.code == code
    assert (chain.rows(), chain.steps()) == (before, steps)
    chain.show.sync.ws.reload()
    assert chain.show.sync.ws.project.edit_decisions == []


def test_settings_without_a_name_must_be_those_at_the_index(chain: _Chain) -> None:
    before = chain.rows()
    for kind, extra in (("RemoveEffect", {}), ("SetEffectBypass", {"bypass": True})):
        with pytest.raises(DocumentConflictError) as stale:
            # They are the settings of the effect at 1.
            picked = {"effect_index": 0, "effect_params": COMPRESSOR}
            chain.send(kind, track_id="host", **picked, **extra)
        assert stale.value.code == "effect_changed"
    assert chain.rows() == before
    with pytest.raises(CodedValueError) as nothing_named:
        chain.send("RemoveEffect", track_id="host", effect_params=COMPRESSOR)
    assert nothing_named.value.code == "missing_argument"
    chain.send("RemoveEffect", track_id="host", effect_index=1, effect_params=COMPRESSOR)
    assert chain.names() == ["equalizer", "equalizer", "loudnorm"]


def test_a_name_that_two_effects_have_is_refused_with_their_places(chain: _Chain) -> None:
    before, steps = chain.rows(), chain.steps()
    said = (
        "This track has 2 equalizer effects: effect_index 0 (f 250, g -3); "
        "effect_index 2 (f 3000, g 2). Name one by its effect_index."
    )
    with pytest.raises(CodedValueError) as tool:
        remove_effect_tool(chain.path, track_id="host", effect="equalizer")
    # Also a held removal by name alone, as one stored before the index existed.
    with pytest.raises(ValueError) as command:
        chain.send("RemoveEffect", track_id="host", effect="equalizer")
    for refused in (tool, command):
        assert (refused.value.code, str(refused.value)) == ("effect_ambiguous", said)  # type: ignore[attr-defined]
    assert (chain.rows(), chain.steps()) == (before, steps)


def test_a_held_removal_takes_the_one_it_was_asked_for(chain: _Chain) -> None:
    item = chain.held(lambda: remove_effect_tool(chain.path, track_id="host", effect_index=2))
    chain.send("AddEffect", track_id="host", effect="highpass")
    chain.change(4, "highpass", {}, to_index=0)
    assert chain.approve(item) == {}
    assert [params.get("f") for _, params in chain.rows()] == [None, 250, None, None]


def test_removing_what_is_not_there_makes_no_step(chain: _Chain) -> None:
    steps = chain.steps()
    out = json.loads(remove_effect_tool(chain.path, track_id="host", effect="deesser"))
    assert (out["removed"], out["removed_effects"]) == (0, [])
    chain.send("RemoveEffect", track_id="host", effect="")
    assert chain.steps() == steps
    assert chain.send("RemoveEffect", track_id="host")["command"]["payload"]["result"] == {
        "track_id": "host",
        "removed": 4,
        "removed_effects": [
            {"effect_index": index, "effect": name}
            for index, name in enumerate(["equalizer", "acompressor", "equalizer", "loudnorm"])
        ],
    }
    steps = chain.steps()
    chain.send("RemoveEffect", track_id="host")
    assert (chain.names(), chain.steps()) == ([], steps)


def test_a_frequency_the_recording_cannot_hold_is_refused(chain: _Chain) -> None:
    project = load_project(chain.path)
    media = project.track_by_id("host").media
    with wave.open(str(project.workspace_path() / media.path)) as audio:
        limit = audio.getframerate() / 2
    before = chain.rows()
    said = f"must be below {limit:g} Hz, half of this track's sample rate"
    for effect, key in (("highpass", "frequency"), ("equalizer", "f"), ("bandreject", "f")):
        with pytest.raises(ValueError, match=said):
            chain.send("AddEffect", track_id="host", effect=effect, params={key: limit})
    with pytest.raises(ValueError, match=said):
        chain.change(0, "equalizer", {"f": 250, "g": -3}, params={"f": limit + 1000})
    assert chain.rows() == before
    chain.change(0, "equalizer", {"f": 250, "g": -3}, params={"f": limit - 100})

    chain.rows()
    project = chain.show.sync.ws.project
    project.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="highpass", params={"frequency": limit})],
        )
    ]
    [row] = list_track_effects(project, "host")
    assert row["warning"].startswith("This effect does nothing: invalid highpass parameter")
