import { describe, expect, it } from "vitest";
import { inTurn } from "../../test/inbox/stamps";
import { savedMacFor } from "./keys";
import {
  REASON_CLASS,
  REFUSAL_REASONS,
  REVOCATION_KINDS,
  type ReceiptPhase,
  type Refused,
  type WireState,
} from "./policy";
import {
  COPY_WAITING_HOST,
  COPY_WITHDRAWN,
  HINT_ASK_HOST,
  HINT_NO_COPY,
  HINT_SEND_AGAIN,
  HINT_UNREACHABLE,
  HINT_UNREACHABLE_KEEP,
} from "./receipt";
import type { Attempt, LinkRecord, Withdrawal } from "./records";
import { type ReplyEvent, reduce } from "./reduce";
import type { FileFact, FileProbe } from "./source";
import { blockedItems, type InboxItem, itemsOf, type ViewWorld } from "./view";
import { XWING_PK_LEN } from "./wire";

const GUEST = "sess-1/p_0a1b2c3d";
const NOW = 1_000_000;
const PATH = "keeper.wav";
const SEGMENT = `${GUEST}/0/0/aa`;
const TAKE = `${GUEST}/0`;
const LINK: LinkRecord = {
  key: `${GUEST}/cap/keys`,
  capabilityId: "cap",
  linkSecret: new Uint8Array(32).fill(1),
  inboxPk: new Uint8Array(XWING_PK_LEN),
  recoveryPk: new Uint8Array(XWING_PK_LEN),
  sessionId: "sess-1",
  participantId: "p_0a1b2c3d",
  accepted: { textSha256: "", atMs: 1 },
  openedAtMs: 1,
};
const ENVELOPE = new Uint8Array(16).fill(2);
const FILE_SHA = new Uint8Array(32).fill(3);

const refused = (
  reason: Refused["reason"],
  revocation: Refused["revocation"] = null,
): Refused => ({ kind: "refused", reason, revocation });
const closed = (
  cause: Extract<WireState, { kind: "closed" }>["cause"],
  detail: string | null = null,
): WireState => ({ kind: "closed", cause, detail });
const uploading: WireState = {
  kind: "uploading",
  parts: [],
  manifestStaged: false,
};
const GRANT = { kind: "grant" } as const;

type Record = {
  state: WireState | null;
  next?: Refused;
  ended?: Attempt["ended"];
  proven?: boolean;
  refused?: Refused;
};

const RECORDS: { readonly [name: string]: Record | null } = {
  none: null,
  unreserved: { state: null },
  unreserved_expired: {
    state: null,
    next: refused("expired"),
    refused: refused("expired"),
  },
  unreserved_removed: { state: null, next: refused("revoked", "removed") },
  uploading: { state: uploading },
  paused_expired: {
    state: uploading,
    next: refused("expired"),
    refused: refused("expired"),
  },
  stuck: { state: uploading, refused: refused("part_invalid") },
  ended_closed: { state: uploading, ended: refused("attempt_closed") },
  ended_conflict: { state: uploading, ended: refused("part_conflict") },
  source_changed: { state: uploading, ended: "source_changed" },
  abandoned: { state: closed("abandoned") },
  abandoned_expired: { state: closed("abandoned"), next: refused("expired") },
  key_retired: { state: closed("key_retired") },
  damaged: { state: closed("damaged") },
  expired: { state: closed("expired") },
  expired_removed: {
    state: closed("expired"),
    next: refused("revoked", "removed"),
  },
  not_accepted: { state: closed("refused", "participant_removed") },
  staged: { state: { kind: "staged" } as WireState },
  saved: {
    state: {
      kind: "saved",
      savedMac: savedMacFor(LINK.linkSecret, ENVELOPE, FILE_SHA),
    },
    proven: true,
  },
};

