from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.util.coded_error import CodedValueError


class SessionConfig(BaseModel):
    """Shared podcast session clock (remote recorders with different start/stop)."""

    # A removed key (``hint_sec``) fails loudly instead of being dropped.
    model_config = ConfigDict(extra="forbid")

    reference_speaker: str | None = Field(
        default=None,
        description="Speaker whose file clock anchors session t=0 (default: first in list)",
    )


class SpeakerGroup(BaseModel):
    name: str
    sources: list[str] = Field(min_length=1)
    session_start_in_file_sec: float | None = Field(
        default=None,
        description="File timestamp for session t=0; 0 if omitted (see `podcast ingest suggest`)",
    )
    session_offset_sec: float | None = Field(
        default=None,
        description="Fine-tune: shift this speaker later on session clock (subtract from trim)",
    )


class AlignAnchor(BaseModel):
    """Semantic anchor: place source phrase after reference phrase on the session clock."""

    reference_speaker: str
    reference_contains: str
    source_speaker: str
    source_contains: str
    gap_sec: float = 1.0
    align_to: str = Field(
        default="after_reference",
        description="after_reference (Q→A) or start (same moment on session clock)",
    )


class IngestManifest(BaseModel):
    """User-authored mapping from raw audio files to speakers (no DAW project files)."""

    session: SessionConfig | None = None
    speakers: list[SpeakerGroup] = Field(min_length=1)
    exclude: list[str] = Field(default_factory=list)
    align_anchors: list[AlignAnchor] = Field(default_factory=list)

    def reference_speaker_name(self) -> str:
        names = [speaker.name for speaker in self.speakers]
        if not (self.session and self.session.reference_speaker):
            return names[0]
        if self.session.reference_speaker not in names:
            raise CodedValueError(
                f"ingest.yaml names {self.session.reference_speaker!r} as the reference speaker, "
                f"but the speakers are {', '.join(names)}. Set session.reference_speaker to one of these names.",
                code="ingest_reference_unknown",
            )
        return self.session.reference_speaker

    @classmethod
    def load(cls, path: Path) -> IngestManifest:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return cls.model_validate(data)

    def resolve_sources(self, audio_dir: Path) -> list[tuple[str, list[Path]]]:
        out: list[tuple[str, list[Path]]] = []
        for group in self.speakers:
            paths = [(audio_dir / name).resolve() for name in group.sources]
            for p in paths:
                if not p.is_file():
                    raise FileNotFoundError(f"missing source for {group.name}: {p}")
            out.append((group.name, paths))
        return out
