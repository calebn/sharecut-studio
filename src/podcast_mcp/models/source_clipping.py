from __future__ import annotations

from pydantic import BaseModel, Field, model_validator


class SourceClippingRegion(BaseModel):
    """Encoder-detected sample-peak clipping span in source seconds (recording sessions)."""

    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _end_after_start(self) -> SourceClippingRegion:
        if self.end_s <= self.start_s:
            raise ValueError("end_s must be greater than start_s")
        return self
