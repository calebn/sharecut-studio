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

function trackHeight(track: MediaStreamTrack | null): number | null {
  const height = track?.getSettings?.().height;
  return typeof height === "number" && height > 0 ? height : null;
}

/**
 * Scale-down factor that keeps the sent picture at or under `maxHeight`.
 * A camera already at or under that height is sent as captured.
 */
export function scaleDownFor(
  track: MediaStreamTrack | null,
  maxHeight: number,
): number {
  const height = trackHeight(track);
  if (height === null || height <= maxHeight) return 1;
  return height / maxHeight;
}

/**
 * Applies the per-peer ceilings to one video sender. Browsers that reject a
 * parameter keep sending at their own rate; the plan's audio reserve is
 * already held back from the video budget, so audio stays first either way.
 */
export async function applyVideoSendCaps(
  sender: RTCRtpSender,
  caps: LiveVideoSendCaps,
): Promise<void> {
  if (typeof sender.getParameters !== "function") return;
  const params = sender.getParameters();
  const encodings =
    params.encodings && params.encodings.length > 0
      ? params.encodings
      : [{} as RTCRtpEncodingParameters];
  const first = encodings[0];
  if (!first) return;
  first.maxBitrate = Math.floor(caps.maxBitrateBps);
  first.maxFramerate = caps.maxFramerate;
  first.scaleResolutionDownBy = scaleDownFor(sender.track, caps.maxHeight);
  params.encodings = encodings;
  try {
    await sender.setParameters(params);
  } catch {
    // Some engines refuse parameters before negotiation; the next sync retries.
  }
}

/** Same camera at the same caps, so nothing needs to change. */
export function sameLocalVideo(a: LocalLiveVideo, b: LocalLiveVideo): boolean {
  return a?.track === b?.track && sameCaps(a?.caps ?? null, b?.caps ?? null);
}

/** The camera fields one mesh peer keeps beside its audio. */
export type VideoSlot = {
  readonly pc: RTCPeerConnection;
  dead: boolean;
  videoSender: RTCRtpSender | null;
  videoCaps: LiveVideoSendCaps | null;
  remoteVideo: MediaStream | null;
};

/**
 * Adds, swaps or empties one peer's camera sender. Returns true only when a
 * sender was added, which is the one change that needs a new offer.
 */
export async function syncVideoSender(
  slot: VideoSlot,
  wanted: LocalLiveVideo,
  stream: MediaStream | null,
): Promise<boolean> {
  if (slot.dead) return false;
  const existing = slot.videoSender;
  if (!wanted) {
    if (existing?.track) await existing.replaceTrack(null);
    slot.videoCaps = null;
    return false;
  }
  if (!existing) {
    const added = slot.pc.addTrack(
      wanted.track,
      stream ?? new MediaStream([wanted.track]),
    );
    slot.videoSender = added;
    slot.videoCaps = wanted.caps;
    await applyVideoSendCaps(added, wanted.caps);
    return true;
  }
  if (existing.track !== wanted.track) {
    await existing.replaceTrack(wanted.track);
    slot.videoCaps = null;
  }
  if (!sameCaps(slot.videoCaps, wanted.caps)) {
    slot.videoCaps = wanted.caps;
    await applyVideoSendCaps(existing, wanted.caps);
  }
  return false;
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
