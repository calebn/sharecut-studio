import { DocumentCommand } from "../types/documentCommands.generated";
import type { AutomationPoint, ProjectView, TrackView } from "../types/project";
import type { EditMode, TrimEdge } from "../utils/clipEdgePreview";
import { withVolumeEnvelopePoints } from "../utils/envelopes";
import { type ClipFadeCurves, payloadFadeCurves } from "../utils/fadeCurves";
import {
  type PendingRippleStep,
  patchClipTrim,
  patchClipTrimWithStep,
} from "../utils/ripplePreview";
import { documentAuthority } from "./authorityState";
import {
  type ClipMoveItem,
  patchClipAutoReduction,
  patchClipFade,
  patchClipGain,
  patchClipsMove,
  patchPendingEdit,
  patchProjectName,
  patchTrackMeta,
  patchTrackMix,
  patchTracksOrder,
} from "./projectPatch";

type Draft =
  | { kind: "move"; clips: ClipMoveItem[] }
  | {
      kind: "fade";
      clipId: string;
      fadeInMs: number;
      fadeOutMs: number;
      curves: ClipFadeCurves;
    }
  | { kind: "gain"; clipId: string; gainDb: number }
  | { kind: "autoReduction"; clipId: string; autoReduction: boolean }
  /**
   * A queued clip-edge trim, kept as the command asked for it (one per command,
   * applied in queue order like the server's replay) and worked out against the
   * latest project each time, so a ripple across tracks shows exactly as the
   * server will apply it.
   */
  | {
      kind: "trim";
      clipId: string;
      edge: TrimEdge;
      sourceSec: number;
      mode: EditMode;
    }
  /**
   * One saved bound of a pending edit, keyed per edge so a save of the other
   * edge never replaces it. A save that sends no baseline (the overlay drag)
   * holds both bounds.
   */
  | { kind: "pendingRange"; editId: string; start?: number; end?: number }
  /** A held control's local preview, a function of the latest project (not a copy of one). */
  | {
      kind: "preview";
      owner: symbol;
      apply: (project: ProjectView) => ProjectView;
    }
  | { kind: "order"; track: string; index: number }
  | {
      kind: "meta";
      track: string;
      fields: Partial<Pick<TrackView, "label" | "role" | "speaker">>;
    }
  | {
      kind: "mix";
      track: string;
      fields: Partial<Pick<TrackView, "muted" | "fader_db">>;
    }
  | { kind: "envelope"; track: string; points: AutomationPoint[] }
  | { kind: "name"; name: string };
