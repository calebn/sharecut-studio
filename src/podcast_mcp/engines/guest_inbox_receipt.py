"""The one guest receipt function and its words (#5268)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from podcast_mcp.engines.guest_inbox import (
    REVOCATION_CLOSE,
    Closed,
    InboxState,
    LocalCopy,
    Saved,
    Uploading,
    may_release_local_copy,
    staged_bytes,
)
from podcast_mcp.engines.guest_inbox_capability import (
    FINAL_REVOCATIONS,
    INCOMPLETE_DAYS,
    STAGING_DAYS,
    IntentGrant,
    RefusalReason,
    Refused,
)
from podcast_mcp.engines.guest_inbox_wire import EnvelopeId, Sha256

ReceiptCause = Literal[
    "uploading",
    "retrying",
    "paused",
    "unreachable",
    "waiting_pickup",
    "saved",
    "not_accepted",
    "not_agreed",
    "withdrawn",
    "key_retired",
    "damaged",
    "expired",
    "abandoned",
    "part_conflict",
    "waiting_host",
]
Phase = Literal[
    "uploading",
    "paused",
    "waiting_for_host",
    "saved",
    "not_accepted",
    "not_agreed",
    "withdrawn",
    "expired",
    "damaged",
    "free_path",
]


@dataclass(frozen=True)
class Unreachable:
    pass


NextAttempt = IntentGrant | Refused | Unreachable

COPY_UPLOADING = "Uploading"
COPY_WAITING_PICKUP = "Waiting for host to pick up"
COPY_SAVED = "Saved to project"
COPY_NOT_ACCEPTED = "Not accepted by the host"
COPY_NOT_AGREED = "Not saved, because the recording was not agreed to"
COPY_WITHDRAWN = "Withdrawn"
COPY_EXPIRED_KEPT = "Expired, your recording is still on this device"
COPY_EXPIRED = "Expired"
COPY_WAITING_HOST = "Waiting for host to come online"
COPY_DAMAGED = "This upload did not arrive intact"
COPY_NOT_DELIVERED = "This upload did not reach the host"
COPY_NOT_FINISHED = "This upload is not finished"
COPY_PAUSED = "Upload paused"
HINT_NEW_LINK = "Ask the host for a new link once they are back."
HINT_NO_COPY = "No copy was found on this device. Ask the host what they have."
HINT_ASK_HOST = "Ask the host what they have."
HINT_HOST_CANNOT_TAKE = "The host's plan or storage cannot take it now. Keep this copy."
HINT_KEEP = "Keep this copy."
HINT_ASK_KEEP = "The host cannot take uploads this way right now. Keep this copy and ask the host."
HINT_TRY_LATER = "A temporary problem. Keep this copy and try again later."
HINT_WILL_RETRY = "A temporary problem. This upload will be retried."
HINT_RENEW_LINK = "The link has expired. Keep this copy and ask the host to renew it."
HINT_RENEW_ASK = "The link has expired. Ask the host to renew it."
HINT_HOST_UNAVAILABLE = "The host cannot take uploads this way right now. Ask the host."
HINT_HOST_FULL = "The host's plan or storage cannot take it now. Ask the host."
HINT_LINK_FULL = "This link has no room left for it. Keep this copy and ask the host."
HINT_LINK_FULL_ASK = "This link has no room left for it. Ask the host."
HINT_NOT_COVERED = "This link does not cover this recording. Keep this copy and ask the host."
HINT_NOT_COVERED_ASK = "This link does not cover this recording. Ask the host."
HINT_STUCK = "This upload cannot continue right now. Keep this copy and ask the host."
HINT_STUCK_ASK = "This upload cannot continue right now. Ask the host."
HINT_SEND_AGAIN = "Send it again. The host does not need to be online."
HINT_UNREACHABLE = (
    "The upload service cannot be reached. Keep this page open. "
    "The upload continues when the connection returns."
)
HINT_UNREACHABLE_KEEP = (
    "The upload service cannot be reached. Keep this copy. "
    "You can send it again when the connection returns."
)

_WORDS: dict[ReceiptCause, tuple[Phase, str]] = {
    "uploading": ("uploading", COPY_UPLOADING),
    "retrying": ("uploading", COPY_UPLOADING),
    "paused": ("paused", COPY_PAUSED),
    "unreachable": ("paused", COPY_PAUSED),
    "waiting_pickup": ("waiting_for_host", COPY_WAITING_PICKUP),
    "saved": ("saved", COPY_SAVED),
    "not_accepted": ("not_accepted", COPY_NOT_ACCEPTED),
    "not_agreed": ("not_agreed", COPY_NOT_AGREED),
    "withdrawn": ("withdrawn", COPY_WITHDRAWN),
    "key_retired": ("free_path", COPY_WAITING_HOST),
    "damaged": ("damaged", COPY_DAMAGED),
    "expired": ("expired", COPY_EXPIRED_KEPT),
    "abandoned": ("free_path", COPY_WAITING_HOST),
    "part_conflict": ("free_path", COPY_WAITING_HOST),
    "waiting_host": ("free_path", COPY_WAITING_HOST),
}
_RETRIABLE: frozenset[ReceiptCause] = frozenset(
    {"damaged", "expired", "abandoned", "part_conflict", "waiting_host"}
)
_NOT_DELIVERED_ON_RETRY: frozenset[ReceiptCause] = frozenset(
    {"abandoned", "part_conflict", "waiting_host"}
)
_NO_LOCAL_SAVE: frozenset[ReceiptCause] = frozenset({"uploading", "saved"})
_ABSENT_TEXT: dict[ReceiptCause, str] = {
    "uploading": COPY_NOT_FINISHED,
    "retrying": COPY_NOT_FINISHED,
    "paused": COPY_NOT_FINISHED,
    "unreachable": COPY_NOT_FINISHED,
    "key_retired": COPY_NOT_DELIVERED,
    "abandoned": COPY_NOT_DELIVERED,
    "part_conflict": COPY_NOT_DELIVERED,
    "waiting_host": COPY_NOT_DELIVERED,
}
_BLOCKED_HINT: dict[RefusalReason, str] = {
    "expired": HINT_NEW_LINK,
    "no_entitlement": HINT_ASK_KEEP,
    "entitlement_unavailable": HINT_TRY_LATER,
    "presign_unavailable": HINT_TRY_LATER,
    "over_quota": HINT_HOST_CANNOT_TAKE,
    "capacity": HINT_HOST_CANNOT_TAKE,
    "over_budget": HINT_LINK_FULL,
    "out_of_scope": HINT_NOT_COVERED,
    "part_invalid": HINT_STUCK,
    "unknown_suite": HINT_STUCK,
}
_PAUSED_HINT: dict[RefusalReason, tuple[str, str]] = {
    "expired": (HINT_RENEW_LINK, HINT_RENEW_ASK),
    "no_entitlement": (HINT_ASK_KEEP, HINT_HOST_UNAVAILABLE),
    "over_quota": (HINT_HOST_CANNOT_TAKE, HINT_HOST_FULL),
    "capacity": (HINT_HOST_CANNOT_TAKE, HINT_HOST_FULL),
    "over_budget": (HINT_LINK_FULL, HINT_LINK_FULL_ASK),
    "out_of_scope": (HINT_NOT_COVERED, HINT_NOT_COVERED_ASK),
}
_TEMPORARY: frozenset[RefusalReason] = frozenset({"presign_unavailable", "entitlement_unavailable"})
_ENDS_LIVE_ATTEMPT: frozenset[RefusalReason] = frozenset(
    {
        "revoked",
        "key_mismatch",
        "attempt_closed",
        "not_uploading",
        "not_reserved",
        "part_conflict",
    }
)


def disclosure_text(host_name: str, staging_days: int = STAGING_DAYS) -> str:
    return (
        "Your recording is sent encrypted to temporary storage, and only "
        f"{host_name}'s Studio, or the recovery code {host_name} keeps, can open it. "
        f"It stays there up to {staging_days} days after it finishes sending, "
        f"or until {host_name} saves it, then it is deleted. "
        f"An upload that does not finish is kept for up to {INCOMPLETE_DAYS} days after its last new part. "
        f"We will not delete your copy on this device until {host_name} has saved it. "
        "Do not clear this browser's data before then."
    )


@dataclass(frozen=True)
class GuestReceipt:
    phase: Phase
    text: str
    bytes_staged: int = 0
    offers_local_save: bool = False
    offers_retry: bool = False
    hint: str = ""


def cause_of_closed(state: Closed) -> ReceiptCause:
    if state.cause == "refused":
        return "not_agreed" if state.detail == "consent_withdrawn" else "not_accepted"
    return state.cause


def _revocation_cause(refused: Refused) -> ReceiptCause | None:
    if refused.reason == "key_mismatch":
        return "key_retired"
    if refused.reason == "revoked" and refused.kind in REVOCATION_CLOSE:
        return cause_of_closed(Closed(*REVOCATION_CLOSE[refused.kind]))
    return None


def _final(answer: NextAttempt) -> bool:
    """True for a final revocation: nothing takes over an upload told of it."""
    return (
        isinstance(answer, Refused)
        and answer.reason == "revoked"
        and answer.kind in FINAL_REVOCATIONS
    )


def _spares_completed(answer: NextAttempt) -> bool:
    """True for a link revocation or a removal: neither refuses a completed upload."""
    return (
        isinstance(answer, Refused)
        and answer.reason == "revoked"
        and answer.kind in ("link", "removed")
    )


def receipt_for(
    cause: ReceiptCause,
    local_copy: LocalCopy,
    next_attempt: NextAttempt,
    bytes_staged: int = 0,
) -> GuestReceipt:
    # A retired key lifts with a new link, so only a final revocation goes before it.
    replaceable = cause in _RETRIABLE or (cause == "key_retired" and _final(next_attempt))
    # An expired upload was complete, so what spares a complete one leaves its words.
    if cause == "expired" and _spares_completed(next_attempt):
        replaceable = False
    if replaceable and isinstance(next_attempt, Refused):
        cause = _revocation_cause(next_attempt) or cause
    phase, text = _WORDS[cause]
    present = local_copy == "present"
    if cause == "expired" and not present:
        text = COPY_EXPIRED
    elif local_copy == "absent":
        text = _ABSENT_TEXT.get(cause, text)
    retry = cause in _RETRIABLE and present and isinstance(next_attempt, IntentGrant)
    save = present and cause not in _NO_LOCAL_SAVE
    # Held back only by the silence: the upload is still closed, not waiting.
    kept_for_later = present and isinstance(next_attempt, Unreachable)
    if (retry or kept_for_later) and cause in _NOT_DELIVERED_ON_RETRY:
        text = COPY_NOT_DELIVERED
    hint = HINT_SEND_AGAIN if retry else _hint(cause, local_copy, next_attempt)
    return GuestReceipt(phase, text, bytes_staged, save, retry, hint)


def _hint(cause: ReceiptCause, local_copy: LocalCopy, next_attempt: NextAttempt) -> str:
    if cause in {"waiting_pickup", "saved"}:
        return ""
    if local_copy == "absent":
        return HINT_NO_COPY
    if cause == "uploading":
        return ""
    if cause == "retrying":
        return HINT_WILL_RETRY
    if cause == "unreachable":
        return HINT_UNREACHABLE
    if cause == "paused":
        pair = (HINT_STUCK, HINT_STUCK_ASK)
        if isinstance(next_attempt, Refused):
            pair = _PAUSED_HINT.get(next_attempt.reason, pair)
        present, unknown = pair
        return present if local_copy == "present" else unknown
    if local_copy == "unknown":
        return HINT_ASK_HOST
    if cause == "key_retired":
        return HINT_NEW_LINK
    if cause in _RETRIABLE and isinstance(next_attempt, Unreachable):
        return HINT_UNREACHABLE_KEEP
    if cause in _RETRIABLE and isinstance(next_attempt, Refused):
        if next_attempt.reason == "revoked" and next_attempt.kind == "link":
            return HINT_NEW_LINK
        return _BLOCKED_HINT.get(next_attempt.reason, HINT_KEEP)
    return ""


def _ends(answer: NextAttempt) -> bool:
    """True for an answer that says this upload will never be accepted."""
    return isinstance(answer, Refused) and answer.reason in _ENDS_LIVE_ATTEMPT


def _free_receipt(
    refused: Refused, local_copy: LocalCopy, next_attempt: NextAttempt
) -> GuestReceipt:
    """For a refusal with no envelope state to show in its place."""
    cause = _revocation_cause(refused)
    if cause is None:
        cause = "part_conflict" if refused.reason == "part_conflict" else "waiting_host"
    return receipt_for(cause, local_copy, next_attempt)


def guest_receipt(
    state: InboxState,
    *,
    link_secret: bytes,
    envelope_id: EnvelopeId,
    file_sha256: Sha256,
    local_copy: LocalCopy,
    next_attempt: NextAttempt,
) -> GuestReceipt:
    if isinstance(state, Uploading):
        if isinstance(next_attempt, Refused) and _ends(next_attempt):
            return _free_receipt(next_attempt, local_copy, next_attempt)
        live: ReceiptCause = "unreachable" if isinstance(next_attempt, Unreachable) else "uploading"
        return receipt_for(live, local_copy, next_attempt, staged_bytes(state))
    if isinstance(state, Saved):
        proven = may_release_local_copy(state, envelope_id, file_sha256, link_secret)
        return receipt_for("saved" if proven else "waiting_pickup", local_copy, next_attempt)
    if isinstance(state, Closed):
        return receipt_for(cause_of_closed(state), local_copy, next_attempt)
    return receipt_for("waiting_pickup", local_copy, next_attempt)


def refusal_receipt(
    answer: Refused | Unreachable,
    state: InboxState | None,
    *,
    link_secret: bytes,
    envelope_id: EnvelopeId,
    file_sha256: Sha256,
    local_copy: LocalCopy,
    next_attempt: NextAttempt,
) -> GuestReceipt:
    if isinstance(answer, Unreachable) and isinstance(next_attempt, IntentGrant):
        next_attempt = answer
    # Short of past Uploading, an answer that ends the upload beats the rest.
    if state is None or isinstance(state, Uploading):
        # A final revocation goes before whichever ending came first.
        for ending in sorted((answer, next_attempt), key=lambda a: not _final(a)):
            if isinstance(ending, Refused) and _ends(ending):
                return _free_receipt(ending, local_copy, next_attempt)
    if state is None:
        if isinstance(answer, Unreachable):
            return receipt_for("unreachable", local_copy, answer)
        return _free_receipt(answer, local_copy, next_attempt)
    own = guest_receipt(
        state,
        link_secret=link_secret,
        envelope_id=envelope_id,
        file_sha256=file_sha256,
        local_copy=local_copy,
        next_attempt=next_attempt,
    )
    if not isinstance(state, Uploading):
        return own
    live: ReceiptCause = "unreachable"
    if isinstance(answer, Refused):
        live = "retrying" if answer.reason in _TEMPORARY else "paused"
    return receipt_for(live, local_copy, answer, own.bytes_staged)
