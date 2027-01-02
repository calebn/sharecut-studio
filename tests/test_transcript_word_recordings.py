"""Words sent once and seated in the client equal the word view they replace (#6503).

The expected words are frozen: they are what the removed per-word view listed, and for stored
copies what v0.1.6 and af23c309 wrote. ``seatWords.test.ts`` seats
every case in ``fixtures/transcript_words/cases.json``; this file keeps that file true.
Rewrite it with ``python tests/test_transcript_word_recordings.py --write``.
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.edits.unsure_words import unsure_predicate
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    ProjectMeta,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming, QuietSpan, TimingStep
from podcast_mcp.services.collaboration import GuestWords
from podcast_mcp.services.collaboration import transcript_words as tw
from podcast_mcp.services.collaboration.guest_transcript_rows import guest_transcript
from podcast_mcp.services.collaboration.timeline_format import upgrade_timeline_snapshot
from podcast_mcp.services.document import LaneRecordings, heard_project
from podcast_mcp.services.document_sync.projection_mapper import (
    map_transcript_utterances_to_timeline,
)
from transcript_word_helpers import seated

FIXTURES = Path(__file__).parent / "fixtures" / "transcript_words"
CASES = FIXTURES / "cases.json"
CAPTURED = sorted((FIXTURES / "captured").glob("*.timeline.json"))
# Captured at format 2, which holds only the words a Viewer may hear.
HEARD_ONLY = "c095a700"
GRANTS = (GuestWords.READING, GuestWords.SELECTABLE)


def _unsure(word: Any) -> bool:
    return word.confidence is not None and word.confidence < 0.5


def _word(text: str, start: float, end: float, **flags: Any) -> TranscriptWord:
    return TranscriptWord(text=text, start=start, end=end, **{"confidence": 0.9, **flags})


def _clip(ident: str, track: str, start: float, end: float, at: float, **more: Any) -> Clip:
    return Clip(
        id=ident, track_id=track, source_start=start, source_end=end, timeline_start=at, **more
    )


def _track(ident: str, **more: Any) -> Track:
    fields = {"role": TrackRole.DIALOGUE, **more}
    return Track(
        id=ident,
        label=ident,
        media=MediaAsset(path=f"raw/{ident}.wav", duration_sec=60.0),
        **fields,
    )


def _source(ident: str, path: str) -> SourceRecording:
    return SourceRecording(id=ident, path=path, speaker=ident)


def _project(
    tracks: list[Track],
    clips: list[Clip],
    transcripts: list[Transcript],
    sources: list[SourceRecording] | None = None,
) -> EpisodeProject:
    project = EpisodeProject(
        meta=ProjectMeta(name="words", workspace_dir="/nonexistent/words"),
        sources=sources or [],
    )
    project.transcripts = transcripts
    project.timeline.tracks = tracks
    project.timeline.clips = clips
    return project


def _row(track: str, start: float, end: float, source_id: str | None = None) -> dict[str, Any]:
    row = {"track_id": track, "speaker": track, "start": start, "end": end, "text": "row"}
    return {**row, "source_id": source_id}


def _one_lane(clips: list[Clip], words: list[TranscriptWord], **track: Any):
    return _project([_track("a", **track)], clips, [Transcript(track_id="a", words=words)])


SPOKEN = [
    _word("zero", 0.2, 0.6),
    _word("one", 1.0, 1.4, confidence=0.2),
    _word("two", 1.6, 2.4, ignored=True),
    _word("three", 3.0, 3.5, confidence=None),
    _word("four", 4.0, 4.5, suspect_hallucination=True),
    _word("five", 5.0, 5.5, audibility_locked=True),
]


def _teaser():
    clips = [_clip("t", "a", 1.0, 2.0, 0.0), _clip("b", "a", 0.0, 6.0, 1.0)]
    return _one_lane(clips, SPOKEN), [_row("a", 0.0, 6.0)]


def _zero_length_at_clip_end():
    words = [
        _word("before", 1.5, 2.0),
        _word("edge", 2.0, 2.0),
        _word("gone", 2.5, 2.5),
        _word("start", 3.0, 3.0),
        _word("late", 4.9995, 4.9995),
        _word("head", 2.9, 3.1),
        _word("past", 2.0005, 2.0005),
    ]
    clips = [_clip("x", "a", 0.0, 2.0, 0.0), _clip("y", "a", 3.0, 5.0, 2.0)]
    return _one_lane(clips, words), [_row("a", 0.0, 6.0)]


def _zero_length_at_a_main_line_end():
    words = [_word("edge", 2.0, 2.0), _word("in", 2.5, 2.9)]
    clips = [_clip("t", "a", 2.0, 3.0, 0.0), _clip("b", "a", 0.0, 2.0, 1.0)]
    return _one_lane(clips, words), [_row("a", 0.0, 3.0)]


def _plays_as_recorded():
    return _one_lane([], SPOKEN), [_row("a", 0.0, 6.0)]


def _plays_nothing():
    return _one_lane([], SPOKEN, timeline_empty=True), [_row("a", 0.0, 6.0)]


def _overlapping_and_repeated():
    clips = [
        _clip("long", "a", 0.0, 6.0, 0.0),
        _clip("inside", "a", 1.2, 1.3, 6.0),
        _clip("again", "a", 1.0, 3.2, 7.0),
        _clip("cut_left", "a", 3.2, 4.2, 10.0),
        _clip("cut_right", "a", 4.3, 6.0, 12.0),
    ]
    return _one_lane(clips, SPOKEN), [_row("a", 0.0, 3.0), _row("a", 3.0, 6.0)]


def _repeated_off_the_main_line():
    words = [_word("body", 0.5, 0.9), _word("only", 3.5, 3.9), _word("twice", 5.6, 5.9)]
    clips = [
        _clip("late", "a", 3.0, 5.0, 6.0),
        _clip("early", "a", 3.0, 5.0, 0.0),
        _clip("sliver", "a", 3.1, 3.2, 3.0),
        _clip("first", "a", 5.5, 6.0, 2.0),
        _clip("second", "a", 5.5, 6.0, 8.0),
        _clip("body", "a", 0.0, 2.9, 10.0),
    ]
    return _one_lane(clips, words), [_row("a", 0.0, 6.0)]


def _multi_take():
    clips = [
        _clip("first", "a", 0.0, 6.0, 0.0),
        _clip("second", "a", 0.0, 4.0, 6.0, source_id="take2"),
    ]
    project = _project(
        [_track("a")],
        clips,
        [
            Transcript(track_id="a", words=SPOKEN),
            Transcript(track_id="a", source_id="take2", words=[_word("again", 1.0, 1.5)]),
        ],
        [_source("take2", "raw/take2.wav")],
    )
    return project, [_row("a", 0.0, 6.0), _row("a", 0.0, 4.0, "take2")]


def _music_lane():
    project = _one_lane([_clip("c", "a", 0.0, 6.0, 2.0)], SPOKEN)
    project.timeline.tracks.append(_track("bed", role=TrackRole.MUSIC))
    project.timeline.clips.append(_clip("m", "bed", 0.0, 30.0, 0.0))
    return project, [_row("a", 0.0, 6.0)]


def _clip_moved_to_another_lane():
    clips = [
        _clip("stays", "a", 0.0, 3.0, 0.0),
        _clip("moved", "b", 3.0, 6.0, 10.0, source_id="a_src"),
        _clip("own", "b", 0.0, 2.0, 0.0),
    ]
    project = _project(
        [_track("a"), _track("b")],
        clips,
        [
            Transcript(track_id="a", words=SPOKEN),
            Transcript(track_id="b", words=[_word("bee", 0.5, 0.9)]),
        ],
        [_source("a_src", "raw/a.wav")],
    )
    return project, [_row("b", 0.0, 2.0), _row("a", 0.0, 6.0)]


def _retimed_clip():
    timing = ClipTiming(
        steps=[
            TimingStep(at=2.5, delta_sec=0.25),
            TimingStep(at=3.6, delta_sec=-0.2, quiet=QuietSpan(start_s=3.55, end_s=3.95)),
        ],
        drift_ppm=200.0,
    )
    return (
        _one_lane([_clip("c", "a", 0.0, 6.0, 1.0, timing=timing)], SPOKEN),
        [_row("a", 0.0, 6.0)],
    )


def _off_record():
    words = [_word("kept", 0.2, 0.6), _word("", 1.0, 1.4, suppressed=True), _word("on", 2.0, 2.4)]
    return _one_lane([_clip("c", "a", 0.0, 3.0, 0.0)], words), [_row("a", 0.0, 3.0)]


def _edge_suppressed():
    words = [
        _word("lead", 0.1, 0.3, suppressed=True),
        _word("said", 1.0, 1.4),
        _word("tail", 2.0, 2.4, suppressed=True),
    ]
    return _one_lane([_clip("c", "a", 0.0, 3.0, 0.0)], words), [_row("a", 1.0, 1.4)]


def _suppressed_only():
    project = _project(
        [_track("a"), _track("b")],
        [_clip("c", "a", 0.0, 6.0, 0.0), _clip("d", "b", 0.0, 6.0, 0.0)],
        [
            Transcript(track_id="a", words=SPOKEN),
            Transcript(
                track_id="b",
                words=[
                    _word("bleed", 0.7, 0.9, suppressed=True),
                    _word("more", 4.0, 4.2, suppressed=True),
                ],
            ),
        ],
    )
    return project, [_row("a", 0.0, 6.0)]


def _one_word_on_two_rows():
    return (
        _one_lane([_clip("c", "a", 0.0, 6.0, 0.0)], SPOKEN),
        [_row("a", 0.0, 1.8), _row("a", 2.0, 6.0)],
    )


BUILT = {
    builder.__name__.lstrip("_"): builder
    for builder in (
        _teaser,
        _zero_length_at_clip_end,
        _zero_length_at_a_main_line_end,
        _plays_as_recorded,
        _plays_nothing,
        _overlapping_and_repeated,
        _repeated_off_the_main_line,
        _multi_take,
        _music_lane,
        _clip_moved_to_another_lane,
        _retimed_clip,
        _off_record,
        _edge_suppressed,
        _suppressed_only,
        _one_word_on_two_rows,
    )
}


def _mapped(name: str) -> tuple[EpisodeProject, list[dict[str, Any]]]:
    project, rows = BUILT[name]()
    mapped = map_transcript_utterances_to_timeline(project, {"utterances": rows}, is_unsure=_unsure)
    assert mapped is not None
    return project, mapped["utterances"]


def _frozen() -> dict[str, Any]:
    return json.loads(CASES.read_text(encoding="utf-8"))["cases"]


def _sent(name: str) -> tuple[EpisodeProject, list[dict[str, Any]], tw.TranscriptWords]:
    """The mapped project, its rows and the words sent for them."""
    project, rows = BUILT[name]()
    mapped = map_transcript_utterances_to_timeline(project, {"utterances": rows}, is_unsure=_unsure)
    assert mapped is not None
    return project, mapped["utterances"], mapped["words"]


def _case(name: str, rows: list[dict[str, Any]], words: tw.TranscriptWords) -> dict[str, Any]:
    """Rows and words as sent, with the frozen words they have to seat to."""
    wire = [{k: v for k, v in row.items() if k != "words"} for row in rows]
    return {"utterances": wire, "words": words, "expected": _frozen()[name]["expected"]}


def _variants(name: str, mapped: list[dict[str, Any]], words: tw.TranscriptWords) -> dict[str, Any]:
    out = {"host": words, "host_fixed": tw.fixed_clock(words)}
    cases = {
        f"{name}/{variant}": _case(f"{name}/{variant}", mapped, sent)
        for variant, sent in out.items()
    }
    links = [(grant.value, grant, False) for grant in GRANTS]
    links.append(("editor", GuestWords.SELECTABLE, True))
    for link, grant, cut_words in links:
        kept = [
            i
            for i, row in enumerate(mapped)
            if not row.get("suppressed_only") and (cut_words or not row.get("unheard"))
        ]
        for clock, source in (("", words), ("_fixed", tw.fixed_clock(words))):
            seen = guest_transcript(
                {"utterances": mapped, "words": source}, words=grant, cut_words=cut_words
            )
            view = tw.guest_words_view(source, kept, grant, cut_words=cut_words)
            assert seen is not None and view is not None and seen["words"] == view
            key = f"{name}/{link}{clock}"
            cases[key] = _case(key, seen["utterances"], view)
    return cases


def _captured_rows(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["view"]["transcript"]["utterances"]


def _upgraded(path: Path) -> dict[str, Any]:
    # Format 1 rows have format 2's shape, so the older captures still prove the conversion.
    raw = json.loads(path.read_text(encoding="utf-8"))
    snapshot = upgrade_timeline_snapshot({**raw, "format": 2})
    assert snapshot is not None
    return snapshot["view"]["transcript"]


def _edited() -> dict[str, Any]:
    project, _, before = _sent("multi_take")
    words = [w.model_copy() for w in SPOKEN if w.text != "three"]
    words[0].text = "Zero"
    words.insert(2, _word("new", 1.45, 1.55))
    project.transcripts[0].words = words
    project.timeline.clips[0] = _clip("first", "a", 0.0, 4.2, 0.0)
    after_view = map_transcript_utterances_to_timeline(
        project,
        {"utterances": [_row("a", 0.0, 6.0), _row("a", 0.0, 4.0, "take2")]},
        is_unsure=_unsure,
    )
    assert after_view is not None
    after = after_view["words"]
    return {"before": before, "op": tw.words_op(before, after), "after": after}


def _for_reading(edit: dict[str, Any]) -> dict[str, Any]:
    before, after = (
        tw.guest_words_view(
            edit[key], range(len(edit[key]["runs"])), GuestWords.READING, cut_words=False
        )
        for key in ("before", "after")
    )
    assert before is not None and after is not None
    return {"before": before, "op": tw.words_op(before, after), "after": after}


def generated() -> dict[str, Any]:
    cases: dict[str, Any] = {}
    for name in BUILT:
        _, mapped, words = _sent(name)
        cases.update(_variants(name, mapped, words))
    for path in CAPTURED:
        name = path.name.removesuffix(".timeline.json")
        rows, transcript = _captured_rows(path), _upgraded(path)
        cases[f"{name}/stored"] = _case(f"{name}/stored", rows, transcript["words"])
        for grant in GRANTS:
            seen = guest_transcript(transcript, words=grant)
            view = tw.guest_words_view(
                transcript["words"], range(len(rows)), grant, cut_words=False
            )
            assert seen is not None and view is not None
            key = f"{name}/{grant.value}"
            cases[key] = _case(key, seen["utterances"], view)
    edit = _edited()
    return {"cases": cases, "op": edit, "reading_op": _for_reading(edit)}


def _encoded(value: dict[str, Any]) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n"


def test_the_fixture_matches_the_builders():
    """``expected`` is frozen: it is what the removed per-word view listed."""
    assert json.loads(CASES.read_text(encoding="utf-8")) == json.loads(_encoded(generated()))


@pytest.mark.parametrize("name", BUILT)
def test_a_stored_clock_holds_the_times_the_word_view_listed(name):
    _, mapped, words = _sent(name)
    rows = seated({"utterances": [{}] * len(mapped), "words": words})["utterances"]
    assert [row["words"] for row in rows] == _frozen()[f"{name}/host"]["expected"]


def test_the_cases_reach_what_they_are_named_for():
    cases = generated()["cases"]

    def words(name: str) -> list[dict[str, Any]]:
        return [w for row in cases[f"{name}/host"]["expected"] for w in row]

    assert words("teaser")[1]["timeline_start"] == 2.0
    assert cases["teaser/host"]["words"]["recordings"][0]["clock"]["main"]
    assert [w["mappable"] for w in words("zero_length_at_clip_end")] == [
        True,
        True,
        False,
        True,
        True,
        True,
        False,
    ]
    [_, only, twice] = words("repeated_off_the_main_line")
    assert (only["timeline_start"], only["timeline_end"]) == (0.5, 6.9)
    assert (twice["timeline_start"], twice["timeline_end"]) == pytest.approx((2.1, 8.4))
    assert cases["plays_as_recorded/host"]["words"]["recordings"][0]["clock"]["played"] is None
    assert cases["plays_nothing/host"]["words"]["recordings"][0]["clock"]["played"] == []
    assert len(cases["multi_take/host"]["words"]["recordings"]) == 2
    assert cases["plays_nothing/reading"]["expected"] == []
    assert cases["plays_nothing/selectable"]["words"]["recordings"] == []
    assert cases["plays_nothing/editor"]["words"]["recordings"]
    assert "" not in [w["text"] for w in words("off_record")]
    assert [w["text"] for w in words("edge_suppressed")] == ["lead", "said", "tail"]
    assert cases["suppressed_only/host"]["utterances"][1]["suppressed_only"]
    assert [w["text"] for w in words("one_word_on_two_rows")].count("two") == 2


def test_word_recordings_leaves_an_off_record_word_out():
    project, mapped, _ = _sent("off_record")
    heard = heard_project(project)
    sent = tw.word_recordings(
        mapped,
        [LaneRecordings(heard).for_row(mapped[0])],
        [[0, 1, 2]],
        [[]],
        SessionTimeline(heard),
    )
    assert sent["recordings"][0]["facts"][1] is None
    assert sent["runs"] == [[[0, 0, 1], [0, 2, 1]]]


def test_a_later_build_sees_an_edited_word_and_a_moved_unsure_line():
    project, rows = BUILT["one_word_on_two_rows"]()

    def facts(threshold: float) -> list[tw.Fact | None]:
        mapped = map_transcript_utterances_to_timeline(
            project, {"utterances": rows}, is_unsure=unsure_predicate(threshold)
        )
        assert mapped is not None
        return mapped["words"]["recordings"][0]["facts"]

    before = facts(0.5)
    assert before[0] is not None and before[0][4] & tw.UNSURE == 0
    assert (after := facts(0.95)[0]) is not None and after[4] & tw.UNSURE
    project.transcripts[0].words[0].text = "edited"
    assert (after := facts(0.5)[0]) is not None and after[0] == "edited"
    assert facts(0.5)[1:] == before[1:]


@pytest.mark.parametrize("grant", GRANTS)
def test_a_guest_holds_nothing_about_a_hidden_word(grant):
    _, _, host = _sent("suppressed_only")
    view = tw.guest_words_view(host, [0], grant, cut_words=False)
    assert view is not None
    [recording] = view["recordings"]
    assert recording["facts"][2] is None
    assert recording["rev"] == tw.facts_rev(recording["facts"])
    assert recording["rev"] != host["recordings"][0]["rev"]
    assert "bleed" not in json.dumps(view) and "two" not in json.dumps(view)


def test_a_guest_with_no_grant_gets_no_words():
    assert tw.guest_words_view(_sent("teaser")[2], [0], GuestWords.NONE, cut_words=False) is None


def _listed(listed: object) -> tw.TranscriptWords:
    host = dict(_sent("teaser")[2])
    host.pop("unheard")
    if listed is not None:
        host["unheard"] = listed
    return host  # type: ignore[return-value]


@pytest.mark.parametrize("listed", [None, [], [[], [], [], [], [], [], [], []], "none", [["0"]]])
def test_a_link_that_reads_no_cut_word_gets_no_words_without_the_unheard_list(listed):
    host = _listed(listed)

    for grant in (GuestWords.READING, GuestWords.SELECTABLE):
        assert tw.guest_words_view(host, [0], grant, cut_words=False) is None
    assert tw.guest_words_view(host, [0], GuestWords.SELECTABLE, cut_words=True) is not None


def test_the_unheard_list_reaches_no_guest_view_and_no_op():
    _, _, host = _sent("multi_take")
    rows = range(len(host["runs"]))
    assert len(host["unheard"]) == len(host["runs"])

    for grant, cut_words in ((GuestWords.READING, False), (GuestWords.SELECTABLE, True)):
        view = tw.guest_words_view(host, rows, grant, cut_words=cut_words)
        assert view is not None and "unheard" not in view
    assert "unheard" not in tw.words_op(host, host)


def _applied(before: tw.TranscriptWords, op: tw.WordsOp) -> list[list[Any]]:
    held = {r["rev"]: r["facts"] for r in before["recordings"]}
    out = []
    for delta in op["recordings"]:
        facts = list(delta["facts"]) if "facts" in delta else list(held[delta["base_rev"]])
        for edit in reversed(delta.get("splices", [])):
            facts[edit["index"] : edit["index"] + edit["delete"]] = edit["insert"]
        out.append(facts)
    return out


def test_words_op_rebuilds_any_successor_exactly():
    pick = random.Random(6503)

    def facts() -> list[tw.Fact | None]:
        return [
            None
            if pick.random() < 0.2
            else [pick.choice("ab"), pick.randrange(8) / 4, 2.0, None, 0]
            for _ in range(pick.randrange(9))
        ]

    def holding(found: list[tw.Fact | None]) -> tw.TranscriptWords:
        clock: tw.Clock = {"kind": "clips", "played": None, "main": None}
        recording: tw.Recording = {
            "track_id": "a",
            "source_id": None,
            "rev": tw.facts_rev(found),
            "clock": clock,
            "facts": found,
        }
        return {"detail": "full", "recordings": [recording], "runs": []}

    for _ in range(2000):
        before, after = holding(facts()), holding(facts())
        assert _applied(before, tw.words_op(before, after)) == [after["recordings"][0]["facts"]]
    first = holding(facts())
    assert _applied(first, tw.words_op(None, first)) == [first["recordings"][0]["facts"]]


@pytest.mark.parametrize(
    "path", [p for p in CAPTURED if p.name.startswith(HEARD_ONLY)], ids=lambda p: p.name
)
def test_a_captured_copy_upgrades_without_being_rewritten(path):
    stored = path.read_bytes()
    raw = json.loads(stored)
    snapshot = upgrade_timeline_snapshot(raw)
    assert snapshot is not None
    assert raw == json.loads(stored)
    assert snapshot["format"] == 3
    transcript = snapshot["view"]["transcript"]
    assert all("words" not in row for row in transcript["utterances"])
    assert {r["source_id"] for r in transcript["words"]["recordings"]} == {None, "reference_take2"}
    untouched = {k: v for k, v in raw["view"].items() if k != "transcript"}
    assert untouched == {k: v for k, v in snapshot["view"].items() if k != "transcript"}
    assert upgrade_timeline_snapshot(dict(snapshot)) == snapshot


@pytest.mark.parametrize(
    "path", [p for p in CAPTURED if not p.name.startswith(HEARD_ONLY)], ids=lambda p: p.name
)
def test_a_captured_copy_that_holds_cut_words_is_refused(path):
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["format"] == 1
    assert upgrade_timeline_snapshot(raw) is None


def _stored(*words: dict[str, Any]) -> dict[str, Any]:
    rows = [{"track_id": "a", "words": [word]} for word in words]
    return {"format": 2, "view": {"transcript": {"utterances": rows}}}


def _stored_word(**changed: Any) -> dict[str, Any]:
    word = {
        "text": "hi",
        "start": 0.0,
        "end": 0.5,
        "timeline_start": 0.0,
        "timeline_end": 0.5,
        "word_index": 0,
        "timing_target": {"track_id": "a", "source_id": None, "word_index": 0},
    }
    return {**word, **changed}


def test_one_index_with_two_values_opens_another_recording():
    later = _stored_word(timeline_start=9.0, timeline_end=9.5)
    snapshot = upgrade_timeline_snapshot(_stored(_stored_word(), later, _stored_word()))
    assert snapshot is not None
    words = snapshot["view"]["transcript"]["words"]
    assert [r["clock"]["times"] for r in words["recordings"]] == [[[0.0, 0.5]], [[9.0, 9.5]]]
    assert words["runs"] == [[[0, 0, 1]], [[1, 0, 1]], [[0, 0, 1]]]


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {"format": 4, "view": {}},
        {"format": "2", "view": {}},
        {**_stored(_stored_word()), "format": 1},
        {"format": 2, "view": None},
        {"format": 2, "view": {"transcript": {"utterances": "no"}}},
        _stored(_stored_word(text=1)),
        _stored(_stored_word(start="0")),
        _stored(_stored_word(start=10**400)),
        _stored(_stored_word(timeline_end=None)),
        _stored(_stored_word(word_index=-1)),
        _stored(_stored_word(word_index=1)),
        _stored(_stored_word(word_index=10**9)),
        _stored(_stored_word(timing_target=None)),
        _stored(_stored_word(ignored="yes")),
    ],
)
def test_an_unknown_format_or_a_malformed_word_is_refused(raw):
    assert upgrade_timeline_snapshot(raw) is None


def test_word_recordings_parity_mixed_slots_all_off_record_and_non_contiguous():
    project = EpisodeProject.create("wr-parity", "/tmp/wr-parity")
    project.tracks = [
        Track(id="a", label="A", role=TrackRole.DIALOGUE),
        Track(id="b", label="B", role=TrackRole.DIALOGUE),
        Track(id="c", label="C", role=TrackRole.DIALOGUE),
    ]
    project.transcripts = [
        Transcript(
            track_id="a",
            words=[
                TranscriptWord(text="w0", start=0.1, end=0.3),
                TranscriptWord(text="", start=0.4, end=0.5, suppressed=True),  # off-record
                TranscriptWord(text="w2", start=0.6, end=0.8),
                TranscriptWord(text="w3", start=0.9, end=1.1),
            ],
        ),
        Transcript(
            track_id="b",
            words=[
                TranscriptWord(text="", start=1.2, end=1.3, suppressed=True),  # all off-record
            ],
        ),
        Transcript(
            track_id="c",
            words=[
                TranscriptWord(text="c0", start=2.0, end=2.3),
            ],
        ),
    ]
    recs = LaneRecordings(project)
    rec_a = recs.for_source("a", None)
    rec_b = recs.for_source("b", None)
    rec_c = recs.for_source("c", None)
    # Distinct LaneRecording sharing same key with rec_a
    rec_a_dup = tw.LaneRecording(
        rec_a.track_id, rec_a.transcript, rec_a.placements, rec_a.clip_sources
    )
    rows = [
        {"track_id": "a"},
        {"track_id": "b"},
        {"track_id": "c"},
        {"track_id": "a"},
        {"track_id": "a"},
    ]
    row_recs = [rec_a, rec_b, rec_c, rec_a_dup, rec_a]
    row_ords = [[0, 1, 2, 3], [0], [0], [], [2, 3]]
    row_unheard = [[2], [0], [], [], [3]]
    sent = tw.word_recordings(rows, row_recs, row_ords, row_unheard, SessionTimeline(project))
    assert sent["unheard"] == row_unheard
    assert [r["track_id"] for r in sent["recordings"]] == ["a", "c"]
    assert sent["runs"] == [
        [[0, 0, 1], [0, 2, 2]],
        [],
        [[1, 0, 1]],
        [],
        [[0, 2, 2]],
    ]


if __name__ == "__main__" and "--write" in sys.argv:
    CASES.write_text(_encoded(generated()), encoding="utf-8")
