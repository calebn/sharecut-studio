import { describe, expect, it } from "vitest";
import {
  emitRecordE2ee,
  HELD_MS,
  isRecordE2ee,
  type RecordE2ee,
  subscribeRecordE2ee,
} from "./e2eeBus";

const hello = (from: string, proof = "p"): RecordE2ee => ({
  type: "E2ee",
  from,
  to: "p_host",
  kind: "hello",
  public_key: "k",
  proof,
});

describe("the record socket's encryption messages (#6557)", () => {
  it("knows one when it sees one", () => {
    expect(isRecordE2ee(hello("p_a"))).toBe(true);
    expect(
      isRecordE2ee({
        type: "E2ee",
        from: "p_host",
        to: "p_a",
        kind: "key",
        wrapped: {},
      }),
    ).toBe(true);
    for (const reason of ["unsupported", "no-link-keys", "encrypt-failed"]) {
      expect(
        isRecordE2ee({
          type: "E2ee",
          from: "p_a",
          to: "p_host",
          kind: "cant",
          reason,
        }),
      ).toBe(true);
    }
    for (const bad of [
      null,
      { type: "E2ee", from: "a", to: "b", kind: "cant" },
      { type: "E2ee", from: "a", to: "b", kind: "cant", reason: "other" },
      { type: "E2ee", from: "a", to: "b", kind: "cant", reason: "has" },
      {
        type: "E2ee",
        from: "a",
        to: "b",
        kind: "cant",
        reason: "encrypt_failed",
      },
      { type: "Signal", from: "a", to: "b" },
      { type: "E2ee", from: "a", to: "b", kind: "hello" },
      { type: "E2ee", from: "a", to: "b", kind: "key", wrapped: null },
      {
        type: "E2ee",
        from: 1,
        to: "b",
        kind: "hello",
        public_key: "k",
        proof: "p",
      },
    ]) {
      expect(isRecordE2ee(bad)).toBe(false);
    }
  });

  it("holds the newest message per sender until someone listens", () => {
    emitRecordE2ee(hello("p_a", "old"));
    emitRecordE2ee(hello("p_a", "new"));
    emitRecordE2ee(hello("p_b"));
    const got: RecordE2ee[] = [];
    const off = subscribeRecordE2ee((m) => got.push(m));
    expect(
      got.map((m) => (m.kind === "hello" ? `${m.from}:${m.proof}` : "")),
    ).toEqual(["p_a:new", "p_b:p"]);
    emitRecordE2ee(hello("p_c"));
    expect(got).toHaveLength(3);
    off();
    const later: RecordE2ee[] = [];
    const off2 = subscribeRecordE2ee((m) => later.push(m));
    expect(later).toEqual([]);
    off2();
  });

  it("drops a held message that has waited too long", () => {
    const realNow = Date.now;
    try {
      Date.now = () => 1_000;
      emitRecordE2ee(hello("p_old"));
      Date.now = () => 1_000 + HELD_MS + 1;
      const got: RecordE2ee[] = [];
      const off = subscribeRecordE2ee((m) => got.push(m));
      expect(got).toEqual([]);
      off();
    } finally {
      Date.now = realNow;
    }
  });
});
