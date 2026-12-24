/**
 * Byte layouts of the guest inbox format, a port of
 * `guest_inbox_wire.py`. Contract: docs/guest-inbox.md.
 */

export const MAGIC = "SCIB";
export const FORMAT_VERSION = 1;
export const MANIFEST_VERSION = 1;
export const FRAGMENT_VERSION = 1;
export const FRAGMENT_VERSION_2 = 2;
export const SUITE_1 = 1;
export const SUITE_2 = 2;
export type SuiteId = typeof SUITE_1 | typeof SUITE_2;
export const HEADER_LEN = 276;
export const HEADER_CORE_LEN = 116;
export const WRAP_LEN = 80;
export const X25519_PK_LEN = 32;
/** An X-Wing public key, `pk_M(1184) || pk_X(32)`. */
export const XWING_PK_LEN = 1216;
/** An X-Wing ciphertext, `ct_M(1088) || ct_X(32)`: HPKE's `enc` in suite 2. */
export const XWING_ENC_LEN = 1120;
export const WRAP_LEN_2 = XWING_ENC_LEN + 32 + 16;
export const HEADER_LEN_2 = HEADER_CORE_LEN + 2 * WRAP_LEN_2;
export const TAG_LEN = 16;
export const SALT_LEN = 32;
export const WAV_HEADER_LEN = 44;
export const PCM_PART_BYTES = 2_880_000;
export const MAX_PARTS = 256;
export const MAX_WAV_BYTES = 512 * 1024 * 1024;
export const MAX_JOIN_OFFSET_MS = 86_400_000;
export const MAX_CLIPPING_CHARS = 4096;
export const MAX_CLIPPING_SPANS = 100;
export const MAX_SESSION_ID = 128;
export const MAX_PARTICIPANT_ID = 64;
export const MAX_INPUT_DEVICE = 64;
export const FRAGMENT_LEN = 113;
export const ROOM_TONE_TAKE_INDEX = 2_147_483_647;
export const ROOM_TONE_MAX_PCM_BYTES = 48_000 * 2 * 70;

const PREFIX = "sharecut/inbox/v1/";
export const LABELS = {
  LABEL_LINK_ROOT: `${PREFIX}link-root`,
  LABEL_LINK: `${PREFIX}link`,
  LABEL_TAKE_REF: `${PREFIX}take-ref`,
  LABEL_CAP_TOKEN: `${PREFIX}token`,
  LABEL_ENVELOPE_ID: `${PREFIX}envelope-id`,
  LABEL_ORIGIN: `${PREFIX}origin`,
  LABEL_SAVED: `${PREFIX}saved`,
  LABEL_BODY: `${PREFIX}body`,
  LABEL_MANIFEST_SALT: `${PREFIX}manifest-salt`,
  LABEL_MANIFEST: `${PREFIX}manifest`,
  LABEL_INBOX_KEM: `${PREFIX}kem/x25519`,
  LABEL_RECOVERY_KEM: `${PREFIX}recovery/x25519`,
  LABEL_INBOX_KEM_2: `${PREFIX}kem/xwing`,
  LABEL_RECOVERY_KEM_2: `${PREFIX}recovery/xwing`,
  WRAP_INFO_PREFIX: `${PREFIX}wrap`,
} as const;

export type InboxFormatCode =
  | "inbox_bad_field"
  | "inbox_bad_fragment"
  | "inbox_bad_header"
  | "inbox_bad_keys"
  | "inbox_key_pin_mismatch"
  | "inbox_bad_length"
  | "inbox_bad_manifest"
  | "inbox_bad_part"
  | "inbox_unknown_suite";

export class InboxFormatError extends Error {
  readonly code: InboxFormatCode;

  constructor(code: InboxFormatCode, message: string) {
    super(message);
    this.name = "InboxFormatError";
    this.code = code;
  }
}

function refuse(code: InboxFormatCode, message: string): InboxFormatError {
  return new InboxFormatError(code, message);
}

export function concatBytes(...chunks: Uint8Array[]): Uint8Array<ArrayBuffer> {
  const size = chunks.reduce((total, chunk) => total + chunk.length, 0);
  const out = new Uint8Array(size);
  let at = 0;
  for (const chunk of chunks) {
    out.set(chunk, at);
    at += chunk.length;
  }
  return out;
}

export function ascii(text: string): Uint8Array<ArrayBuffer> {
  return new TextEncoder().encode(text);
}

export function toHex(data: Uint8Array): string {
  return Array.from(data, (byte) => byte.toString(16).padStart(2, "0")).join(
    "",
  );
}

