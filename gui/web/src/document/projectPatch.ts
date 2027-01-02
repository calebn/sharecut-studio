import type {
  ClipRow,
  FadeCurve,
  PendingEditView,
  ProjectView,
  TimelineComment,
  TrackView,
} from "../types/project";
import type { ClipFadeCurves } from "../utils/fadeCurves";
import { pendingEdgePlacement } from "../utils/pendingEdgePlacement";
import {
  clipsForOriginTrack,
  sourceSecInClipToTimeline,
} from "../utils/timebase";
import type { DocumentFileSignature } from "./cursor";
import {
  overlayTranscriptWords,
  utteranceSourceKey,
} from "./overlayTranscriptWords";
import { reuseUnchanged } from "./reuseUnchanged";

export { utteranceSourceKey };

export type ProjectHydration = {
  transcript_words?: boolean;
  history_groups?: boolean;
};

export type DocumentSnapshot = {
  server_seq?: number;
  delta?: unknown;
  state_token?: string;
  comments?: TimelineComment[];
  project?: ProjectView;
  patch?: Partial<ProjectView>;
  resync?: boolean;
  /** Identity of the episode.sharecut this snapshot was built from (#657). */
  file?: DocumentFileSignature;
  /** The file the command applied on top of, present only on a submit's Applied (#657). */
  file_before?: DocumentFileSignature;
  history?: {
    cursor?: number;
    head_id?: ProjectView["history"]["head_id"];
    edit_head_id?: ProjectView["history"]["edit_head_id"];
    can_undo?: boolean;
    can_redo?: boolean;
    groups?: ProjectView["history"]["groups"];
    entries?: ProjectView["history"]["entries"];
    snapshots?: ProjectView["history"]["snapshots"];
  };
};

const PROJECT_KEYS: (keyof ProjectView)[] = [
  "project_path",
  "meta",
  "timeline_duration_sec",
  "tracks",
  "clips",
  "chapters",
  "pending_edits",
  "session_suggestions",
  "edit_boundaries",
  "applied_edits",
  "effects_by_track",
  "envelopes",
  "social_clips",
  "comments",
  "render_status",
  "edit_impact",
  "history",
  "transcript",
  "deliver_skip",
  "deliver_empty",
  "video",
];

function mergeHydration(
  previous: ProjectView["meta"],
  incoming: ProjectView["meta"],
): ProjectView["meta"] {
  const prevH = previous.hydration;
  const nextH = incoming.hydration;
  const hydration =
    prevH || nextH
      ? {
          transcript_words: Boolean(
            nextH?.transcript_words || prevH?.transcript_words,
          ),
          history_groups: Boolean(
            nextH?.history_groups || prevH?.history_groups,
          ),
        }
      : undefined;
  return {
    ...previous,
    ...incoming,
    ...(hydration ? { hydration } : {}),
  };
}

function mergeHistory(
  previous: ProjectView["history"],
  incoming: Partial<ProjectView["history"]>,
): ProjectView["history"] {
  const next = { ...previous, ...incoming };
  if (next.head_id !== previous.head_id && incoming.edit_head_id === undefined)
    delete next.edit_head_id;
  return next;
}

/** Shallow-merge a projection patch; keys omitted from ``patch`` keep identity. */
export function mergeProjectPatch(
  previous: ProjectView,
  patch: Partial<ProjectView>,
): ProjectView {
  const next: ProjectView = { ...previous };
  for (const key of PROJECT_KEYS) {
    if (!Object.hasOwn(patch, key)) {
      continue;
    }
    const value = patch[key];
    if (value === undefined) {
      continue;
    }
    if (key === "meta" && value && typeof value === "object") {
      next.meta = mergeHydration(previous.meta, value as ProjectView["meta"]);
      continue;
    }
    if (key === "history" && value && typeof value === "object") {
      next.history = mergeHistory(
        previous.history,
        value as ProjectView["history"],
      );
      continue;
    }
    (next as unknown as Record<string, unknown>)[key] = value;
  }
  return reuseUnchanged(previous, next);
}

