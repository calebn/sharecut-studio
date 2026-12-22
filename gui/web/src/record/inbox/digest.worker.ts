/** One pass over a WAV: the part digests and the whole-file digest together. */

import { sha256 } from "@noble/hashes/sha2.js";
import { PCM_PART_BYTES, WAV_HEADER_LEN } from "./wire";

export type Digest = {
  header: Uint8Array;
  byteLength: number;
  fileSha256: Uint8Array;
  partSha256: Uint8Array[];
};

export async function digestWav(blob: Blob): Promise<Digest> {
  const header = new Uint8Array(
    await blob.slice(0, WAV_HEADER_LEN).arrayBuffer(),
  );
  const file = sha256.create().update(header);
  const partSha256: Uint8Array[] = [];
  for (let at = WAV_HEADER_LEN; at < blob.size; at += PCM_PART_BYTES) {
    const slice = await blob.slice(at, at + PCM_PART_BYTES).arrayBuffer();
    file.update(new Uint8Array(slice));
    partSha256.push(
      new Uint8Array(await crypto.subtle.digest("SHA-256", slice)),
    );
  }
  return {
    header,
    byteLength: blob.size,
    fileSha256: file.digest(),
    partSha256,
  };
}

export type DigestRequest = { id: number; blob: Blob };
export type DigestResponse =
  | { id: number; digest: Digest }
  | { id: number; error: string };

type Scope = {
  onmessage: ((event: MessageEvent<DigestRequest>) => void) | null;
  postMessage(message: DigestResponse): void;
};

if (
  typeof (globalThis as { WorkerGlobalScope?: unknown }).WorkerGlobalScope !==
  "undefined"
) {
  const scope = globalThis as unknown as Scope;
  scope.onmessage = ({ data: { id, blob } }) => {
    void digestWav(blob).then(
      (digest) => scope.postMessage({ id, digest }),
      (error: unknown) => scope.postMessage({ id, error: String(error) }),
    );
  };
}
