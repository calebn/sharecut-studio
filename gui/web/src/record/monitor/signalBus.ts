import { RECORD_E2E_BUILD } from "./e2eHook";
import { EarlySignals, queueSignal } from "./earlySignals";

export type RecordSignalDescription = {
  type: RTCSdpType;
  sdp: string;
};

export type RecordSignal = {
  type: "Signal";
  plane?: "record";
  from: string;
  to: string;
  connected_wall_ms?: number;
  description?: RecordSignalDescription;
  candidate?: RTCIceCandidateInit | null;
  /** `"video"`: for the direct video connection (#6041), never the live room's. */
  purpose?: "video";
  /** Which direct video connection: the one its offer named. */
  connection_id?: string;
};

export type SignalPayload = {
  to: string;
  purpose?: "video";
  connection_id?: string;
  connected_wall_ms?: number;
  description?: RecordSignalDescription;
  candidate?: RTCIceCandidateInit | null;
};

const listeners = new Set<(msg: RecordSignal) => void>();
const videoListeners = new Set<(msg: RecordSignal) => void>();
const backlog = new Map<string, RecordSignal[]>();
const BACKLOG_MAX_PER_PEER = 64;
/** The newest offer from each page, with its candidates, while nobody listens. */
const videoBacklog = new EarlySignals(BACKLOG_MAX_PER_PEER);

function peerKey(from: string, to: string): string {
  return `${from}\0${to}`;
}

function hasXorPayload(msg: RecordSignal): boolean {
  return Boolean(msg.description) !== Boolean(msg.candidate);
}

export function subscribeRecordSignal(
  listener: (msg: RecordSignal) => void,
): () => void {
  listeners.add(listener);
  const queued = [...backlog.values()].flat();
  backlog.clear();
  for (const msg of queued) {
    listener(msg);
  }
  return () => {
    listeners.delete(listener);
  };
}

/** The direct video connection's signals, those that came before anyone listened first. */
export function subscribeVideoSignal(
  listener: (msg: RecordSignal) => void,
): () => void {
  videoListeners.add(listener);
  for (const msg of videoBacklog.takeAll()) listener(msg);
  return () => {
    videoListeners.delete(listener);
  };
}

export function emitRecordSignal(msg: RecordSignal): void {
  if (!msg.from || !msg.to || !hasXorPayload(msg)) {
    return;
  }
  if (msg.purpose !== undefined) {
    if (msg.purpose !== "video") return;
    if (videoListeners.size === 0) videoBacklog.hold(msg);
    for (const listener of [...videoListeners]) listener(msg);
    return;
  }
  if (RECORD_E2E_BUILD && recordE2eWindow()) {
    const w = window as unknown as { __recordSignalCount?: number };
    w.__recordSignalCount = (w.__recordSignalCount ?? 0) + 1;
  }
  if (listeners.size === 0) {
    const key = peerKey(msg.from, msg.to);
    const queue = backlog.get(key) ?? [];
    queueSignal(queue, msg, BACKLOG_MAX_PER_PEER);
    backlog.set(key, queue);
    return;
  }
  for (const listener of listeners) {
    listener(msg);
  }
}

function recordE2eWindow(): boolean {
  try {
    return Boolean(
      (window as unknown as { __SHARECUT_E2E?: boolean }).__SHARECUT_E2E,
    );
  } catch {
    return false;
  }
}

export function isRecordSignal(msg: unknown): msg is RecordSignal {
  if (!msg || typeof msg !== "object") {
    return false;
  }
  const row = msg as Record<string, unknown>;
  if (
    row.type !== "Signal" ||
    typeof row.from !== "string" ||
    typeof row.to !== "string"
  ) {
    return false;
  }
  return Boolean(row.description) !== Boolean(row.candidate);
}
