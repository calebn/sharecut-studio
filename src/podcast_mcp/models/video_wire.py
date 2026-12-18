from __future__ import annotations

from typing import Any

SHOT_WIRE_KEYS = ("s", "e", "c")


def _start_of(item: Any) -> Any:
    if isinstance(item, dict):
        return item.get("s", item.get("start"))
    return getattr(item, "start", None)


def shots_to_wire(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        following = rows[index + 1]["start"] if index + 1 < len(rows) else None
        item: dict[str, Any] = {"id": row["id"], "s": row["start"]}
        if row["end"] != following:
            item["e"] = row["end"]
        item["c"] = row["cam"]
        item.update(
            (key, value) for key, value in row.items() if key not in ("id", "start", "end", "cam")
        )
        wire.append(item)
    return wire


def shots_from_wire(items: list[Any]) -> list[Any]:
    shots: list[Any] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or "s" not in item:
            shots.append(item)
            continue
        row = {key: value for key, value in item.items() if key not in SHOT_WIRE_KEYS}
        row["start"] = item["s"]
        if "e" in item:
            row["end"] = item["e"]
        elif index + 1 < len(items) and _start_of(items[index + 1]) is not None:
            row["end"] = _start_of(items[index + 1])
        if "c" in item:
            row["cam"] = item["c"]
        shots.append(row)
    return shots


def program_to_wire(data: dict[str, Any]) -> dict[str, Any]:
    if "shots" in data:
        data["shots"] = shots_to_wire(data["shots"])
    return data


def program_from_wire(data: Any) -> Any:
    if isinstance(data, dict) and isinstance(data.get("shots"), list):
        return {**data, "shots": shots_from_wire(data["shots"])}
    return data
