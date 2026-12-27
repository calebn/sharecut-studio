from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from podcast_mcp.services.document_sync.payloads_times import TimesReadAt
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope


class AddChapterPayload(TimesReadAt):
    time: float
    title: str


class UpdateChapterPayload(TimesReadAt):
    old_time: float
    old_title: str
    time: float
    title: str


class DeleteChapterPayload(TimesReadAt):
    time: float
    title: str


class AddSocialClipPayload(TimesReadAt):
    track_id: str
    start: float
    end: float
    title: str | None = None


class ProposeSocialClipsPayload(BaseModel):
    """Rerun clip proposals; approved and manual clips stay, the rest are replaced."""

    platform: str | None = None
    max_clips: int | None = Field(default=None, gt=0)


class ApproveSocialClipsPayload(BaseModel):
    """Approve social clip candidates by id in one undo step."""

    ids: list[str]


class RejectSocialClipsPayload(BaseModel):
    """Reject social clip candidates by id in one undo step."""

    ids: list[str]


class UpdateSocialClipPayload(TimesReadAt):
    id: str
    start: float
    end: float


class UpdateSocialClipDetailsPayload(BaseModel):
    """Retitle and/or approve one clip; an omitted field stays as it is, an empty title clears it."""

    id: str
    title: str | None = None
    approved: bool | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> UpdateSocialClipDetailsPayload:
        if self.title is None and self.approved is None:
            raise ValueError("set a title or an approval")
        return self


class DeleteSocialClipPayload(BaseModel):
    id: str


class AddChapterCommand(DocumentCommandEnvelope):
    type: Literal["AddChapter"] = "AddChapter"
    payload: AddChapterPayload


class UpdateChapterCommand(DocumentCommandEnvelope):
    type: Literal["UpdateChapter"] = "UpdateChapter"
    payload: UpdateChapterPayload


class DeleteChapterCommand(DocumentCommandEnvelope):
    type: Literal["DeleteChapter"] = "DeleteChapter"
    payload: DeleteChapterPayload


class AddSocialClipCommand(DocumentCommandEnvelope):
    type: Literal["AddSocialClip"] = "AddSocialClip"
    payload: AddSocialClipPayload


class ProposeSocialClipsCommand(DocumentCommandEnvelope):
    type: Literal["ProposeSocialClips"] = "ProposeSocialClips"
    payload: ProposeSocialClipsPayload


class ApproveSocialClipsCommand(DocumentCommandEnvelope):
    type: Literal["ApproveSocialClips"] = "ApproveSocialClips"
    payload: ApproveSocialClipsPayload


class RejectSocialClipsCommand(DocumentCommandEnvelope):
    type: Literal["RejectSocialClips"] = "RejectSocialClips"
    payload: RejectSocialClipsPayload


class UpdateSocialClipCommand(DocumentCommandEnvelope):
    type: Literal["UpdateSocialClip"] = "UpdateSocialClip"
    payload: UpdateSocialClipPayload


class UpdateSocialClipDetailsCommand(DocumentCommandEnvelope):
    type: Literal["UpdateSocialClipDetails"] = "UpdateSocialClipDetails"
    payload: UpdateSocialClipDetailsPayload


class DeleteSocialClipCommand(DocumentCommandEnvelope):
    type: Literal["DeleteSocialClip"] = "DeleteSocialClip"
    payload: DeleteSocialClipPayload
