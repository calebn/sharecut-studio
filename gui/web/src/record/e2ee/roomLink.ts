import { fromB64u, LINK_SECRET_BYTES, toB64u } from "./roomKeyWrap";

/**
 * The invite link's part for end-to-end encryption (#6557): the fingerprint of
 * the host's signing key and the link secret, in the fragment, which browsers
 * never send to a server, so neither the app's relay nor the media server sees
 * them. `e2ee=<fingerprint>.<secret>`, both base64url; other fragment parts are
 * kept as they are.
 */

export type RoomLinkKeys = {
  readonly hostFingerprint: string;
  readonly linkSecret: Uint8Array;
};

const PART = "e2ee";
/** A SHA-256 digest in base64url, unpadded. */
const FINGERPRINT = /^[A-Za-z0-9_-]{43}$/;

/** The link with the keys in its fragment, replacing any earlier ones. */
export function withRoomLinkKeys(url: string, keys: RoomLinkKeys): string {
  if (!FINGERPRINT.test(keys.hostFingerprint)) {
    throw new RangeError("not a host fingerprint");
  }
  if (keys.linkSecret.byteLength !== LINK_SECRET_BYTES) {
    throw new RangeError("a link secret is 32 bytes");
  }
  const hashAt = url.indexOf("#");
  const base = hashAt < 0 ? url : url.slice(0, hashAt);
  const others = hashAt < 0 ? [] : fragmentParts(url.slice(hashAt + 1));
  const kept = others.filter((part) => !part.startsWith(`${PART}=`));
  const value = `${keys.hostFingerprint}.${toB64u(keys.linkSecret)}`;
  return `${base}#${[...kept, `${PART}=${value}`].join("&")}`;
}

/** The keys in a page's fragment (`location.hash`), or null when there are none or they're malformed. */
export function readRoomLinkKeys(hash: string): RoomLinkKeys | null {
  const parts = fragmentParts(hash.replace(/^#/, "")).filter((p) =>
    p.startsWith(`${PART}=`),
  );
  // None, or more than one to choose between. Nothing is percent-decoded: a
  // link whose fragment was encoded reads as having no keys.
  if (parts.length !== 1) return null;
  const part = parts[0] as string;
  const [fingerprint, secret, extra] = part.slice(PART.length + 1).split(".");
  if (extra !== undefined || !fingerprint || !secret) return null;
  if (!FINGERPRINT.test(fingerprint)) return null;
  let linkSecret: Uint8Array;
  try {
    linkSecret = fromB64u(secret);
  } catch {
    return null;
  }
  if (linkSecret.byteLength !== LINK_SECRET_BYTES) return null;
  return { hostFingerprint: fingerprint, linkSecret };
}

function fragmentParts(fragment: string): string[] {
  return fragment.split("&").filter((part) => part !== "");
}
