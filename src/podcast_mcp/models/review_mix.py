"""Frozen review-mix version snapshot model."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, SerializerFunctionWrapHandler, model_serializer


class ReviewMixVersion(BaseModel):
    """Frozen review mix snapshot under artifacts/review/{id}/."""

    id: str
    label: str
    created_at: str
    audio_relpath: str
    duration_sec: float | None = None
    sha256: str | None = None
    source: str | None = None
    mp3_relpath: str | None = None
    object_store_key: str | None = None
    object_store_uploaded_at: str | None = None
    edit_head_id: str | None = None

    @model_serializer(mode="wrap")
    def _omit_none_edit_head(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if self.edit_head_id is None:
            data.pop("edit_head_id", None)
        return data
