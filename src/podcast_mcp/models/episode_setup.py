"""What the app keeps about an episode beside its edits, so History can undo it."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, model_serializer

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


class EpisodeSetup(BaseModel):
    """Replace this model to change it; never edit it in place (``edits/project_copy.py``)."""

    sign_offs: dict[ReviewGateName, SignOff] = Field(default_factory=dict)

    def is_empty(self) -> bool:
        return not self.sign_offs


def without_align_sign_off(data: dict[str, Any]) -> None:
    """Drop the alignment sign-off from a raw project document.

    A copy without ``artifacts/`` leaves the align plan behind, so the accept of it cannot
    come along.
    """
    sign_offs = (data.get("setup") or {}).get("sign_offs") or {}
    sign_offs.pop("align", None)
    if "setup" in data and not sign_offs:
        del data["setup"]


def take_refine_sign_off(data: dict[str, Any], source: dict[str, Any]) -> None:
    """Make the transcript check in the raw project document ``data`` that of ``source``."""
    record = ((source.get("setup") or {}).get("sign_offs") or {}).get("refine")
    sign_offs = dict((data.get("setup") or {}).get("sign_offs") or {})
    sign_offs.pop("refine", None)
    if record is not None:
        sign_offs["refine"] = record
    data.pop("setup", None)
    if sign_offs:
        data["setup"] = {"sign_offs": sign_offs}
