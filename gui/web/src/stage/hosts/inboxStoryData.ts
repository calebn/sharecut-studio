import type { InboxItem } from "../../record";

/** Far enough ahead that the stories' dates never pass. */
const DELETE_BY = "2099-01-09T14:05:00+00:00";

export const CHECKED_AT = "2098-12-24T14:05:00+00:00";

export function storedItem(over: Partial<InboxItem> = {}): InboxItem {
  return {
    envelope_id: "e1",
    state: "waiting",
    reason: "queued",
    kind: "take",
    take_index: 1,
    session_id: "s1",
    sent_at: "2098-12-24T09:12:00+00:00",
    delete_by: DELETE_BY,
    duration_ms: 2_530_000,
    ...over,
  };
}

export const LONG_NAME =
  "Alexandrina-Wilhelmina Featherstonehaugh-Cholmondeley of the Night Desk";
