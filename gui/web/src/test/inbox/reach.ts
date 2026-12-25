/**
 * Every record one upload can leave behind, found by walking the broker's rules
 * and the client's reducer until nothing new turns up. Nothing here reads the
 * view, so a row can be held to what the broker really said.
 *
 * Beside each record it keeps `told`: the broker as it was at its last readable
 * reply. That is all the client can know, so it decides what a row may promise.
 */

import type { Snapshot } from "../../record/inbox/broker";
import { savedMacFor } from "../../record/inbox/keys";
import {
  type NextAttempt,
  REASON_CLASS,
  type RefusalReason,
  type Refused,
  type RevocationKind,
  type WireState,
} from "../../record/inbox/policy";
import type {
  Attempt,
  ItemStatus,
  LinkRecord,
} from "../../record/inbox/records";
import { type Call, pastUploading, reduce } from "../../record/inbox/reduce";
import { finalRefusal } from "../../record/inbox/renewal";
import {
  fromHex,
  type InboxHeader,
  partCiphertextLen,
  SUITE_2,
  sealedManifestMaxLen,
  toHex,
  WRAP_LEN_2,
  XWING_PK_LEN,
} from "../../record/inbox/wire";
import {
  apply,
  type BrokerEvent,
  type CapabilityState,
  DAY_MS,
  decideIntent,
  decidePresign,
  type Entitlement,
  type Envelope,
  type InboxCapability,
  reservationFor,
  startEnvelope,
  stateView,
} from "./brokerRules";
import { inTurn, tick } from "./stamps";

export const NOW = 1_000 * DAY_MS;
export const GUEST = "sess-1/p_0a1b2c3d";
export const SEGMENT = `${GUEST}/0/0/aa`;
export const LINK: LinkRecord = {
  key: `${GUEST}/cap/keys`,
  capabilityId: "02".repeat(16),
  linkSecret: new Uint8Array(32).fill(1),
  inboxPk: new Uint8Array(XWING_PK_LEN),
  recoveryPk: new Uint8Array(XWING_PK_LEN),
  sessionId: "sess-1",
  participantId: "p_0a1b2c3d",
  accepted: { textSha256: "", atMs: 1 },
  openedAtMs: 1,
};

const FILE_SHA = new Uint8Array(32).fill(3);
const TAKE = new Uint8Array(16).fill(4);
const HASH = "ab".repeat(32);
const HEADER: InboxHeader = {
  suiteId: SUITE_2,
  envelopeId: new Uint8Array(16).fill(5),
  capabilityId: fromHex(LINK.capabilityId),
  takeRef: TAKE,
  segmentIndex: 0,
  wavByteLength: 644,
  inboxKeyId: new Uint8Array(8).fill(6),
  recoveryKeyId: new Uint8Array(8).fill(7),
  savedCommit: new Uint8Array(32),
  wrapInbox: new Uint8Array(WRAP_LEN_2),
  wrapRecovery: new Uint8Array(WRAP_LEN_2),
};
const PROOF = savedMacFor(LINK.linkSecret, HEADER.envelopeId, FILE_SHA);

/** What can be wrong at the broker or with the host. All of it at once is one. */
export type Trouble = {
  /** In the order they were made. Nothing removes one. */
  revoked: readonly RevocationKind[];
  expired: boolean;
  entitlement: "ok" | "not_paid" | "over_quota" | "down";
  full: boolean;
  spent: boolean;
  rekeyed: boolean;
  narrowed: boolean;
  /** What a presign answers whatever the rules say. */
  presign: RefusalReason | null;
};
const NO_TROUBLE: Trouble = {
  revoked: [],
  expired: false,
  entitlement: "ok",
  full: false,
  spent: false,
  rekeyed: false,
  narrowed: false,
  presign: null,
};

/** The kinds that name a take. The others are about the whole link. */
export const TAKE_KINDS: readonly RevocationKind[] = [
  "consent",
  "tombstone",
  "guest_withdrew",
];

