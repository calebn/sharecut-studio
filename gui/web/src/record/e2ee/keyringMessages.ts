import type { LiveMedia } from "./frameCrypto";
import type { EncodedFrameLike, LiveKeyring } from "./liveKeyring";

/**
 * What the page tells the keyring, and what each frame transform is for. The
 * same handling runs in the encryption worker and, on engines without
 * `RTCRtpScriptTransform`, on the page.
 */

export type KeyMessage =
  | { type: "roomKey"; epoch: number; roomKey: Uint8Array }
  | { type: "sendEpoch"; epoch: number }
  | { type: "drop"; epoch: number }
  | { type: "sending"; sending: boolean }
  | { type: "clear" };

export type TransformOptions =
  | { role: "send"; media: LiveMedia; codecHint?: string }
  | { role: "receive"; media: LiveMedia; peerId: string };

/** Applies one message; anything malformed is ignored. */
export async function applyKeyMessage(
  ring: LiveKeyring,
  msg: unknown,
): Promise<void> {
  if (!isRecord(msg)) return;
  switch (msg.type) {
    case "roomKey":
      if (typeof msg.epoch === "number" && msg.roomKey instanceof Uint8Array) {
        try {
          await ring.addRoomKey(msg.epoch, msg.roomKey);
        } finally {
          msg.roomKey.fill(0); // the ring keeps its own copy
        }
      }
      return;
    case "sendEpoch":
      if (typeof msg.epoch === "number") ring.setSendEpoch(msg.epoch);
      return;
    case "drop":
      if (typeof msg.epoch === "number") ring.dropEpoch(msg.epoch);
      return;
    case "sending":
      if (typeof msg.sending === "boolean") ring.setSending(msg.sending);
      return;
    case "clear":
      ring.clear();
      return;
  }
}

/** The transform's options, checked; `null` when they make no sense. */
export function parseTransformOptions(raw: unknown): TransformOptions | null {
  if (!isRecord(raw)) return null;
  const media = raw.media;
  if (media !== "audio" && media !== "video") return null;
  if (raw.role === "send") {
    const hint = typeof raw.codecHint === "string" ? raw.codecHint : undefined;
    return { role: "send", media, codecHint: hint };
  }
  if (raw.role === "receive" && typeof raw.peerId === "string") {
    return { role: "receive", media, peerId: raw.peerId };
  }
  return null;
}

/**
 * Pipes encoded frames through the keyring: each is sealed or opened in place
 * and passed on, or dropped when it can't be. Options that make no sense pass
 * nothing at all.
 */
export function pipeFrames(
  ring: LiveKeyring,
  readable: ReadableStream<EncodedFrameLike>,
  writable: WritableStream<EncodedFrameLike>,
  options: TransformOptions | null,
): Promise<void> {
  const step = (frame: EncodedFrameLike): Promise<boolean> => {
    if (options === null) return Promise.resolve(false);
    return options.role === "send"
      ? ring.seal(frame, options.media, options.codecHint)
      : ring.open(frame, options.peerId, options.media);
  };
  return readable
    .pipeThrough(
      new TransformStream<EncodedFrameLike, EncodedFrameLike>({
        async transform(frame, controller) {
          try {
            if (await step(frame)) controller.enqueue(frame);
          } catch {
            // A frame that throws is dropped; the stream goes on.
          }
        },
      }),
    )
    .pipeTo(writable)
    .catch(() => undefined);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}
