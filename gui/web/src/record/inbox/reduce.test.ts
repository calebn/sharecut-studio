import { describe, expect, it } from "vitest";
import { savedMacFor } from "./keys";
import type { WireState } from "./policy";
import type { Attempt } from "./records";
import { type ReplyEvent, reduce, stateRank } from "./reduce";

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
