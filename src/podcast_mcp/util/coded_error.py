"""A domain refusal: an anticipated condition whose message is written for the caller.

A ``CodedError`` says the request cannot be honoured as asked (a stale guard, an unknown id,
an out-of-range index, a missing file or project, a required step not done yet). Its message
is safe to show the host, and its ``code`` is a stable, machine-readable name for the refusal.
Never build the message from another exception's text: log that and chain it with ``from``.
Any other exception is treated as a bug: adapters that must not leak internals (MCP, owner and
guest) keep its text on the server.

Every adapter reports the same message and code: the MCP tool result's
``structured_content.error_code`` (``mcp/tool_errors.py`` and guest remote MCP, both through
``util/tool_refusal.py``, which reads ``guest_message()`` instead for a share guest), the CLI's
``Error: <message> (code <code>)`` line (``cli/busy.py``) and, on routes that map one, the
GUI's ``X-Sharecut-Error-Code`` header (set by ``gui.routes.deps.coded_http_error``). ``project_busy`` (a lock timeout) uses the same
adapters but is not a ``CodedError``; see ``util/project_state.py``.

Raise a refusal through the class matching the builtin the call site always raised
(``CodedValueError`` / ``CodedKeyError`` / ``CodedFileNotFoundError``), so callers that catch
the builtin keep working, or give a named guard class both bases and a class-level ``code``::

    class TranscriptTextChangedError(CodedError, ValueError):
        code = "transcript_changed"
"""

from __future__ import annotations

from typing import Any

from podcast_mcp.util.redact import mentions_host_path

GENERIC_GUEST_MESSAGE = "That didn't work; ask the host to check this episode."
"""Fallback for a code without approved guest-facing copy."""

