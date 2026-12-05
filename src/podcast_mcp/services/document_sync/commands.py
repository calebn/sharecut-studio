"""Typed document-plane commands. Separate from transport."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from podcast_mcp.models import CutIntent
from podcast_mcp.services.session_sync import ClientRole
from podcast_mcp.util.coded_error import CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.services.document_sync.expected_file import FileStampWire

ActorKind = Literal["host", "agent", "cli", "guest", "system"]

_ROLE_TO_ACTOR_KIND: dict[ClientRole, ActorKind] = {
    "viewer": "host",
    "agent": "agent",
    "cli": "cli",
    "guest": "guest",
}


def _normalize_capabilities(capabilities: Iterable[str] | None) -> tuple[str, ...] | None:
    if capabilities is None:
        return None
    return tuple(sorted(set(capabilities)))


def _kind_for_role(role: ClientRole) -> ActorKind:
    kind = _ROLE_TO_ACTOR_KIND.get(role)
    if kind is None:
        raise CodedValueError(f"Unknown client role: {role!r}", code="unknown_client_role")
    return kind


@dataclass(frozen=True)
class Actor:
    """Explicit identity of the client or system submitting a document command."""

    kind: ActorKind
    client_id: str
    role: ClientRole
    capabilities: tuple[str, ...] | None = None
    author: str | None = None

    @classmethod
    def host(cls, client_id: str, *, author: str | None = None) -> Actor:
        """Interactive host viewer submitting from ShareCut Studio."""
        return cls(kind="host", client_id=client_id, role="viewer", author=author)

    @classmethod
    def agent(cls, client_id: str = "mcp-agent", *, author: str | None = None) -> Actor:
        """Host MCP or embedded agent submitting a document command."""
        return cls(kind="agent", client_id=client_id, role="agent", author=author)

    @classmethod
    def cli(cls, client_id: str = "cli", *, author: str | None = None) -> Actor:
        """Host CLI submitting a document command."""
        return cls(kind="cli", client_id=client_id, role="cli", author=author)

    @classmethod
    def guest(
        cls,
        client_id: str,
        *,
        capabilities: Iterable[str] | None = None,
        author: str | None = None,
    ) -> Actor:
        """Share guest submitting via review link or remote MCP."""
        return cls(
            kind="guest",
            client_id=client_id,
            role="guest",
            capabilities=_normalize_capabilities(capabilities),
            author=author,
        )

    @classmethod
    def system(cls, client_id: str = "system", *, author: str | None = None) -> Actor:
        """Internal host system operation submitting a document command."""
        return cls(kind="system", client_id=client_id, role="agent", author=author)


DocumentCommandType = Literal[
    "AddComment",
    "UpdateComment",
    "ResolveComment",
    "DeleteComment",
    "AddReply",
    "SetActionDone",
    "AddAction",
    "UndoHistory",
    "RedoHistory",
    "GotoHistory",
    "RecordHistory",
    "ApproveEdits",
    "RejectEdits",
    "ApplySuggestedActions",
    "UpdatePendingEdit",
    "RestoreAppliedEdit",
    "RestoreClipBleed",
    "SetClipFade",
    "SetClipsFade",
    "SetClipGain",
    "SetClipsGain",
    "SetJoinFadeLimit",
    "TrimClipEdge",
    "RollClipJoin",
    "SetJoinMode",
    "SetClipJoin",
    "ApplyFadeRecommendations",
    "ApplyFadeRecommendationList",
    "SetEffectBypass",
    "AddEffect",
    "ReconcileTranscript",
    "SuppressBleed",
    "SuppressLowAudibility",
    "SetBleedAlignmentMode",
    "RemoveEffect",
    "ReplaceTranscriptMatches",
    "CorrectTranscriptWord",
    "ApplyTranscriptCleanup",
    "VerifyTranscript",
    "CorrectTranscriptPhrase",
    "SetTranscriptWordSuppressed",
    "SetTranscriptWordAutomatic",
    "SetTranscriptWordsIgnored",
    "SetTranscriptWordTiming",
    "LabelSpeakerWindow",
    "AddChapter",
    "UpdateChapter",
    "DeleteChapter",
    "SetFeedField",
    "ClearFeedField",
    "AddSocialClip",
    "ProposeSocialClips",
    "ApproveSocialClips",
    "RejectSocialClips",
    "UpdateSocialClip",
    "UpdateSocialClipDetails",
    "DeleteSocialClip",
    "SetEnvelope",
    "ApplyDucking",
    "EditSelectedRange",
    "SuggestPendingEdit",
    "StageTimeRangeCut",
    "StageTextMatchCut",
    "StageUtteranceCut",
    "StageWordsCut",
    "SplitAtTime",
    "DeleteClip",
    "DuplicateSegment",
    "MoveSegment",
    "InsertGap",
    "InsertSegment",
    "FillRoomTone",
    "ExtractRoomToneBed",
    "ClearExtractedRoomToneBed",
    "ApplyAutoEdits",
    "ProposeTighten",
    "ApplyEditPlan",
    "ShortenWordGaps",
    "StripSilence",
    "FadeJoins",
    "CrossfadeJoins",
    "MoveByText",
    "MoveClips",
    "PasteSegment",
    "CutRange",
    "RippleDeleteText",
    "RenameProject",
    "SetRecordSessionName",
    "AcceptSessionSuggestion",
    "SkipSessionSuggestion",
    "SelectSessionTake",
    "AddTrack",
    "SetTrackMedia",
    "SetTrackMeta",
    "SetTrackFader",
    "SetTrackMute",
    "RemoveTrack",
    "ReorderTrack",
]


@dataclass
class DocumentCommand:
    type: DocumentCommandType
    payload: dict[str, Any]
    client_id: str
    role: ClientRole
    client_seq: (
        int | None
    )  # None: the server assigns a negative sequence (host MCP/CLI, remote MCP)
    command_id: str = field(default_factory=lambda: uuid4().hex)
    causation_id: str | None = None
    expected_file: FileStampWire | Mapping[str, int] | None = None

    def to_row(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "client_id": self.client_id,
            "client_seq": self.client_seq,
            "role": self.role,
            "type": self.type,
            "payload": self.payload,
            "causation_id": self.causation_id,
        }


@dataclass(frozen=True)
class TrustedCommandContext:
    """Origin facts that only a server-side command adapter may establish."""

    boundary_intent: CutIntent = CutIntent.PROGRAMMATIC
    comment_id: str | None = None
    reply_id: str | None = None
    review_version_id: str | None = None
    record_guest_receipt: bool = False
    allow_unguarded_history_move: bool = False


PROGRAMMATIC_COMMAND = TrustedCommandContext()
INTERACTIVE_COMMAND = TrustedCommandContext(boundary_intent=CutIntent.HUMAN_BOUNDARIES)
UNGUARDED_HISTORY_COMMAND = TrustedCommandContext(allow_unguarded_history_move=True)


def command_context_for_role(role: ClientRole) -> TrustedCommandContext:
    """Only the host's own viewer role stamps a human cut; every other actor is programmatic."""
    return INTERACTIVE_COMMAND if role == "viewer" else PROGRAMMATIC_COMMAND


def command_context_for_share(capabilities: list[str] | None) -> TrustedCommandContext:
    """An Editor share's hand edits are human like the host's; a Commenter's stay programmatic."""
    from podcast_mcp.services.document_sync.capabilities import edit_commands_allowed

    return INTERACTIVE_COMMAND if edit_commands_allowed(capabilities) else PROGRAMMATIC_COMMAND


def actor_from_command(
    command: DocumentCommand,
    *,
    capabilities: Iterable[str] | None = None,
    author: str | None = None,
) -> Actor:
    """Derive an ``Actor`` from a ``DocumentCommand`` when no explicit actor was passed."""
    kind = _ROLE_TO_ACTOR_KIND.get(command.role, "agent")
    return Actor(
        kind=kind,
        client_id=command.client_id,
        role=command.role,
        capabilities=_normalize_capabilities(capabilities),
        author=author,
    )


def actor_for_host_role(
    role: ClientRole,
    client_id: str,
    *,
    author: str | None = None,
) -> Actor:
    """Build the ``Actor`` matching a host adapter's ``ClientRole``."""
    return Actor(
        kind=_kind_for_role(role),
        client_id=client_id,
        role=role,
        author=author,
    )