export function fromHex(text: string): Uint8Array<ArrayBuffer> {
  if (text.length % 2 !== 0 || !/^[0-9a-f]*$/.test(text)) {
    throw refuse("inbox_bad_field", "not lowercase hex");
  }
  const out = new Uint8Array(text.length / 2);
  for (let i = 0; i < out.length; i += 1) {
    out[i] = Number.parseInt(text.slice(2 * i, 2 * i + 2), 16);
  }
  return out;
}

export function fixedBytes(
  value: Uint8Array,
  size: number,
  name: string,
): Uint8Array {
  if (!(value instanceof Uint8Array) || value.length !== size) {
    throw refuse("inbox_bad_field", `${name} must be ${size} bytes`);
  }
  return value;
}

function int(value: number, width: number): Uint8Array<ArrayBuffer> {
  const out = new Uint8Array(width);
  let rest = value;
  for (let i = width - 1; i >= 0; i -= 1) {
    out[i] = rest % 256;
    rest = Math.floor(rest / 256);
  }
  return out;
}

export const u8 = (value: number) => int(value, 1);
export const u16 = (value: number) => int(value, 2);
export const u32 = (value: number) => int(value, 4);
export const u64 = (value: number) => int(value, 8);

function isU32(value: number): boolean {
  return Number.isInteger(value) && value >= 0 && value <= 0xffffffff;
}

function base64urlEncode(data: Uint8Array): string {
  let binary = "";
  for (const byte of data) binary += String.fromCharCode(byte);
  return btoa(binary)
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");
}

/** Version 1: suite 1, both X25519 public keys carried whole. */
export type LinkFragment = {
  linkSecret: Uint8Array;
  capabilityId: Uint8Array;
  inboxPk: Uint8Array;
  recoveryPk: Uint8Array;
};

/**
 * Version 2: suite 2. The X-Wing keys are too long for a link, so it pins the
 * SHA-256 of each and the broker hands over the keys (`checkedPublicKeys`).
 */
export type PinnedLinkFragment = {
  linkSecret: Uint8Array;
  capabilityId: Uint8Array;
  inboxPkSha256: Uint8Array;
  recoveryPkSha256: Uint8Array;
};

export function isPinned(
  fragment: LinkFragment | PinnedLinkFragment,
): fragment is PinnedLinkFragment {
  return "inboxPkSha256" in fragment;
}

export function encodeFragment(f: LinkFragment | PinnedLinkFragment): string {
  const [version, first, second, names] = isPinned(f)
    ? [
        FRAGMENT_VERSION_2,
        f.inboxPkSha256,
        f.recoveryPkSha256,
        ["inbox_pk_sha256", "recovery_pk_sha256"],
      ]
    : [FRAGMENT_VERSION, f.inboxPk, f.recoveryPk, ["inbox_pk", "recovery_pk"]];
  return base64urlEncode(
    concatBytes(
      u8(version),
      fixedBytes(f.linkSecret, 32, "link_secret"),
      fixedBytes(f.capabilityId, 16, "capability_id"),
      fixedBytes(first, 32, names[0] ?? ""),
      fixedBytes(second, 32, names[1] ?? ""),
    ),
  );
}

export function parseFragment(text: string): LinkFragment | PinnedLinkFragment {
  const bad = (message: string) => refuse("inbox_bad_fragment", message);
  if (!/^[A-Za-z0-9_-]*$/.test(text) || text.length % 4 === 1) {
    throw bad("link fragment is not base64url");
  }
  const binary = atob(text.replaceAll("-", "+").replaceAll("_", "/"));
  const raw = Uint8Array.from(binary, (char) => char.charCodeAt(0));
  if (raw.length !== FRAGMENT_LEN || base64urlEncode(raw) !== text) {
    throw bad("link fragment is not 113 bytes of base64url");
  }
  const linkSecret = raw.slice(1, 33);
  const capabilityId = raw.slice(33, 49);
  if (raw[0] === FRAGMENT_VERSION_2) {
    return {
      linkSecret,
      capabilityId,
      inboxPkSha256: raw.slice(49, 81),
      recoveryPkSha256: raw.slice(81, 113),
    };
  }
  if (raw[0] !== FRAGMENT_VERSION) throw bad("unknown link fragment version");
  return {
    linkSecret,
    capabilityId,
    inboxPk: raw.slice(49, 81),
    recoveryPk: raw.slice(81, 113),
  };
}

const WRAP_LENS: Record<SuiteId, number> = {
  [SUITE_1]: WRAP_LEN,
  [SUITE_2]: WRAP_LEN_2,
};

