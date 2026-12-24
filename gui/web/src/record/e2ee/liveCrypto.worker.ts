/**
 * The live room's encryption worker (#6557): each `RTCRtpScriptTransform` the
 * page sets on a sender or receiver lands here, and the page sends the room
 * keys by message. The keys stay in this worker once posted.
 */
import {
  applyKeyMessage,
  parseTransformOptions,
  pipeFrames,
} from "./keyringMessages";
import { type EncodedFrameLike, LiveKeyring } from "./liveKeyring";

export type WorkerTransformEvent = {
  transformer: {
    readable: ReadableStream<EncodedFrameLike>;
    writable: WritableStream<EncodedFrameLike>;
    options: unknown;
  };
};

/** The worker's handlers, apart from the global scope so they can be tested. */
export function createLiveCryptoWorker() {
  let ring: LiveKeyring | null = null;
  let queue: Promise<void> = Promise.resolve();
  return {
    onmessage(data: unknown): Promise<void> {
      const msg = data as { type?: unknown; localId?: unknown } | null;
      if (msg?.type === "init") {
        // Once only: transforms already set up stay tied to this ring.
        if (!ring && typeof msg.localId === "string") {
          ring = new LiveKeyring(msg.localId);
        }
        return queue;
      }
      const held = ring;
      if (!held) return queue;
      // One message at a time, so a send switch never runs before its key is added.
      queue = queue
        .then(() => applyKeyMessage(held, msg))
        .catch(() => undefined);
      return queue;
    },
    onrtctransform(ev: WorkerTransformEvent): Promise<void> {
      const { readable, writable, options } = ev.transformer;
      if (!ring) return readable.cancel().catch(() => undefined);
      return pipeFrames(
        ring,
        readable,
        writable,
        parseTransformOptions(options),
      );
    },
  };
}

type Scope = {
  onmessage: ((event: MessageEvent) => void) | null;
  onrtctransform: ((event: WorkerTransformEvent) => void) | null;
};

if (
  typeof (globalThis as { WorkerGlobalScope?: unknown }).WorkerGlobalScope !==
  "undefined"
) {
  const scope = globalThis as unknown as Scope;
  const worker = createLiveCryptoWorker();
  scope.onmessage = (ev) => {
    void worker.onmessage(ev.data);
  };
  scope.onrtctransform = (ev) => {
    void worker.onrtctransform(ev);
  };
}
