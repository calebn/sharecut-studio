/** Hashes off the main thread. */

import type { Digest, DigestRequest, DigestResponse } from "./digest.worker";

export type DigestWav = (blob: Blob) => Promise<Digest>;

export type DigestWorker = {
  postMessage(message: DigestRequest): void;
  terminate(): void;
  onmessage: ((event: MessageEvent<DigestResponse>) => void) | null;
  onerror: ((event: Event) => void) | null;
};

function spawnDigestWorker(): DigestWorker {
  return new Worker(new URL("./digest.worker.ts", import.meta.url), {
    type: "module",
  }) as DigestWorker;
}

type Pending = {
  resolve: (digest: Digest) => void;
  reject: (error: Error) => void;
};

export function createDigestClient(
  spawn: () => DigestWorker = spawnDigestWorker,
): DigestWav {
  let worker: DigestWorker | null = null;
  let nextId = 0;
  const pending = new Map<number, Pending>();

  const fail = (error: Error): void => {
    worker?.terminate();
    worker = null;
    for (const waiting of pending.values()) waiting.reject(error);
    pending.clear();
  };

  const start = (): DigestWorker => {
    const started = spawn();
    started.onmessage = ({ data }) => {
      const waiting = pending.get(data.id);
      if (!waiting) return;
      pending.delete(data.id);
      if ("digest" in data) waiting.resolve(data.digest);
      else waiting.reject(new Error(data.error));
    };
    started.onerror = () => fail(new Error("the hashing worker failed"));
    return started;
  };

  return (blob) =>
    new Promise<Digest>((resolve, reject) => {
      worker ??= start();
      nextId += 1;
      pending.set(nextId, { resolve, reject });
      worker.postMessage({ id: nextId, blob });
    });
}