export function isSuite(value: unknown): value is SuiteId {
  return value === SUITE_1 || value === SUITE_2;
}

/** Each wrap's length in a header of this suite. */
export function wrapLen(suite: SuiteId): number {
  return WRAP_LENS[suite];
}

export function headerLen(suite: SuiteId): number {
  return HEADER_CORE_LEN + 2 * wrapLen(suite);
}

/** Suite 1 keys are X25519 points; suite 2 keys are X-Wing keys. */
export function suiteOfPublicKey(publicKey: Uint8Array): SuiteId {
  if (publicKey instanceof Uint8Array) {
    if (publicKey.length === X25519_PK_LEN) return SUITE_1;
    if (publicKey.length === XWING_PK_LEN) return SUITE_2;
  }
  throw refuse(
    "inbox_bad_field",
    "public key is neither an X25519 nor an X-Wing key",
  );
}

export function partCount(wavByteLength: number): number {
  if (
    !Number.isInteger(wavByteLength) ||
    wavByteLength <= WAV_HEADER_LEN ||
    wavByteLength > MAX_WAV_BYTES
  ) {
    throw refuse("inbox_bad_length", "wav_byte_length is out of range");
  }
  return Math.ceil((wavByteLength - WAV_HEADER_LEN) / PCM_PART_BYTES);
}

export function partBounds(
  wavByteLength: number,
  seq: number,
): [number, number] {
  if (!Number.isInteger(seq) || seq < 0 || seq >= partCount(wavByteLength)) {
    throw refuse("inbox_bad_part", "part sequence is out of range");
  }
  const pcm = wavByteLength - WAV_HEADER_LEN;
  return [seq * PCM_PART_BYTES, Math.min((seq + 1) * PCM_PART_BYTES, pcm)];
}

export function partCiphertextLen(wavByteLength: number, seq: number): number {
  const [start, end] = partBounds(wavByteLength, seq);
  return end - start + TAG_LEN;
}

export function partNonce(seq: number, last: boolean): Uint8Array<ArrayBuffer> {
  if (!isU32(seq)) {
    throw refuse("inbox_bad_part", "part sequence must fit u32");
  }
  return concatBytes(u8(0), new Uint8Array(6), u32(seq), u8(last ? 1 : 0));
}

export function manifestNonce(): Uint8Array<ArrayBuffer> {
  return concatBytes(u8(1), new Uint8Array(6), u32(0), u8(1));
}

export function manifestMaxLen(parts: number): number {
  const fixed =
    1 + 1 + 4 + 32 + 1 + 4 + (1 + MAX_SESSION_ID) + (1 + MAX_PARTICIPANT_ID);
  const tail = 1 + MAX_INPUT_DEVICE + (2 + MAX_CLIPPING_CHARS) + 32;
  return fixed + tail + 32 * parts;
}

export function sealedManifestMaxLen(parts: number): number {
  return manifestMaxLen(parts) + SALT_LEN + TAG_LEN;
}

export type InboxHeader = {
  /** Absent means suite 1, as every header written before suite 2. */
  suiteId?: SuiteId;
  envelopeId: Uint8Array;
  capabilityId: Uint8Array;
  takeRef: Uint8Array;
  segmentIndex: number;
  wavByteLength: number;
  inboxKeyId: Uint8Array;
  recoveryKeyId: Uint8Array;
  savedCommit: Uint8Array;
  wrapInbox: Uint8Array;
  wrapRecovery: Uint8Array;
};

function suiteOf(h: InboxHeader): SuiteId {
  const suite = h.suiteId ?? SUITE_1;
  if (!isSuite(suite)) {
    throw refuse("inbox_unknown_suite", "unknown cipher suite");
  }
  return suite;
}

export function encodeHeaderCore(h: InboxHeader): Uint8Array<ArrayBuffer> {
  const suite = suiteOf(h);
  partCount(h.wavByteLength);
  if (!isU32(h.segmentIndex)) {
    throw refuse("inbox_bad_field", "segment_index must fit u32");
  }
  return concatBytes(
    ascii(MAGIC),
    u8(FORMAT_VERSION),
    u8(suite),
    u16(0),
    fixedBytes(h.envelopeId, 16, "envelope_id"),
    fixedBytes(h.capabilityId, 16, "capability_id"),
    fixedBytes(h.takeRef, 16, "take_ref"),
    u32(h.segmentIndex),
    u64(h.wavByteLength),
    fixedBytes(h.inboxKeyId, 8, "inbox_key_id"),
    fixedBytes(h.recoveryKeyId, 8, "recovery_key_id"),
    fixedBytes(h.savedCommit, 32, "saved_commit"),
  );
}

