/**
 * Live room video over the record monitor mesh (`VID-16`).
 *
 * The mesh's audio path stays as it was: video rides its own sender and its
 * own remote stream, so a camera never re-creates a peer's audio source and a
 * mic mute never blanks a camera.
 */

/** Send caps for one outbound camera, taken from `planLiveVideoRoom`. */
export type LiveVideoSendCaps = {
  /** Per-peer encoder ceiling in bits per second. */
  readonly maxBitrateBps: number;
  /** Frame rate ceiling (15 at full budget, lower under pressure). */
  readonly maxFramerate: number;
  /** Height the encoder scales down to (360 for `360p15`). */
  readonly maxHeight: number;
};

/** A local camera offered to every peer, or `null` for audio only. */
export type LocalLiveVideo = {
  readonly track: MediaStreamTrack;
  readonly caps: LiveVideoSendCaps;
} | null;

/** A peer's camera started (`stream`) or stopped (`null`). */
export type RemoteVideoListener = (
  peerId: string,
  stream: MediaStream | null,
) => void;

/** True when the caps allow any video at all. */
export function capsAllowVideo(caps: LiveVideoSendCaps): boolean {
  return (
    Number.isFinite(caps.maxBitrateBps) &&
    caps.maxBitrateBps > 0 &&
    Number.isFinite(caps.maxFramerate) &&
    caps.maxFramerate > 0 &&
    Number.isFinite(caps.maxHeight) &&
    caps.maxHeight > 0
  );
}

/** Same send caps, so a re-render does not touch the encoder. */
export function sameCaps(
  a: LiveVideoSendCaps | null,
  b: LiveVideoSendCaps | null,
): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return (
    a.maxBitrateBps === b.maxBitrateBps &&
    a.maxFramerate === b.maxFramerate &&
    a.maxHeight === b.maxHeight
  );
}

function shortSide(track: MediaStreamTrack | null): number | null {
  const settings = track?.getSettings?.();
  const sides = [settings?.width, settings?.height].filter(
    (v): v is number => typeof v === "number" && v > 0,
  );
  return sides.length > 0 ? Math.min(...sides) : null;
}

/**
 * Scale-down factor that keeps the sent picture's short side at or under
 * `maxHeight` (360 for 360p), so a portrait phone camera is not squeezed.
 * A camera already that small is sent as captured.
 */
export function scaleDownFor(
  track: MediaStreamTrack | null,
  maxHeight: number,
): number {
  const side = shortSide(track);
  if (side === null || side <= maxHeight) return 1;
  return side / maxHeight;
}

async function trySetParameters(
  sender: RTCRtpSender,
  params: RTCRtpSendParameters,
): Promise<boolean> {
  try {
    await sender.setParameters(params);
    return true;
  } catch {
    return false;
  }
}

/**
 * Applies the per-peer ceilings to one video sender and returns whether the
 * engine took them. An engine that refuses the frame rate or the scale still
 * gets the bit rate ceiling alone. A refusal before negotiation is retried
 * once the peer's answer lands.
 */
export async function applyVideoSendCaps(
  sender: RTCRtpSender,
  caps: LiveVideoSendCaps,
): Promise<boolean> {
  if (typeof sender.getParameters !== "function") return true;
  const params = sender.getParameters();
  const first = params.encodings?.[0];
  if (!first) return false;
  first.maxBitrate = Math.floor(caps.maxBitrateBps);
  first.maxFramerate = caps.maxFramerate;
  first.scaleResolutionDownBy = scaleDownFor(sender.track, caps.maxHeight);
  if (await trySetParameters(sender, params)) return true;
  const rateOnly = sender.getParameters();
  const only = rateOnly.encodings?.[0];
  if (!only) return false;
  only.maxBitrate = Math.floor(caps.maxBitrateBps);
  return trySetParameters(sender, rateOnly);
}

/** Same camera at the same caps, so nothing needs to change. */
export function sameLocalVideo(a: LocalLiveVideo, b: LocalLiveVideo): boolean {
  return a?.track === b?.track && sameCaps(a?.caps ?? null, b?.caps ?? null);
}

/**
 * The camera fields one mesh peer keeps beside its audio. `videoWant` counts
 * camera changes that need an offer, `videoSent` the count the last offer
 * carried, and `videoDone` the count the peer has answered.
 */
export type VideoSlot = {
  readonly pc: RTCPeerConnection;
  dead: boolean;
  videoSender: RTCRtpSender | null;
  videoCaps: LiveVideoSendCaps | null;
  remoteVideo: MediaStream | null;
  videoWant: number;
  videoSent: number;
  videoDone: number;
};

/** Fresh camera fields for a new peer connection. */
export function newVideoSlotFields(): Omit<VideoSlot, "pc" | "dead"> {
  return {
    videoSender: null,
    videoCaps: null,
    remoteVideo: null,
    videoWant: 0,
    videoSent: 0,
    videoDone: 0,
  };
}

/** True when a camera change has not been offered and answered yet. */
export function videoOfferOwed(slot: VideoSlot): boolean {
  return slot.videoDone < slot.videoWant;
}

/** An offer is going out: it carries every camera change so far. */
export function noteVideoOffered(slot: VideoSlot): void {
  slot.videoSent = slot.videoWant;
}

/** The peer answered our offer; true when a later change is still owed. */
export function noteVideoAnswered(slot: VideoSlot): boolean {
  slot.videoDone = Math.max(slot.videoDone, slot.videoSent);
  return videoOfferOwed(slot);
}

type DirectedTransceiver = {
  sender: RTCRtpSender;
  direction: RTCRtpTransceiverDirection;
  currentDirection?: RTCRtpTransceiverDirection | null;
  stopped?: boolean;
};