type Broker = { trouble: Trouble; envelope: Envelope | null };

function decide(broker: Broker, ask: "fresh" | "intent" | "presign") {
  const { trouble, envelope } = broker;
  const entitlement: Entitlement =
    trouble.entitlement === "down"
      ? null
      : {
          reason: trouble.entitlement,
          capacity_bytes: trouble.full ? 0 : 1e12,
        };
  const cap: InboxCapability = {
    capability_id: LINK.capabilityId,
    workspace_ref: "ws",
    take_refs: trouble.narrowed ? [] : [toHex(TAKE)],
    max_segments_per_take: 8,
    max_bytes: trouble.spent ? reservationFor(HEADER) - 1 : 1e12,
    inbox_key_id: toHex(trouble.rekeyed ? TAKE.slice(0, 8) : HEADER.inboxKeyId),
    recovery_key_id: toHex(HEADER.recoveryKeyId),
    suite_id: SUITE_2,
  };
  const over = envelope?.kind === "closed" || envelope?.kind === "saved";
  const state: CapabilityState = {
    revocations: trouble.revoked.map((kind, at) => ({
      kind,
      at_ms: at,
      seq: at,
      take_refs: TAKE_KINDS.includes(kind) ? [toHex(TAKE)] : null,
    })),
    notAfterMs: trouble.expired ? NOW - 1 : NOW + DAY_MS,
    reservations: new Map(envelope ? [[HASH, reservationFor(HEADER)]] : []),
    closed: new Set(over ? [HASH] : []),
  };
  if (ask !== "presign") {
    const attempt = ask === "fresh" ? "fresh" : HASH;
    return decideIntent(entitlement, cap, state, HEADER, attempt, NOW);
  }
  if (trouble.presign) return refusal(trouble.presign);
  return envelope
    ? decidePresign(
        entitlement,
        cap,
        state,
        envelope,
        { kind: "part", seq: 0 },
        partCiphertextLen(HEADER.wavByteLength, 0),
        "part",
        HASH,
        NOW,
      )
    : refusal("not_reserved");
}

export function refusal(
  reason: RefusalReason,
  revocation: RevocationKind | null = null,
): Refused {
  return { kind: "refused", reason, revocation };
}

const answer = (from: ReturnType<typeof decide>): Snapshot["next"] =>
  from.kind === "grant"
    ? { kind: "grant" }
    : refusal(from.reason, from.revocation);

export type Record_ = {
  attempt: Attempt;
  item: ItemStatus;
  withdrawal: "none" | "pending" | "confirmed";
  /** What the broker, left as it was last heard, would say next. */
  told: Verdict;
  /** Every revocation the client was told of. Nothing removes one. */
  finals: readonly RevocationKind[];
};

type Node = Record_ & {
  broker: Broker;
  /** Why a call for this very upload was refused, while no answer undid it. */
  met: Refused | null;
};

function first(): Node {
  return {
    broker: { trouble: NO_TROUBLE, envelope: null },
    told: { upload: null, fresh: null },
    met: null,
    finals: [],
    withdrawal: "none",
    item: {},
    attempt: {
      headerHash: "h",
      frozen: {
        v: 1,
        capabilityId: LINK.capabilityId,
        linkKey: LINK.key,
        segmentKey: SEGMENT,
        takeIndex: 0,
        segmentIndex: 0,
        kind: "keeper",
        takeRef: TAKE,
        envelopeId: HEADER.envelopeId,
        wavPath: "keeper.wav",
        fileSha256: FILE_SHA,
        wavByteLength: HEADER.wavByteLength,
        header: new Uint8Array(0),
      },
      sealing: {
        ck: new Uint8Array(32),
        manifest: new Uint8Array(1),
        partSha256: [],
      },
      checksum: "",
      last: null,
      ended: null,
      refused: null,
      proven: false,
      terminalAtMs: null,
    },
  };
}

function wire(envelope: Envelope | null): WireState | null {
  if (!envelope) return null;
  const view = stateView(envelope);
  return view.kind === "saved"
    ? { kind: "saved", savedMac: fromHex(view.savedMac) }
    : (view as WireState);
}