export function encodeHeader(h: InboxHeader): Uint8Array<ArrayBuffer> {
  const core = encodeHeaderCore(h);
  const size = wrapLen(suiteOf(h));
  return concatBytes(
    core,
    fixedBytes(h.wrapInbox, size, "wrap_inbox"),
    fixedBytes(h.wrapRecovery, size, "wrap_recovery"),
  );
}

function readInt(data: Uint8Array, at: number, width: number): number {
  let value = 0;
  for (let i = at; i < at + width; i += 1) value = value * 256 + (data[i] ?? 0);
  return value;
}

export function parseHeader(raw: Uint8Array): InboxHeader {
  const bad = (message: string) => refuse("inbox_bad_header", message);
  if (raw.length !== HEADER_LEN && raw.length !== HEADER_LEN_2) {
    throw bad("header must be 276 or 2452 bytes");
  }
  if (ascii(MAGIC).some((byte, i) => raw[i] !== byte)) {
    throw bad("unknown header magic");
  }
  if (raw[4] !== FORMAT_VERSION) throw bad("unknown header version");
  const suite = raw[5];
  if (!isSuite(suite)) {
    throw refuse("inbox_unknown_suite", "unknown cipher suite");
  }
  if (readInt(raw, 6, 2) !== 0) throw bad("reserved bytes must be zero");
  if (raw.length !== headerLen(suite)) {
    throw bad("header length does not match its suite");
  }
  const wraps = HEADER_CORE_LEN + wrapLen(suite);
  const header: InboxHeader = {
    ...(suite === SUITE_1 ? {} : { suiteId: suite }),
    envelopeId: raw.slice(8, 24),
    capabilityId: raw.slice(24, 40),
    takeRef: raw.slice(40, 56),
    segmentIndex: readInt(raw, 56, 4),
    wavByteLength: readInt(raw, 60, 8),
    inboxKeyId: raw.slice(68, 76),
    recoveryKeyId: raw.slice(76, 84),
    savedCommit: raw.slice(84, 116),
    wrapInbox: raw.slice(HEADER_CORE_LEN, wraps),
    wrapRecovery: raw.slice(wraps),
  };
  partCount(header.wavByteLength);
  return header;
}

export type ManifestKind = "keeper" | "room_tone";

export type InboxManifest = {
  kind: ManifestKind;
  takeIndex: number;
  fileSha256: Uint8Array;
  joinOffsetMs: number | null;
  sessionId: string;
  participantId: string;
  inputDevice: string | null;
  clipping: string | null;
  clippingTruncated: boolean;
  partSha256: Uint8Array[];
  originMac: Uint8Array;
};

const KIND_CODES: Record<ManifestKind, number> = { keeper: 0, room_tone: 1 };
const FLAG_JOIN = 1;
const FLAG_CLIP = 2;
const FLAG_TRUNC = 4;
export const SESSION_ID_RE = /^[A-Za-z0-9._-]{1,128}$/;
export const PARTICIPANT_ID_RE = /^p_[A-Za-z0-9]+$/;
export const INPUT_DEVICE_RE = /^[A-Za-z0-9_-]{1,64}$/;

export function isSessionId(value: string): boolean {
  return SESSION_ID_RE.test(value) && value !== "." && value !== "..";
}

function badManifest(message: string): InboxFormatError {
  return refuse("inbox_bad_manifest", message);
}

export function checkClipping(text: string): void {
  if (text.length > MAX_CLIPPING_CHARS || !/^\d+-\d+(,\d+-\d+)*$/.test(text)) {
    throw badManifest("clipping must be a-b,c-d");
  }
  const spans = text.split(",").map((chunk) => chunk.split("-").map(Number));
  let previousEnd = 0;
  for (const [start = 0, end = 0] of spans) {
    if (end <= start || end > MAX_JOIN_OFFSET_MS || start < previousEnd) {
      throw badManifest("clipping spans must ascend and not overlap");
    }
    previousEnd = end;
  }
  if (spans.length > MAX_CLIPPING_SPANS) {
    throw badManifest("too many clipping spans");
  }
}

