import { KEEPER_JOURNAL_SUFFIX } from "./opfsPath";

const KEEPER_JOURNAL_MAGIC = "SCJRNL01";
export const KEEPER_JOURNAL_HEADER_BYTES = 48;

const MAGIC_BYTES = new TextEncoder().encode(KEEPER_JOURNAL_MAGIC);
const DIGEST_BYTES = 32;
const DIGEST_OFFSET = 16;

export type KeeperDigest = (bytes: Uint8Array) => Promise<Uint8Array>;

export function journalPath(path: string): string {
  return `${path}${KEEPER_JOURNAL_SUFFIX}`;
}

export async function keeperDigest(bytes: Uint8Array): Promise<Uint8Array> {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  return new Uint8Array(await crypto.subtle.digest("SHA-256", copy));
}

export async function encodeJournal(
  payload: Uint8Array,
  digest: KeeperDigest,
): Promise<Uint8Array> {
  const out = new Uint8Array(KEEPER_JOURNAL_HEADER_BYTES + payload.byteLength);
  out.set(MAGIC_BYTES, 0);
  new DataView(out.buffer).setBigUint64(8, BigInt(payload.byteLength), true);
  out.set((await digest(payload)).subarray(0, DIGEST_BYTES), DIGEST_OFFSET);
  out.set(payload, KEEPER_JOURNAL_HEADER_BYTES);
  return out;
}

export async function decodeJournal(
  bytes: Uint8Array,
  digest: KeeperDigest,
): Promise<Uint8Array | null> {
  if (bytes.byteLength < KEEPER_JOURNAL_HEADER_BYTES) {
    return null;
  }
  for (let i = 0; i < MAGIC_BYTES.length; i += 1) {
    if (bytes[i] !== MAGIC_BYTES[i]) {
      return null;
    }
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const length = Number(view.getBigUint64(8, true));
  if (
    !Number.isSafeInteger(length) ||
    bytes.byteLength !== KEEPER_JOURNAL_HEADER_BYTES + length
  ) {
    return null;
  }
  const payload = bytes.subarray(KEEPER_JOURNAL_HEADER_BYTES);
  const hash = await digest(payload);
  for (let i = 0; i < DIGEST_BYTES; i += 1) {
    if (hash[i] !== bytes[DIGEST_OFFSET + i]) {
      return null;
    }
  }
  return payload;
}