/** One readable reply: the reducer keeps it, and `told` moves up to now. */
function heard(
  node: Node,
  call: Call,
  refused?: Refused,
  stamp = inTurn(),
): Node {
  const next = answer(decide(node.broker, "fresh"));
  const snapshot = { attempt: "h", state: wire(node.broker.envelope), next };
  const attempt = reduce(node.attempt, {
    type: "reply",
    reply: refused
      ? { kind: "refused", refused, snapshot }
      : { kind: "ok", snapshot },
    call,
    ...stamp,
    linkSecret: LINK.linkSecret,
    atMs: NOW - DAY_MS,
  });
  const named = [refused, next].flatMap((a) =>
    a && a.kind === "refused" && a.revocation && finalRefusal(a)
      ? [a.revocation]
      : [],
  );
  return {
    ...node,
    attempt,
    finals: [...new Set([...node.finals, ...named])],
    told: verdict(node.broker, node.met, next),
  };
}

function moved(node: Node, event: BrokerEvent, atMs = NOW): Node {
  const { envelope } = node.broker;
  if (!envelope) return node;
  const next = apply(envelope, event, atMs);
  return next.kind === "rejected"
    ? node
    : { ...node, broker: { ...node.broker, envelope: next } };
}

function status(node: Node): Node {
  const { met } = node;
  /* The rules are asked afresh. Only a presign's own refusal is not in them. */
  const now = rules(node.broker, met);
  const own = met && OF_THE_PRESIGN.includes(met.reason);
  return heard({ ...node, met: now ?? (own ? met : null) }, "status");
}

/** The calls of an upload run. Each needs what `plan` and `send` need. */
function calls(node: Node): Node[] {
  const { attempt, broker, withdrawal } = node;
  const out = [status(node)];
  const state = attempt.last?.state ?? null;
  const sends =
    attempt.sealing &&
    !attempt.ended &&
    !pastUploading(state) &&
    withdrawal === "none";
  if (!sends || pastUploading(wire(broker.envelope))) return out;
  /* `send` asks for status first, and goes by its answer. */
  const asked = status(node);
  const paused =
    attempt.refused && REASON_CLASS[attempt.refused.reason] === "paused";
  if (!broker.envelope || paused) {
    const said = decide(broker, "intent");
    if (said.kind === "grant") {
      const envelope = broker.envelope ?? startEnvelope(HEADER, NOW);
      const next = { ...asked, broker: { ...broker, envelope } };
      out.push(heard({ ...next, met: null }, "upload"));
    } else {
      const met = refusal(said.reason, said.revocation);
      out.push(heard({ ...asked, met }, "upload", met));
    }
  }
  if (broker.envelope) out.push(...presigns(asked));
  return out;
}

/** What can come to be wrong while the parts of one run are being asked for. */
const MEANWHILE: readonly Partial<Trouble>[] = [
  { expired: true },
  { entitlement: "not_paid" },
  { narrowed: true },
  { revoked: ["consent"] },
  { revoked: ["link"] },
];

/**
 * After a refused presign, the reply to a part that went out with it, at `sent`,
 * may still arrive. A grant or a hiccup is weaker than what was heard, or as
 * strong, so `told` stays. After a hiccup it may also be a lasting refusal, and
 * then that is what the client was told.
 */
