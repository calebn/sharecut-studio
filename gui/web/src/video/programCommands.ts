import { submitDocumentCommand } from "../api";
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
  readonly historyHead: HistoryEntryId | null;
};

const TYPE_OF = {
  pin: DocumentCommand.PinShot,
  angle: DocumentCommand.SetShotAngle,
  unpin: DocumentCommand.UnpinShots,
  review: DocumentCommand.MarkShotsReviewed,
  mode: DocumentCommand.SetProgramMode,
} as const satisfies Record<ProgramCommand["kind"], DocumentCommandType>;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The handler's own result inside a document command reply; empty when it has none. */
export function resultOf(reply: Readonly<Record<string, unknown>>) {
  const payload = isRecord(reply.command) ? reply.command.payload : null;
  const result = isRecord(payload) ? payload.result : null;
  return isRecord(result) ? result : {};
}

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
    historyHead: parseHistoryEntryId(reply.history_head_id),
  };
}

export async function sendProgramCommand(
  projectPath: string,
  command: ProgramCommand,
): Promise<ProgramReply> {
  const reply = await submitDocumentCommand(
    projectPath,
    TYPE_OF[command.kind],
    { ...command.payload },
  );
  return parseProgramReply(reply);
}
