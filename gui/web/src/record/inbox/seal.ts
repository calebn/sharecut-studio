import { wrapContentKey } from "./hpke";
import {
  bodyKey,
  constantTimeEqual,
  headerHash,
  keyId,
  manifestKey,
  manifestSalt,
  wrapInfo,
} from "./keys";
import {
  concatBytes,
  encodeHeader,
  encodeHeaderCore,
  InboxFormatError,
  type InboxHeader,
  manifestNonce,
  partBounds,
  partCount,
  partNonce,
  SUITE_1,
  suiteOfPublicKey,
  wrapLen,
} from "./wire";

declare const sealed: unique symbol;
/** Ciphertext. Only this type may be handed to a broker `put`. */
export type Sealed = Uint8Array<ArrayBuffer> & { readonly [sealed]: true };

/** The bytes being sealed are not the bytes that were hashed. */
export class SourceChangedError extends Error {
  readonly code = "source_changed";

  constructor() {
    super("the recording changed after it was hashed");
    this.name = "SourceChangedError";
  }
}

export type HeaderFields = Omit<
  InboxHeader,
  "suiteId" | "inboxKeyId" | "recoveryKeyId" | "wrapInbox" | "wrapRecovery"
> & { inboxPk: Uint8Array; recoveryPk: Uint8Array };

/**
 * The suite is the keys': X25519 keys make a suite 1 header, X-Wing keys a
 * suite 2 one, and a mixed pair is refused. A suite 2 link stores only X-Wing
 * keys, so it can never make a suite 1 envelope.
 */
export async function makeHeader(
  fields: HeaderFields & { ck: Uint8Array },
): Promise<InboxHeader> {
  const { ck, inboxPk, recoveryPk, ...rest } = fields;
  const suite = suiteOfPublicKey(inboxPk);
  if (suiteOfPublicKey(recoveryPk) !== suite) {
    throw new InboxFormatError(
      "inbox_unknown_suite",
      "the two keys are of different suites",
    );
  }
  const blank = new Uint8Array(wrapLen(suite));
  const draft: InboxHeader = {
    ...(suite === SUITE_1 ? {} : { suiteId: suite }),
    ...rest,
    inboxKeyId: keyId(inboxPk),
    recoveryKeyId: keyId(recoveryPk),
    wrapInbox: blank,
    wrapRecovery: blank,
  };
  const info = wrapInfo(encodeHeaderCore(draft));
  return {
    ...draft,
    wrapInbox: await wrapContentKey(inboxPk, info, ck),
    wrapRecovery: await wrapContentKey(recoveryPk, info, ck),
  };
}

async function gcm(
  key: Uint8Array,
  nonce: Uint8Array<ArrayBuffer>,
  aad: Uint8Array,
  data: Uint8Array<ArrayBuffer>,
): Promise<Uint8Array<ArrayBuffer>> {
  const imported = await crypto.subtle.importKey(
    "raw",
    concatBytes(key),
    "AES-GCM",
    false,
    ["encrypt"],
  );
  const out = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv: nonce, additionalData: concatBytes(aad) },
    imported,
    data,
  );
  return new Uint8Array(out);
}

export async function sealPart(
  ck: Uint8Array,
  header: InboxHeader,
  seq: number,
  plaintext: Uint8Array,
  partSha256: Uint8Array[],
): Promise<Sealed> {
  const [start, end] = partBounds(header.wavByteLength, seq);
  const own = concatBytes(plaintext);
  const expected = partSha256[seq];
  const actual = new Uint8Array(await crypto.subtle.digest("SHA-256", own));
  if (
    partSha256.length !== partCount(header.wavByteLength) ||
    own.length !== end - start ||
    !expected ||
    !constantTimeEqual(actual, expected)
  ) {
    throw new SourceChangedError();
  }
  const hash = headerHash(encodeHeader(header));
  const last = seq === partCount(header.wavByteLength) - 1;
  return (await gcm(
    bodyKey(ck, hash, partSha256),
    partNonce(seq, last),
    hash,
    own,
  )) as Sealed;
}

/** `salt || AES-256-GCM(manifest bytes including the origin MAC)`. */
export async function sealManifest(
  ck: Uint8Array,
  header: InboxHeader,
  manifest: Uint8Array,
): Promise<Sealed> {
  const hash = headerHash(encodeHeader(header));
  const salt = manifestSalt(ck, hash, manifest);
  const body = await gcm(
    manifestKey(ck, hash, salt),
    manifestNonce(),
    hash,
    concatBytes(manifest),
  );
  return concatBytes(salt, body) as Sealed;
}