function together(node: Node, sent: number, first: Refused): Node[] {
  const snapshot = {
    attempt: "h",
    state: wire(node.broker.envelope),
    next: { kind: "grant" } as const,
  };
  const weaker = [
    { kind: "ok" as const, snapshot },
    {
      kind: "refused" as const,
      refused: refusal("presign_unavailable"),
      snapshot,
    },
  ].map((reply) => ({
    ...node,
    attempt: reduce(node.attempt, {
      type: "reply",
      reply,
      call: "upload",
      sent,
      heard: tick(),
      linkSecret: LINK.linkSecret,
      atMs: NOW - DAY_MS,
    }),
  }));
  if (REASON_CLASS[first.reason] !== "temporary") return weaker;
  const stronger = MEANWHILE.flatMap((change) => {
    const trouble = { ...node.broker.trouble, presign: null, ...change };
    const broker = { ...node.broker, trouble };
    const said = decide(broker, "presign");
    if (said.kind === "grant") return [];
    const met = refusal(said.reason, said.revocation);
    return [
      heard({ ...node, broker, met }, "upload", met, { sent, heard: tick() }),
    ];
  });
  return [...weaker, ...stronger];
}

function presigns(node: Node): Node[] {
  const said = decide(node.broker, "presign");
  if (said.kind === "refused") {
    const refused = refusal(said.reason, said.revocation);
    const conflicted =
      said.reason === "part_conflict"
        ? moved(node, { type: "presign_conflicted" })
        : node;
    /* Sent with it, first or last: of unequal answers it makes no difference. */
    const sent = tick();
    const told = heard({ ...conflicted, met: refused }, "upload", refused);
    return [told, ...together(told, sent, refused)];
  }
  const granted = heard({ ...node, met: null }, "upload");
  const part = moved(granted, {
    type: "part_arrived",
    seq: 0,
    ct_len: partCiphertextLen(HEADER.wavByteLength, 0),
    ct_sha256: "part",
  });
  const put = { ...part, item: { ...part.item, parts: [0] } };
  const whole = moved(
    moved(put, {
      type: "manifest_staged",
      ct_len: sealedManifestMaxLen(1),
      ct_sha256: "manifest",
    }),
    { type: "completed" },
  );
  return [granted, put, heard(whole, "upload")];
}

/** What the host, the clock and the broker's operator can do. */
function elsewhere(node: Node, pauses: boolean): Node[] {
  const { trouble, envelope } = node.broker;
  const change = (changes: Partial<Trouble>): Node => ({
    ...node,
    broker: { trouble: { ...trouble, ...changes }, envelope },
  });
  const out: Node[] = [];
  /* A registered capability keeps its takes and never gets its old keys back. */
  if (!trouble.rekeyed) out.push(change({ rekeyed: true }));
  if (pauses && !trouble.narrowed) out.push(change({ narrowed: true }));
  for (const flag of pauses ? (["expired", "full", "spent"] as const) : []) {
    out.push(change({ [flag]: !trouble[flag] }));
  }
  for (const entitlement of pauses
    ? (["ok", "not_paid", "over_quota", "down"] as const)
    : []) {
    if (entitlement !== trouble.entitlement) out.push(change({ entitlement }));
  }
  /* Refusals only the broker's own state gives, as after a lost answer. */
  for (const presign of [
    null,
    "presign_unavailable",
    "part_invalid",
    "part_conflict",
    "attempt_closed",
  ] as const) {
    if (
      pauses &&
      envelope?.kind === "uploading" &&
      presign !== trouble.presign
    ) {
      out.push(change({ presign }));
    }
  }
  for (const kind of [
    "link",
    "removed",
    "consent",
    "tombstone",
    "guest_withdrew",
    "key_retired",
  ] as const) {
    if (trouble.revoked.includes(kind)) continue;
    const at_ms = trouble.revoked.length + NOW + 1;
    out.push(
      moved(change({ revoked: [...trouble.revoked, kind] }), {
        type: "revoked",
        kind,
        at_ms,
        seq: at_ms,
        take_refs: null,
      }),
    );
  }
  if (!envelope) return out;
  out.push(moved(node, { type: "tick" }, NOW + 15 * DAY_MS));
  if (envelope.kind === "saved") return out;
  out.push({
    ...node,
    broker: { trouble, envelope: { kind: "saved", savedMac: toHex(PROOF) } },
  });
  if (envelope.kind === "closed" || envelope.kind === "uploading") return out;
  /* A broker that claims Saved with nothing to show for it. */
  out.push({
    ...node,
    broker: { trouble, envelope: { kind: "saved", savedMac: "00".repeat(32) } },
  });
  for (const kind of [
    "bad_digest",
    "scope_mismatch",
    "consent_withdrawn",
    "link_revoked",
    "guest_withdrew",
    "key_retired",
  ]) {
    out.push(moved(node, { type: "host_refused", kind }));
  }
  return out;
}

