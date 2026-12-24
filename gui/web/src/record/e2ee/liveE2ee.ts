import type { LiveMedia } from "./frameCrypto";
import {
  applyKeyMessage,
  type KeyMessage,
  pipeFrames,
  type TransformOptions,
} from "./keyringMessages";
import { type EncodedFrameLike, LiveKeyring } from "./liveKeyring";

/**
 * Puts end-to-end encryption on the media server connection's senders and
 * receivers (#6557, docs/record-sfu.md "Privacy"). Engines with
 * `RTCRtpScriptTransform` (Safari, Firefox, current Chromium) transform frames
 * in a worker; older Chromium uses `createEncodedStreams`, which needs the
 * connection made with `encodedInsertableStreams` and transforms on the page.
 * An engine with neither can't take part: `mode` is `"none"` and nothing is
 * attached, so the caller keeps such a browser off the encrypted room.
 *
 * Senders prefer VP8 and Opus alone (and so no audio RED), the only codecs the
 * frame crypto can seal; a frame of any other codec is dropped, never sent in
 * the clear.
 */

export type E2eeMode = "script" | "legacy" | "none";

type ScriptTransformCtor = new (
  worker: Worker,
  options: TransformOptions,
) => unknown;

type EncodedStreams = {
  readable: ReadableStream<EncodedFrameLike>;
  writable: WritableStream<EncodedFrameLike>;
};

type WithEncodedStreams = {
  createEncodedStreams?: () => EncodedStreams;
  transform?: unknown;
};

export type LiveE2eeDeps = {
  /** Test seam: the engine's `RTCRtpScriptTransform`, or none. */
  scriptTransform?: ScriptTransformCtor | null;
  /** Test seam: whether senders have `createEncodedStreams`. */
  encodedStreams?: boolean;
  /** Test seam: the worker the script transforms run in. */
  spawnWorker?: () => Worker;
  /** Test seam: whether senders and receivers take a `transform`. */
  transformProperty?: boolean;
};

/** Which way this engine can transform encoded frames. */
export function detectE2eeMode(deps: LiveE2eeDeps = {}): E2eeMode {
  const script =
    deps.scriptTransform !== undefined
      ? deps.scriptTransform
      : ((globalThis as { RTCRtpScriptTransform?: ScriptTransformCtor })
          .RTCRtpScriptTransform ?? null);
  // A constructor alone isn't enough: without the `transform` property, setting
  // one would only add a plain field and frames would go out in the clear.
  const takesTransform =
    deps.transformProperty ??
    (typeof RTCRtpSender !== "undefined" &&
      typeof RTCRtpReceiver !== "undefined" &&
      "transform" in RTCRtpSender.prototype &&
      "transform" in RTCRtpReceiver.prototype);
  if (script && takesTransform) return "script";
  const streams =
    deps.encodedStreams ??
    (typeof RTCRtpSender !== "undefined" &&
      typeof (RTCRtpSender.prototype as WithEncodedStreams)
        .createEncodedStreams === "function");
  return streams ? "legacy" : "none";
}

function spawnLiveCryptoWorker(): Worker {
  return new Worker(new URL("./liveCrypto.worker.ts", import.meta.url), {
    type: "module",
  });
}

const PREFERRED: Record<LiveMedia, string> = {
  audio: "audio/opus",
  video: "video/vp8",
};
/** Codecs that carry no frames of their own (retransmission, error correction). */
const PACKET_ONLY = new Set([
  "video/rtx",
  "video/red",
  "video/ulpfec",
  "video/flexfec-03",
]);

/**
 * Narrows a sending transceiver to the codec the frame crypto seals. True when
 * the engine took it, so frames that come without a MIME type are that codec.
 */
export function preferE2eeCodecs(
  transceiver: Pick<RTCRtpTransceiver, "setCodecPreferences">,
  media: LiveMedia,
  capabilities: RTCRtpCapabilities | null = typeof RTCRtpSender !== "undefined"
    ? RTCRtpSender.getCapabilities(media)
    : null,
): boolean {
  if (!capabilities || typeof transceiver.setCodecPreferences !== "function") {
    return false;
  }
  const want = PREFERRED[media];
  const codecs = capabilities.codecs.filter((c) => {
    const mime = c.mimeType.toLowerCase();
    return mime === want || PACKET_ONLY.has(mime);
  });
  if (!codecs.some((c) => c.mimeType.toLowerCase() === want)) return false;
  try {
    transceiver.setCodecPreferences(codecs);
    return true;
  } catch {
    return false;
  }
}

