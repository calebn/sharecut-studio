import { type OverlayEntryResponse, submitDocumentCommand } from "../api";
import {
  type AddOverlayPayload,
  DocumentCommand,
  type DocumentCommandType,
  type MoveOverlayPayload,
  type RemoveOverlayPayload,
  type TrimOverlayPayload,
  type UpdateOverlayPayload,
} from "../types/documentCommands.generated";
import { type HistoryEntryId, parseHistoryEntryId } from "../types/project";
import { resultOf } from "./programCommands";

export type OverlayCommand =
  | { readonly kind: "add"; readonly payload: AddOverlayPayload }
  | { readonly kind: "move"; readonly payload: MoveOverlayPayload }
  | { readonly kind: "trim"; readonly payload: TrimOverlayPayload }
  | { readonly kind: "update"; readonly payload: UpdateOverlayPayload }
  | { readonly kind: "remove"; readonly payload: RemoveOverlayPayload };

export type OverlayReply = {
  readonly changed: boolean;
  readonly queued: boolean;
  readonly historyHead: HistoryEntryId | null;
};

const TYPE_OF = {
  add: DocumentCommand.AddOverlay,
  move: DocumentCommand.MoveOverlay,
  trim: DocumentCommand.TrimOverlay,
  update: DocumentCommand.UpdateOverlay,
  remove: DocumentCommand.RemoveOverlay,
} as const satisfies Record<OverlayCommand["kind"], DocumentCommandType>;

const SAME_LENGTH_SEC = 1e-6;

/**
 * The one command that saves an overlay's edit form, so a save is one undo step:
 * a move or a trim when that is all it did, else an update. It carries only what
 * changed, so it cannot undo an edit that lands before it. Null when nothing did.
 */
export function overlayEditCommand(
  overlay: OverlayEntryResponse,
  next: {
    readonly ref: string;
    readonly startSec: number;
    readonly endSec: number;
    readonly z: number;
  },
): OverlayCommand | null {
  const overlay_id = overlay.id;
  const shift = next.startSec - overlay.start_sec;
  const times = {
    ...(shift !== 0 ? { start: next.startSec } : {}),
    ...(next.endSec !== overlay.end_sec ? { end: next.endSec } : {}),
  };
  const rest = {
    ...(next.ref !== overlay.ref ? { ref: next.ref } : {}),
    ...(next.z !== overlay.z ? { z: next.z } : {}),
  };
  const moved =
    shift !== 0 &&
    Math.abs(next.endSec - overlay.end_sec - shift) <= SAME_LENGTH_SEC;
  if (moved && !("ref" in rest)) {
    return {
      kind: "move",
      payload: { overlay_id, start: next.startSec, ...rest },
    };
  }
  const timed = Object.keys(times).length > 0;
  if (Object.keys(rest).length === 0) {
    return timed ? { kind: "trim", payload: { overlay_id, ...times } } : null;
  }
  return { kind: "update", payload: { overlay_id, ...rest, ...times } };
}

export async function sendOverlayCommand(
  projectPath: string,
  command: OverlayCommand,
): Promise<OverlayReply> {
  const reply = await submitDocumentCommand(
    projectPath,
    TYPE_OF[command.kind],
    { ...command.payload },
  );
  return {
    changed: resultOf(reply).changed === true,
    queued: reply.queued === true,
    historyHead: parseHistoryEntryId(reply.history_head_id),
  };
}
