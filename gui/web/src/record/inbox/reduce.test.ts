import { describe, expect, it } from "vitest";
import { inTurn } from "../../test/inbox/stamps";
import { savedMacFor } from "./keys";
import type { Refused, WireState } from "./policy";
import type { Attempt, LinkRecord } from "./records";
import { linkReplied, type ReplyEvent, reduce, stateRank } from "./reduce";
import { XWING_PK_LEN } from "./wire";

const linkSecret = new Uint8Array(32).fill(1);
const envelopeId = new Uint8Array(16).fill(2);
const fileSha256 = new Uint8Array(32).fill(3);

type Named = { name: string; state: WireState | null; proven: boolean };

const STATES: Named[] = [
  { name: "none", state: null, proven: false },
  {
    name: "uploading",
    state: { kind: "uploading", parts: [1], manifestStaged: false },
    proven: false,
  },
  { name: "staged", state: { kind: "staged" }, proven: false },
  { name: "picked_up", state: { kind: "picked_up" }, proven: false },
  { name: "needs_review", state: { kind: "needs_review" }, proven: false },
  {
    name: "unproven saved",
    state: { kind: "saved", savedMac: new Uint8Array(32) },
    proven: false,
  },
  {
    name: "closed",
    state: { kind: "closed", cause: "expired", detail: null },
    proven: false,
  },
  {
    name: "saved",
    state: {
      kind: "saved",
      savedMac: savedMacFor(linkSecret, envelopeId, fileSha256),
    },
    proven: true,
  },
];

const fresh: Attempt = {
  headerHash: "h",
  frozen: { envelopeId, fileSha256 } as Attempt["frozen"],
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
};

function reply(state: WireState | null, attempt = "h"): ReplyEvent {
  return {
    type: "reply",
    reply: {
      kind: "ok",
      snapshot: { attempt, state, next: { kind: "grant" } },
    },
    call: "status",
    linkSecret,
    atMs: 7,
    ...inTurn(),
  };
}

function after(held: Named, incoming: Named): Attempt {
  return reduce(reduce(fresh, reply(held.state)), reply(incoming.state));
}

describe("reduce", () => {
  it.each(
    STATES.flatMap((held) => STATES.map((incoming) => ({ held, incoming }))),
  )("$held.name then $incoming.name never goes down", ({ held, incoming }) => {
    const result = after(held, incoming);
    const state = result.last?.state ?? null;
    const wanted =
      stateRank(incoming.state, incoming.proven) >=
      stateRank(held.state, held.proven)
        ? incoming
        : held;
    expect(state?.kind).toBe(wanted.state?.kind);
    expect(result.proven).toBe(wanted.proven);
    const open = state === null || state.kind === "uploading";
    expect(result.sealing !== null).toBe(open);
    expect(result.terminalAtMs !== null).toBe(
      result.proven || state?.kind === "closed",
    );
  });

  it("keeps every part it has heard of", () => {
    const first = reduce(
      fresh,
      reply({ kind: "uploading", parts: [2], manifestStaged: true }),
    );
    const second = reduce(
      first,
      reply({ kind: "uploading", parts: [0], manifestStaged: false }),
    );
    expect(second.last?.state).toEqual({
      kind: "uploading",
      parts: [0, 2],
      manifestStaged: true,
    });
  });

  it("refuses a reply about another attempt", () => {
    expect(reduce(fresh, reply({ kind: "staged" }, "other"))).toBe(fresh);
  });

  it("does not end an attempt for its source once it is staged", () => {
    const staged = reduce(fresh, reply({ kind: "staged" }));
    const event = { type: "source_changed", atMs: 1 } as const;
    expect(reduce(staged, event)).toBe(staged);
    expect(reduce(fresh, event)).toMatchObject({
      ended: "source_changed",
      sealing: null,
    });
  });

  it("drops the content key when superseded or withdrawn", () => {
    expect(reduce(fresh, { type: "withdrawn" }).sealing).toBeNull();
    expect(reduce(fresh, { type: "superseded", atMs: 3 })).toMatchObject({
      sealing: null,
      terminalAtMs: 3,
    });
  });

  it("keeps a refusal until a call sent after it is granted", () => {
    const refused = no("part_invalid");
    const told = reduce(fresh, {
      ...reply(uploading()),
      reply: presigned(refused),
      call: "upload",
      sent: 101,
      heard: 104,
    });
    const heard = (call: ReplyEvent["call"], sent: number) =>
      reduce(told, { ...reply(uploading()), call, sent, heard: 106 }).refused;
    /* Sent before it, or after it but before its answer was in. */
    expect(heard("upload", 100)).toEqual(refused);
    expect(heard("upload", 102)).toEqual(refused);
    /* A status does not say what a presign is refused for. */
    expect(heard("status", 105)).toEqual(refused);
    expect(heard("upload", 105)).toBeNull();
  });

  it("keeps the ending the broker gave over a file that changed here", () => {
    const changed = reduce(fresh, { type: "source_changed", atMs: 1 });
    const ending = no("revoked", "consent");
    const told = { ...reply(uploading()), reply: presigned(ending) };
    expect(reduce(changed, told).ended).toEqual(ending);
  });

  it("keeps a changed file marked when a later state drops the ending", () => {
    const changed = reduce(fresh, { type: "source_changed", atMs: 1 });
    const told = {
      ...reply({ kind: "staged" }),
      reply: presigned(no("revoked", "link"), { kind: "staged" }),
    };
    expect(reduce(changed, told).ended).toBe("source_changed");
  });
});