type Pending = { commandId: string; draft: Draft };
const drafts = new Map<string, Pending>();
const heldAcks = new Map<string, number>();
let generation = -1;
function current(): Map<string, Pending> {
  if (generation !== documentAuthority.generation) {
    drafts.clear();
    heldAcks.clear();
    generation = documentAuthority.generation;
  }
  return drafts;
}
function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}
export function hasDocumentDrafts(): boolean {
  return current().size > 0;
}
export function beginDocumentDraft(
  commandId: string,
  type: string,
  payload: Record<string, unknown>,
  replaying = false,
): void {
  heldAcks.delete(commandId);
  const entries: [string, Draft][] = [];
  const track = payload.track_id;
  if (type === DocumentCommand.MoveClips && Array.isArray(payload.clips)) {
    const clips: ClipMoveItem[] = [];
    if (payload.clips.length > 10_000)
      throw new Error("Too many pending clip moves");
    for (const raw of payload.clips) {
      const value = record(raw);
      if (
        !value ||
        typeof value.clip_id !== "string" ||
        typeof value.track_id !== "string" ||
        typeof value.timeline_start !== "number" ||
        !Number.isFinite(value.timeline_start)
      )
        return;
      clips.push({
        clip_id: value.clip_id,
        track_id: value.track_id,
        timeline_start: value.timeline_start,
      });
    }
    entries.push([commandId, { kind: "move", clips }]);
  } else if (
    type === DocumentCommand.SetClipFade &&
    typeof payload.clip_id === "string" &&
    typeof payload.fade_in_ms === "number" &&
    Number.isFinite(payload.fade_in_ms) &&
    typeof payload.fade_out_ms === "number" &&
    Number.isFinite(payload.fade_out_ms)
  ) {
    entries.push([
      `fade:${payload.clip_id}`,
      {
        kind: "fade",
        clipId: payload.clip_id,
        fadeInMs: payload.fade_in_ms,
        fadeOutMs: payload.fade_out_ms,
        curves: payloadFadeCurves(payload),
      },
    ]);
  } else if (
    type === DocumentCommand.SetClipGain &&
    typeof payload.clip_id === "string" &&
    typeof payload.gain_db === "number" &&
    Number.isFinite(payload.gain_db)
  ) {
    entries.push([
      `gain:${payload.clip_id}`,
      { kind: "gain", clipId: payload.clip_id, gainDb: payload.gain_db },
    ]);
  } else if (
    type === DocumentCommand.SetClipsGain &&
    Array.isArray(payload.gains)
  ) {
    if (payload.gains.length > 10_000)
      throw new Error("Too many pending clip gains");
    const gains: [string, Draft][] = [];
    for (const raw of payload.gains) {
      const value = record(raw);
      if (
        !value ||
        typeof value.clip_id !== "string" ||
        typeof value.gain_db !== "number" ||
        !Number.isFinite(value.gain_db)
      )
        return;
      gains.push([
        `gain:${value.clip_id}`,
        { kind: "gain", clipId: value.clip_id, gainDb: value.gain_db },
      ]);
    }
    entries.push(...gains);
  } else if (
    type === DocumentCommand.SetClipAutoReduction &&
    typeof payload.clip_id === "string" &&
    typeof payload.auto_reduction === "boolean"
  ) {
    entries.push([
      `autoReduction:${payload.clip_id}`,
      {
        kind: "autoReduction",
        clipId: payload.clip_id,
        autoReduction: payload.auto_reduction,
      },
    ]);
  } else if (
    type === DocumentCommand.TrimClipEdge &&
    typeof payload.clip_id === "string" &&
    (payload.edge === "in" || payload.edge === "out") &&
    (payload.mode === "ripple" || payload.mode === "gap") &&
    typeof payload.source_sec === "number" &&
    Number.isFinite(payload.source_sec)
  ) {
    entries.push([
      commandId,
      {
        kind: "trim",
        clipId: payload.clip_id,
        edge: payload.edge,
        sourceSec: payload.source_sec,
        mode: payload.mode,
      },
    ]);
  } else if (
    type === DocumentCommand.RenameProject &&
    typeof payload.name === "string"
  ) {
    entries.push(["project:name", { kind: "name", name: payload.name.trim() }]);
  } else if (
    type === DocumentCommand.UpdatePendingEdit &&
    typeof payload.id === "string" &&
    payload.snap === false &&
    payload.track_ids == null
  ) {
    const expected = record(payload.expected);
    const bounds: { start?: number; end?: number } = {};
    for (const key of ["start", "end"] as const) {
      const value = payload[key];
      if (value === undefined || value === expected?.[key]) continue;
      if (typeof value !== "number" || !Number.isFinite(value)) return;
      bounds[key] = value;
    }
    for (const key of ["start", "end"] as const)
      if (bounds[key] !== undefined)
        entries.push([
          `pendingRange:${payload.id}:${key}`,
          { kind: "pendingRange", editId: payload.id, [key]: bounds[key] },
        ]);
  } else if (typeof track === "string") {
    if (
      type === DocumentCommand.ReorderTrack &&
      typeof payload.index === "number" &&
      Number.isSafeInteger(payload.index) &&
      payload.index >= 0
    )
      entries.push([commandId, { kind: "order", track, index: payload.index }]);
    if (type === DocumentCommand.SetTrackMeta)
      for (const key of ["label", "role", "speaker"] as const) {
        const value = payload[key];
        if (typeof value === "string" || (key === "speaker" && value === null))
          entries.push([
            `meta:${track}:${key}`,
            { kind: "meta", track, fields: { [key]: value } },
          ]);
      }
    if (
      type === DocumentCommand.SetTrackFader &&
      typeof payload.fader_db === "number" &&
      Number.isFinite(payload.fader_db)
    )
      entries.push([
        `mix:${track}:fader`,
        { kind: "mix", track, fields: { fader_db: payload.fader_db } },
      ]);
    if (
      type === DocumentCommand.SetTrackMute &&
      typeof payload.muted === "boolean"
    ) {
      const more = Array.isArray(payload.track_ids) ? payload.track_ids : [];
      for (const id of new Set([track, ...more]))
        entries.push([
          `mix:${id}:muted`,
          { kind: "mix", track: id, fields: { muted: payload.muted } },
        ]);
    }
    if (
      type === DocumentCommand.SetEnvelope &&
      (payload.parameter === undefined || payload.parameter === "volume") &&
      Array.isArray(payload.points)
    ) {
      const points: AutomationPoint[] = [];
      if (payload.points.length > 10_000)
        throw new Error("Too many pending envelope points");
      for (const raw of payload.points) {
        const point = record(raw);
        if (
          !point ||
          typeof point.id !== "string" ||
          typeof point.time !== "number" ||
          !Number.isFinite(point.time) ||
          typeof point.value !== "number" ||
          !Number.isFinite(point.value)
        )
          return;
        points.push({ id: point.id, time: point.time, value: point.value });
      }
      entries.push([`envelope:${track}`, { kind: "envelope", track, points }]);
    }
  }
  const pending = current();
  if (pending.size + entries.filter(([key]) => !pending.has(key)).length > 256)
    throw new Error(
      "Wait for pending edits to finish before editing more tracks",
    );
  const candidate = new Map(pending);
  for (const [key, draft] of entries) {
    if (
      replaying &&
      candidate.has(key) &&
      candidate.get(key)?.commandId !== commandId
    )
      continue;
    candidate.set(key, { commandId, draft });
  }
  let items = 0;
  for (const { draft } of candidate.values()) {
    items +=
      draft.kind === "move"
        ? draft.clips.length
        : draft.kind === "envelope"
          ? draft.points.length
          : 1;
    if (items > 20_000)
      throw new Error(
        "Wait for pending edits to finish before editing more items",
      );
  }
  for (const [key, value] of candidate) pending.set(key, value);
}
/** Show `apply` over the latest project until `clearPreviewDraft`; the caller redisplays. */
export function setPreviewDraft(
  key: string,
  owner: symbol,
  apply: (project: ProjectView) => ProjectView,
): void {
  const pending = current();
  const id = `preview:${key}`;
  if (!pending.has(id) && pending.size >= 256)
    throw new Error(
      "Wait for pending edits to finish before editing more tracks",
    );
  pending.set(id, { commandId: id, draft: { kind: "preview", owner, apply } });
}
/** True when `owner` held the preview, so the caller knows to redisplay. */
export function clearPreviewDraft(key: string, owner: symbol): boolean {
  const id = `preview:${key}`;
  const held = current().get(id)?.draft;
  if (held?.kind !== "preview" || held.owner !== owner) return false;
  return current().delete(id);
}
/**
 * True when a pending command (queued, or sent and not yet answered) has moved
 * a clip of `trackId` away from where the host holds it. A boundary token is
 * the host's digest of the track as it stands, so a trim asked for against
 * the drafted lane would be refused as stale: it waits until they agree.
 */
