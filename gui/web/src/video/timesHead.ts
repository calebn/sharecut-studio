import { hasPendingRipple } from "../document/pendingDrafts";
import { useDawStore } from "../state/dawStore";
import type { HistoryEntryId } from "../types/project";

type Timed = {
  readonly start?: number | null;
  readonly end?: number | null;
  readonly times_head_id?: string | null;
};

/**
 * The step of History that the project here is at: the one for times that the host gave, as in
 * a list of overlays. An own trim that is on its way has not moved those.
 */
export const savedHead = (): HistoryEntryId | null =>
  useDawStore.getState().projectEditBasis()?.history?.head_id ?? null;

/**
 * The step of History that the times on screen are read at. The host takes a time along with
 * the edits made since, so one sent late still lands on its words. Read it when the times are
 * read, not when they are sent.
 *
 * Null while an own ripple trim is on its way: the times on screen are those after it, and it
 * has no step yet. The document queue sends in order, so the trim has landed by
 * the time that they arrive, and they are those of the show as it is then.
 */
export const timesHead = (): HistoryEntryId | null =>
  hasPendingRipple() ? null : savedHead();

/** *payload* with the step its times were read at; one that has it, or names no time, as it is. */
export function atHead<Payload extends Timed>(
  payload: Payload,
  headId: HistoryEntryId | null,
): Payload {
  return headId === null ||
    payload.times_head_id != null ||
    (payload.start == null && payload.end == null)
    ? payload
    : { ...payload, times_head_id: headId };
}