function attemptOf(record: Record): Attempt {
  /* The reducer drops the key once nothing more can be sent. */
  const open = record.state === null || record.state.kind === "uploading";
  return {
    headerHash: "h",
    frozen: {
      v: 1,
      capabilityId: "cap",
      linkKey: LINK.key,
      segmentKey: SEGMENT,
      takeIndex: 0,
      segmentIndex: 0,
      kind: "keeper",
      takeRef: new Uint8Array(16),
      envelopeId: ENVELOPE,
      wavPath: PATH,
      fileSha256: FILE_SHA,
      wavByteLength: 644,
      header: new Uint8Array(0),
    },
    sealing:
      open && !record.ended
        ? { ck: ENVELOPE, manifest: ENVELOPE, partSha256: [] }
        : null,
    checksum: "",
    last:
      record.state === null && !record.next && !record.ended
        ? null
        : { attempt: "h", state: record.state, next: record.next ?? GRANT },
    ended: record.ended ?? null,
    refused: record.refused ?? null,
    proven: record.proven ?? false,
    terminalAtMs: null,
  };
}

const PROBES = [
  "present",
  "unknown",
  "absent",
  "reclaimed",
  "replaced",
] as const;
const NETS = ["heard", "silent", "offline"] as const;
const WITHDRAWALS = ["none", "pending", "confirmed"] as const;

type Case = {
  hostReachable: boolean;
  net: (typeof NETS)[number];
  probe: FileProbe;
  record: string;
  withdrawal: (typeof WITHDRAWALS)[number];
  unusable: boolean;
};

function fileOf(probe: FileProbe, record: Record | null): FileFact {
  const source = {
    kind: "keeper" as const,
    takeIndex: 0,
    segmentIndex: 0,
    wavPath: PATH,
    joinOffsetMs: null,
  };
  const none = { source, segmentKey: null, size: 0, version: "" };
  if (probe === "absent" || probe === "reclaimed") {
    return { ...none, gone: true };
  }
  if (probe === "unknown") {
    return { ...none, source: { ...source, unreadable: true } };
  }
  const segmentKey =
    probe === "replaced" || !record ? `${GUEST}/0/0/bb` : SEGMENT;
  return { source, segmentKey, size: 644, version: "v" };
}

function worldOf(c: Case): ViewWorld {
  const record = RECORDS[c.record] ?? null;
  const attempt = record ? attemptOf(record) : null;
  const withdrawals = new Map<string, Withdrawal>();
  if (c.withdrawal !== "none") {
    withdrawals.set(TAKE, {
      key: TAKE,
      atMs: 1,
      confirmed: c.withdrawal === "confirmed" ? [LINK.key] : [],
    });
  }
  return {
    nowMs: NOW,
    online: c.net !== "offline",
    offlineSince: c.net === "offline" ? NOW - 60_000 : null,
    hostReachable: c.hostReachable,
    guest: GUEST,
    links: [LINK],
    linkInForce: LINK,
    attempts: attempt ? [attempt] : [],
    current: new Map(attempt ? [[SEGMENT, "h"]] : []),
    lost: new Set(),
    files: [fileOf(c.probe, record)],
    withdrawals,
    restarts: new Set(),
    probes: new Map([["h", c.probe]]),
    status: {
      silentSince: c.net === "silent" ? NOW - 60_000 : null,
      answeredAtMs: NOW - 120_000,
      items: {},
      unusable: c.unusable
        ? {
            [PATH]: {
              segmentKey: SEGMENT,
              takeIndex: 0,
              segmentIndex: 0,
              kind: "keeper",
              wavByteLength: 644,
            },
          }
        : {},
    },
  };
}

function cases(): Case[] {
  const all: Case[] = [];
  for (const hostReachable of [false, true])
    for (const net of NETS)
      for (const probe of PROBES)
        for (const record of Object.keys(RECORDS))
          for (const withdrawal of WITHDRAWALS)
            for (const unusable of record === "none" ? [false, true] : [false])
              all.push({
                hostReachable,
                net,
                probe,
                record,
                withdrawal,
                unusable,
              });
  return all;
}

const onDisk = (probe: FileProbe) =>
  probe === "present" || probe === "unknown" || probe === "replaced";