export function hasPendingLaneGeometry(trackId: string): boolean {
  const held = documentAuthority.project;
  if (!held) return false;
  const drafted = overlayDocumentDrafts(held, false);
  const was = held.clips.tracks[trackId] ?? [];
  const now = drafted.clips.tracks[trackId] ?? [];
  return (
    was.length !== now.length ||
    was.some((clip, i) => {
      const other = now[i];
      return (
        other === undefined ||
        clip.id !== other.id ||
        clip.source_id !== other.source_id ||
        clip.source_start !== other.source_start ||
        clip.source_end !== other.source_end ||
        clip.timeline_start !== other.timeline_start
      );
    })
  );
}
/**
 * True while a ripple trim of this tab is queued or unanswered: what is on screen has moved
 * with it, but History's head is still the one before it.
 */
export function hasPendingRipple(): boolean {
  return [...current().values()].some(
    ({ draft }) => draft.kind === "trim" && draft.mode === "ripple",
  );
}

/**
 * Ripple steps produced by pending `TrimClipEdge` drafts over `basis` in queue
 * order, or null when a pending ripple trim cannot be resolved against `basis`.
 */
export function pendingRippleSteps(
  basis: ProjectView | null,
): PendingRippleStep[] | null {
  const ordered = [...current().values()]
    .map(({ draft }) => draft)
    .filter((d) => d.kind !== "preview");
  if (!ordered.some((d) => d.kind === "trim" && d.mode === "ripple")) return [];
  if (!basis) return null;
  let result = basis;
  const steps: PendingRippleStep[] = [];
  for (const draft of ordered) {
    if (draft.kind === "move") {
      result = patchClipsMove(result, draft.clips);
    } else if (draft.kind === "trim") {
      const { project: next, step } = patchClipTrimWithStep(
        result,
        draft.clipId,
        draft.edge,
        draft.sourceSec,
        draft.mode,
      );
      if (draft.mode === "ripple") {
        if (next === result) {
          // A pending ripple whose clip isn't on `basis` yet (or couldn't resolve)
          // leaves the trim delta unknown; match legacy `timesHead() === null`.
          const hasClip = Object.values(result.clips.tracks).some((lane) =>
            lane.some((c) => c.id === draft.clipId),
          );
          if (!hasClip) return null;
        }
        if (step) steps.push(step);
      }
      result = next;
    }
  }
  return steps;
}
export function finishDocumentDraft(commandId: string): void {
  if (heldAcks.has(commandId)) return;
  for (const [key, value] of current())
    if (value.commandId === commandId) drafts.delete(key);
}
/**
 * Finish every trim draft the project already holds. A trim the host took from
 * another tab never reaches this tab's own drain, so nothing else would end its
 * draft, and the next Undo would be trimmed again by it. A draft for a clip
 * that is not there yet stays: the command that brings the clip may still wait.
 */
