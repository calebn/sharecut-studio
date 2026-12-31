import {
  type OfflineConflict,
  type QueuedCommand,
  roomToneWaitingIds,
} from "../services/offlineQueue/offlineStoreTypes";

/** One in-memory offline queue standing in for the IndexedDB rows of every project key. */
export const rows: QueuedCommand[] = [];
export const filed: OfflineConflict[] = [];

const enqueue = async (_key: string, cmd: QueuedCommand) => {
  const at = rows.findIndex((row) => row.command_id === cmd.command_id);
  if (at >= 0) return { persisted: true, hadPredecessor: at > 0 };
  rows.push(cmd);
  return { persisted: true, hadPredecessor: rows.length > 1 };
};
const drop = (ids: readonly string[]) => {
  for (let i = rows.length - 1; i >= 0; i -= 1)
    if (ids.includes(rows[i]!.command_id)) rows.splice(i, 1);
};
const settle = async (
  _key: string,
  id: string,
  outcome: OfflineConflict | null,
  remove: boolean,
) => {
  const at = filed.findIndex((c) => c.command.command_id === id);
  if (at >= 0) filed.splice(at, 1);
  if (outcome) filed.push(outcome);
  if (remove) drop([id]);
};
const mark = async (_key: string, id: string, waiting: boolean) => {
  const at = rows.findIndex((row) => row.command_id === id);
  if (at < 0) return;
  for (let i = at; i < (waiting ? at + 1 : rows.length); i += 1) {
    const { waiting_room_tone: _, ...rest } = rows[i]!;
    rows[i] = waiting ? { ...rest, waiting_room_tone: true } : rest;
  }
};
const load = async () => [...rows];
const attention = async () => ({
  pending: rows.length,
  conflicts: [...filed],
  queuedCommandIds: rows.map((row) => row.command_id),
  waitingEditIds: roomToneWaitingIds(rows),
});
const remove = async (_key: string, ids: string[]) => drop(ids);

export const roomToneStore = {
  loadHostCommandQueue: load,
  loadCommandQueue: load,
  enqueueHostCommand: enqueue,
  enqueueCommand: enqueue,
  settleHostCommandOutcome: settle,
  settleGuestCommandOutcome: settle,
  markHostRoomToneWait: mark,
  markGuestRoomToneWait: mark,
  loadHostAttention: attention,
  loadGuestAttention: attention,
  removeHostQueuedCommands: remove,
  removeQueuedCommands: remove,
  removeHostConflictsWhere: async () => {},
  removeConflictsWhere: async () => {},
};
