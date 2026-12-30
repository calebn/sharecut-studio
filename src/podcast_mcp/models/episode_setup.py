"""What the app keeps about an episode beside its edits, so History can undo it."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    BaseModel,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from podcast_mcp.models.video import WHOLE

ReviewGateName = Literal["refine", "align"]


class SignOff(BaseModel):
    """One review gate's record. ``fingerprint`` is of what was reviewed."""

    status: Literal["pending", "done", "waived"]
    updated_at: str
    source: str
    notes: str = ""
    fingerprint: str
    accepted_drift: list[dict[str, Any]] | None = None
    accepted_plan_digest: str | None = None

    # A lambda has no return annotation; one would reduce the saved shape to a bare object.
    _omit_unset = model_serializer(mode="wrap")(
        lambda self, handler: _without_unset_align_fields(self, handler)
    )


def _without_unset_align_fields(
    sign_off: SignOff, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    data: dict[str, Any] = handler(sign_off)
    for name in ("accepted_drift", "accepted_plan_digest"):
        if data.get(name) is None:
            data.pop(name, None)
    return data


class ContextLeaf(BaseModel):
    """One transcript setting the app set, under its dotted key (``project/transcript_context``)."""

    value: Any
    over: str | None
    """Digest of the leaf the episode's ``transcript_context.yaml`` held when the app set it;
    None when the file held none."""


class EpisodeSetup(BaseModel):
    """Replace this model to change it; never edit it in place (``edits/project_copy.py``)."""

    sign_offs: dict[ReviewGateName, SignOff] = Field(default_factory=dict)
    context: dict[str, ContextLeaf] = Field(default_factory=dict)

    # A lambda has no return annotation; one would reduce the saved shape to a bare object.
    _omit_empty = model_serializer(mode="wrap")(
        lambda self, handler, info: _without_empty_context(self, handler, info)
    )

    def is_empty(self) -> bool:
        return not self.sign_offs and not self.context


def _without_empty_context(
    setup: EpisodeSetup, handler: SerializerFunctionWrapHandler, info: SerializationInfo
) -> dict[str, Any]:
    data: dict[str, Any] = handler(setup)
    if info.context != WHOLE and not setup.context:
        data.pop("context", None)
    return data


def without_align_sign_off(data: dict[str, Any]) -> None:
    """Drop the alignment sign-off from a raw project document.

    A copy without ``artifacts/`` leaves the align plan behind, so the accept of it cannot
    come along.
    """
    setup = data.get("setup")
    if setup is None:
        return
    sign_offs = setup.get("sign_offs") or {}
    sign_offs.pop("align", None)
    _drop_if_empty(data)


def take_source_setup(data: dict[str, Any], source: dict[str, Any]) -> None:
    """Make the transcript check and settings in the raw project document ``data`` those of ``source``."""
    held = source.get("setup") or {}
    record = (held.get("sign_offs") or {}).get("refine")
    sign_offs = dict((data.get("setup") or {}).get("sign_offs") or {})
    sign_offs.pop("refine", None)
    if record is not None:
        sign_offs["refine"] = record
    setup: dict[str, Any] = {"sign_offs": sign_offs}
    if held.get("context"):
        setup["context"] = held["context"]
    data["setup"] = setup
    _drop_if_empty(data)


def _drop_if_empty(data: dict[str, Any]) -> None:
    setup = data["setup"]
    if not setup.get("sign_offs") and not setup.get("context"):
        del data["setup"]
