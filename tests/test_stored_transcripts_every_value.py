"""Every value the transcript models accept comes back from disk (#6495).

The values to try come from each field's own type, so a new field is covered on its own and
a field of a new type fails here until ``_values`` knows it.
"""

from __future__ import annotations

import itertools
import json
import random
import types
import typing
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.models.project_errors import ProjectUnreadableError
from podcast_mcp.models.stored_transcripts import COMBINED as COMBINED_TABLE
from podcast_mcp.models.stored_transcripts import (
    StoredWordsError,
    decode_rows,
    encode_rows,
    pack_combined,
    pack_words,
    unpack_combined,
    unpack_words,
)
from podcast_mcp.models.transcript import (
    ArchivedTranscriptWord,
    CombinedTranscript,
    CombinedUtterance,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.services.app import ProjectWorkspace

pytestmark = pytest.mark.unscoped_ok

TEXTS = ["", " ", "host", "0", "null", "\x00", "\n", 'q"\\', "wörld", "\u2028", "\U0001f600"]
FLOATS = [0.0, -0.0, 1.0, -1.5, 0.1 + 0.2, 1e-320, 1e308, 123456.789]
WHOLE = [0, 1, 2**63]


def _values(annotation: Any) -> list[Any]:
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType):
        return [value for arg in args for value in _values(arg)]
    if origin is typing.Literal:
        return list(args)
    if origin is tuple:
        return [tuple(pair) for pair in itertools.product([0.0, -0.0, 2.5], repeat=len(args))]
    known = {str: TEXTS, float: FLOATS, int: WHOLE, bool: [False, True], type(None): [None]}
    return known[annotation]


def _fields(model: type[BaseModel], *skip: str) -> dict[str, list[Any]]:
    return {
        name: _values(field.annotation)
        for name, field in model.model_fields.items()
        if name not in skip
    }


WORD_FIELDS = _fields(TranscriptWord)
UTTERANCE_FIELDS = _fields(CombinedUtterance)
SCALAR_FIELDS = _fields(Transcript, "words", "archived_words")


def _exact(value: Any) -> Any:
    """``value`` with its types, so ``0``, ``0.0``, ``-0.0`` and ``False`` all differ."""
    if isinstance(value, BaseModel):
        return {name: _exact(getattr(value, name)) for name in type(value).model_fields}
    if isinstance(value, (list, tuple)):
        return ("tuple" if isinstance(value, tuple) else "list", [_exact(v) for v in value])
    if isinstance(value, float):
        return value.hex()
    return (type(value).__name__, value)


def _word(**values: Any) -> TranscriptWord:
    return TranscriptWord(**{"text": "a", "start": 0.5, "end": 1.0, **values})


def _utterance(**values: Any) -> CombinedUtterance:
    base = {"track_id": "host", "speaker": "Host", "start": 0.5, "end": 1.0, "text": "a"}
    return CombinedUtterance(**{**base, **values})


def _cases(fields: dict[str, list[Any]]) -> list[Any]:
    return [
        pytest.param(name, value, id=f"{name}-{index}")
        for name, values in fields.items()
        for index, value in enumerate(values)
    ]


def _random_rows(rng: random.Random, fields: dict[str, list[Any]], count: int) -> list[dict]:
    """Rows whose columns are each constant, repeated in runs, or random."""
    columns = {}
    for name, values in fields.items():
        shape = rng.randrange(3)
        if shape == 0:
            columns[name] = [rng.choice(values)] * count
        elif shape == 1:
            half = rng.randrange(count + 1)
            columns[name] = [rng.choice(values)] * half + [rng.choice(values)] * (count - half)
        else:
            columns[name] = [rng.choice(values) for _ in range(count)]
    return [{name: column[row] for name, column in columns.items()} for row in range(count)]


@pytest.mark.parametrize(("name", "value"), _cases(WORD_FIELDS))
@pytest.mark.parametrize("count", [1, 3])
def test_a_word_field_holding_one_value_everywhere_round_trips(
    name: str, value: Any, count: int
) -> None:
    words = [_word(**{name: value}) for _ in range(count)]
    cut = [ArchivedTranscriptWord(ordinal=i, word=_word(**{name: value})) for i in range(count)]
    for active, archived in ((words, []), (words, cut), ([], cut)):
        packed = pack_words(active, archived)
        again = unpack_words(packed.data, packed.archived, count=packed.ref.count)
        assert _exact(again[0]) == _exact(active)
        assert _exact(again[1]) == _exact(archived)


@pytest.mark.parametrize(("name", "value"), _cases(UTTERANCE_FIELDS))
@pytest.mark.parametrize("count", [1, 3])
def test_an_utterance_field_holding_one_value_everywhere_round_trips(
    name: str, value: Any, count: int
) -> None:
    combined = CombinedTranscript(utterances=[_utterance(**{name: value}) for _ in range(count)])
    packed = pack_combined(combined)
    assert _exact(unpack_combined(packed.data, count=packed.ref.count)) == _exact(combined)


