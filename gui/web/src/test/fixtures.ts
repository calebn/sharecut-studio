import { encodePcmWav } from "../audio/wavHeader";
import { rosterFromList, type SessionRoster } from "../presence/roster";
import type { RecordParticipant, RecordSnapshot } from "../record/types";
import type {
  OfflineConflict,
  QueuedCommand,
} from "../services/offlineQueue/offlineStore";
import type { LayerVisibility } from "../state/types";
import { DocumentCommand } from "../types/documentCommands.generated";
import type { PipelineJobSnapshot } from "../types/pipeline";
import {
  type AppliedEditRecord,
  type ClipRow,
  type EditBoundaryView,
  HISTORY_ROOT_ID,
  type PendingEditView,
  type ProjectView,
  type SessionSuggestionView,
  type TimelineComment,
  type TrackView,
} from "../types/project";
import { REVIEW_ROLE_CAPABILITIES } from "../types/roles.generated";
import type { SessionClient } from "../types/session";
import type { HostShareRow } from "../types/shares";
import { at } from "./at";

/** A silent 16-bit mono WAV of `seconds` at 1 kHz, as the pending-preview route returns. */
export function wavResponse(seconds: number): Response {
  const bytes = encodePcmWav(new Int16Array(Math.round(seconds * 1000)), 1000);
  return new Response(bytes.buffer as ArrayBuffer, { status: 200 });
}

/** A transcript of one speaker whose words, in recorded order, play at *at*. */
export function wordsPlayingAt(
  at: readonly number[],
  trackId = "host",
): NonNullable<ProjectView["transcript"]> {
  return {
    utterances: [
      {
        track_id: trackId,
        speaker: "Host",
        start: 0,
        end: at.length,
        text: "",
        words: at.map((timeline_start, word_index) => ({
          text: "word",
          word_index,
          start: word_index,
          end: word_index + 1,
          timeline_start,
          timeline_end: timeline_start + 1,
        })),
      },
    ],
  };
}

/** Minimal ProjectView for unit tests that need DawProvider / store hydrate. */
export function minimalProject(
  overrides: Partial<ProjectView> = {},
): ProjectView {
  return {
    project_path: "/tmp/test/episode.sharecut",
    meta: { name: "Test Episode", workspace_dir: "/tmp/test" },
    timeline_duration_sec: 60,
    tracks: [],
    clips: { tracks: {}, clip_count: 0 },
    chapters: [],
    pending_edits: [],
    applied_edits: { count: 0, records: [] },
    effects_by_track: {},
    envelopes: [],
    social_clips: [],
    comments: [],
    render_status: {
      needs_rerender: false,
      reconciliation: { stale: false },
      premix: { exists: false, rebuilding: false },
    },
    edit_impact: {
      pending_review_count: 0,
      total_removed_sec: 0,
      by_track_sec: {},
    },
    history: {
      cursor: 0,
      head_id: HISTORY_ROOT_ID,
      edit_head_id: HISTORY_ROOT_ID,
      can_undo: false,
      can_redo: false,
      groups: [],
    },
    transcript: null,
    ...overrides,
  };
}

/** A dialogue track with media, a fresh stem and no saved mix changes. */
export function sampleTrack(overrides: Partial<TrackView> = {}): TrackView {
  const id = overrides.id ?? "host";
  return {
    id,
    label: id,
    role: "dialogue",
    speaker: null,
    gain_db: 0,
    balance_stale: null,
    balance_ungated: null,
    balance_measured_lufs: null,
    fader_db: 0,
    muted: false,
    duration_sec: 60,
    media_path: `/tmp/${id}.wav`,
    fx_count: 0,
    stem_is_fresh: true,
    ...overrides,
  };
}

export function sampleComment(
  overrides: Partial<TimelineComment> = {},
): TimelineComment {
  return {
    id: "c1",
    body: "Needs a tighter open",
    author: "caleb",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: null,
    timeline_start: 12.5,
    timeline_end: null,
    track_ids: [],
    action_items: [],
    replies: [],
    resolved: false,
    resolved_at: null,
    resolved_by: null,
    ...overrides,
  };
}

