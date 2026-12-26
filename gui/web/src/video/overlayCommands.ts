import type { OverlayEntryResponse } from "../api";
import {
  type AddOverlayPayload,
  DocumentCommand,
  type DocumentCommandType,
  type MoveOverlayPayload,
  type RemoveOverlayPayload,
  type TrimOverlayPayload,
  type UpdateOverlayPayload,
} from "../types/documentCommands.generated";
import type { HistoryEntryId } from "../types/project";
import { atHead, timesHead } from "./timesHead";
import { sendVideoEdit, type VideoEditReply } from "./videoEdits";
import type { LowerThirdTextDraft } from "./videoOverlaysDraft";

export type OverlayCommand =
  | { readonly kind: "add"; readonly payload: AddOverlayPayload }
  | { readonly kind: "move"; readonly payload: MoveOverlayPayload }
  | { readonly kind: "trim"; readonly payload: TrimOverlayPayload }
  | { readonly kind: "update"; readonly payload: UpdateOverlayPayload }
  | { readonly kind: "remove"; readonly payload: RemoveOverlayPayload };

const TYPE_OF = {
  add: DocumentCommand.AddOverlay,
  move: DocumentCommand.MoveOverlay,
  trim: DocumentCommand.TrimOverlay,
  update: DocumentCommand.UpdateOverlay,
  remove: DocumentCommand.RemoveOverlay,
} as const satisfies Record<OverlayCommand["kind"], DocumentCommandType>;

const SAME_LENGTH_SEC = 1e-6;

type LowerThirdText = Pick<UpdateOverlayPayload, "name" | "subtitle" | "align">;

function textChanges(
  overlay: OverlayEntryResponse,
  next: LowerThirdTextDraft,
): LowerThirdText {
  const name = next.name.trim();
  const subtitle = next.subtitle.trim();
  return {
    ...(name !== (overlay.name ?? "") ? { name } : {}),
    ...(subtitle !== (overlay.subtitle ?? "") ? { subtitle } : {}),
    ...(next.alignment !== (overlay.align ?? "left")
      ? { align: next.alignment }
      : {}),
  };
}

/** The text of a new lower third, without what is empty. */
export function lowerThirdTextPayload(
  text: LowerThirdTextDraft,
): LowerThirdText {
  const name = text.name.trim();
  const subtitle = text.subtitle.trim();
  return {
    ...(name ? { name } : {}),
    ...(subtitle ? { subtitle } : {}),
    align: text.alignment,
  };
}

/**
 * The one command that saves an overlay's edit form, so a save is one undo step:
 * a move or a trim when that is all it did, else an update. It carries only what
 * changed, so it cannot undo an edit that lands before it. Null when nothing did.
 */
export function overlayEditCommand(
  overlay: OverlayEntryResponse,
  next: {
    readonly ref: string;
    /** The file of another *ref*, as the show keeps it. */
    readonly media_path?: string;
    readonly startSec: number;
    readonly endSec: number;
    readonly z: number;
    readonly sourceStartSec: number;
    /** Someone typed it, so a trimmed start doesn't move it along. */
    readonly sourceStartTyped: boolean;
    readonly text: LowerThirdTextDraft;
  },
): OverlayCommand | null {
  const overlay_id = overlay.id;
  const shift = next.startSec - overlay.start_sec;
  const times = {
    ...(shift !== 0 ? { start: next.startSec } : {}),
    ...(next.endSec !== overlay.end_sec ? { end: next.endSec } : {}),
  };
  const rest = {
    ...(next.ref !== overlay.ref
      ? {
          ref: next.ref,
          ...(next.media_path ? { media_path: next.media_path } : {}),
        }
      : {}),
    ...(next.z !== overlay.z ? { z: next.z } : {}),
    // The host starts another clip at its first frame.
    ...(next.sourceStartSec !==
      (next.ref === overlay.ref ? (overlay.source_start ?? 0) : 0) ||
    (next.sourceStartTyped && shift !== 0)
      ? { source_start: next.sourceStartSec }
      : {}),
    ...(overlay.kind === "lower_third" ? textChanges(overlay, next.text) : {}),
  };
  const moved =
    shift !== 0 &&
    Math.abs(next.endSec - overlay.end_sec - shift) <= SAME_LENGTH_SEC;
  if (moved && Object.keys(rest).every((key) => key === "z")) {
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

/** *command* with the step of History that its times were read at, unless it has one already. */
export function overlayCommandAt(
  command: OverlayCommand,
  headId: HistoryEntryId | null = timesHead(),
): OverlayCommand {
  switch (command.kind) {
    case "add":
      return { ...command, payload: atHead(command.payload, headId) };
    case "move":
      return { ...command, payload: atHead(command.payload, headId) };
    case "trim":
      return { ...command, payload: atHead(command.payload, headId) };
    case "update":
      return { ...command, payload: atHead(command.payload, headId) };
    default:
      return command;
  }
}

export const sendOverlayCommand = (
  projectPath: string,
  command: OverlayCommand,
): Promise<VideoEditReply> =>
  sendVideoEdit(
    projectPath,
    TYPE_OF[command.kind],
    overlayCommandAt(command).payload,
  );
