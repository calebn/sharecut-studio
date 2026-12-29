export const STALL_RETRY_BASE_MS = 8_000;
export const STALL_RETRY_MAX_MS = 30_000;

export function isPairUp(pc: RTCPeerConnection): boolean {
  if (pc.connectionState) return pc.connectionState === "connected";
  const ice = pc.iceConnectionState;
  return ice === "connected" || ice === "completed";
}

function dtlsFingerprint(sdp: string | undefined): string | null {
  return sdp?.match(/^a=fingerprint:(.+)$/m)?.[1]?.trim() ?? null;
}

export function isFromReplacedPc(
  pc: RTCPeerConnection,
  description: RTCSessionDescriptionInit,
): boolean {
  const before = dtlsFingerprint(pc.remoteDescription?.sdp);
  const next = dtlsFingerprint(description.sdp);
  return before !== null && next !== null && before !== next;
}

export class PairWatch {
  private readonly timers = new Map<string, ReturnType<typeof setTimeout>>();
  private readonly attempts = new Map<string, number>();
  private readonly onStalled: (peerId: string) => void;

  private readonly jitterMs: () => number;

  constructor(
    onStalled: (peerId: string) => void,
    jitterMs: () => number = () => 0,
  ) {
    this.onStalled = onStalled;
    this.jitterMs = jitterMs;
  }

  note(peerId: string, pc: RTCPeerConnection): void {
    if (isPairUp(pc) && pc.signalingState === "stable") {
      this.stop(peerId);
      this.attempts.delete(peerId);
    } else {
      this.arm(peerId);
    }
  }

  arm(peerId: string): void {
    if (this.timers.has(peerId)) return;
    const tried = this.attempts.get(peerId) ?? 0;
    const delayMs =
      Math.min(STALL_RETRY_BASE_MS * 2 ** tried, STALL_RETRY_MAX_MS) +
      this.jitterMs();
    this.timers.set(
      peerId,
      setTimeout(() => {
        this.timers.delete(peerId);
        this.attempts.set(peerId, tried + 1);
        this.onStalled(peerId);
      }, delayMs),
    );
  }

  stop(peerId: string): void {
    clearTimeout(this.timers.get(peerId));
    this.timers.delete(peerId);
  }

  forget(peerId: string): void {
    this.stop(peerId);
    this.attempts.delete(peerId);
  }
}
