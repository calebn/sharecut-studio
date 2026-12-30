import { describe, expect, it } from "vitest";
import {
  apply,
  type BrokerEvent,
  type CapabilityState,
  decideIntent,
  decidePresign,
  type Envelope,
  type InboxCapability,
  newCapabilityState,
  type Revocation,
  renewCapability,
  requestComplete,
  settle,
  startEnvelope,
  stateView,
} from "../../test/inbox/brokerRules";
import { fixture } from "../../test/inbox/fixtures";
import { headerHash } from "./keys";
import { fromHex, parseHeader, toHex } from "./wire";

type Step = {
  op: string;
  header: number;
  at_ms: number;
  not_after_ms: number;
  entitlement: { reason: string; capacity_bytes: number } | null;
  target: { kind: "part"; seq: number } | { kind: "manifest" };
  ct_len: number;
  ct_sha256: string;
  event: BrokerEvent;
  revocation: Revocation;
  expect: Record<string, unknown>;
};

type Trace = {
  name: string;
  capability: InboxCapability;
  registered_at_ms: number;
  not_after_ms: number;
  headers: string[];
  steps: Step[];
};

const { traces } = fixture<{ traces: Trace[] }>("broker_traces.json");

function recorded(state: Envelope) {
  return state.kind === "needs_review"
    ? { ...stateView(state), reason: state.reason }
    : stateView(state);
}

function run(trace: Trace): void {
  const headers = trace.headers.map((hex) => fromHex(hex));
  const states = new Map<number, Envelope>();
  let cap: CapabilityState = newCapabilityState(trace.not_after_ms);
  for (const [index, step] of trace.steps.entries()) {
    const label = `${trace.name} step ${index} ${step.op}`;
    const raw = headers[step.header ?? 0];
    if (!raw) throw new Error(label);
    const header = parseHeader(raw);
    const hash = toHex(headerHash(raw));
    if (step.op === "intent") {
      const answer = decideIntent(
        step.entitlement,
        trace.capability,
        cap,
        header,
        hash,
        step.at_ms,
      );
      if (answer.kind === "grant") {
        cap = answer.capState;
        if (!states.has(step.header)) {
          states.set(step.header, startEnvelope(header, step.at_ms));
        }
        expect(
          { reservation: answer.reservation, part_count: answer.partCount },
          label,
        ).toEqual(step.expect);
      } else {
        expect(
          { refused: answer.reason, kind: answer.revocation },
          label,
        ).toEqual(step.expect);
      }
    } else if (step.op === "presign") {
      const state = states.get(step.header);
      if (!state) throw new Error(label);
      const grant = decidePresign(
        { reason: "ok", capacity_bytes: 10 ** 12 },
        trace.capability,
        cap,
        state,
        step.target,
        step.ct_len,
        step.ct_sha256,
        hash,
        step.at_ms,
      );
      expect(
        grant.kind === "grant"
          ? { key: grant.key, ttl_s: grant.ttlS }
          : { refused: grant.reason, kind: grant.revocation },
        label,
      ).toEqual(step.expect);
    } else if (step.op === "event") {
      const state = states.get(step.header);
      if (!state) throw new Error(label);
      const result = apply(state, step.event, step.at_ms);
      if (result.kind === "rejected") {
        expect(
          { rejected: result.reason, state: recorded(state) },
          label,
        ).toEqual(step.expect);
      } else {
        states.set(step.header, result);
        expect({ state: recorded(result) }, label).toEqual(step.expect);
      }
    } else if (step.op === "complete" || step.op === "status") {
      const state = states.get(step.header);
      if (!state) throw new Error(label);
      const run = step.op === "complete" ? requestComplete : settle;
      const result = run(cap, state, step.at_ms);
      if (result.kind === "rejected") throw new Error(label);
      states.set(step.header, result);
      expect({ state: recorded(result) }, label).toEqual(step.expect);
    } else if (step.op === "revoke") {
      cap = {
        ...cap,
        revocations: [...cap.revocations, step.revocation],
      };
    } else if (step.op === "close_attempt") {
      cap = { ...cap, closed: new Set([...cap.closed, hash]) };
    } else if (step.op === "release") {
      const reservations = new Map(cap.reservations);
      reservations.delete(hash);
      cap = { ...cap, reservations };
    } else if (step.op === "renew") {
      cap = renewCapability(cap, step.at_ms, step.not_after_ms);
      expect({ not_after_ms: cap.notAfterMs }, label).toEqual(step.expect);
    } else {
      throw new Error(`unknown step ${label}`);
    }
  }
}

describe("a capacity that is not a whole number", () => {
  const trace = traces[0] as Trace;
  const raw = fromHex(trace.headers[0] as string);
  // NaN and undefined have no JSON form, so no shared trace can carry them.
  it.each([Number.NaN, undefined, Number.POSITIVE_INFINITY])(
    "refuses %s at intent and at presign",
    (capacity) => {
      const entitlement = { reason: "ok", capacity_bytes: capacity as number };
      const header = parseHeader(raw);
      const hash = toHex(headerHash(raw));
      const now = trace.registered_at_ms;
      const refusal = { kind: "refused", reason: "capacity" };
      const cap = newCapabilityState(trace.not_after_ms);
      expect(
        decideIntent(entitlement, trace.capability, cap, header, hash, now),
      ).toMatchObject(refusal);
      expect(
        decidePresign(
          entitlement,
          trace.capability,
          { ...cap, reservations: new Map([[hash, 1]]) },
          startEnvelope(header, now),
          { kind: "manifest" },
          200,
          "22".repeat(32),
          hash,
          now,
        ),
      ).toMatchObject(refusal);
    },
  );
});

describe("the fake broker follows the engine", () => {
  it.each(traces)("$name", (trace) => {
    run(trace);
  });
});