/** What the guest and the file on this device can do. */
function here(node: Node): Node[] {
  const { attempt, withdrawal, broker } = node;
  const out: Node[] = [];
  for (const type of ["source_changed", "source_gone"] as const) {
    out.push({ ...node, attempt: reduce(attempt, { type, atMs: NOW }) });
  }
  if (withdrawal === "none") {
    out.push({
      ...node,
      withdrawal: "pending",
      attempt: reduce(attempt, { type: "withdrawn" }),
      item: node.item,
    });
  }
  if (withdrawal === "pending") {
    const { trouble } = broker;
    const revoked = [
      ...trouble.revoked.filter((kind) => kind !== "guest_withdrew"),
      "guest_withdrew" as const,
    ];
    const sent = moved(
      { ...node, broker: { ...broker, trouble: { ...trouble, revoked } } },
      { type: "guest_withdrew" },
    );
    const said = status(sent);
    const state = said.attempt.last?.state ?? null;
    /* The broker took the withdrawal, and its answer to `status` got lost. */
    out.push(sent);
    if (!state || state.kind === "closed" || said.attempt.proven) {
      out.push({ ...said, withdrawal: "confirmed" });
    }
  }
  return out;
}

function troubles(node: Node): number {
  const { revoked, entitlement, presign, ...flags } = node.broker.trouble;
  return (
    revoked.length +
    Number(entitlement !== "ok") +
    Number(presign !== null) +
    Object.values(flags).filter(Boolean).length
  );
}

const plain = (_: string, value: unknown): unknown => {
  if (value instanceof Uint8Array) return value[0];
  if (value instanceof Map) return [...value.keys()];
  return value;
};

const brokerKey = ({ trouble, envelope }: Broker): string =>
  JSON.stringify([trouble, envelope && stateView(envelope)]);

function recordKey(record: Record_): string {
  const { last, ended, refused, proven, sealing } = record.attempt;
  return JSON.stringify(
    [
      last?.state,
      last?.next,
      ended,
      refused,
      proven,
      sealing !== null,
      record.item,
      record.withdrawal,
      record.finals,
      record.told,
    ],
    plain,
  );
}

export type Verdict = {
  /** Why the upload cannot go on, as far as the client was told. */
  upload: Refused | null;
  /** Why a new attempt under the same link cannot start. */
  fresh: Refused | null;
};

/** Named for a fresh header, these leave open what is already reserved. */
const FRESH_ONLY: readonly RefusalReason[] = ["over_quota", "over_budget"];
/** What only a presign is refused for. */
const OF_THE_PRESIGN: readonly RefusalReason[] = [
  "presign_unavailable",
  "part_invalid",
  "part_conflict",
  "attempt_closed",
];

/**
 * What the rules refuse this upload for, or null when they let it go on. What
 * it was refused for before does not count, except that want of room, which a
 * status names for a new upload, is known to stop this one once it has.
 */
function rules(
  { trouble, envelope }: Broker,
  met: Refused | null,
): Refused | null {
  const live = envelope?.kind === "uploading";
  const broker = { trouble: { ...trouble, presign: null }, envelope };
  const says = decide(broker, live ? "presign" : "intent");
  if (says.kind === "grant" || REASON_CLASS[says.reason] === "temporary") {
    return null;
  }
  if (live && FRESH_ONLY.includes(says.reason)) {
    if (met?.reason !== says.reason) return null;
  }
  return refusal(says.reason, says.revocation);
}

function verdict(
  broker: Broker,
  met: Refused | null,
  next: NextAttempt,
): Verdict {
  return {
    upload: rules(broker, met) ?? met,
    fresh: next.kind === "refused" ? next : null,
  };
}