function no(
  reason: Refused["reason"],
  revocation: Refused["revocation"] = null,
): Refused {
  return { kind: "refused", reason, revocation };
}

/** Of a presign alone, so a new header would still be granted. */
const OF_THE_PART = new Set([
  "presign_unavailable",
  "part_invalid",
  "part_conflict",
  "attempt_closed",
  "not_uploading",
]);
const GRANT = { kind: "grant" } as const;

function uploading(...parts: number[]): WireState {
  return { kind: "uploading", parts, manifestStaged: false };
}

type Said = Pick<ReplyEvent, "reply" | "call">;

/** What a call for this upload is answered. Null is a grant. */
function presigned(
  decision: Refused | null,
  state = uploading(),
): ReplyEvent["reply"] {
  const next = decision && !OF_THE_PART.has(decision.reason) ? decision : GRANT;
  const snapshot = { attempt: "h", state, next };
  return decision
    ? { kind: "refused", refused: decision, snapshot }
    : { kind: "ok", snapshot };
}

const upload = (decision: Refused | null, state?: WireState): Said => ({
  reply: presigned(decision, state),
  call: "upload",
});
const status = (next: Refused | null, state = uploading()): Said => ({
  reply: {
    kind: "ok",
    snapshot: { attempt: "h", state, next: next ?? GRANT },
  },
  call: "status",
});

const closed = (cause: "abandoned" | "expired"): WireState => ({
  kind: "closed",
  cause,
  detail: null,
});

/** Each kind of answer the rules tell apart, to either kind of call. */
const KINDS: readonly Said[] = [
  upload(null, uploading(0)),
  upload(null, uploading(1)),
  upload(null, { kind: "staged" }),
  upload(no("presign_unavailable")),
  upload(no("entitlement_unavailable")),
  upload(no("part_invalid")),
  upload(no("expired")),
  upload(no("no_entitlement")),
  upload(no("over_quota")),
  upload(no("out_of_scope")),
  upload(no("not_uploading"), { kind: "staged" }),
  upload(no("attempt_closed"), closed("abandoned")),
  upload(no("part_conflict")),
  upload(no("key_mismatch")),
  upload(no("revoked", "link")),
  upload(no("revoked", "key_retired")),
  upload(no("revoked", "consent")),
  upload(no("revoked", "guest_withdrew")),
  status(null),
  status(null, { kind: "needs_review" }),
  status(null, closed("expired")),
  status(no("expired")),
  status(no("over_quota")),
  status(no("entitlement_unavailable")),
  status(no("revoked", "link")),
  status(no("revoked", "consent")),
];

const link: LinkRecord = {
  key: "k",
  capabilityId: "c",
  linkSecret,
  inboxPk: new Uint8Array(XWING_PK_LEN),
  recoveryPk: new Uint8Array(XWING_PK_LEN),
  sessionId: "s",
  participantId: "p",
  accepted: null,
  openedAtMs: 1,
};

type Step = { at: number; does: "send" | "hear" };

/**
 * Every way in which calls sent one after another can be answered: each reply
 * comes after its own call, before or after any later call goes out.
 */
function schedules(calls: number): Step[][] {
  const out: Step[][] = [];
  const go = (steps: Step[], sent: number, open: readonly number[]) => {
    if (sent === calls && !open.length) out.push(steps);
    if (sent < calls) {
      const step: Step = { at: sent, does: "send" };
      go([...steps, step], sent + 1, [...open, sent]);
    }
    for (const at of open) {
      const rest = open.filter((other) => other !== at);
      go([...steps, { at, does: "hear" }], sent, rest);
    }
  };
  go([], 0, []);
  return out;
}

/** By call, the calls whose replies were in when it went out. */
function knownTo(steps: readonly Step[], calls: number): number[][] {
  const known: number[][] = Array.from({ length: calls }, () => []);
  const heard: number[] = [];
  for (const { at, does } of steps) {
    if (does === "hear") heard.push(at);
    else known[at] = [...heard].sort();
  }
  return known;
}

/** The records once a run's opening status and then `calls` were answered. */
function run(calls: readonly Said[], steps: readonly Step[]) {
  let now = 0;
  const hear = (said: Said, sent: number) => {
    now += 1;
    const event: ReplyEvent = {
      type: "reply",
      ...said,
      sent,
      heard: now,
      linkSecret,
      atMs: 7,
    };
    attempt = reduce(attempt, event);
    heard = linkReplied(heard, event);
  };
  let attempt = fresh;
  let heard = link;
  hear(status(null), 0);
  const sent: number[] = [];
  for (const { at, does } of steps) {
    if (does === "send") {
      now += 1;
      sent[at] = now;
    } else hear(calls[at] as Said, sent[at] as number);
  }
  const { last, ended, refused, proven, sealing } = attempt;
  return {
    state: last?.state,
    next: last?.next,
    ended,
    refused,
    proven,
    sends: sealing !== null,
    said: heard.said,
  };
}