_GUEST_MESSAGES = {
    "account_exists": "An account with this email already exists. Try signing in instead.",
    "applied_edit_not_found": "That edit is no longer in this episode. Look at History again.",
    "assistant_link_limited": (
        "This link was made by the host's AI assistant, so it can't do this. Ask the host for a "
        "link made in Studio. If you are that assistant, use your own ShareCut tool, which asks "
        "the host when it needs to. Nothing was changed."
    ),
    "auth_email_required": "An email address is required to sign in.",
    "auth_identity_required": "Sign-in information is missing. Try again.",
    "auth_provider_unknown": "That sign-in provider isn't supported.",
    "auth_provider_unsupported": "That sign-in provider isn't supported.",
    "authentication_required": "Sign in to open this link.",
    "authz_denied": "This action isn't available to you here.",
    "bleed_restore_changed": "The audio you selected changed. Nothing was changed. Select the clip and try again.",
    "boundary_changed": "This clip's edge changed. Nothing was saved. Adjust the edge again.",
    "chapter_not_found": "That chapter was renamed, moved or removed. Look at the chapter list and try again.",
    "chapter_time_taken": "Another chapter already starts in that second. Choose a different time.",
    "chapter_title_required": "A chapter needs a title. Name it and try again.",
    "client_outdated": "This episode changed since your view loaded. Reloading the latest version.",
    "clip_auto_reduction_changed": "This clip changed. Nothing was saved. Toggle auto reduction again.",
    "clip_fade_changed": "This clip changed. Nothing was saved. Adjust the fade again.",
    "clip_gain_changed": "This clip changed. Nothing was saved. Adjust the gain again.",
    "clip_not_found": "That clip is unavailable. Reload the page to see the latest version.",
    "comment_not_found": "That comment was deleted. Add a new comment instead.",
    "comment_thread_exists": "There is already a question on this suggestion. Reply there.",
    "cut_scope_changed": "That edit was not applied. Nothing was changed. Select it again to try another cut, or leave a comment for the host.",
    "document_conflict": "This part of the episode changed first, so nothing was saved. Look at it again, then make your change.",
    "duplicate_track_target": "Each track can only be replaced once in the same import.",
    "edit_not_found": "That suggestion is no longer waiting. Look at the list again.",
    "effect_ambiguous": "This track has that effect more than once. Choose which one you mean.",
    "effect_changed": "That effect was moved or changed on this track. Nothing was changed. Pick it again.",
    "empty_text": "Enter some text and try again.",
    "enrollment_past_end": "A voice sample is past the end of this recording. Choose a sample inside the audio.",
    "envelope_changed": "This track's volume points changed. Nothing was saved. Adjust them again.",
    "export_busy": "This project is busy with an export or render. Try again when it finishes.",
    "effect_would_harm": "This effect would harm the voice on this track, so it was not added.",
    "export_file_changed": "That file changed after the list loaded. Refresh and download again.",
    "export_file_held": "A file is open on the host's computer, so it could not be replaced. Ask the host to close it, then try again.",
    "export_file_gone": "That file is no longer there. Refresh to see what is available.",
    "export_out_of_date": "This file is older than the current edit. Export again to download it.",
    "export_running": "Exporting now. Download when it finishes.",
    "export_target_not_file": "An export file can't be written because something else is in its place. Ask the host to check the export folder.",
    "export_ticket_expired": "That download link has expired. Refresh and download again.",
    "export_ticket_invalid": "That download link is not valid. Refresh and download again.",
    "feed_field_changed": "This changed after you started editing, so your change wasn't saved. Read the newer version, then save yours again if you still want it.",
    "feed_value_invalid": "One of the show details isn't valid. Check what you entered, or ask the host to check the rest.",
    "feed_write_failed": "The feed file could not be written on the host's computer. Ask the host to check that its disk has space and is not read-only, then try again.",
    "frozen_review_view": "This version is a published copy. Ask the host for the latest version to do that.",
    "frozen_review_view_unavailable": "This version's published timeline isn't available right now. Ask the host to republish.",
    "held_times_changed": "That part of the show changed after this was suggested. Reject it and suggest it again.",
    "history_entry_not_found": "That History step is no longer there. Look at History again.",
    "history_stale": "The episode changed first, so nothing was undone or redone. Look at the latest change, then try again.",
    "invalid_project_name": "That name can't be used. Enter one of up to 120 letters, numbers and signs and try again.",
    "live_approval_unavailable": "Episode approval is available only on review links.",
    "gate_text_too_long": "That note is too long. Shorten it and try again.",
    "guest_render_disabled": "Heavy rendering on shared links is turned off on this host. Ask the host to enable it.",
    "invalid_audio": "This upload is not a playable audio file. Choose a supported audio file and try again.",
    "invalid_batch_id": "This upload batch isn't valid. Try importing again.",
    "invalid_credentials": "That email or password wasn't recognized. Try again.",
    "invalid_lease": "Your recording access is no longer valid. Ask the host to reconnect you.",
    "job_not_found": "That job isn't available. Refresh and try again.",
    "job_running": "Another job is already running for this episode. Wait for it to finish and try again.",
    "magic_link_invalid": "That sign-in link is invalid or has expired. Request a new one.",
    "media_tools_unavailable": "ShareCut can't process audio on this device yet.",
    "missing_argument": "Something is missing from that request. Fill it in and try again.",
    "missing_media": "A file of this episode is missing on the host's computer. Ask the host to check it.",
    "mix_out_of_date": "The mix is out of date. Ask the host to refresh it before playing this range.",
    "model_needed": "The host needs to download a model first; ask the host to open ShareCut Studio.",
    "move_busy_jobs": "This episode is busy with a run or export. Move it when that finishes.",
    "move_cross_volume": "That folder is on a different drive, which isn't supported yet. Choose a folder on the same drive.",
    "move_dest_exists": "This episode is already in that folder. Choose another folder.",
    "move_dest_invalid": "Choose an existing folder you can write to, outside this episode.",
    "move_failed": "The move didn't finish, so the episode stays where it was.",
    "move_in_use": "Another program is using this episode's files. Close it and try again.",
    "move_others_connected": "Someone else has this episode open. Ask them to close it, then move it.",
    "move_room_open": "A recording room is open for this episode. End it before moving the episode.",
    "no_clip_at_time": "Nothing plays there. Choose a place with audio.",
    "no_mix": "No mix is available yet. Ask the host to refresh it.",
    "no_transcript_match": "Nobody says that in this episode. Search for other words.",
    "nothing_of_yours_to_redo": "There is nothing of yours to redo. Redo brings back only what you undid.",
    "nothing_of_yours_to_undo": "There is nothing of yours to undo. The latest change is someone else's.",
    "nothing_to_redo": "There is nothing to redo.",
    "nothing_to_undo": "There is nothing to undo.",
    "oauth_callback_incomplete": "Sign-in didn't finish. Try signing in again.",
    "oauth_credentials_incomplete": "Sign-in with that provider isn't configured on the host. Ask the host to check it.",
    "oauth_email_missing": "That account didn't share an email address. Try another sign-in option.",
    "oauth_exchange_failed": "Sign-in didn't complete with that provider. Try again.",
    "oauth_provider_error": "Sign-in didn't complete with that provider. Try signing in again.",
    "oauth_provider_unavailable": "Sign-in with that provider isn't available right now. Try again in a moment.",
    "oauth_provider_unsupported": "That sign-in provider isn't supported.",
    "oauth_state_invalid": "Your sign-in session expired or couldn't be verified. Try signing in again.",
    "out_of_range": "That is outside the episode or the allowed values. Choose another value and try again.",
    "passkey_authentication_challenge_invalid": "That passkey sign-in expired or couldn't be verified. Try again.",
    "passkey_invalid": "That passkey couldn't be verified. Try again or use another sign-in option.",
    "paused_review_view_unavailable": "This paused snapshot isn't available right now. Ask the host to resume or resend the link.",
    "passkey_registration_challenge_invalid": "That passkey registration expired or couldn't be verified. Try again.",
    "passkey_signature_invalid": "That passkey couldn't be verified. Try again or use another sign-in option.",
    "passkey_signature_required": "Passkey verification was incomplete. Try again.",
    "passkey_unknown": "That passkey isn't recognized. Try another passkey or sign-in option.",
    "passkey_user_mismatch": "That passkey belongs to a different account. Try another sign-in option.",
    "passkey_user_missing": "That passkey's account isn't available. Try another sign-in option.",
    "passkey_verification_unavailable": "Passkey sign-in isn't available on this host. Try another sign-in option.",
    "password_empty": "Enter a password and try again.",
    "password_too_short": "Password must be at least 8 characters.",
    "pending_edit_changed": "This edit changed since you reviewed it. Review the updated edit before trying again.",
    "pending_preview_unavailable": "This preview isn't available right now. Ask the host to check the project.",
    "pipeline_attended": "The host set this project to attended runs; ask the host to start it.",
    "pipeline_config_invalid": "That pipeline setting isn't valid. Ask the host to check the pipeline settings.",
    "pipeline_from_step_unknown": "That pipeline step isn't available. Choose one of the pipeline's steps.",
    "pipeline_job_unavailable": "The run started but its status isn't available. Ask the host to check the project.",
    "pipeline_no_steps": "That run has no steps to do. Choose at least one step that isn't skipped.",
    "pipeline_only_step_unknown": "That pipeline step isn't available. Choose one of the pipeline's steps.",
    "pipeline_retime_with_force": "Re-time words and re-transcribe can't run together. Choose one.",
    "pipeline_skip_steps_unknown": "A step to skip isn't available. Choose from the pipeline's steps.",
    "pipeline_step_not_shared": "That step is not available on a share link.",
    "project_busy": "This project is busy; try again.",
    "project_file_unreadable": "The project file can't be read right now; ask the host to check it.",
    "project_moved_partial": "The episode moved, but some links could not be updated. Reopen it from its new folder.",
    "project_not_found": "This link isn't available right now; ask the host to check it.",
    "project_saved_write_failed": "Your change is saved, but the host's computer could not write after it. Ask the host to check that its disk has space before you make the next one.",
    "project_unreadable": "This project can't be opened right now; ask the host to check it.",
    "project_version_newer": "This episode needs a newer version of ShareCut Studio; ask the host to update the app.",
    "project_version_unsupported": "This episode can't be opened by this version of ShareCut Studio; ask the host to check it.",
    "project_write_failed": "Your change could not be saved on the host's computer. Ask the host to check that its disk has space and is not read-only, then try again.",
    "range_changed": "This part changed since you selected it. Select it again and retry.",
    "readable_timing_unavailable": "This reading copy needs word timings after a partial cut. Choose Text or Markdown instead.",
    "record_consent_required": "Confirm your consent for this take before uploading.",
    "record_removed_refused": "The host isn't accepting more recordings from you.",
    "record_video_required": "This link does not include video. Ask the host for a link with video.",
    "registry_backup_integrity_changed": "The host's sharing setup needs attention; ask the host to check it.",
    "registry_backup_invalid_path": "The host's sharing setup needs attention; ask the host to check it.",
    "registry_not_private": "The host's sharing setup needs attention; ask the host to check it.",
    "replacement_match_out_of_range": "That match changed. Preview again and retry.",
    "replacement_token_invalid": "Each replacement word needs a letter or number.",
    "rerender_not_allowed": "Re-rendering audio isn't available on this link. Ask the host to refresh the mix.",
    "review_artifacts_not_private": "The host's review files need attention; ask the host to check them.",
    "review_media_not_found": "This review's audio isn't available right now; ask the host to republish.",
    "review_version_not_found": "This link's audio isn't available right now. Ask the host to check it.",
    "roll_needs_abutting_clips": "These clips need to touch before their join can be rolled. Move one clip to the other or trim an edge.",
    "room_tone_measuring": "Room tone is still being measured for this episode. Try again in a moment.",
    "review_mix_out_of_date": "This published mix includes audio that was since cut or muted, so this link can't download it. Open the link to play the current edit, or ask the host to publish a new version.",
    "share_acl_denied": "Your account is not on this link's guest list. Ask the host to invite you.",
    "live_media_unavailable": "Live video and audio can't connect right now. Your recording on this device carries on.",
    "live_media_refused": "Live video and audio couldn't start for this room. Your recording on this device carries on.",
    "live_media_off": "This room connects people directly, without a media server. Your recording on this device carries on.",
    "live_track_gone": "That person's live video or audio has stopped. Your recording on this device carries on.",
    "history_step_missing": "That step's saved state is missing, so it can't be undone or redone. Ask the host to check this episode.",
    "host_decides_agent_proposals": "Only the host can decide what an agent proposed.",
    "share_capability_required": "This action isn't available on this link. Ask the host to update its access.",
    "share_not_found": "This link isn't available right now; ask the host to check it.",
    "share_pause_audio_unavailable": "This link couldn't be paused. Ask the host to check the episode's audio.",
    "share_pause_not_live": "Only live review links can be paused.",
    "share_sidecar_corrupt": "The host's sharing setup needs attention; ask the host to check it.",
    "shared_audio_out_of_date": "This audio is older than the current edit, so this link can't download it. Ask the host to refresh the mix.",
    "shared_track_muted": "This track is muted in the episode, so this link can't download its audio.",
    "share_paused": "Live updates are paused right now. You can still play and leave comments.",
    "share_token_mismatch": "This link isn't available right now; ask the host to check it.",
    "sign_in_required": "Sign in to continue.",
    "social_clip_not_found": "That clip is no longer in the list. Look at the list again.",
    "speaker_backend_unavailable": "Speaker recognition isn't available on the host's computer. Ask the host to check it.",
    "speaker_enrolled_count_mismatch": "More speakers have voice samples than the speaker count. Raise the count or leave a speaker out.",
    "speaker_enrolled_name_unknown": "A speaker with a voice sample is not in the list of names. Add the name or leave the speaker out.",
    "speaker_merge_lane_crosstalk": "The Crosstalk track holds what several people say at once. Merge it into one speaker's track instead.",
    "speaker_merge_lane_debleed": "Bleed removal lowers words that would move there. Turn it off for that track, then merge.",
    "speaker_merge_lane_media": "The two tracks play different files. Give both the same file with Replace audio, then merge them.",
    "speaker_merge_lane_muted": "One of the two tracks is muted. Mute or unmute both, then merge them.",
    "speaker_merge_lane_overlap": "The two tracks play different audio at the same time. Move one of those clips out of the way, then merge them.",
    "speaker_merge_lane_same_lane": "Choose a different track to merge into.",
    "speaker_merge_lane_session": "A waiting recording has takes for both tracks. Accept or skip it, then merge them.",
    "speaker_move_lane_span_empty": "That range is empty. Select some audio to move.",
    "speaker_move_lane_span_not_sibling": "Both tracks must be lanes of the same speaker split.",
    "speaker_move_lane_span_other_audio": "That range also plays audio that was added to this track later. Select only words of the split recording, or drag that clip to the other track instead.",
    "speaker_move_lane_span_overlap": "The other track plays something else at that time. Move that clip out of the way first, then move these words again.",
    "speaker_move_lane_span_range_required": "Select some audio to move.",
    "speaker_move_lane_span_same_lane": "Choose a different track to move this range to.",
    "speaker_move_lane_span_take": "That part is a take added later, not part of the split. Drag its clip to the other track instead.",
    "speaker_move_lane_span_timeline": "This track plays nothing of the split recording there. Select some of its words.",
    "speaker_names_count_mismatch": "Give one name for each speaker.",
    "speaker_names_invalid": "Speaker names must be different and not blank.",
    "speaker_split_already_split": "This track is already split by speaker.",
    "speaker_split_media_changed": "This track's audio changed while its speakers were being found. Split it again.",
    "speaker_split_multiple_recordings": "This track plays more than one recording, so it can't be split by speaker.",
    "speaker_split_no_media": "This track has no recording to split.",
    "staged_media_invalid": "That uploaded file isn't valid for this import. Try importing again.",
    "staged_media_missing": "The uploaded audio is no longer available. Try importing again.",
    "source_cancelled": "Fetching this recording was cancelled from this link. Press Play to fetch it again.",
    "source_released": "A recording for this episode is not on the host's computer. Ask the host to restore it.",
    "source_restoring": "This recording is being prepared. Try again in a moment.",
    "take_discarded": "The host discarded this take, so it is no longer being saved.",
    "times_cut": "That part of the show was cut or changed in the meantime. Pick it again.",
    "times_unknown": "The show has changed too much since that time was picked. Pick it again.",
    "track_has_no_media": "That track has no audio any more. Choose another track.",
    "track_names_changed": "This track was renamed after you started editing, so your name wasn't saved. Look at the newer name, then rename it again if you still want to.",
    "track_not_found": "That track is unavailable. Reload the page to see the latest version.",
    "transcript_changed": "The transcript changed since you reviewed it. Review the updated transcript before trying again.",
    "transcript_empty": "Every word is cut or muted, so there is nothing to export.",
    "transcript_missing": "This episode has no transcript yet. Ask the host to transcribe it.",
    "transcript_not_found": "That track has no transcript. Choose another track, or ask the host to transcribe it.",
    "transcript_source_ambiguous": "This transcript can't be searched right now. Ask the host to regenerate it.",
    "transcript_timing_changed": "This word changed. Select it again before adjusting its timing.",
    "triage_item_not_found": "That suggestion is no longer waiting. Look at the list again.",
    "triage_item_stale": "The words changed since this suggestion was listed. Look at the list again.",
    "upload_quota_exceeded": "Too many files are waiting to be imported on the host's computer. Import fewer files at once, or try again in an hour.",
    "upload_too_large": "This file is too large to import. Save it as FLAC, or in two parts, then import that.",
    "video_attempts_exceeded": "This video part could not be saved after several tries. Keep your copy and tell the host.",
    "video_disabled": "Video is turned off on the host's computer. Ask the host to check it.",
    "video_object_rejected": "The video part did not arrive intact. Send it again.",
    "video_parts_missing": "Part of the video is still missing. Send it again.",
    "video_quota_exceeded": "There is no room for more video from you right now. Keep your copy and tell the host.",
    "video_session_full": "The host can't take any more video from you. Keep your copy and tell the host.",
    "video_segment_conflict": "A different recording already holds this place. Keep your copy and tell the host.",
    "video_segment_too_large": "This video part is too large to send. Keep your copy and tell the host.",
    "video_store_error": "The video could not be sent just now. Try again in a moment.",
    "video_upload_gone": "The video upload expired. Send it again.",
    "vocabulary_conflict": "The vocabulary changed in another window. Reload it before saving.",
    "vocabulary_empty": "Each vocabulary entry needs text and must be at most 100 characters. Check the list and try again.",
    "vocabulary_prompt_too_long": "That vocabulary is too long for the transcription prompt. Remove some terms or names.",
    "word_not_found": "That word is unavailable. Select it again.",
}