/** The attempt once the broker has given the refusal it would give. */
export function afterAsking({ attempt, told }: Record_): Attempt {
  if (!told.upload) return attempt;
  return reduce(attempt, {
    type: "reply",
    reply: {
      kind: "refused",
      refused: told.upload,
      snapshot: {
        attempt: "h",
        state: attempt.last?.state ?? null,
        next: told.fresh ?? { kind: "grant" },
      },
    },
    call: "upload",
    ...inTurn(),
    linkSecret: LINK.linkSecret,
    atMs: NOW,
  });
}

function walk(
  records: Map<string, Record_>,
  atOnce: number,
  pauses: boolean,
): void {
  const seen = new Set<string>();
  const open: Node[] = [first()];
  while (open.length) {
    const node = open.pop() as Node;
    if (troubles(node) > atOnce) continue;
    const { broker, met, ...record } = node;
    const kept = recordKey(node);
    /* A weaker refusal still standing shows once the stronger is taken back. */
    const under = node.attempt.order?.refused.map(
      (told) => told.refused.reason,
    );
    const key = `${kept}|${under?.join()}|${brokerKey(broker)}|${met?.reason}`;
    if (seen.has(key)) continue;
    seen.add(key);
    if (!records.has(kept)) records.set(kept, record);
    open.push(...calls(node), ...elsewhere(node, pauses), ...here(node));
  }
}

/** Alike to every rule that is walked, so they only swap places afterwards. */
const ALIKE: readonly (readonly [string, string])[] = [
  ["staged", "picked_up"],
  ["staged", "needs_review"],
  ["scope_mismatch", "participant_removed"],
  ["scope_mismatch", "take_discarded"],
];

function swapped<T>(value: T, from: string, to: string): T {
  if (value === from) return to as T;
  if (Array.isArray(value)) {
    return value.map((item) => swapped(item, from, to)) as T;
  }
  if (typeof value !== "object" || !value || value instanceof Uint8Array) {
    return value;
  }
  return Object.fromEntries(
    Object.entries(value).map(([key, item]) => [key, swapped(item, from, to)]),
  ) as T;
}

/**
 * Every record, once for each thing the broker may last have said. One trouble
 * at a time, in any order, covers the pauses: two at once only settle which the
 * broker names. Endings last, so two of those are also walked at once.
 */
export function reachable(): Record_[] {
  const records = new Map<string, Record_>();
  walk(records, 1, true);
  walk(records, 2, false);
  const found = [...records.values()];
  const alike = ALIKE.flatMap(([from, to]) =>
    found
      .filter((record) => JSON.stringify(record).includes(`"${from}"`))
      .map((record) => swapped(record, from, to)),
  );
  return [...found, ...alike];
}

/**
 * What the broker, with this trouble, says of a new upload and of one it has
 * reserved. For rows about one link read side by side.
 */
export function saysUnder(changes: Partial<Trouble>): Verdict {
  const trouble = { ...NO_TROUBLE, ...changes };
  const said = (live: boolean): Refused | null => {
    const envelope = live ? startEnvelope(HEADER, NOW) : null;
    const from = decide({ trouble, envelope }, live ? "presign" : "fresh");
    const open =
      from.kind === "grant" || (live && FRESH_ONLY.includes(from.reason));
    return open ? null : refusal(from.reason, from.revocation);
  };
  return { upload: said(true), fresh: said(false) };
}

/** The record of a file never asked about, or asked about once. */
export function recordOf(
  state: WireState | null,
  heardAt: number | null,
  next: Refused | null,
): Attempt {
  const { attempt } = first();
  if (heardAt === null) return attempt;
  return reduce(attempt, {
    type: "reply",
    reply: {
      kind: "ok",
      snapshot: { attempt: "h", state, next: next ?? { kind: "grant" } },
    },
    call: "status",
    ...inTurn(),
    linkSecret: LINK.linkSecret,
    atMs: heardAt,
  });
}
