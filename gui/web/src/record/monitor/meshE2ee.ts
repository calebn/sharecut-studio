/**
 * End-to-end encryption on each browser-to-browser pair of the mesh (#6557,
 * docs/record-sfu.md): the same frame encryption the media server connection
 * (`sfu.ts`) carries, so a small room can get the same post-quantum keys.
 *
 * Every sender gets the sealing transform before the offer that carries it,
 * narrowed to the codec the frame crypto seals, and the microphone leaves the
 * audio level header out. Every receiver gets the opening transform before its
 * track plays. A sender encryption can't be put on, or whose agreed codec it
 * can't seal, never carries a track again on that connection; a receiver it
 * can't be put on is never played. Each is reported once, never sent or played
 * in the clear.
 *
 * A transform stays on its sender or receiver for good, so it is put on once:
 * renegotiation, an ICE restart, a new microphone or camera (`replaceTrack`)
 * and a mute keep the same sender and receiver. A rebuilt connection, or a
 * peer who left and came back, has new ones, which get it again.
 */

import {
  type FrameE2ee,
  hideAudioLevels,
  preferE2eeCodecs,
  sealsWhatWasAgreed,
  withoutAudioLevels,
} from "../e2ee/liveE2ee";
import { E2eeRefusedError } from "../e2ee/refused";

type Media = "audio" | "video";

type Sealed = { readonly media: Media; readonly pinned: boolean };

type WithTransceivers = { getTransceivers?: () => RTCRtpTransceiver[] };

function transceiverOf(
  pc: RTCPeerConnection,
  sender: RTCRtpSender,
): RTCRtpTransceiver | undefined {
  try {
    return (pc as WithTransceivers)
      .getTransceivers?.()
      .find((t) => t.sender === sender);
  } catch {
    return undefined;
  }
}

/**
 * Whether `sender` was agreed to send. An engine that names no transceiver is
 * judged by whether a codec was agreed at all, so a camera not negotiated yet
 * isn't refused for want of one.
 */
function agreedToSend(pc: RTCPeerConnection, sender: RTCRtpSender): boolean {
  const transceiver = transceiverOf(pc, sender);
  if (transceiver) {
    const current = transceiver.currentDirection;
    return current === "sendrecv" || current === "sendonly";
  }
  try {
    return (sender.getParameters().codecs?.length ?? 0) > 0;
  } catch {
    return false;
  }
}

export class MeshSeal {
  private readonly e2ee: FrameE2ee;
  private readonly onError: (err: unknown) => void;
  /** Senders that carry the sealing transform. */
  private readonly sealed = new WeakMap<RTCRtpSender, Sealed>();
  /** Senders that must never carry a track: no transform, or a codec it can't seal. */
  private readonly refused = new WeakSet<RTCRtpSender>();
  /** Receivers that carry the opening transform. */
  private readonly opened = new WeakSet<RTCRtpReceiver>();
  /** Receivers it couldn't be put on: never played. */
  private readonly shut = new WeakSet<RTCRtpReceiver>();
  /** Encrypted, on an engine that couldn't leave the audio level header out by itself. */
  private stripLevels = false;

  constructor(e2ee: FrameE2ee, onError: (err: unknown) => void) {
    this.e2ee = e2ee;
    this.onError = onError;
  }

  /** What each peer connection must be made with, beside its ICE servers. */
  get peerConfig(): Partial<RTCConfiguration> {
    return this.e2ee.peerConfig;
  }

  /**
   * Puts the sealing transform on `sender`, once, before the offer that
   * carries it. False when it can't be (now or before): the sender must then
   * carry no track.
   */
  seal(
    pc: RTCPeerConnection,
    sender: RTCRtpSender,
    media: Media,
    transceiver: RTCRtpTransceiver | undefined = transceiverOf(pc, sender),
  ): boolean {
    if (this.refused.has(sender)) return false;
    if (this.sealed.has(sender)) return true;
    let pinned = false;
    let attached = false;
    try {
      if (transceiver) pinned = preferE2eeCodecs(transceiver, media);
      if (media === "audio" && !(transceiver && hideAudioLevels(transceiver))) {
        // No control over the extensions: every description from now on drops them.
        this.stripLevels = true;
      }
      attached = this.e2ee.attachSender(sender, media, pinned);
    } catch {
      attached = false;
    }
    if (attached) {
      this.sealed.set(sender, { media, pinned });
      return true;
    }
    this.refused.add(sender);
    this.onError(
      new E2eeRefusedError("encryption could not be put on the track"),
    );
    return false;
  }

