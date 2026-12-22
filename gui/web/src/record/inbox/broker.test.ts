import { describe, expect, it } from "vitest";
import { decodePresigned, decodeReply } from "./broker";

const ATTEMPT = "ab".repeat(32);
const expected = { attempt: ATTEMPT, partCount: 3 };
const snapshot = {
  attempt: ATTEMPT,
  state: { kind: "uploading", parts: [0, 2], manifestStaged: false },
  next: { kind: "grant" },
};
const unreachable = { kind: "unreachable", retryAfterMs: null };
const none = () => null;

function reply(patch: object = {}): unknown {
  return { kind: "ok", snapshot: { ...snapshot, ...patch } };
}

describe("decoding what an untrusted broker says", () => {
  it("accepts a good snapshot and a good proof", () => {
    expect(decodeReply(reply(), expected, none)).toEqual({
      kind: "ok",
      value: null,
      snapshot,
    });
    const saved = reply({
      state: { kind: "saved", savedMac: "cd".repeat(32) },
    });
    const decoded = decodeReply(saved, expected, none);
    expect(decoded.kind).toBe("ok");
    if (decoded.kind !== "ok") return;
    expect(decoded.snapshot.state).toEqual({
      kind: "saved",
      savedMac: new Uint8Array(32).fill(0xcd),
    });
  });

  it("accepts a refusal with its snapshot", () => {
    const raw = {
      kind: "refused",
      refused: { reason: "revoked", revocation: "removed" },
      snapshot,
    };
    expect(decodeReply(raw, expected, none)).toEqual({
      kind: "refused",
      refused: { kind: "refused", reason: "revoked", revocation: "removed" },
      snapshot,
    });
  });

  it.each([
    ["not an object", "nope"],
    ["null", null],
    ["no kind", {}],
    ["unknown kind", { kind: "maybe", snapshot }],
    ["wrong attempt", reply({ attempt: "cd".repeat(32) })],
    ["unknown state", reply({ state: { kind: "vanished" } })],
    [
      "out of range seq",
      reply({
        state: { kind: "uploading", parts: [3], manifestStaged: false },
      }),
    ],
    [
      "negative seq",
      reply({
        state: { kind: "uploading", parts: [-1], manifestStaged: false },
      }),
    ],
    ["short proof", reply({ state: { kind: "saved", savedMac: "cd" } })],
    [
      "unknown cause",
      reply({ state: { kind: "closed", cause: "gone", detail: null } }),
    ],
    [
      "unknown reason",
      { kind: "refused", refused: { reason: "nah" }, snapshot },
    ],
    [
      "unreachable as next",
      reply({ next: { kind: "unreachable" } }),
    ],
    ["missing next", reply({ next: undefined })],
  ])("reads %s as unreachable, never closed or saved", (_name, raw) => {
    expect(decodeReply(raw, expected, none)).toEqual(unreachable);
  });

  it("passes a retry delay through and drops a bad one", () => {
    expect(
      decodeReply(
        { kind: "unreachable", retryAfterMs: 5000 },
        expected,
        none,
      ),
    ).toEqual({ kind: "unreachable", retryAfterMs: 5000 });
    expect(
      decodeReply({ kind: "unreachable", retryAfterMs: -1 }, expected, none),
    ).toEqual(unreachable);
  });

  it("decodes a presigned PUT and refuses a broken one", () => {
    const good = {
      url: "https://bucket.test/o",
      headers: { "if-none-match": "*" },
      expiresMs: 5,
    };
    expect(decodePresigned(good)).toEqual(good);
    expect(decodePresigned({ ...good, url: 5 })).toBeUndefined();
    expect(decodePresigned({ ...good, headers: { a: 1 } })).toBeUndefined();
    expect(decodePresigned({ ...good, expiresMs: "5" })).toBeUndefined();
  });
});