function preserveHydratedFields(
  previous: ProjectView,
  incoming: ProjectView,
): ProjectView {
  let next = incoming;
  if (
    previous.history.edit_head_id !== undefined &&
    incoming.history.edit_head_id === undefined &&
    incoming.history.head_id === previous.history.head_id
  )
    next = {
      ...incoming,
      history: mergeHistory(previous.history, incoming.history),
    };

  const incomingH = incoming.meta?.hydration;
  if (!incomingH) return next;
  if (incomingH.transcript_words === false && previous.transcript) {
    const { transcript, complete } = overlayTranscriptWords(
      previous.transcript,
      incoming.transcript,
      previous,
      incoming,
    );
    const mergedMeta = mergeHydration(previous.meta, incoming.meta);
    next = {
      ...next,
      transcript,
      meta: {
        ...mergedMeta,
        hydration: {
          ...mergedMeta.hydration,
          transcript_words: complete,
        },
      },
    };
  }
  if (
    incomingH.history_groups === false &&
    previous.meta?.hydration?.history_groups &&
    previous.history.groups.length > 0
  ) {
    next = {
      ...next,
      history: {
        ...next.history,
        groups: previous.history.groups,
      },
      meta: mergeHydration(next.meta, {
        ...next.meta,
        hydration: { ...next.meta.hydration, history_groups: true },
      }),
    };
  }
  return next;
}

function mergeSnapshotHistory(
  next: ProjectView,
  history: DocumentSnapshot["history"],
): ProjectView {
  if (!history) {
    return next;
  }
  let merged = { ...next, history: mergeHistory(next.history, history) };
  if (Array.isArray(history.groups)) {
    merged = mergeProjectPatch(merged, {
      meta: {
        ...merged.meta,
        hydration: {
          ...merged.meta.hydration,
          history_groups: true,
        },
      },
    });
  }
  return merged;
}

export function projectFromDocumentSnapshot(
  previous: ProjectView | null,
  snap: DocumentSnapshot,
): ProjectView | null {
  if (snap.project) {
    let next = previous
      ? preserveHydratedFields(previous, snap.project)
      : snap.project;
    if (snap.comments) {
      next = { ...next, comments: snap.comments };
    }
    return reuseUnchanged(previous, mergeSnapshotHistory(next, snap.history));
  }
  if (!previous) {
    return null;
  }
  let next = previous;
  if (snap.patch) {
    next = mergeProjectPatch(next, snap.patch);
  }
  if (snap.comments) {
    next = { ...next, comments: snap.comments };
  }
  return reuseUnchanged(previous, mergeSnapshotHistory(next, snap.history));
}

export function patchTracksOrder(
  project: ProjectView,
  trackId: string,
  index: number,
): ProjectView {
  const tracks = [...project.tracks];
  const current = tracks.findIndex((t) => t.id === trackId);
  if (current < 0) {
    return project;
  }
  const [track] = tracks.splice(current, 1);
  if (!track) {
    return project;
  }
  const dest = Math.max(0, Math.min(index, tracks.length));
  tracks.splice(dest, 0, track);
  if (tracks.length === project.tracks.length) {
    let same = true;
    for (let i = 0; i < tracks.length; i++) {
      if (tracks[i] !== project.tracks[i]) {
        same = false;
        break;
      }
    }
    if (same) {
      return project;
    }
  }
  return { ...project, tracks };
}

export function patchClipGain(
  project: ProjectView,
  clipId: string,
  gainDb: number,
): ProjectView {
  for (const [trackId, lane] of Object.entries(project.clips.tracks)) {
    const index = lane.findIndex((c) => c.id === clipId);
    const clip = lane[index];
    if (!clip) continue;
    if ((clip.gain_db ?? 0) === gainDb) return project;
    const next = lane.map((c, i) =>
      i === index ? { ...c, gain_db: gainDb } : c,
    );
    return {
      ...project,
      clips: {
        ...project.clips,
        tracks: { ...project.clips.tracks, [trackId]: next },
      },
    };
  }
  return project;
}