def _random_transcript(rng: random.Random, key: int) -> Transcript:
    rows = _random_rows(rng, WORD_FIELDS, rng.randrange(0, 12))
    words = [TranscriptWord(**row) for row in rows]
    split = rng.randrange(len(words) + 1)
    scalars = {name: rng.choice(values) for name, values in SCALAR_FIELDS.items()}
    scalars["track_id"] = f"{scalars['track_id']}{key}"
    return Transcript(
        **scalars,
        words=words[:split],
        archived_words=[
            ArchivedTranscriptWord(ordinal=rng.randrange(20), word=word) for word in words[split:]
        ],
    )


def _random_combined(rng: random.Random) -> CombinedTranscript | None:
    if rng.random() < 0.1:
        return None
    rows = _random_rows(rng, UTTERANCE_FIELDS, rng.randrange(0, 8))
    return CombinedTranscript(utterances=[CombinedUtterance(**row) for row in rows])


@pytest.mark.parametrize("seed", range(40))
def test_random_transcripts_survive_a_save_and_a_load(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    project = ProjectWorkspace.create(tmp_path / "ws").project
    project.transcript_data.per_track = [_random_transcript(rng, i) for i in range(3)]
    project.transcript_data.combined = _random_combined(rng)
    path = save_project(project)
    loaded = load_project(path)
    assert _exact(loaded.transcript_data) == _exact(project.transcript_data)
    first = path.read_bytes()
    save_project(loaded)
    assert path.read_bytes() == first


@pytest.mark.parametrize("name", ["speaker", "track_id", "text"])
def test_an_older_file_with_an_empty_utterance_field_opens(tmp_path: Path, name: str) -> None:
    path = _older_file(tmp_path, utterance={name: ""})
    combined = load_project(path).transcript_data.combined
    assert combined is not None
    assert [getattr(u, name) for u in combined.utterances] == ["", ""]


def _older_file(tmp_path: Path, *, word: dict | None = None, utterance: dict | None = None) -> Path:
    path = ProjectWorkspace.create(tmp_path / "ws").project.workspace_path()
    path /= EPISODE_PROJECT_FILENAME
    document = json.loads(path.read_text(encoding="utf-8"))
    row = {"text": "a", "start": 0, "end": 1, **(word or {})}
    said = {"track_id": "host", "speaker": "Host", "text": "a", "start": 0, "end": 1}
    document["version"] = "2.29"
    document["transcripts"] = {
        "per_track": [
            {
                "track_id": "host",
                "words": [row],
                "archived_words": [{"ordinal": "1", "word": row}],
            }
        ],
        "combined": {"utterances": [{**said, **(utterance or {})}] * 2},
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_an_older_file_is_read_as_leniently_as_the_models_read_it(tmp_path: Path) -> None:
    word = {"start": "1.5", "suppressed": 1, "confidence": "0.25", "trimmed_from": ["1", 2]}
    project = load_project(_older_file(tmp_path, word=word, utterance={"end": "2"}))
    expected = TranscriptWord.model_validate({"text": "a", "end": 1, **word})
    transcript = project.transcripts[0]
    assert _exact(transcript.words) == _exact([expected])
    assert _exact(transcript.archived_words) == _exact(
        [ArchivedTranscriptWord(ordinal=1, word=expected)]
    )
    combined = project.transcript_data.combined
    assert combined is not None and combined.utterances[0].end == 2.0


@pytest.mark.parametrize("bad", [{"start": "soon"}, {"suppressed": 7}, {"text": None}])
def test_an_older_file_the_models_refuse_is_a_coded_refusal(tmp_path: Path, bad: dict) -> None:
    with pytest.raises(ProjectUnreadableError):
        load_project(_older_file(tmp_path, word=bad))


@pytest.mark.parametrize("name", ["track_id", "speaker"])
def test_a_row_or_a_blob_without_a_required_run_column_is_refused(name: str) -> None:
    row = _utterance().model_dump()
    with pytest.raises(StoredWordsError):
        encode_rows([{k: v for k, v in row.items() if k != name}], COMBINED_TABLE)
    document = json.loads(encode_rows([row], COMBINED_TABLE))
    del document["runs"][name]
    with pytest.raises(StoredWordsError, match=f"{name} is missing"):
        decode_rows(json.dumps(document).encode(), table=COMBINED_TABLE)


def test_text_no_load_could_read_back_is_refused_at_the_save(tmp_path: Path) -> None:
    project = ProjectWorkspace.create(tmp_path / "ws").project
    project.transcript_data.per_track = [Transcript(track_id="host", words=[_word()])]
    path = save_project(project)
    before = path.read_bytes()
    project.transcripts[0].words[0].text = "\ud800"
    with pytest.raises(StoredWordsError):
        save_project(project)
    assert path.read_bytes() == before