function transceiverOf(
  slot: VideoSlot,
  sender: RTCRtpSender,
): DirectedTransceiver | undefined {
  const pc = slot.pc as RTCPeerConnection & {
    getTransceivers?: () => DirectedTransceiver[];
  };
  return pc.getTransceivers?.().find((t) => t.sender === sender);
}

export function setSending(
  slot: VideoSlot,
  sender: RTCRtpSender | null,
  sending: boolean,
): boolean {
  const transceiver = sender ? transceiverOf(slot, sender) : undefined;
  // A transceiver the peer rejected (no common codec) is stopped for good,
  // and setting its direction throws; leave it so the answer still goes out.
  if (!transceiver || transceiver.stopped) return false;
  if (transceiver.currentDirection === "stopped") return false;
  const next: RTCRtpTransceiverDirection = sending ? "sendrecv" : "recvonly";
  if (transceiver.direction === next) return false;
  try {
    transceiver.direction = next;
  } catch {
    return false;
  }
  return true;
}

async function capSender(
  slot: VideoSlot,
  sender: RTCRtpSender,
  caps: LiveVideoSendCaps,
): Promise<void> {
  if (sameCaps(slot.videoCaps, caps)) return;
  slot.videoCaps = (await applyVideoSendCaps(sender, caps)) ? caps : null;
}

/**
 * Adds, swaps or stops one peer's camera sender, and re-applies caps that an
 * engine refused before negotiation. Returns true when the change needs a new
 * offer (a sender added, or sending turned on or off), and counts it in
 * `videoWant` so it is offered even if the first offer is lost to glare.
 *
 * With end-to-end encryption, `seal` puts it on the sender before the offer
 * that carries it (`MeshSeal`); a sender it refuses, now or before, carries
 * no camera on this connection, never one in the clear.
 */
export async function syncVideoSender(
  slot: VideoSlot,
  next: LocalLiveVideo,
  stream: MediaStream | null,
  seal?: (sender: RTCRtpSender) => boolean,
): Promise<boolean> {
  if (slot.dead) return false;
  const existing = slot.videoSender;
  const wanted = existing && seal && !seal(existing) ? null : next;
  let renegotiate = false;
  if (!wanted) {
    if (existing?.track) await existing.replaceTrack(null);
    slot.videoCaps = null;
    renegotiate = setSending(slot, existing, false);
  } else if (!existing) {
    const added = slot.pc.addTrack(
      wanted.track,
      stream ?? new MediaStream([wanted.track]),
    );
    slot.videoSender = added;
    slot.videoCaps = null;
    renegotiate = true;
    if (seal && !seal(added)) {
      // Before any offer carries it, so no frame of it has left.
      await added.replaceTrack(null);
      setSending(slot, added, false);
    } else {
      await capSender(slot, added, wanted.caps);
    }
  } else {
    if (existing.track !== wanted.track) {
      await existing.replaceTrack(wanted.track);
      slot.videoCaps = null;
    }
    renegotiate = setSending(slot, existing, true);
    await capSender(slot, existing, wanted.caps);
  }
  if (renegotiate) slot.videoWant += 1;
  return renegotiate;
}

/** Forgets a closed peer's camera; true when one was showing. */
export function dropRemoteVideo(slot: VideoSlot): boolean {
  const had = slot.remoteVideo !== null;
  slot.remoteVideo = null;
  return had;
}

/**
 * Reports a peer's camera as its own stream. A sender that stops (`replaceTrack
 * (null)`) mutes the track here, so the tile drops back to the name.
 */
export function watchRemoteVideo(
  slot: VideoSlot,
  track: MediaStreamTrack,
  meshOpen: () => boolean,
  emit: (stream: MediaStream | null) => void,
): void {
  const stream = new MediaStream([track]);
  const live = (): boolean =>
    meshOpen() && !slot.dead && slot.remoteVideo === stream;
  slot.remoteVideo = stream;
  track.onmute = () => {
    if (live()) emit(null);
  };
  track.onunmute = () => {
    if (live()) emit(stream);
  };
  track.onended = () => {
    if (!live()) return;
    slot.remoteVideo = null;
    emit(null);
  };
  if (!track.muted) emit(stream);
}

type TransceiverPeer = {
  getTransceivers?: () => Array<{
    sender: RTCRtpSender;
    receiver?: { track?: MediaStreamTrack | null } | null;
  }>;
};

/**
 * The peer's mic sender. A video transceiver that a remote offer created has
 * an empty sender too, so its kind comes from the paired receiver.
 */
export function audioSender(slot: VideoSlot): RTCRtpSender | undefined {
  const pc = slot.pc as RTCPeerConnection & TransceiverPeer;
  const kinds = new Map<RTCRtpSender, string | undefined>();
  for (const t of pc.getTransceivers?.() ?? []) {
    kinds.set(t.sender, t.receiver?.track?.kind);
  }
  return pc.getSenders().find((item) => {
    if (item === slot.videoSender) return false;
    const kind = item.track?.kind ?? kinds.get(item);
    return kind === undefined || kind === "audio";
  });
}

function micSendOwed(slot: VideoSlot): boolean {
  const sender = audioSender(slot);
  const transceiver = sender ? transceiverOf(slot, sender) : undefined;
  if (transceiver?.direction !== "sendrecv") return false;
  const current = transceiver.currentDirection;
  return current === "recvonly" || current === "inactive";
}

export function offerOwed(slot: VideoSlot): boolean {
  return videoOfferOwed(slot) || micSendOwed(slot);
}
