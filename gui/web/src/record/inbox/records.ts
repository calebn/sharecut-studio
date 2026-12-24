/** The durable records of the guest inbox database. Types only. */

import type { Snapshot } from "./broker";
import type { Told } from "./order";
import type { Refused } from "./policy";
import type { ManifestKind } from "./wire";

/** One key set of one link, in one room. A swapped key set is its own row. */
export type LinkRecord = {
  /** `session/participant/capability_id/keys_digest`. */
  key: string;
  capabilityId: string;
  linkSecret: Uint8Array;
  /**
   * X25519 (32 bytes) for a version 1 link, X-Wing (1216 bytes) for a version 2
   * one, checked against its pins. The keys' length is the suite it seals in.
   */
  inboxPk: Uint8Array;
  recoveryPk: Uint8Array;
  sessionId: string;
  participantId: string;
  accepted: { textSha256: string; atMs: number } | null;
  openedAtMs: number;
  /**
   * The last refusal of any file under it that holds for all of them. Null once
   * an answer went past it, unset before the first.
   */
  said?: Refused | null;
  /** What `said` is read from. See `order.ts`. */
  told?: Told[];
  /** Counts the calls sent under it and the replies stored. Only goes up. */
  calls?: number;
};

export type Frozen = {
  v: 1;
  capabilityId: string;
  /** The row whose secret and keys it was sealed under. */
  linkKey: string;
  /** `session/participant/take/segment/file_sha256`: the content, not a link. */
  segmentKey: string;
  takeIndex: number;
  segmentIndex: number;
  kind: ManifestKind;
  takeRef: Uint8Array;
  envelopeId: Uint8Array;
  wavPath: string;
  fileSha256: Uint8Array;
  wavByteLength: number;
  header: Uint8Array;
};

/** Secret, and dropped once nothing can be uploaded any more. */
export type Sealing = {
  ck: Uint8Array;
  manifest: Uint8Array;
  partSha256: Uint8Array[];
};

export type Mutable = {
  last: Snapshot | null;
  ended: Refused | "source_changed" | null;
  /** What the broker last said holds this upload up. Only a reply changes it. */
  refused: Refused | null;
  /** The stored `saved` state carries a mac that verifies. */
  proven: boolean;
  terminalAtMs: number | null;
  /**
   * When it was last known not yet Staged: at its making, or at the last reply
   * that still read uploading. Its time in storage runs from no earlier.
   */
  unstagedAtMs?: number;
  /** What orders the next reply against those above. Unset before the first. */
  order?: {
    /** When the calls that gave the state and the ending were sent. */
    stateSent: number;
    endedSent: number;
    /** What `last.next` and `refused` are read from. */
    next: Told[];
    refused: Told[];
  };
};

export type Attempt = Mutable & {
  headerHash: string;
  frozen: Frozen;
  sealing: Sealing | null;
  checksum: string;
};

export type Withdrawal = {
  /** `session/participant/take`. */
  key: string;
  atMs: number;
  /** Links whose broker has confirmed it. */
  confirmed: string[];
};

/** What any tab asks of the sending one. */
export type Requests = {
  tryNowSeq: number;
  /** Attempts whose Send again is waiting. */
  restarts: string[];
};

/** A file the host could only reject, listed so the guest can still save it. */
export type Unusable = {
  segmentKey: string;
  takeIndex: number;
  segmentIndex: number;
  kind: ManifestKind;
  wavByteLength: number;
};

/** What the sending tab knows about one attempt or file. */
export type ItemStatus = {
  silentSince?: number;
  putFailingSince?: number;
  /** Parts stored by the sending page that no snapshot has reported yet. */
  parts?: number[];
};

/** The sending tab's live facts, stored for waiting tabs. */
export type SendingStatus = {
  /** Since when no call has had a readable reply. */
  silentSince: number | null;
  answeredAtMs: number | null;
  /** By header hash. */
  items: Record<string, ItemStatus>;
  /** By WAV path. */
  unusable: Record<string, Unusable>;
};