/** Fictional applied cut for timeline previews and component tests. */
export function appliedEditRecord(
  overrides: Partial<AppliedEditRecord> = {},
): AppliedEditRecord {
  return {
    id: "edit-1",
    applied_at: "2026-01-01T00:00:00Z",
    operation: "remove",
    track_ids: ["mira-voice"],
    timeline_start: 2,
    timeline_end: 3,
    source_start: 2,
    source_end: 3,
    reason: "Shorten the pause",
    params: {},
    restore: { state: "history_only" },
    ...overrides,
  };
}

/** Fictional offline queue conflict for Review-queue attention tests and stories. */
export function offlineConflict(
  overrides: {
    command?: Partial<QueuedCommand>;
    kind?: OfflineConflict["kind"];
    reason?: string;
    recovery?: OfflineConflict["recovery"];
    blocksSave?: boolean;
    code?: string;
  } = {},
): OfflineConflict {
  const kind = overrides.kind ?? "refused";
  const command: QueuedCommand = {
    command_id: "sample-command",
    client_id: "fixture-client",
    client_seq: 1,
    type: DocumentCommand.SetEnvelope,
    payload: {},
    created_at: 0,
    ...overrides.command,
  };
  const reason =
    overrides.reason ?? "Envelope changed since this edit was queued";
  if (kind === "refused") {
    return {
      command,
      kind,
      reason,
      recovery: "edit-and-resubmit",
      ...(overrides.code ? { code: overrides.code } : {}),
      ...(overrides.blocksSave ? { blocksSave: true } : {}),
    };
  }
  return {
    command,
    kind,
    reason,
    recovery:
      overrides.recovery === "retry-same-command"
        ? "retry-same-command"
        : "inspect-history",
  };
}

/** Fictional pending edit for timeline previews and component tests. */
export function pendingEditView(
  overrides: Partial<PendingEditView> = {},
): PendingEditView {
  return {
    id: "pending-1",
    track_id: "mira-voice",
    track_ids: ["mira-voice"],
    type: "remove",
    reason: "guest:suggest",
    kind: "other",
    sound_kind: null,
    why: null,
    source_start: 2,
    source_end: 3,
    source_start_timeline: 2,
    source_end_timeline: 3,
    timeline_start: 2,
    timeline_end: 3,
    timeline_spans: [{ start: 2, end: 3 }],
    mappable: true,
    crossfade_ms: 10,
    boundary_mode: null,
    cut_confidence: null,
    review_required: true,
    harsh: false,
    applied: false,
    suggest_reason: null,
    ...overrides,
  };
}

/** Fictional clip row for timeline unit tests and stories. */
export function clipRow(overrides: Partial<ClipRow> = {}): ClipRow {
  return {
    id: "clip-1",
    track_id: "mira-voice",
    source_start: 0,
    source_end: 10,
    timeline_start: 0,
    timeline_end: 10,
    fade_in_ms: 0,
    fade_out_ms: 0,
    join_in_mode: "fade",
    source_id: null,
    source_duration_sec: null,
    recording_key: null,
    ...overrides,
  };
}

/** A connected, consented recording participant (defaults to a guest). */
export function recordParticipant(
  overrides: Partial<RecordParticipant> = {},
): RecordParticipant {
  return {
    participant_id: "guest-1",
    role: "guest",
    display_name: "Bo",
    connected: true,
    consented: true,
    muted: false,
    headphones_ack: true,
    ...overrides,
  };
}

/** A recording-room snapshot at the default caps (4 recorded / 2 producers). */
export function recordSnapshot(
  overrides: Partial<RecordSnapshot> = {},
): RecordSnapshot {
  return {
    session_id: "sess-1",
    state: "recording",
    take_index: 0,
    participants: [],
    caps: { recorded: 4, producers: 2 },
    ...overrides,
  };
}

