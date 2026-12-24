import type { RecordSignal } from "./signalBus";

export class EarlySignals {
  private readonly held = new Map<string, RecordSignal[]>();

  private readonly maxPerPeer: number;

  constructor(maxPerPeer: number) {
    this.maxPerPeer = maxPerPeer;
  }

  hold(msg: RecordSignal): void {
    const fresh = msg.description?.type === "offer";
    const queue = fresh ? [] : (this.held.get(msg.from) ?? []);
    queue.push(msg);
    while (queue.length > this.maxPerPeer) queue.shift();
    this.held.set(msg.from, queue);
  }

  take(peerId: string): RecordSignal[] {
    const queue = this.held.get(peerId) ?? [];
    this.held.delete(peerId);
    return queue;
  }

  drop(peerId: string): void {
    this.held.delete(peerId);
  }

  clear(): void {
    this.held.clear();
  }
}

/** Adds the ICE candidates held until the remote description was set. */
export async function flushPendingIce(slot: {
  readonly pc: RTCPeerConnection;
  readonly pendingIce: RTCIceCandidateInit[];
  readonly dead: boolean;
}): Promise<boolean> {
  if (!slot.pc.remoteDescription || slot.dead) return false;
  const queued = slot.pendingIce.splice(0);
  for (const candidate of queued) {
    try {
      await slot.pc.addIceCandidate(candidate.candidate ? candidate : null);
    } catch {
      // outdated
    }
  }
  return queued.length > 0;
}
