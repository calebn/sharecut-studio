/**
 * Makes a run depend on its commands alone. The inbox waits on three things that
 * finish when the machine pleases: WebCrypto and Blob reads, which run on
 * threads, and IndexedDB, which fake-indexeddb steps with `setImmediate`. Here
 * all of them are delivered in the order they were asked for, from one queue,
 * and random bytes come from a counter. So a seed replays the same way on any
 * machine under any load.
 */

import { sha256 } from "@noble/hashes/sha2.js";

const SUBTLE = [
  "decrypt",
  "deriveBits",
  "deriveKey",
  "digest",
  "encrypt",
  "exportKey",
  "generateKey",
  "importKey",
  "sign",
  "verify",
] as const;

function createQueue() {
  let real: typeof setImmediate;
  let waiting: (() => void)[] = [];
  const tasks: (() => unknown)[] = [];
  const undo: (() => void)[] = [];
  let pumping = false;
  let draws = 0;

  /** One task at a time, and its microtasks done before the next. */
  const pump = async (): Promise<void> => {
    const task = tasks.shift();
    if (!task) {
      pumping = false;
      for (const wake of waiting.splice(0)) wake();
      return;
    }
    await task();
    real(() => void pump());
  };

  const push = (task: () => unknown): void => {
    tasks.push(task);
    if (pumping) return;
    pumping = true;
    real(() => void pump());
  };

  /** Holds the place in the queue until the real work is done. */
  const inTurn = <T>(work: Promise<T>): Promise<T> =>
    new Promise<T>((resolve, reject) => {
      const settled = work.then(
        (value) => () => resolve(value),
        (error: unknown) => () => reject(error),
      );
      push(async () => (await settled)());
    });

  const replace = (target: object, name: string, value: unknown): void => {
    const own = Object.getOwnPropertyDescriptor(target, name);
    Object.defineProperty(target, name, {
      configurable: true,
      writable: true,
      value,
    });
    undo.push(() => {
      if (own) Object.defineProperty(target, name, own);
      else delete (target as Record<string, unknown>)[name];
    });
  };

  const queued = (target: object, name: string): void => {
    const run = (target as Record<string, (...a: unknown[]) => unknown>)[name];
    replace(target, name, function (this: unknown, ...args: unknown[]) {
      return inTurn(run?.apply(this, args) as Promise<unknown>);
    });
  };

  const turn = (): Promise<void> => new Promise((resolve) => push(resolve));

  return {
    install(): void {
      real = globalThis.setImmediate;
      replace(globalThis, "setImmediate", (run: () => void) => push(run));
      for (const name of SUBTLE) queued(crypto.subtle, name);
      queued(Blob.prototype, "arrayBuffer");
      replace(
        crypto,
        "getRandomValues",
        <T extends ArrayBufferView>(out: T) => {
          const bytes = new Uint8Array(
            out.buffer,
            out.byteOffset,
            out.byteLength,
          );
          for (let at = 0; at < bytes.length; at += 32) {
            draws += 1;
            const block = sha256(new TextEncoder().encode(`draw ${draws}`));
            bytes.set(block.subarray(0, bytes.length - at), at);
          }
          return out;
        },
      );
    },
    restore(): void {
      waiting = [];
      for (const put of undo.splice(0).reverse()) put();
    },
    /** Each run draws the same bytes, whatever ran before it. */
    reseed(): void {
      draws = 0;
    },
    installed: (): boolean => undo.length > 0,
    /** Resolves after everything queued before it. */
    turn,
    /** Resolves once nothing is queued: only held work is left. */
    async quiet(): Promise<void> {
      await turn();
      await new Promise<void>((resolve) => waiting.push(resolve));
    },
  };
}

/** A test file has one global scope, and so one queue. */
export const queue = createQueue();