/** All timeline layers visible except the opt-in Prosody layer, for tests and prop-only chrome stories. */
export function layerVisibility(
  overrides: Partial<LayerVisibility> = {},
): LayerVisibility {
  return {
    showLevels: true,
    showSilence: true,
    showProsody: false,
    ...overrides,
  };
}

/** A single session-roster entry for tests and prop-only chrome stories. */
export function sessionClient(
  overrides: Partial<SessionClient> = {},
): SessionClient {
  return {
    client_id: "sample-client",
    role: "viewer",
    meta: { display_name: "Sample viewer", color_index: 0 },
    ...overrides,
  };
}

/** `store.sessionClients` (`SessionRoster`, keyed by `client_id`) from a plain client
 * list: the shape most tests build fixtures in. */
export function sessionRoster(clients: SessionClient[]): SessionRoster {
  return rosterFromList(clients);
}

/** Fictional activity for tests and published, prop-only chrome stories. */
export function pipelineJobSnapshot(
  overrides: Partial<PipelineJobSnapshot> = {},
): PipelineJobSnapshot {
  return {
    id: "sample-job",
    project_path: "/tmp/sample/episode.sharecut",
    from_step: null,
    only_step: null,
    kind: "pipeline",
    status: "running",
    current: 1,
    total: 3,
    message: "Preparing mix preview",
    error: null,
    elapsed_sec: 12,
    steps: [],
    ...overrides,
  };
}

/** A Commenter review link's capabilities. */
export const COMMENTER_CAPABILITIES: string[] = [
  ...REVIEW_ROLE_CAPABILITIES.commenter,
];

/** A Viewer review link's capabilities. */
export const VIEWER_CAPABILITIES: string[] = [
  ...REVIEW_ROLE_CAPABILITIES.viewer,
];

/** An Editor review link's capabilities. */
export const EDITOR_CAPABILITIES: string[] = [
  ...REVIEW_ROLE_CAPABILITIES.editor,
];

/** A fictional live review share row (never a real token or relay URL). */
export function hostShareRow(
  overrides: Partial<HostShareRow> = {},
): HostShareRow {
  return {
    token: "sample-review-link",
    url: "http://127.0.0.1:8765/r/sample-review-link",
    kind: "review",
    docs_role: "commenter",
    mcp_url: null,
    usable: true,
    invite_closed: overrides.kind === "record" ? false : null,
    review_version_label: "Share mix",
    follow_latest: true,
    last_used_at: null,
    ...overrides,
  };
}

/** Fictional staged record session (an insert unless `kind` says replace). */
export function sessionSuggestionView(
  overrides: Partial<SessionSuggestionView> = {},
): SessionSuggestionView {
  return {
    id: "ss-1",
    kind: "insert",
    session_id: "sess-2",
    session_number: 2,
    at_sec: 724,
    from_sec: null,
    to_sec: null,
    track_ids: ["host"],
    take_count: 1,
    take_indexes: [0],
    selected_take: null,
    ...overrides,
  };
}

/** The boundary row the server derives for a neighbouring clip pair (`mapper.map_edit_boundaries`). */
export function editBoundary(
  left: ClipRow,
  right: ClipRow,
  overrides: Partial<EditBoundaryView> = {},
): EditBoundaryView {
  const cutaway = right.source_start - left.source_end;
  return {
    id: `eb:${left.id}:${right.id}`,
    track_id: left.track_id,
    left_clip_id: left.id,
    right_clip_id: right.id,
    timeline_join_sec: left.timeline_end,
    cutaway_source_start: left.source_end,
    cutaway_source_end: Math.max(left.source_end, right.source_start),
    has_cutaway: cutaway > 1e-9,
    cutaway_word_ids: [],
    ...overrides,
  };
}

export function editBoundaries(lane: readonly ClipRow[]): EditBoundaryView[] {
  return lane.slice(1).map((right, i) => editBoundary(at(lane, i), right));
}
