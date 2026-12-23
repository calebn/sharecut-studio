import { describe, expect, it } from "vitest";
import { savedMacFor } from "./keys";
import type { Refused, WireState } from "./policy";
import {
  COPY_WAITING_HOST,
  COPY_WITHDRAWN,
  HINT_ASK_HOST,
  HINT_NO_COPY,
  HINT_UNREACHABLE,
  HINT_UNREACHABLE_KEEP,
} from "./receipt";
import type { Attempt, ItemStatus, LinkRecord, Withdrawal } from "./records";
import type { FileFact, FileProbe } from "./source";
import { blockedItems, type InboxItem, itemsOf, type ViewWorld } from "./view";

const GUEST = "sess-1/p_0a1b2c3d";
const NOW = 1_000_000;
const PATH = "keeper.wav";
const SEGMENT = `${GUEST}/0/0/aa`;
const TAKE = `${GUEST}/0`;
const LINK: LinkRecord = {
  key: `${GUEST}/cap/keys`,
  capabilityId: "cap",
  linkSecret: new Uint8Array(32).fill(1),
  inboxPk: new Uint8Array(32),
  recoveryPk: new Uint8Array(32),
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
  item?: ItemStatus;
};

const RECORDS: { readonly [name: string]: Record | null } = {
  none: null,
  unreserved: { state: null },
  unreserved_expired: { state: null, next: refused("expired") },
  unreserved_removed: { state: null, next: refused("revoked", "removed") },
  uploading: { state: uploading },
  paused_expired: {
    state: uploading,
    next: refused("expired"),
    item: { refused: refused("expired") },
  },
  paused_reloaded: { state: uploading, next: refused("expired") },
  stuck: { state: uploading, item: { refused: refused("part_invalid") } },
  ended_closed: { state: uploading, ended: refused("attempt_closed") },
  ended_conflict: { state: uploading, ended: refused("part_conflict") },
  source_changed: { state: uploading, ended: "source_changed" },
  abandoned: { state: closed("abandoned") },
  abandoned_expired: { state: closed("abandoned"), next: refused("expired") },
  key_retired: { state: closed("key_retired") },
  damaged: { state: closed("damaged") },
  expired: { state: closed("expired") },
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
    sealing: null,
    checksum: "",
    last:
      record.state === null && !record.next && !record.ended
        ? null
        : { attempt: "h", state: record.state, next: record.next ?? GRANT },
    ended: record.ended ?? null,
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
      items: record?.item ? { h: record.item } : {},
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
    record?.item?.refused ?? (c.record.endsWith("expired") && record?.next);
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