/** RTP header extensions that carry how loud the audio is, outside the encryption. */
const LEVEL_EXTENSIONS: ReadonlySet<string> = new Set([
  "urn:ietf:params:rtp-hdrext:ssrc-audio-level",
  "urn:ietf:params:rtp-hdrext:csrc-audio-level",
]);

type HeaderExtensionControl = {
  getHeaderExtensionsToNegotiate?: () => Array<{
    uri: string;
    direction: RTCRtpTransceiverDirection;
  }>;
  setHeaderExtensionsToNegotiate?: (
    extensions: Array<{ uri: string; direction: RTCRtpTransceiverDirection }>,
  ) => void;
};

/**
 * Keeps the speaking level of encrypted audio from the media server. The
 * level travels in an RTP header extension beside the frame, so encryption
 * doesn't cover it, and it would tell the server when each person speaks.
 * True when the engine let it be left out of the negotiation; engines without
 * header extension control still send it (docs/record-sfu.md).
 */
export function hideAudioLevels(transceiver: object): boolean {
  const control = transceiver as HeaderExtensionControl;
  if (
    typeof control.getHeaderExtensionsToNegotiate !== "function" ||
    typeof control.setHeaderExtensionsToNegotiate !== "function"
  ) {
    return false;
  }
  try {
    const extensions = control.getHeaderExtensionsToNegotiate();
    control.setHeaderExtensionsToNegotiate(
      extensions.map((ext) =>
        LEVEL_EXTENSIONS.has(ext.uri)
          ? { ...ext, direction: "stopped" as RTCRtpTransceiverDirection }
          : ext,
      ),
    );
    return true;
  } catch {
    return false;
  }
}

/**
 * A description without the audio level header extensions on the audio this
 * page sends, for an engine that has no control over which extensions it
 * negotiates: their `a=extmap` lines are taken out of each `m=audio` section
 * that sends (`sendonly` or `sendrecv`). Received audio sends no RTP, so its
 * sections are left as the server agreed them.
 */
export function withoutAudioLevels(sdp: string): string {
  const lines = sdp.split(/(?<=\n)/);
  const sections: string[][] = [[]];
  for (const line of lines) {
    if (line.startsWith("m=")) sections.push([]);
    sections[sections.length - 1]?.push(line);
  }
  return sections
    .map((section) => {
      const sends =
        section[0]?.startsWith("m=audio") &&
        section.some((line) => /^a=(?:sendonly|sendrecv)\s*$/.test(line));
      return sends ? section.filter((line) => !isLevelExtmap(line)) : section;
    })
    .flat()
    .join("");
}

function isLevelExtmap(line: string): boolean {
  const match = /^a=extmap:\d+(?:\/\w+)?\s+(\S+)/.exec(line);
  return Boolean(match?.[1] && LEVEL_EXTENSIONS.has(match[1]));
}

/**
 * What a connection needs of `LiveE2ee` to encrypt its frames: the media
 * server's (`RecordSfu`) and each browser-to-browser pair's (`RecordMesh`).
 */
export type FrameE2ee = {
  readonly peerConfig: Partial<RTCConfiguration>;
  attachSender(
    sender: RTCRtpSender,
    media: LiveMedia,
    codecPinned: boolean,
  ): boolean;
  attachReceiver(
    receiver: RTCRtpReceiver,
    peerId: string,
    media: LiveMedia,
  ): boolean;
};

/**
 * Whether the codec agreed for `sender` is the one the frame crypto seals. An
 * engine that doesn't say is trusted only if the codec was pinned beforehand.
 */
export function sealsWhatWasAgreed(
  sender: RTCRtpSender,
  media: LiveMedia,
  pinned: boolean,
): boolean {
  let mime: string | undefined;
  try {
    mime = sender.getParameters().codecs?.[0]?.mimeType;
  } catch {
    mime = undefined;
  }
  return mime ? mime.toLowerCase() === PREFERRED[media] : pinned;
}

