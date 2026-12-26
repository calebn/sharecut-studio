from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from podcast_mcp.services.record.state import ParticipantState, RecordSnapshot

_SPACES = re.compile(r"\s+")
_NUMBER = re.compile(r" \((?:[2-9]|[1-9]\d)\)$")


def normalize_name(name: str) -> str:
    folded = unicodedata.normalize("NFKD", name)
    bare = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return _SPACES.sub(" ", bare).strip().casefold()


def unnumbered(key: str) -> str | None:
    bare = _NUMBER.sub("", key)
    return None if bare == key else bare


def display_labels(people: Iterable[ParticipantState]) -> Mapping[str, str]:
    taken: set[str] = set()
    labels: dict[str, str] = {}
    for person in sorted(
        people, key=lambda p: p.joined_wall_ms if p.named_wall_ms is None else p.named_wall_ms
    ):
        label, number = person.display_name, 1
        while normalize_name(label) in taken:
            number += 1
            label = f"{person.display_name} ({number})"
        taken.add(normalize_name(label))
        labels[person.participant_id] = label
    return labels


def removed_labels(snap: RecordSnapshot | None) -> Mapping[str, str]:
    """The label of each person the host removed."""
    if snap is None:
        return {}
    labels = display_labels(snap.participants)
    return {p.participant_id: labels[p.participant_id] for p in snap.participants if p.removed}


def with_labels(
    rows: Sequence[Mapping[str, Any]], snap: RecordSnapshot | None
) -> list[dict[str, Any]]:
    labels = display_labels(snap.participants) if snap is not None else {}
    out: list[dict[str, Any]] = []
    for row in rows:
        person = dict(row)
        label = labels.get(person["participant_id"])
        if label is not None and label != person["display_name"]:
            person["display_label"] = label
        out.append(person)
    return out


def named_wall(person: Mapping[str, Any]) -> Mapping[str, int]:
    at = person.get("named_wall_ms")
    return {} if at is None else {"named_wall_ms": int(at)}