/** Every way a row's words can be contradicted by what is true now. */
function broken(c: Case, rows: InboxItem[]): string[] {
  const record = RECORDS[c.record] ?? null;
  const out: string[] = [];
  const withdrawn = c.withdrawal !== "none";
  const blocking =
    record?.refused ?? (c.record.endsWith("expired") && record?.next);
  if (!record && !onDisk(c.probe) && rows.length) out.push("row for no file");
  if (withdrawn && onDisk(c.probe) && !rows.length) out.push("vanished");
  /* A new recording reads for itself, beside the audio it replaced. */
  const fresh = rows.filter((row) => row.attemptId === null);
  const again = !!record && withdrawn && c.probe === "replaced";
  if (again && fresh[0]?.receipt.text !== COPY_WITHDRAWN) {
    out.push("new recording not Withdrawn");
  }
  if (rows.length > (again ? 2 : 1) && withdrawn) {
    out.push("two rows for one take");
  }
  if (!record && withdrawn && onDisk(c.probe)) {
    if (rows[0]?.receipt.text !== COPY_WITHDRAWN) out.push("not Withdrawn");
  }
  for (const { receipt, attemptId } of rows) {
    const { text, hint, offersRetry } = receipt;
    if (c.hostReachable) {
      if (text === COPY_WAITING_HOST) out.push("waiting for a reachable host");
      if (offersRetry) out.push("Send again while reachable");
      if (![HINT_NO_COPY, HINT_ASK_HOST, ""].includes(hint)) {
        out.push(`hint while reachable: ${hint}`);
      }
    }
    if (hint === HINT_UNREACHABLE) {
      if (blocking && attemptId) out.push("says it continues though refused");
      if (withdrawn) out.push("says it continues though withdrawn");
    }
    if (withdrawn) {
      if (offersRetry) out.push("Send again after Withdraw");
      if (text === COPY_WAITING_HOST) out.push("waits though withdrawn");
      if (hint === HINT_UNREACHABLE_KEEP)
        out.push("send again though withdrawn");
    }
    if (offersRetry && (c.probe !== "present" || c.net === "silent")) {
      out.push("Send again that cannot work");
    }
  }
  return out;
}

describe("a removal", () => {
  it("leaves an expired row Expired, with Save and no Send again", () => {
    const [row] = itemsOf(
      worldOf({
        hostReachable: false,
        net: "heard",
        probe: "present",
        record: "expired_removed",
        withdrawal: "none",
        unusable: false,
      }),
    );

    expect(row?.receipt).toMatchObject({
      text: "Expired, your recording is still on this device",
      offersLocalSave: true,
      offersRetry: false,
    });
  });

  it("leaves a staged row waiting beside a sibling it refused", () => {
    const world = worldOf({
      hostReachable: false,
      net: "heard",
      probe: "present",
      record: "staged",
      withdrawal: "none",
      unusable: false,
    });
    const staged = world.attempts[0] as Attempt;
    const other = attemptOf({
      state: null,
      next: refused("revoked", "removed"),
    });
    const segmentKey = `${GUEST}/1/0/cc`;
    const wavPath = "second.wav";
    const sibling = {
      ...other,
      headerHash: "i",
      frozen: { ...other.frozen, takeIndex: 1, segmentKey, wavPath },
    };
    const first = world.files[0] as FileFact;
    const source = { ...first.source, takeIndex: 1, wavPath };
    const file = { ...first, source, segmentKey };

    const rows = itemsOf({
      ...world,
      attempts: [staged, sibling],
      files: [...world.files, file],
      current: new Map([...world.current, [segmentKey, "i"]]),
      probes: new Map([...world.probes, ["i", "present"]]),
    });

    expect(rows.find((row) => row.attemptId === "h")?.receipt.text).toBe(
      "Waiting for host to pick up",
    );
    expect(rows.find((row) => row.attemptId === "i")?.receipt.phase).toBe(
      "not_accepted",
    );
  });
});