function checkManifest(m: InboxManifest): void {
  if (!Object.hasOwn(KIND_CODES, m.kind)) throw badManifest("unknown kind");
  if ((m.kind === "room_tone") !== (m.takeIndex === ROOM_TONE_TAKE_INDEX)) {
    throw badManifest("only room tone names the room tone slot");
  }
  if (
    m.kind === "room_tone" &&
    (m.joinOffsetMs !== null || m.clipping !== null)
  ) {
    throw badManifest("room tone carries no join offset or clipping");
  }
  if (!isU32(m.takeIndex)) throw badManifest("take_index must fit u32");
  if (!isSessionId(m.sessionId)) throw badManifest("invalid session_id");
  if (
    m.participantId.length > MAX_PARTICIPANT_ID ||
    !PARTICIPANT_ID_RE.test(m.participantId)
  ) {
    throw badManifest("invalid participant_id");
  }
  if (m.inputDevice !== null && !INPUT_DEVICE_RE.test(m.inputDevice)) {
    throw badManifest("invalid input_device");
  }
  if (
    m.joinOffsetMs !== null &&
    !(
      Number.isInteger(m.joinOffsetMs) &&
      m.joinOffsetMs >= 0 &&
      m.joinOffsetMs <= MAX_JOIN_OFFSET_MS
    )
  ) {
    throw badManifest("join_offset_ms out of range");
  }
  if (m.clipping !== null) checkClipping(m.clipping);
  else if (m.clippingTruncated) {
    throw badManifest("clipping_truncated needs clipping");
  }
  fixedBytes(m.fileSha256, 32, "file_sha256");
  fixedBytes(m.originMac, 32, "origin_mac");
  for (const digest of m.partSha256) fixedBytes(digest, 32, "part_sha256");
}

function text(value: string | null, width: 1 | 2): Uint8Array {
  const raw = ascii(value ?? "");
  return concatBytes(int(raw.length, width), raw);
}

export function encodeManifestBody(m: InboxManifest): Uint8Array<ArrayBuffer> {
  checkManifest(m);
  const flags =
    (m.joinOffsetMs !== null ? FLAG_JOIN : 0) |
    (m.clipping !== null ? FLAG_CLIP : 0) |
    (m.clippingTruncated ? FLAG_TRUNC : 0);
  return concatBytes(
    u8(MANIFEST_VERSION),
    u8(KIND_CODES[m.kind]),
    u32(m.takeIndex),
    m.fileSha256,
    u8(flags),
    u32(m.joinOffsetMs ?? 0),
    text(m.sessionId, 1),
    text(m.participantId, 1),
    text(m.inputDevice, 1),
    m.clipping === null ? new Uint8Array(0) : text(m.clipping, 2),
    ...m.partSha256,
  );
}

export function encodeManifest(m: InboxManifest): Uint8Array<ArrayBuffer> {
  return concatBytes(encodeManifestBody(m), m.originMac);
}

export function parseManifest(raw: Uint8Array, parts: number): InboxManifest {
  let at = 0;
  const take = (size: number): Uint8Array => {
    if (at + size > raw.length) throw badManifest("manifest is truncated");
    const chunk = raw.slice(at, at + size);
    at += size;
    return chunk;
  };
  const number = (width: number): number => readInt(take(width), 0, width);
  const string = (width: number): string => {
    const chunk = take(number(width));
    if (chunk.some((byte) => byte > 0x7f)) {
      throw badManifest("manifest text must be ASCII");
    }
    return String.fromCharCode(...chunk);
  };
  if (number(1) !== MANIFEST_VERSION) {
    throw badManifest("unknown manifest version");
  }
  const kindCode = number(1);
  const takeIndex = number(4);
  const kind = (Object.keys(KIND_CODES) as ManifestKind[]).find(
    (name) => KIND_CODES[name] === kindCode,
  );
  if (!kind) throw badManifest("unknown kind");
  const fileSha256 = take(32);
  const flags = number(1);
  const joinMs = number(4);
  if (flags & ~(FLAG_JOIN | FLAG_CLIP | FLAG_TRUNC)) {
    throw badManifest("unknown manifest flags");
  }
  if (!(flags & FLAG_JOIN) && joinMs) {
    throw badManifest("join_offset_ms set without its flag");
  }
  const sessionId = string(1);
  const participantId = string(1);
  const device = string(1);
  const clipping = flags & FLAG_CLIP ? string(2) : null;
  const partSha256 = Array.from({ length: parts }, () => take(32));
  const originMac = take(32);
  if (at !== raw.length) throw badManifest("manifest has trailing bytes");
  const manifest: InboxManifest = {
    kind,
    takeIndex,
    fileSha256,
    joinOffsetMs: flags & FLAG_JOIN ? joinMs : null,
    sessionId,
    participantId,
    inputDevice: device || null,
    clipping,
    clippingTruncated: Boolean(flags & FLAG_TRUNC),
    partSha256,
    originMac,
  };
  checkManifest(manifest);
  return manifest;
}