def guest_message_for_code(code: str) -> str:
    """Return approved guest copy for ``code``, or the fixed generic fallback."""
    message = _GUEST_MESSAGES.get(code, GENERIC_GUEST_MESSAGE)
    return GENERIC_GUEST_MESSAGE if mentions_host_path(message) else message


class CodedError(Exception):
    """A refusal whose message reaches the caller; ``code`` names it (for example ``no_mix``).

    Pass ``code`` per raise, or set it once as a class attribute on a named subclass. Guest
    copy comes from the fixed policy for that code, never from the host diagnostic.
    """

    code: str

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if not getattr(self, "code", ""):
            raise TypeError(f"{type(self).__name__} needs a code")

    def __str__(self) -> str:
        # The message as written, also for a KeyError subclass (KeyError quotes its arg).
        return str(self.args[0]) if self.args else ""

    def guest_message(self) -> str:
        """The approved guest-facing message for this code."""
        return guest_message_for_code(self.code)

    def __reduce__(self) -> tuple[Any, ...]:
        # Exception pickling re-calls ``cls(*args)``, which loses a per-raise ``code`` (it is
        # keyword-only) and breaks subclasses with their own ``__init__``. Rebuild without
        # ``__init__`` instead, so a refusal survives a process pool.
        return (_restore_coded_error, (type(self), self.args, dict(self.__dict__)))