describe("every row against every condition", () => {
  it("never says what current conditions contradict", () => {
    const found = new Map<string, Case>();
    for (const c of cases()) {
      for (const what of broken(c, itemsOf(worldOf(c)))) {
        if (!found.has(what)) found.set(what, c);
      }
    }
    expect(Object.fromEntries(found)).toEqual({});
  });

  it("holds for rows kept while the database cannot be read", () => {
    const found = new Map<string, Case>();
    for (const c of cases().filter((each) => !each.hostReachable)) {
      const before = itemsOf(worldOf(c));
      const copies = new Map([
        [
          "h",
          c.probe === "present" || c.probe === "unknown" ? c.probe : "absent",
        ] as const,
      ]);
      for (const hostReachable of [false, true]) {
        const rows = blockedItems(before, copies, hostReachable);
        for (const row of rows) {
          const { text, phase } = row.receipt;
          const was = before.find((b) => b.segmentKey === row.segmentKey);
          if (was?.receipt.phase === "uploading" && !row.withdrawPending) {
            if (text === COPY_WAITING_HOST) found.set("blames the host", c);
            if (phase !== "uploading") found.set("changed phase", c);
          }
          if (hostReachable && text === COPY_WAITING_HOST) {
            found.set("waiting for a reachable host", c);
          }
        }
      }
    }
    expect(Object.fromEntries(found)).toEqual({});
  });
});

/* Every refusal against what its row promises, however and whenever it is read. */

const ANSWERS: readonly Refused[] = REFUSAL_REASONS.flatMap((reason) =>
  reason === "revoked"
    ? REVOCATION_KINDS.map((kind) => refused(reason, kind))
    : [refused(reason)],
);

/** The cause of each answer that says the upload will never be accepted. */
const ENDINGS: { readonly [name: string]: ReceiptPhase } = {
  "revoked:link": "not_accepted",
  "revoked:removed": "not_accepted",
  "revoked:tombstone": "not_accepted",
  "revoked:consent": "not_agreed",
  "revoked:guest_withdrew": "withdrawn",
  "revoked:key_retired": "free_path",
  key_mismatch: "free_path",
  attempt_closed: "free_path",
  not_uploading: "free_path",
  not_reserved: "free_path",
  part_conflict: "free_path",
};
/** Lasting refusals that a fresh header's answer also means for one reserved. */
const ALSO_RESERVED = [
  "expired",
  "no_entitlement",
  "out_of_scope",
  "unknown_suite",
];

const STATES: { readonly [name: string]: WireState | null } = {
  unreserved: null,
  uploading,
  staged: { kind: "staged" },
  abandoned: closed("abandoned"),
  damaged: closed("damaged"),
  not_accepted: closed("refused", "participant_removed"),
};
const PAST: { readonly [name: string]: ReceiptPhase } = {
  staged: "waiting_for_host",
  abandoned: "free_path",
  damaged: "damaged",
  not_accepted: "not_accepted",
};

/**
 * How the client came to hold an answer: named by a status reply, as the
 * refusal of a call, or by a status reply after an earlier pause.
 */
const ARRIVALS = ["named", "refusal", "after_pause"] as const;

/** What the reducer keeps of the answer. */
function store(
  state: WireState | null,
  answer: Refused,
  arrival: (typeof ARRIVALS)[number],
): Attempt {
  const heard = (attempt: Attempt, next: Refused, refusal: boolean) =>
    reduce(attempt, {
      type: "reply",
      reply: {
        ...(refusal ? { kind: "refused", refused: next } : { kind: "ok" }),
        snapshot: { attempt: "h", state, next },
      },
      call: refusal ? "upload" : "status",
      ...inTurn(),
      linkSecret: LINK.linkSecret,
      atMs: NOW,
    } as ReplyEvent);
  let attempt = attemptOf({ state: null });
  if (arrival === "after_pause") {
    attempt = heard(attempt, refused("capacity"), true);
  }
  return heard(attempt, answer, arrival === "refusal");
}

type Promise_ = {
  state: string;
  answer: Refused;
  arrival: (typeof ARRIVALS)[number];
  otherLink: boolean;
};

/**
 * After an upload was refused for capacity, what leaves it paused beside an
 * answer that pauses any upload: the same again, and what no status can say.
 */
const STILL_PAUSED = ["capacity", "part_invalid", "presign_unavailable"];

