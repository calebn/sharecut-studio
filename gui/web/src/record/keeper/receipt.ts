import { captureNow } from "../../utils/roomClock";

export { captureNow, observeStatus, upperOffset } from "../../utils/roomClock";

import type { RecordSnapshot } from "../types";

// Room observations use the same monotonic epoch as the microphone. Rendering
// and state updates can lag the socket by many audio packets.
const receipts = new WeakMap<RecordSnapshot, number>();
export function received(snapshot: RecordSnapshot) {
  if (!receipts.has(snapshot)) receipts.set(snapshot, captureNow());
  return snapshot;
}
export function fromNetwork(snapshot: RecordSnapshot) {
  return receipts.has(snapshot);
}
export function receiptTime(snapshot: RecordSnapshot | null) {
  return (snapshot && receipts.get(snapshot)) ?? captureNow();
}