def _restore_coded_error(
    cls: type[CodedError], args: tuple[Any, ...], state: dict[str, Any]
) -> CodedError:
    exc = cls.__new__(cls, *args)
    exc.args = args
    exc.__dict__.update(state)
    return exc


class CodedValueError(CodedError, ValueError):
    """A refused value or state where the call site raises ``ValueError``."""


class CodedKeyError(CodedError, KeyError):
    """An unknown id where the call site raises ``KeyError``."""


class CodedFileNotFoundError(CodedError, FileNotFoundError):
    """A missing file or project where the call site raises ``FileNotFoundError``."""


class CodedFileExistsError(CodedError, FileExistsError):
    """A name taken where the call site raises ``FileExistsError``."""


class CodedPermissionError(CodedError, PermissionError):
    """A refused permission where the call site raises ``PermissionError``."""


class HostSetupError(CodedPermissionError):
    """The host's own setup refuses to run: a private file or folder is not private.

    Not a caller's missing capability: adapters answer it as a server-side failure (HTTP 500,
    JSON-RPC ``-32603``). The host's message names the path and the fix; guest copy is
    selected by code.
    """


class GuardRefusal(CodedError):
    """An auth guard's refusal: who may call, not what was asked.

    Guest callers always receive the approved copy for ``code`` (never raw host exception
    text); non-relayed host callers receive the message as written unless it names a host path
    (see ``guard_http_error``). The HTTP adapter answers it with
    ``gui.routes.deps.guard_http_error``.
    """


class AccessDeniedError(GuardRefusal, CodedPermissionError):
    """The caller is known and not allowed (HTTP 403)."""


class SignInRequiredError(AccessDeniedError):
    """The share needs a signed-in principal and the caller has none (HTTP 401)."""

    code = "authentication_required"


class UnknownShareError(GuardRefusal, CodedKeyError):
    """No live share has this token (HTTP 404)."""


def coded_cause(exc: BaseException) -> CodedError | None:
    """Walk ``exc`` and its ``__cause__`` chain for a ``CodedError``, else ``None``."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, CodedError):
            return current
        seen.add(id(current))
        current = current.__cause__
    return None


def describe_error(exc: BaseException) -> str:
    """The message, plus ``(code <code>)`` when ``exc`` is a ``CodedError``."""
    if isinstance(exc, CodedError):
        return f"{exc} (code {exc.code})"
    if isinstance(exc, KeyError) and len(exc.args) == 1 and isinstance(exc.args[0], str):
        return exc.args[0]
    return str(exc)