export class LiveE2ee {
  readonly mode: E2eeMode;
  private readonly worker: Worker | null = null;
  private readonly ring: LiveKeyring | null = null;
  private readonly scriptTransform: ScriptTransformCtor | null;
  private disposed = false;
  /** Page-side messages run one at a time, as the worker's do. */
  private queue: Promise<void> = Promise.resolve();

  constructor(localId: string, deps: LiveE2eeDeps = {}) {
    this.mode = detectE2eeMode(deps);
    this.scriptTransform =
      this.mode === "script"
        ? (deps.scriptTransform ??
          (globalThis as { RTCRtpScriptTransform?: ScriptTransformCtor })
            .RTCRtpScriptTransform ??
          null)
        : null;
    if (this.mode === "script") {
      this.worker = (deps.spawnWorker ?? spawnLiveCryptoWorker)();
      this.worker.postMessage({ type: "init", localId });
    } else if (this.mode === "legacy") {
      this.ring = new LiveKeyring(localId);
    }
  }

  /** What the peer connection must be made with (older Chromium's encoded streams). */
  get peerConfig(): Partial<RTCConfiguration> {
    return this.mode === "legacy"
      ? ({ encodedInsertableStreams: true } as Partial<RTCConfiguration>)
      : {};
  }

  /** Seals what `sender` sends; false when this engine can't. */
  attachSender(
    sender: RTCRtpSender,
    media: LiveMedia,
    codecPinned = false,
  ): boolean {
    return this.attach(sender as unknown as WithEncodedStreams, {
      role: "send",
      media,
      codecHint: codecPinned ? PREFERRED[media] : undefined,
    });
  }

  /** Opens what `receiver` gets from `peerId`; false when this engine can't. */
  attachReceiver(
    receiver: RTCRtpReceiver,
    peerId: string,
    media: LiveMedia,
  ): boolean {
    return this.attach(receiver as unknown as WithEncodedStreams, {
      role: "receive",
      media,
      peerId,
    });
  }

  /** Adds the room key of `epoch` for reading. The bytes are copied; wipe yours after. */
  addRoomKey(epoch: number, roomKey: Uint8Array): Promise<void> {
    return this.send({
      type: "roomKey",
      epoch,
      roomKey: new Uint8Array(roomKey),
    });
  }

  setSendEpoch(epoch: number): Promise<void> {
    return this.send({ type: "sendEpoch", epoch });
  }

  dropEpoch(epoch: number): Promise<void> {
    return this.send({ type: "drop", epoch });
  }

  /** Pauses sealing without changing keys, as for a mute. */
  setSending(sending: boolean): Promise<void> {
    return this.send({ type: "sending", sending });
  }

  dispose(): void {
    if (this.disposed) return;
    void this.send({ type: "clear" });
    this.disposed = true;
    // The worker may end before it applies the clear; its memory goes either way.
    this.worker?.terminate();
  }

  private attach(
    target: WithEncodedStreams,
    options: TransformOptions,
  ): boolean {
    if (this.disposed) return false;
    try {
      if (this.mode === "script" && this.worker && this.scriptTransform) {
        const made = new this.scriptTransform(this.worker, options);
        target.transform = made;
        return target.transform === made;
      }
      if (this.mode === "legacy" && this.ring && target.createEncodedStreams) {
        const { readable, writable } = target.createEncodedStreams();
        void pipeFrames(this.ring, readable, writable, options);
        return true;
      }
    } catch {
      // A second `createEncodedStreams`, or a transform the engine refused.
    }
    return false;
  }

  /**
   * In script mode a message is posted and the promise settles at once: the
   * worker applies it in order but sends nothing back yet. On the page the
   * promise settles once it is applied, and rejects if it was refused.
   */
  private send(msg: KeyMessage): Promise<void> {
    if (this.disposed) return Promise.resolve();
    if (this.worker) {
      // The key's bytes move to the worker; none stay on the page.
      const transfer = msg.type === "roomKey" ? [msg.roomKey.buffer] : [];
      this.worker.postMessage(msg, transfer);
      return Promise.resolve();
    }
    const ring = this.ring;
    if (!ring) return Promise.resolve();
    const run = this.queue.then(() => applyKeyMessage(ring, msg));
    this.queue = run.catch(() => undefined);
    return run;
  }
}