export function patchClipAutoReduction(
  project: ProjectView,
  clipId: string,
  autoReduction: boolean,
): ProjectView {
  for (const [trackId, lane] of Object.entries(project.clips.tracks)) {
    const index = lane.findIndex((c) => c.id === clipId);
    const clip = lane[index];
    if (!clip) continue;
    if ((clip.auto_reduction !== false) === autoReduction) return project;
    const next = lane.map((c, i) => {
      if (i !== index) return c;
      if (autoReduction) {
        const { auto_reduction: _, ...rest } = c;
        return rest;
      }
      return { ...c, auto_reduction: false };
    });
    return {
      ...project,
      clips: {
        ...project.clips,
        tracks: { ...project.clips.tracks, [trackId]: next },
      },
    };
  }
  return project;
}

function withCurve(
  clip: ClipRow,
  key: "fade_in_curve" | "fade_out_curve",
  curve: FadeCurve,
): ClipRow {
  const { [key]: _was, ...rest } = clip;
  return curve === "linear" ? rest : { ...rest, [key]: curve };
}

export function patchClipFade(
  project: ProjectView,
  clipId: string,
  fadeInMs: number,
  fadeOutMs: number,
  curves: ClipFadeCurves = {},
): ProjectView {
  for (const [trackId, lane] of Object.entries(project.clips.tracks)) {
    const index = lane.findIndex((c) => c.id === clipId);
    const clip = lane[index];
    if (!clip) continue;
    const curveIn = curves.fade_in_curve ?? clip.fade_in_curve ?? "linear";
    const curveOut = curves.fade_out_curve ?? clip.fade_out_curve ?? "linear";
    if (
      clip.fade_in_ms === fadeInMs &&
      clip.fade_out_ms === fadeOutMs &&
      (clip.fade_in_curve ?? "linear") === curveIn &&
      (clip.fade_out_curve ?? "linear") === curveOut
    )
      return project;
    const faded = withCurve(
      withCurve(
        { ...clip, fade_in_ms: fadeInMs, fade_out_ms: fadeOutMs },
        "fade_in_curve",
        curveIn,
      ),
      "fade_out_curve",
      curveOut,
    );
    const next = lane.map((c, i) => (i === index ? faded : c));
    return {
      ...project,
      clips: {
        ...project.clips,
        tracks: { ...project.clips.tracks, [trackId]: next },
      },
    };
  }
  return project;
}

export type { ClipMoveItem } from "../edit/clipMove";
export { patchClipsMove } from "../edit/clipMove";

function patchTrack<K extends keyof TrackView>(
  project: ProjectView,
  trackId: string,
  fields: Partial<Pick<TrackView, K>>,
): ProjectView {
  let changed = false;
  const keys = Object.keys(fields) as K[];
  const tracks = project.tracks.map((t) => {
    if (t.id !== trackId) {
      return t;
    }
    if (keys.every((key) => fields[key] === t[key])) {
      return t;
    }
    changed = true;
    return { ...t, ...fields };
  });
  return changed ? { ...project, tracks } : project;
}

export function patchTrackMeta(
  project: ProjectView,
  trackId: string,
  fields: Partial<Pick<TrackView, "label" | "role" | "speaker">>,
): ProjectView {
  const next = patchTrack(project, trackId, fields);
  if (
    fields.speaker === undefined ||
    !next.transcript ||
    !next.tracks.some((track) => track.id === trackId)
  )
    return next;
  const speaker = fields.speaker || trackId;
  const utterances = next.transcript.utterances.map((row) =>
    row.track_id === trackId && row.speaker !== speaker
      ? { ...row, speaker }
      : row,
  );
  if (
    utterances.every((row, index) => row === next.transcript?.utterances[index])
  )
    return next;
  return { ...next, transcript: { ...next.transcript, utterances } };
}

export function patchProjectName(
  project: ProjectView,
  name: string,
): ProjectView {
  return project.meta.name === name
    ? project
    : { ...project, meta: { ...project.meta, name } };
}

/** Optimistic splice for SetTrackFader / SetTrackMute. */
export function patchTrackMix(
  project: ProjectView,
  trackId: string,
  fields: Partial<Pick<TrackView, "fader_db" | "muted">>,
): ProjectView {
  return patchTrack(project, trackId, fields);
}

export function snapshotFromResult(
  result: Record<string, unknown>,
): DocumentSnapshot | null {
  const snap = result.snapshot;
  if (!snap || typeof snap !== "object") {
    return null;
  }
  return snap as DocumentSnapshot;
}

