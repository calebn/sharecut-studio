from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from podcast_mcp.edits.review_gate import check_gate_text_length
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope
from podcast_mcp.util.coded_error import CodedValueError

GateName = Literal["refine", "align"]
GateStatus = Literal["done", "waived"]


class StampReviewGatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate: GateName
    status: GateStatus
    text: str | None = Field(default=None, description="Notes for done, the reason for waived.")
    expected_fingerprint: str = Field(
        min_length=1, max_length=64, description="The status fingerprint the caller reviewed."
    )
    expected_plan_digest: str | None = Field(
        default=None,
        description="Align only: the plan digest the caller reviewed, null when none existed.",
    )

    @model_validator(mode="after")
    def _pins(self) -> Self:
        check_gate_text_length(
            self.text, subject="The notes are" if self.status == "done" else "The reason is"
        )
        if self.status == "waived" and not (self.text or "").strip():
            raise CodedValueError("a waiver needs a reason", code="gate_reason_required")
        if self.gate == "refine" and self.expected_plan_digest is not None:
            raise CodedValueError("only the align gate pins a plan", code="invalid_payload")
        if self.gate == "align" and "expected_plan_digest" not in self.model_fields_set:
            raise CodedValueError(
                "the align gate pins the plan it accepts (null when none)",
                code="align_plan_pin_required",
            )
        return self


class StampReviewGateCommand(DocumentCommandEnvelope):
    type: Literal["StampReviewGate"] = "StampReviewGate"
    payload: StampReviewGatePayload


HeldToolCommand = StampReviewGateCommand
