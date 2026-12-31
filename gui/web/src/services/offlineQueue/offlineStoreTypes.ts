import { DocumentCommand } from "../../types/documentCommands.generated";
export interface QueuedCommand {
  client_id: string;
  command_id: string;
  client_seq: number;
  type: string;
  payload: Record<string, unknown>;
  source_anchor?: { clip_id?: string; source_sec: number; track_id?: string };
  structural_mode?: "propose" | "apply";
  created_at: number;
  /** The server refused it while measuring room tone: it waits, with every approval behind it. */
  waiting_room_tone?: true;
}

export function roomToneWaitingIds(queue: readonly QueuedCommand[]) {
  const from = queue.findIndex((row) => row.waiting_room_tone);
  const waiting =
    from < 0 ? [] : queue.slice(from).filter((row) => appliesCuts(row.type));
  return {
    waitingCommandIds: waiting.map((row) => row.command_id),
    waitingEditIds: waiting.flatMap((row) =>
      Array.isArray(row.payload.ids)
        ? row.payload.ids.filter((id): id is string => typeof id === "string")
        : [],
    ),
  };
}

/** The commands the server makes wait for room tone. */
export const appliesCuts = (type: string): boolean =>
  type === DocumentCommand.ApproveEdits ||
  type === DocumentCommand.ApplySuggestedActions;

/** What admitting a command to a persisted queue found: stored, and whether older rows precede it. */
export interface QueueAdmission {
  persisted: boolean;
  hadPredecessor: boolean;
}

export type OfflineConflict =
  | {
      command: QueuedCommand;
      kind: "refused";
      reason: string;
      code?: string;
      recovery: "edit-and-resubmit";
      dismissed?: boolean;
      /** The project file itself is missing or damaged, so nothing can be saved until it is back. */
      blocksSave?: boolean;
    }
  | {
      command: QueuedCommand;
      kind: "unknown";
      reason: string;
      recovery: "retry-same-command" | "inspect-history";
      dismissed?: boolean;
    };

/** Persisted guest snapshot for offline reload (project + optional proxy manifest). */
export interface OfflineSnapshot {
  project?: unknown;
  manifest?: unknown;
  saved_at: number;
}

export type OfflineAttentionData = {
  pending: number;
  conflicts: OfflineConflict[];
  queuedCommandIds?: readonly string[];
  /** Read with the queue: see `roomToneWaitingIds`. */
  waitingEditIds?: readonly string[];
  waitingCommandIds?: readonly string[];
};

export type DismissalResult = OfflineAttentionData;

export type RecordParticipantLease = {
  participant_id: string;
  lease: string;
  issuedAt?: number;
  /** The host removed this participant: a link that has since ended still says so. */
  removed?: true;
  /** And accepts no more recordings from them. */
  refused?: true;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function parseQueuedCommand(value: unknown): QueuedCommand {
  if (
    !isRecord(value) ||
    typeof value.client_id !== "string" ||
    value.client_id.length === 0 ||
    typeof value.command_id !== "string" ||
    value.command_id.length === 0 ||
    typeof value.type !== "string" ||
    value.type.length === 0 ||
    typeof value.client_seq !== "number" ||
    !Number.isSafeInteger(value.client_seq) ||
    value.client_seq <= 0 ||
    !isRecord(value.payload) ||
    typeof value.created_at !== "number" ||
    !Number.isFinite(value.created_at) ||
    (value.structural_mode !== undefined &&
      value.structural_mode !== "propose" &&
      value.structural_mode !== "apply")
  )
    throw new Error("Invalid saved command");
  let source_anchor: QueuedCommand["source_anchor"];
  if (value.source_anchor !== undefined) {
    const anchor = value.source_anchor;
    if (
      !isRecord(anchor) ||
      typeof anchor.source_sec !== "number" ||
      !Number.isFinite(anchor.source_sec) ||
      (anchor.clip_id !== undefined && typeof anchor.clip_id !== "string") ||
      (anchor.track_id !== undefined && typeof anchor.track_id !== "string")
    )
      throw new Error("Invalid saved command anchor");
    source_anchor = {
      source_sec: anchor.source_sec,
      ...(anchor.clip_id === undefined ? {} : { clip_id: anchor.clip_id }),
      ...(anchor.track_id === undefined ? {} : { track_id: anchor.track_id }),
    };
  }
  return {
    client_id: value.client_id,
    command_id: value.command_id,
    client_seq: value.client_seq,
    type: value.type,
    payload: value.payload,
    created_at: value.created_at,
    ...(value.structural_mode === undefined
      ? {}
      : { structural_mode: value.structural_mode }),
    ...(value.waiting_room_tone === true ? { waiting_room_tone: true } : {}),
    ...(source_anchor === undefined ? {} : { source_anchor }),
  };
}

export function parseCommandList(value: unknown): QueuedCommand[] {
  if (value === undefined) return [];
  if (!Array.isArray(value)) throw new Error("Invalid saved command list");
  return Array.from(value, parseQueuedCommand);
}

export function parseConflictList(value: unknown): OfflineConflict[] {
  if (value === undefined) return [];
  if (!Array.isArray(value)) throw new Error("Invalid saved conflict list");
  return Array.from(value, (conflict: unknown) => {
    if (!isRecord(conflict) || typeof conflict.reason !== "string") {
      throw new Error("Invalid saved conflict");
    }
    if (
      conflict.dismissed !== undefined &&
      typeof conflict.dismissed !== "boolean"
    ) {
      throw new Error("Invalid saved conflict dismissal");
    }
    const command = parseQueuedCommand(conflict.command);
    const kind = conflict.kind;
    if (kind === "refused") {
      if (conflict.recovery !== "edit-and-resubmit") {
        throw new Error("Invalid saved conflict outcome");
      }
      return {
        command,
        reason: conflict.reason,
        kind,
        recovery: "edit-and-resubmit",
        ...(typeof conflict.code === "string" && conflict.code
          ? { code: conflict.code }
          : {}),
        ...(typeof conflict.dismissed === "boolean"
          ? { dismissed: conflict.dismissed }
          : {}),
        ...(conflict.blocksSave === true ? { blocksSave: true } : {}),
      };
    }
    if (kind === "unknown") {
      const recovery = conflict.recovery;
      if (recovery !== "retry-same-command" && recovery !== "inspect-history") {
        throw new Error("Invalid saved conflict outcome");
      }
      return {
        command,
        reason: conflict.reason,
        kind,
        recovery,
        ...(typeof conflict.dismissed === "boolean"
          ? { dismissed: conflict.dismissed }
          : {}),
      };
    }
    throw new Error("Invalid saved conflict outcome");
  });
}

export function outcomeIdentity(conflict: OfflineConflict): string {
  const { command } = conflict;
  return JSON.stringify([
    command.command_id,
    command.client_id,
    command.client_seq,
    conflict.kind,
    conflict.reason,
    conflict.recovery,
  ]);
}
