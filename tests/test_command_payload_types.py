from __future__ import annotations

import re

from scripts.export_document_command_schema import _command_type_name, _schema
from scripts.export_project_types import command_types


def _payload_refs() -> dict[str, str]:
    defs = _schema()["$defs"]
    return {
        _command_type_name(node): node["properties"]["payload"]["$ref"].rsplit("/", 1)[-1]
        for name, node in defs.items()
        if name.endswith("Command")
    }


def test_every_command_gets_its_payload_type() -> None:
    text = command_types()
    refs = _payload_refs()
    mapping = dict(
        re.findall(
            r"^\s{2}(\w+): (\w+);$", text.split("DocumentCommandPayloads = {")[1], re.MULTILINE
        )
    )
    assert mapping == refs


def test_payload_declarations_are_emitted_for_every_referenced_def() -> None:
    text = command_types()
    declared = set(re.findall(r"^export (?:interface|type) (\w+)", text, re.MULTILINE))
    assert set(_payload_refs().values()) <= declared
    assert {"PinShotPayload", "UnpinShotsPayload", "SetProgramModePayload"} <= declared
    assert "PinShotCommand" not in declared
