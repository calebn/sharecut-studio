import { describe, expect, it } from "vitest";
import { savedMacFor } from "./keys";
import type { Refused, WireState } from "./policy";
import type { Attempt, LinkRecord } from "./records";
import {
  aboutLink,
  linkReplied,
  type ReplyEvent,
  reduce,
  stateRank,
} from "./reduce";
import { finalRefusal } from "./renewal";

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

  it("keeps a refusal against calls that went out before it", () => {
    const state = {
      kind: "uploading",
      parts: [],
      manifestStaged: false,
    } as const;
    const next = { kind: "grant" } as const;
    const refused = {
      kind: "refused",
      reason: "part_invalid",
      revocation: null,
    } as const;
    const snapshot = { attempt: "h", state, next };
    const told = reduce(fresh, {
      ...reply(state),
      reply: { kind: "refused", refused, snapshot },
      call: "upload",
    });
    const heard = (call: ReplyEvent["call"]) =>
      reduce(told, { ...reply(state), call }).refused;
    expect(heard("overtaken")).toEqual(refused);
    expect(heard("status")).toEqual(refused);
    expect(heard("upload")).toBeNull();
  });
});

const no = (
  reason: Refused["reason"],
  revocation: Refused["revocation"] = null,
): Refused => ({ kind: "refused", reason, revocation });

/** Null is a grant. The rest are each a way the broker refuses a presign. */
const DECISIONS: readonly (Refused | null)[] = [
  null,
  no("presign_unavailable"),
  no("part_invalid"),
  no("entitlement_unavailable"),
  no("expired"),
  no("over_quota"),
  no("over_budget"),
  no("out_of_scope"),
  no("attempt_closed"),
  no("key_mismatch"),
  no("revoked", "link"),
  no("revoked", "key_retired"),
  no("revoked", "consent"),
  no("revoked", "guest_withdrew"),
];

/** Of a presign alone, so a new header would still be granted. */
const OF_THE_PART = new Set([
  "presign_unavailable",
  "part_invalid",
  "attempt_closed",
]);

const uploading = (...parts: number[]): WireState => ({
  kind: "uploading",
  parts,
  manifestStaged: false,
});

function presigned(decision: Refused | null): ReplyEvent["reply"] {
  const next =
    decision && !OF_THE_PART.has(decision.reason)
      ? decision
      : ({ kind: "grant" } as const);
  const snapshot = { attempt: "h", state: uploading(), next };
  return decision
    ? { kind: "refused", refused: decision, snapshot }
    : { kind: "ok", snapshot };
}

const link: LinkRecord = {
  key: "k",
  capabilityId: "c",
  linkSecret,
  inboxPk: new Uint8Array(32),
  recoveryPk: new Uint8Array(32),
  sessionId: "s",
  participantId: "p",
  accepted: null,
  openedAtMs: 1,
};

/** The status a run opens with, then its parts' replies as they arrive. */
function run(arrivals: readonly (Refused | null)[]) {
  let attempt = fresh;
  let heard = link;
  let refusedOnce = false;
  const events: ReplyEvent[] = [
    reply(uploading()),
    ...arrivals.map(
      (decision): ReplyEvent => ({
        ...reply(null),
        reply: presigned(decision),
        call: "upload",
      }),
    ),
  ];
  for (const event of events) {
    /* As `send` marks them: after the run's first refusal. */
    const call = refusedOnce ? "overtaken" : event.call;
    if (event.call === "upload" && event.reply.kind === "refused") {
      refusedOnce = true;
    }
    attempt = reduce(attempt, { ...event, call });
    heard = linkReplied(heard, { ...event, call });
  }
  const { last, ended, refused } = attempt;
  return { next: last?.next, ended, refused, said: heard.said };
}

function orders<T>(items: readonly T[]): T[][] {
  if (items.length < 2) return [[...items]];
  return items.flatMap((item, at) =>
    orders(items.filter((_, i) => i !== at)).map((rest) => [item, ...rest]),
  );
}