export function finishTrimDraftsHeldBy(project: ProjectView): void {
  const clips = new Set(
    Object.values(project.clips.tracks).flatMap((lane) =>
      lane.map((clip) => clip.id),
    ),
  );
  for (const { commandId, draft } of [...current().values()])
    if (
      draft.kind === "trim" &&
      clips.has(draft.clipId) &&
      patchClipTrim(
        project,
        draft.clipId,
        draft.edge,
        draft.sourceSec,
        draft.mode,
      ) === project
    )
      finishDocumentDraft(commandId);
}
export function holdDocumentDraftUntil(commandId: string, seq: number): void {
  current();
  heldAcks.set(commandId, seq);
}
export function releaseHeldDrafts(adoptedSeq: number): void {
  current();
  for (const [commandId, seq] of heldAcks) {
    if (seq > adoptedSeq) continue;
    heldAcks.delete(commandId);
    finishDocumentDraft(commandId);
  }
}
/** Previews go last: a preview that keeps its place in the table must still sit over a newer command draft. */
export function overlayDocumentDrafts(
  project: ProjectView,
  withPreviews = true,
): ProjectView {
  let result = project;
  const drafts = [...current().values()].map(({ draft }) => draft);
  const ordered = withPreviews
    ? [
        ...drafts.filter((d) => d.kind !== "preview"),
        ...drafts.filter((d) => d.kind === "preview"),
      ]
    : drafts.filter((d) => d.kind !== "preview");
  const ranges = new Map<string, { start?: number; end?: number }>();
  for (const draft of ordered)
    if (draft.kind === "pendingRange")
      ranges.set(draft.editId, {
        ...ranges.get(draft.editId),
        ...(draft.start !== undefined ? { start: draft.start } : {}),
        ...(draft.end !== undefined ? { end: draft.end } : {}),
      });
  for (const draft of ordered) {
    switch (draft.kind) {
      case "move":
        result = patchClipsMove(result, draft.clips);
        break;
      case "fade":
        result = patchClipFade(
          result,
          draft.clipId,
          draft.fadeInMs,
          draft.fadeOutMs,
          draft.curves,
        );
        break;
      case "gain":
        result = patchClipGain(result, draft.clipId, draft.gainDb);
        break;
      case "autoReduction":
        result = patchClipAutoReduction(
          result,
          draft.clipId,
          draft.autoReduction,
        );
        break;
      case "trim":
        result = patchClipTrim(
          result,
          draft.clipId,
          draft.edge,
          draft.sourceSec,
          draft.mode,
        );
        break;
      case "pendingRange": {
        const range = ranges.get(draft.editId);
        if (range) {
          ranges.delete(draft.editId);
          result = patchPendingEdit(
            result,
            draft.editId,
            range.start,
            range.end,
          );
        }
        break;
      }
      case "preview":
        result = draft.apply(result);
        break;
      case "order":
        result = patchTracksOrder(result, draft.track, draft.index);
        break;
      case "meta":
        result = patchTrackMeta(result, draft.track, draft.fields);
        break;
      case "mix":
        result = patchTrackMix(result, draft.track, draft.fields);
        break;
      case "name":
        result = patchProjectName(result, draft.name);
        break;
      case "envelope":
        result = {
          ...result,
          envelopes: withVolumeEnvelopePoints(
            result.envelopes,
            draft.track,
            draft.points,
          ),
        };
        break;
    }
  }
  return result;
}
