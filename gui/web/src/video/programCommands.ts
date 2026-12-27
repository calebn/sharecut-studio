import { submitDocumentCommand } from "../api";
import { atHead, timesHead } from "../document/timesHead";
import {
  DocumentCommand,
  type DocumentCommandType,
} from "../types/documentCommands.generated";
import { type HistoryEntryId, parseHistoryEntryId } from "../types/project";
import type {
  PinShotPayload,
  ReviewShots,
  SetProgramModePayload,
  SetShotAnglePayload,
  UnpinShots,
} from "./programPayloads";
import { resultOf } from "./videoEdits";

export type ProgramCommand =
  | { readonly kind: "pin"; readonly payload: PinShotPayload }
  | { readonly kind: "angle"; readonly payload: SetShotAnglePayload }
  | { readonly kind: "unpin"; readonly payload: UnpinShots }
  | { readonly kind: "review"; readonly payload: ReviewShots }
  | { readonly kind: "mode"; readonly payload: SetProgramModePayload };

export type ProgramReply = {
  readonly changed: boolean;
  readonly switchCount: number;
  readonly summary: string;
  readonly stillLocked: readonly string[];
  readonly queued: boolean;
  readonly shotId: string | null;
  /** Where the host put a pin, after the edits made since its times were read. */
  readonly shotSpan?: readonly [startSec: number, endSec: number] | null;
  readonly historyHead: HistoryEntryId | null;
};

const TYPE_OF = {
  pin: DocumentCommand.PinShot,
  angle: DocumentCommand.SetShotAngle,
  unpin: DocumentCommand.UnpinShots,
  review: DocumentCommand.MarkShotsReviewed,
  mode: DocumentCommand.SetProgramMode,
} as const satisfies Record<ProgramCommand["kind"], DocumentCommandType>;

export function parseProgramReply(
  reply: Readonly<Record<string, unknown>>,
): ProgramReply {
  const raw = resultOf(reply);
  const locked = raw.still_locked;
  return {
    changed: raw.changed === true,
    switchCount: typeof raw.switch_count === "number" ? raw.switch_count : 0,
    summary: typeof raw.summary === "string" ? raw.summary : "",
    stillLocked: Array.isArray(locked)
      ? locked.filter((id): id is string => typeof id === "string")
      : [],
    queued: reply.queued === true,
    shotId: typeof raw.shot_id === "string" ? raw.shot_id : null,
    shotSpan:
      typeof raw.shot_start_sec === "number" &&
      typeof raw.shot_end_sec === "number"
        ? [raw.shot_start_sec, raw.shot_end_sec]
        : null,
    historyHead: parseHistoryEntryId(reply.history_head_id),
  };
}

/** Call it in the same turn as the press: a pin's times are read at the step that shows now. */
export async function sendProgramCommand(
  projectPath: string,
  command: ProgramCommand,
): Promise<ProgramReply> {
  const payload =
    command.kind === "pin"
      ? atHead(command.payload, timesHead())
      : command.payload;
  const reply = await submitDocumentCommand(
    projectPath,
    TYPE_OF[command.kind],
    { ...payload },
  );
  return parseProgramReply(reply);
}