/** The one phase of the row, or null when the upload simply goes on. */
function promised(c: Promise_): ReceiptPhase | null {
  const { state, answer, arrival, otherLink } = c;
  const name = answer.revocation
    ? `${answer.reason}:${answer.revocation}`
    : answer.reason;
  const past = PAST[state];
  if (past) {
    /* A closed upload that could go again reads a named revocation instead. */
    const again = state === "abandoned" || state === "damaged";
    const revocation =
      answer.reason === "revoked" || answer.reason === "key_mismatch";
    const final =
      ["removed", "consent", "tombstone", "guest_withdrew"].includes(
        answer.revocation ?? "",
      ) || !otherLink;
    return again && revocation && final ? (ENDINGS[name] ?? past) : past;
  }
  const reason = REASON_CLASS[answer.reason];
  const ending = ENDINGS[name];
  if (ending) {
    /* An old link's answer says nothing about the newer one, so it goes on. */
    const lifted =
      arrival !== "refusal" &&
      otherLink &&
      !["removed", "consent", "tombstone", "guest_withdrew"].includes(
        answer.revocation ?? "",
      );
    return lifted ? null : ending;
  }
  if (
    arrival === "after_pause" &&
    state === "uploading" &&
    STILL_PAUSED.includes(answer.reason)
  ) {
    return "paused";
  }
  if (reason === "temporary") return null;
  /* The newer link takes over no upload the host's plan or a part has stopped. */
  const taken = ["expired", "over_budget", "out_of_scope"];
  if (otherLink && (state === "unreserved" || taken.includes(answer.reason))) {
    return null;
  }
  if (state === "unreserved") return "free_path";
  if (arrival !== "refusal" && !ALSO_RESERVED.includes(answer.reason)) {
    return null;
  }
  return "paused";
}

function answeredRows(c: Promise_) {
  const attempt = store(STATES[c.state] ?? null, c.answer, c.arrival);
  const newer = { ...LINK, key: `${GUEST}/cap2/keys` };
  const seen: { where: string; row: InboxItem | undefined }[] = [];
  for (const net of NETS) {
    const base = worldOf({
      hostReachable: false,
      net,
      probe: "present",
      record: "uploading",
      withdrawal: "none",
      unusable: false,
    });
    const [row] = itemsOf({
      ...base,
      attempts: [attempt],
      links: c.otherLink ? [LINK, newer] : [LINK],
      linkInForce: c.otherLink ? newer : LINK,
    });
    seen.push({ where: net, row });
  }
  return seen;
}

function promises(): Promise_[] {
  return Object.keys(STATES).flatMap((state) =>
    ANSWERS.flatMap((answer) =>
      ARRIVALS.flatMap((arrival) =>
        /* Only a status reply can name an answer after a pause. */
        [false, true].map((otherLink) => ({
          state,
          answer,
          arrival,
          otherLink,
        })),
      ),
    ),
  );
}

describe("every stored answer against what its row promises", () => {
  it("names every ended reason and revocation kind", () => {
    const ended = ANSWERS.filter((a) => REASON_CLASS[a.reason] === "ended");
    expect(
      ended.map((a) => [a.reason, a.revocation].filter(Boolean).join(":")),
    ).toEqual(expect.arrayContaining(Object.keys(ENDINGS)));
    expect(ended).toHaveLength(Object.keys(ENDINGS).length);
  });

  it("reads the same heard, silent and offline", () => {
    const wrong: string[] = [];
    for (const c of promises()) {
      const phase = promised(c);
      const { state, answer, arrival, otherLink } = c;
      const name = [
        state,
        answer.reason,
        answer.revocation,
        arrival,
        otherLink ? "old link" : "own link",
      ].join(" ");
      for (const { where, row } of answeredRows(c)) {
        if (!row) {
          wrong.push(`${name} ${where}: no row`);
          continue;
        }
        const { receipt } = row;
        /* Nothing is reserved yet, so an answered broker reads as the free path. */
        const asFreePath =
          phase === null &&
          state === "unreserved" &&
          REASON_CLASS[answer.reason] === "temporary" &&
          receipt.phase === "free_path";
        if (asFreePath && where.startsWith("heard")) continue;
        const goesOn =
          receipt.phase === "uploading" || receipt.hint === HINT_UNREACHABLE;
        if (phase === null) {
          if (!goesOn) wrong.push(`${name} ${where}: ${receipt.text}`);
          continue;
        }
        if (receipt.phase !== phase || goesOn) {
          wrong.push(`${name} ${where}: ${receipt.phase} ${receipt.hint}`);
        }
        /* Only a closed or ended upload may be offered again. */
        if (receipt.offersRetry) {
          expect(receipt.hint).toBe(HINT_SEND_AGAIN);
          expect(phase).not.toBe("paused");
        }
      }
    }
    expect(wrong).toEqual([]);
  });
});