/** Every ordered pair and triple, so every kind in every place of the order. */
function* sequences(): Generator<Said[]> {
  for (const a of KINDS) {
    for (const b of KINDS) {
      yield [a, b];
      for (const c of KINDS) yield [a, b, c];
    }
  }
}

const FINAL = ["removed", "consent", "tombstone", "guest_withdrew"];
const ENDS = ["key_mismatch", "attempt_closed", "not_uploading"];
const HICCUPS = ["presign_unavailable", "entitlement_unavailable"];
/** The order of strength, written out here and not taken from the code. */
function firm({ reason, revocation }: Refused): number {
  if (revocation) return FINAL.includes(revocation) ? 5 : 4;
  if ([...ENDS, "part_conflict"].includes(reason)) return 3;
  return HICCUPS.includes(reason) ? 1 : 2;
}

/** The strongest, and of equals the one sent last. */
function strongest(said: readonly (Refused | null)[]): Refused | null {
  return said.reduce(
    (best, one) => (one && (!best || firm(one) >= firm(best)) ? one : best),
    null,
  );
}

const refusalOf = (answer: ReplyEvent["reply"]["snapshot"]["next"]) =>
  answer.kind === "refused" ? answer : null;

describe("replies to calls that were out together", () => {
  const plans = [2, 3].map((calls) =>
    schedules(calls).map((steps) => {
      const known = knownTo(steps, calls);
      return { steps, known, group: JSON.stringify(known) };
    }),
  );

  /*
   * What a call can know is only what was in when it went out. With that the
   * same, the order in which the replies arrive must change nothing.
   */
  it("leave the same records in whatever order they arrive", () => {
    /* Three calls out at once arrive in six orders. */
    const together = plans[1]?.filter(({ known }) => !known.flat().length);
    expect(together).toHaveLength(6);
    const wrong: string[] = [];
    for (const calls of sequences()) {
      const first = new Map<string, string>();
      for (const { steps, group } of plans[calls.length - 2] ?? []) {
        const left = JSON.stringify(run(calls, steps));
        const wanted = first.get(group) ?? left;
        first.set(group, wanted);
        if (left !== wanted && wrong.length < 5) {
          wrong.push(`${JSON.stringify([calls, steps])}\n${wanted}\n${left}`);
        }
      }
    }
    expect(wrong).toEqual([]);
  }, 60_000);

  it("hold to the strongest that no later call has replaced", () => {
    const wrong: string[] = [];
    for (const calls of sequences()) {
      for (const { steps, known } of plans[calls.length - 2] ?? []) {
        const { next, said, ended } = run(calls, steps);
        const stands = (at: number, by = (_: number) => true) =>
          !known.some((heard, later) => heard.includes(at) && by(later));
        const nexts = calls.map(({ reply }) => refusalOf(reply.snapshot.next));
        const told = strongest(nexts.filter((_, at) => stands(at)));
        /* A take's own revocation says nothing of its link, either way. */
        const ofTake = (at: number) =>
          ["consent", "guest_withdrew"].includes(nexts[at]?.revocation ?? "");
        const onLink = nexts.filter(
          (one, at) =>
            one?.reason !== "out_of_scope" &&
            !ofTake(at) &&
            stands(at, (later) => !ofTake(later)),
        );
        const endings = calls.map(({ reply }) =>
          reply.kind === "refused" && firm(reply.refused) >= 3
            ? reply.refused
            : null,
        );
        const past = calls.some(
          ({ reply }) => reply.snapshot.state?.kind !== "uploading",
        );
        const ending = strongest(endings);
        const kept = past && ending && firm(ending) < 5 ? null : ending;
        const right =
          JSON.stringify([refusalOf(next ?? GRANT), said, ended]) ===
          JSON.stringify([told, strongest(onLink), kept]);
        if (!right && wrong.length < 5) {
          wrong.push(JSON.stringify([calls, steps, next, said, ended]));
        }
      }
    }
    expect(wrong).toEqual([]);
  }, 60_000);

  it("pause an upload for the lasting reason, not for the hiccup", () => {
    const hiccup = upload(no("presign_unavailable"));
    for (const reason of [
      "expired",
      "no_entitlement",
      "part_invalid",
    ] as const) {
      for (const calls of [
        [hiccup, upload(no(reason))],
        [upload(no(reason)), hiccup],
        [upload(null), hiccup, upload(no(reason))],
      ]) {
        for (const { steps, known } of plans[calls.length - 2] ?? []) {
          if (known.flat().length) continue;
          expect(run(calls, steps).refused?.reason).toBe(reason);
        }
      }
    }
  });
});