/** Every pair and triple, a grant only before the refusals, as sent. */
function sentRuns(): (Refused | null)[][] {
  const pairs = DECISIONS.flatMap((a) => DECISIONS.map((b) => [a, b]));
  const triples = pairs.flatMap((pair) => DECISIONS.map((c) => [...pair, c]));
  return [...pairs, ...triples].filter((sent) =>
    sent.every((decision, at) => !(at && sent[at - 1] && !decision)),
  );
}

const rank = (answer: Refused | null | undefined): number =>
  answer?.revocation ? (finalRefusal(answer) ? 2 : 1) : 0;
const top = (answers: readonly (Refused | null)[]) =>
  Math.max(0, ...answers.map(rank));

describe("replies to parts sent together, in every order", () => {
  it("let the later decision win over every grant sent before it", () => {
    const wrong: string[] = [];
    for (const sent of sentRuns()) {
      const refusals = sent.filter((decision) => decision !== null);
      if (refusals.length !== 1) continue;
      const wanted = JSON.stringify(run(sent));
      for (const arrivals of orders(sent)) {
        if (JSON.stringify(run(arrivals)) !== wanted) {
          wrong.push(JSON.stringify(arrivals));
        }
      }
    }
    expect(wrong).toEqual([]);
  });

  it("never lose a refusal to a grant, nor what nothing takes back", () => {
    const wrong: string[] = [];
    for (const sent of sentRuns()) {
      const refusals = sent.filter((decision) => decision !== null);
      if (!refusals.length) continue;
      const ends = refusals.filter((r) =>
        ["revoked", "attempt_closed", "key_mismatch"].includes(r.reason),
      );
      const onLink = refusals.filter((r) => aboutLink(r));
      const inNext = refusals.filter((r) => !OF_THE_PART.has(r.reason));
      for (const arrivals of orders(sent)) {
        const { next, ended, refused, said } = run(arrivals);
        const first = arrivals.find((decision) => decision !== null);
        const fail = (what: string) =>
          wrong.push(`${what} ${JSON.stringify(arrivals)}`);
        if (ends.length) {
          if (!ended || ended === "source_changed") fail("no ending");
          else if (rank(ended) !== top(ends)) fail("weaker ending");
          if (refused !== null) fail("held up and ended");
        } else if (refused?.reason !== first?.reason) {
          fail("refused replaced");
        }
        const named = next?.kind === "refused" ? next : null;
        if (rank(named) !== top(inNext)) fail("next lost a revocation");
        if (first && !OF_THE_PART.has(first.reason) && !named) {
          fail("next back to a grant");
        }
        if (rank(said) !== top(onLink)) fail("link lost a revocation");
        const early = first && aboutLink(first);
        if (early && !top(onLink) && said?.reason !== early.reason) {
          fail("link replaced");
        }
        if (early === null && !top(onLink) && said) fail("link replaced");
      }
    }
    expect(wrong).toEqual([]);
  });

  it("still take the progress a late reply brings, and nothing staler", () => {
    const late = (held: WireState, incoming: WireState) =>
      reduce(reduce(fresh, reply(held)), {
        ...reply(incoming),
        call: "overtaken",
      }).last?.state;
    expect(late(uploading(0), uploading(1))).toEqual(uploading(0, 1));
    expect(late(uploading(0), { kind: "staged" })).toEqual({ kind: "staged" });
    for (const held of STATES) {
      for (const incoming of STATES) {
        if (!held.state || !incoming.state) continue;
        if (held.state.kind === "uploading") continue;
        const higher =
          stateRank(incoming.state, incoming.proven) >
          stateRank(held.state, held.proven);
        const wanted = higher ? incoming.state : held.state;
        expect(late(held.state, incoming.state)).toEqual(wanted);
      }
    }
  });
});