/* Two endings, one after the other: the one that cannot be undone is read. */

const FINAL = ["removed", "consent", "tombstone", "guest_withdrew"];
/** An unfinished upload's own ending, then what a later status names. */
const FIRST = ["source_changed", ...Object.keys(ENDINGS)];

const answerOf = (name: string): Refused => {
  const [reason, kind] = name.split(":");
  return refused(
    reason as Refused["reason"],
    (kind ?? null) as Refused["revocation"],
  );
};

/** 3: no new link lifts it. 2: a new link does. 1: Send again does. */
function rank(name: string): number {
  if (FINAL.includes(name.split(":")[1] ?? "")) return 3;
  if (["revoked:link", "revoked:key_retired", "key_mismatch"].includes(name)) {
    return 2;
  }
  return 1;
}

function twoEndings(
  state: "unreserved" | "uploading",
  first: string,
  later: string,
  otherLink: boolean,
): string[] {
  const snapshot = (next: Refused) => ({
    attempt: "h",
    state: STATES[state] ?? null,
    next,
  });
  let attempt = attemptOf({ state: null });
  if (first === "source_changed") {
    attempt = reduce(attempt, { type: "source_changed", atMs: NOW });
  } else {
    const answer = answerOf(first);
    attempt = reduce(attempt, {
      type: "reply",
      reply: { kind: "refused", refused: answer, snapshot: snapshot(answer) },
      call: "upload",
      ...inTurn(),
      linkSecret: LINK.linkSecret,
      atMs: NOW,
    });
  }
  attempt = reduce(attempt, {
    type: "reply",
    reply: { kind: "ok", snapshot: snapshot(answerOf(later)) },
    call: "status",
    ...inTurn(),
    linkSecret: LINK.linkSecret,
    atMs: NOW,
  });
  /* An old link's later answer counts only when it is final. */
  const counts = !otherLink || rank(later) === 3;
  /* A changed file is offered to no link, so only a final one says more. */
  const own = first === "source_changed" ? 2 : rank(first);
  const wins = counts && rank(later) > own;
  const phase = wins
    ? ENDINGS[later]
    : first === "source_changed"
      ? "free_path"
      : ENDINGS[first];
  const newer = { ...LINK, key: `${GUEST}/cap2/keys` };
  const wrong: string[] = [];
  for (const net of NETS) {
    const base = worldOf({
      hostReachable: false,
      net,
      probe: "present",
      record: "uploading",
      withdrawal: "none",
      unusable: false,
    });
    const [row] = itemsOf({
      ...base,
      attempts: [attempt],
      links: otherLink ? [LINK, newer] : [LINK],
      linkInForce: otherLink ? newer : LINK,
      status: { ...base.status, items: {} },
    });
    if (row?.receipt.phase !== phase) {
      wrong.push(
        `${state} ${first} then ${later}${otherLink ? " old link" : ""} ` +
          `${net}: ${row?.receipt.phase} ${row?.receipt.text}`,
      );
    }
  }
  return wrong;
}

describe("two endings for one upload", () => {
  const later = REVOCATION_KINDS.map((kind) => `revoked:${kind}`);

  it("never hides the one that cannot be undone", () => {
    const wrong: string[] = [];
    for (const state of ["unreserved", "uploading"] as const)
      for (const first of FIRST)
        for (const second of later)
          for (const otherLink of [false, true]) {
            wrong.push(...twoEndings(state, first, second, otherLink));
          }
    expect(wrong).toEqual([]);
  });

  it("reads a final revocation over a closed retired key", () => {
    for (const second of later) {
      const attempt = attemptOf({
        state: closed("key_retired"),
        next: answerOf(second),
      });
      const base = worldOf({
        hostReachable: false,
        net: "heard",
        probe: "present",
        record: "key_retired",
        withdrawal: "none",
        unusable: false,
      });
      const [row] = itemsOf({ ...base, attempts: [attempt] });
      expect(row?.receipt.phase).toBe(
        rank(second) === 3 ? ENDINGS[second] : "free_path",
      );
    }
  });
});