  /** `seal` for one connection's camera sender (`syncVideoSender`). */
  videoSealer(pc: RTCPeerConnection): (sender: RTCRtpSender) => boolean {
    return (sender) => this.seal(pc, sender, "video");
  }

  /**
   * Puts the opening transform on the receiver of a track that arrived, once.
   * False when it can't be: the track must not be played.
   */
  open(ev: RTCTrackEvent, peerId: string): boolean {
    const receiver = ev.receiver;
    if (!receiver || this.shut.has(receiver)) return false;
    if (this.opened.has(receiver)) return true;
    const media = ev.track?.kind === "video" ? "video" : "audio";
    let attached = false;
    try {
      attached = this.e2ee.attachReceiver(receiver, peerId, media);
    } catch {
      attached = false;
    }
    if (attached) {
      this.opened.add(receiver);
      return true;
    }
    this.shut.add(receiver);
    this.onError(
      new E2eeRefusedError("encryption could not be put on a track"),
    );
    return false;
  }

  /**
   * Once an offer and its answer are both set: takes the track off any sender
   * whose agreed codec the frame crypto can't seal, since every frame of it
   * would be dropped, and says so rather than send silence.
   */
  async checkAgreed(pc: RTCPeerConnection): Promise<void> {
    if (pc.signalingState !== "stable") return;
    for (const sender of pc.getSenders()) {
      const sealed = this.sealed.get(sender);
      if (!sealed || !sender.track || this.refused.has(sender)) continue;
      if (!agreedToSend(pc, sender)) continue;
      if (sealsWhatWasAgreed(sender, sealed.media, sealed.pinned)) continue;
      this.refused.add(sender);
      await emptyQuietly(sender);
      this.onError(
        new E2eeRefusedError(
          "the other browser agreed a codec encryption can't seal",
        ),
      );
    }
  }

  /**
   * Sets an offer or an answer, without the audio level header on the audio
   * sent where the engine couldn't leave it out itself (as `RecordSfu` does).
   * An engine that refuses the edit takes its own description.
   */
  async setLocal(
    pc: RTCPeerConnection,
    desc: RTCSessionDescriptionInit,
  ): Promise<void> {
    if (this.stripLevels && desc.sdp && desc.type !== "rollback") {
      try {
        await pc.setLocalDescription({
          type: desc.type,
          sdp: withoutAudioLevels(desc.sdp),
        });
        return;
      } catch {
        // Refused: the level header goes out as before (docs/record-sfu.md).
      }
    }
    await pc.setLocalDescription(desc);
  }
}

/** A seal for the mesh when it has encryption, else `null`. */
export function meshSeal(
  e2ee: FrameE2ee | undefined,
  onError: (err: unknown) => void,
): MeshSeal | null {
  return e2ee ? new MeshSeal(e2ee, onError) : null;
}

/**
 * True when `sender` may carry a track: no encryption, or it is sealed. One
 * encryption refuses has its track taken off, so nothing of it is sent.
 */
export async function carry(
  seal: MeshSeal | null,
  pc: RTCPeerConnection,
  sender: RTCRtpSender,
  media: Media,
): Promise<boolean> {
  if (!seal || seal.seal(pc, sender, media)) return true;
  if (sender.track) await emptyQuietly(sender);
  return false;
}

/** True when an arriving track may play: no encryption, or it is opened. */
export function opens(
  seal: MeshSeal | null,
  ev: RTCTrackEvent,
  peerId: string,
): boolean {
  return !seal || seal.open(ev, peerId);
}

/** Sets a local description, through the seal when there is one. */
export function setLocal(
  seal: MeshSeal | null,
  pc: RTCPeerConnection,
  desc: RTCSessionDescriptionInit,
): Promise<void> {
  return seal ? seal.setLocal(pc, desc) : pc.setLocalDescription(desc);
}

/** Takes a refused sender's track off, so nothing of it is ever sent. */
async function emptyQuietly(sender: RTCRtpSender): Promise<void> {
  try {
    await sender.replaceTrack(null);
  } catch {
    // A closed connection sends nothing anyway.
  }
}
