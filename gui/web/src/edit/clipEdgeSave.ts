/**
 * One fade or trim change to a clip edge, and the save both the timeline
 * handles (`useClipEdgeHandles`) and the inspector sheet's nudges
 * (`edit/nudge.ts`) send.
 */
import { clipFadeBaseline, setClipFade, trimClipEdge } from "../api";
import { loadBoundaryContext } from "../api/boundary";
import { hasPendingLaneGeometry } from "../document/pendingDrafts";
import { trackEditSave } from "../state/documentSendOrder";
import type { ClipRow, HistoryEntryId } from "../types/project";
import type { EditMode, TrimEdge } from "../utils/clipEdgePreview";

/**
 * The mode every clip-edge trim previews and saves with: one value, so a
 * drag's preview and its save never disagree. The Edges switch (#1138) will
 * set it.
 */
export const TRIM_MODE: EditMode = "ripple";

/** Said where a trim cannot start: the host does not yet hold the lane the person sees. */
export const TRIM_WAITS_LINE =
  "This clip is waiting to send. Trim it again once it has.";

export type ClipEdgeChange =
  | { kind: "fade"; inMs: number; outMs: number }
  | { kind: "trim"; edge: TrimEdge; mode: EditMode; sourceSec: number };

/**
 * A completed edit attempt. A queued edit is kept to send later and offers no
 * Undo. An acknowledged edit may return its History entry for Undo.
 */
export type EdgeSaved = { undo: HistoryEntryId | null; queued?: boolean };

/**
 * Saves `change` to `clip`; a ripple trim moves every dialogue track. Returns null
 * if the trim becomes stale while waiting for its boundary token and is never sent.
 * The save counts as in flight from the call, boundary token included, so an
 * Undo pressed meanwhile waits behind it (`trackEditSave`).
 */
export function saveClipEdge(
  projectPath: string,
  clip: ClipRow,
  change: ClipEdgeChange,
  fresh: () => boolean = () => true,
  settled: () => void = () => {},
): Promise<EdgeSaved | null> {
  return trackEditSave(
    projectPath,
    send(projectPath, clip, change, fresh).finally(settled),
  );
}

async function send(
  projectPath: string,
  clip: ClipRow,
  change: ClipEdgeChange,
  fresh: () => boolean,
): Promise<EdgeSaved | null> {
  if (change.kind === "fade") {
    return setClipFade(
      projectPath,
      clip.id,
      change.inMs,
      change.outMs,
      clipFadeBaseline(clip),
    );
  }
  if (hasPendingLaneGeometry(clip.track_id)) throw new Error(TRIM_WAITS_LINE);
  const { id, source_start, source_end, timeline_start, source_id } = clip;
  const boundary = await loadBoundaryContext(
    projectPath,
    { kind: "trim", clip_id: id, edge: change.edge, mode: change.mode },
    [{ id, source_start, source_end, timeline_start, source_id }],
  );
  if (!fresh()) return null;
  const { undo, queued } = await trimClipEdge(
    projectPath,
    id,
    change.edge,
    change.sourceSec,
    change.mode,
    boundary.token,
  );
  return { undo, queued };
}
