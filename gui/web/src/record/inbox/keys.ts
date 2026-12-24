import { hkdf } from "@noble/hashes/hkdf.js";
import { hmac } from "@noble/hashes/hmac.js";
import { sha256 } from "@noble/hashes/sha2.js";
import {
  ascii,
  concatBytes,
  fixedBytes,
  InboxFormatError,
  isSessionId,
  LABELS,
  type PinnedLinkFragment,
  suiteOfPublicKey,
  u8,
  u32,
  XWING_PK_LEN,
} from "./wire";

function derive(secret: Uint8Array, info: Uint8Array): Uint8Array {
  return hkdf(sha256, secret, undefined, info, 32);
}

function mac(key: Uint8Array, ...chunks: Uint8Array[]): Uint8Array {
  return hmac(sha256, key, concatBytes(...chunks));
}

function subkey(linkSecret: Uint8Array, label: string): Uint8Array {
  return derive(fixedBytes(linkSecret, 32, "link_secret"), ascii(label));
}

export function constantTimeEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let difference = 0;
  for (let i = 0; i < a.length; i += 1) difference |= (a[i] ?? 0) ^ (b[i] ?? 0);
  return difference === 0;
}

export function keyId(publicKey: Uint8Array): Uint8Array {
  suiteOfPublicKey(publicKey);
  return sha256(publicKey).slice(0, 8);
}

/** What a broker answers for a suite 2 link: `inbox_pk || recovery_pk`. */
export const PUBLIC_KEYS_LEN = 2 * XWING_PK_LEN;

/**
 * The suite 2 keys an untrusted source returned, refused unless each hashes
 * to the pin the link carries.
 */
export function checkedPublicKeys(
  fragment: PinnedLinkFragment,
  raw: Uint8Array,
): { inboxPk: Uint8Array; recoveryPk: Uint8Array } {
  if (!(raw instanceof Uint8Array) || raw.length !== PUBLIC_KEYS_LEN) {
    throw new InboxFormatError(
      "inbox_bad_keys",
      "public keys must be 2432 bytes",
    );
  }
  const inboxPk = raw.slice(0, XWING_PK_LEN);
  const recoveryPk = raw.slice(XWING_PK_LEN);
  if (
    !constantTimeEqual(sha256(inboxPk), fragment.inboxPkSha256) ||
    !constantTimeEqual(sha256(recoveryPk), fragment.recoveryPkSha256)
  ) {
    throw new InboxFormatError(
      "inbox_key_pin_mismatch",
      "public keys do not match the link",
    );
  }
  return { inboxPk, recoveryPk };
}

export function headerHash(header: Uint8Array): Uint8Array {
  return sha256(header);
}

export function wrapInfo(headerCore: Uint8Array): Uint8Array {
  return concatBytes(ascii(LABELS.WRAP_INFO_PREFIX), sha256(headerCore));
}

export function capTokenFor(linkSecret: Uint8Array): Uint8Array {
  return subkey(linkSecret, LABELS.LABEL_CAP_TOKEN);
}

export function takeRefFor(
  linkSecret: Uint8Array,
  sessionId: string,
  takeIndex: number,
): Uint8Array {
  if (
    !isSessionId(sessionId) ||
    !Number.isInteger(takeIndex) ||
    takeIndex < 0
  ) {
    throw new InboxFormatError("inbox_bad_field", "invalid session or take");
  }
  const session = ascii(sessionId);
  return mac(
    subkey(linkSecret, LABELS.LABEL_TAKE_REF),
    u8(session.length),
    session,
    u32(takeIndex),
  ).slice(0, 16);
}

export function envelopeIdFor(
  linkSecret: Uint8Array,
  takeRef: Uint8Array,
  segmentIndex: number,
  fileSha256: Uint8Array,
): Uint8Array {
  return mac(
    subkey(linkSecret, LABELS.LABEL_ENVELOPE_ID),
    fixedBytes(takeRef, 16, "take_ref"),
    u32(segmentIndex),
    fixedBytes(fileSha256, 32, "file_sha256"),
  ).slice(0, 16);
}

export function savedMacFor(
  linkSecret: Uint8Array,
  envelopeId: Uint8Array,
  fileSha256: Uint8Array,
): Uint8Array {
  return mac(
    subkey(linkSecret, LABELS.LABEL_SAVED),
    ascii("saved"),
    fixedBytes(envelopeId, 16, "envelope_id"),
    fixedBytes(fileSha256, 32, "file_sha256"),
  );
}

export function savedCommitFor(
  linkSecret: Uint8Array,
  envelopeId: Uint8Array,
  fileSha256: Uint8Array,
): Uint8Array {
  return sha256(savedMacFor(linkSecret, envelopeId, fileSha256));
}

export function originMac(
  linkSecret: Uint8Array,
  hashOfHeader: Uint8Array,
  manifestBody: Uint8Array,
): Uint8Array {
  return mac(
    subkey(linkSecret, LABELS.LABEL_ORIGIN),
    hashOfHeader,
    manifestBody,
  );
}

export function bodyKey(
  ck: Uint8Array,
  hashOfHeader: Uint8Array,
  partSha256: Uint8Array[],
): Uint8Array {
  return derive(
    fixedBytes(ck, 32, "ck"),
    concatBytes(
      ascii(LABELS.LABEL_BODY),
      hashOfHeader,
      sha256(concatBytes(...partSha256)),
    ),
  );
}

export function manifestSalt(
  ck: Uint8Array,
  hashOfHeader: Uint8Array,
  manifest: Uint8Array,
): Uint8Array {
  const key = derive(
    fixedBytes(ck, 32, "ck"),
    ascii(LABELS.LABEL_MANIFEST_SALT),
  );
  return mac(key, hashOfHeader, manifest);
}

export function manifestKey(
  ck: Uint8Array,
  hashOfHeader: Uint8Array,
  salt: Uint8Array,
): Uint8Array {
  return derive(
    fixedBytes(ck, 32, "ck"),
    concatBytes(ascii(LABELS.LABEL_MANIFEST), hashOfHeader, salt),
  );
}
