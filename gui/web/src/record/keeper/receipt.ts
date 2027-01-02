import type { RecordSnapshot } from "../types";

// Room observations use the same monotonic epoch as the microphone. Rendering
// and state updates can lag the socket by many audio packets.
const receipts = new WeakMap<RecordSnapshot, number>();
export const captureNow = () => performance.timeOrigin + performance.now();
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

// An authenticated, uncached response is stamped *after* our request left.
// Its room time minus our send time therefore bounds the room clock from
// above. Socket receipt alone provides only a lower bound. Keep the tightest
// recent observation, allowing for relative drift between clocks.
type Bound = { sent: number; received: number; upper: number };
const samples = new Map<string, Bound[]>();
const DRIFT = 0.0005;
export function observeStatus(
  status: { session_id?: string; server_time_ns?: number },
  sent: number,
) {
  const id = status.session_id;
  if (!id || !status.server_time_ns || !Number.isFinite(status.server_time_ns))
    return;
  const now = captureNow();
  if (now < sent) return;
  const list = samples.get(id) ?? [];
  list.push({
    sent,
    received: now,
    upper: status.server_time_ns / 1e6 - sent + 0.001,
  });
  if (list.length > 32) list.shift();
  if (samples.size >= 8 && !samples.has(id))
    samples.delete(samples.keys().next().value!);
  samples.set(id, list);
}

export function upperOffset(sessionId: string, at: number) {
  const observations = samples.get(sessionId);
  if (!observations) return;
  return Math.min(
    ...observations.map(
      ({ sent, received, upper }) =>
        upper + DRIFT * Math.max(Math.abs(at - sent), Math.abs(at - received)),
    ),
  );
}