/** The server's sequence number of the save that a command reply is about. */
export function serverSeqOf(result: Record<string, unknown>): number | null {
  const seq = snapshotFromResult(result)?.server_seq ?? result.server_seq;
  return typeof seq === "number" && Number.isSafeInteger(seq) && seq > 0
    ? seq
    : null;
}

export function commentFromCommandResult(
  result: Record<string, unknown>,
): TimelineComment | null {
  const cmd = result.command;
  if (cmd && typeof cmd === "object") {
    const payload = (cmd as { payload?: Record<string, unknown> }).payload;
    const inner = payload?.result;
    if (inner && typeof inner === "object" && inner !== null && "id" in inner) {
      return inner as TimelineComment;
    }
  }
  const comments = snapshotFromResult(result)?.comments;
  if (Array.isArray(comments) && comments.length > 0) {
    return comments[comments.length - 1] ?? null;
  }
  return null;
}

/** Bounds this close are the same bound (float noise); placing an endpoint on a clip uses the looser `ENDPOINT_EPSILON_SEC`. */
const PENDING_BOUND_EPSILON = 1e-9;

/** One edge of a pending edit put at `sourceSec` on the source clock and `timelineSec` on the timeline. */
export function patchPendingEdge(
  project: ProjectView,
  editId: string,
  edge: "start" | "end",
  sourceSec: number,
  timelineSec: number,
): ProjectView {
  const start = edge === "start";
  let changed = false;
  const pending_edits = project.pending_edits.map((e) => {
    if (e.id !== editId) return e;
    const spans = e.timeline_spans.map((s, i, all) =>
      start && i === 0
        ? { ...s, start: timelineSec }
        : !start && i === all.length - 1
          ? { ...s, end: timelineSec }
          : s,
    );
    changed = true;
    return start
      ? {
          ...e,
          source_start: sourceSec,
          source_start_timeline: timelineSec,
          timeline_start: timelineSec,
          timeline_spans: spans,
        }
      : {
          ...e,
          source_end: sourceSec,
          source_end_timeline: timelineSec,
          timeline_end: timelineSec,
          timeline_spans: spans,
        };
  });
  return changed ? { ...project, pending_edits } : project;
}

function pendingEdgeTimeline(
  project: ProjectView,
  edit: PendingEditView,
  edge: "start" | "end",
  sourceSec: number,
): number | null {
  const current = edge === "start" ? edit.source_start : edit.source_end;
  const timeline =
    edge === "start" ? edit.source_start_timeline : edit.source_end_timeline;
  if (current == null || timeline == null) return null;
  const placement = pendingEdgePlacement(
    clipsForOriginTrack(project.clips.tracks, edit.track_id),
    current,
    timeline,
  );
  if (!placement) return null;
  return placement.kind === "identity"
    ? sourceSec
    : sourceSecInClipToTimeline(placement.clip, sourceSec);
}

/**
 * A pending edit's saved source range, placed on the timeline from its
 * current endpoints. A bound that already holds changes nothing; an edit that
 * is gone, split, an exact range or cannot be placed is left as it is.
 */
export function patchPendingEdit(
  project: ProjectView,
  editId: string,
  start?: number,
  end?: number,
): ProjectView {
  const edit = project.pending_edits.find((e) => e.id === editId);
  if (
    !edit ||
    edit.exact_range ||
    edit.type === "split" ||
    edit.applied ||
    edit.source_start == null ||
    edit.source_end == null ||
    (start ?? edit.source_start) >= (end ?? edit.source_end)
  )
    return project;
  const moves: ["start" | "end", number, number][] = [];
  for (const [edge, want, have] of [
    ["start", start, edit.source_start],
    ["end", end, edit.source_end],
  ] as const) {
    if (want === undefined || Math.abs(want - have) <= PENDING_BOUND_EPSILON)
      continue;
    const at = pendingEdgeTimeline(project, edit, edge, want);
    if (at == null) return project;
    moves.push([edge, want, at]);
  }
  return moves.reduce(
    (result, [edge, want, at]) =>
      patchPendingEdge(result, editId, edge, want, at),
    project,
  );
}
