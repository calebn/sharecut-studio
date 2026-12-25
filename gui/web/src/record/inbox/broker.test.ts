import { describe, expect, it } from "vitest";
import {
  decodeKeys,
  decodePresigned,
  decodeReply,
  decodeWithdraw,
} from "./broker";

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
    ["unreachable as next", reply({ next: { kind: "unreachable" } })],
    ["missing next", reply({ next: undefined })],
  ])("reads %s as unreachable, never closed or saved", (_name, raw) => {
    expect(decodeReply(raw, expected, none)).toEqual(unreachable);
  });

  it("passes a retry delay through and drops a bad one", () => {
    expect(
      decodeReply({ kind: "unreachable", retryAfterMs: 5000 }, expected, none),
    ).toEqual({ kind: "unreachable", retryAfterMs: 5000 });
    expect(
      decodeReply({ kind: "unreachable", retryAfterMs: -1 }, expected, none),
    ).toEqual(unreachable);
  });

  const put = {
    url: "https://bucket.test/o",
    headers: { "if-none-match": "*", "x-amz-acl": "private" },
    expiresInMs: 900_000,
  };

  it("times a presigned PUT on this device's clock", () => {
    expect(decodePresigned(put, 1000)).toEqual({
      url: put.url,
      headers: put.headers,
      expiresMs: 901_000,
    });
    for (const url of ["http://127.0.0.1:1/o", "http://[::1]/o"]) {
      expect(decodePresigned({ ...put, url }, 0)?.url).toBe(url);
    }
  });

  it.each([
    ["no URL", { url: 5 }],
    ["plain http", { url: "http://bucket.test/o" }],
    ["userinfo", { url: "https://a:b@bucket.test/o" }],
    ["a fragment", { url: "https://bucket.test/o#x" }],
    ["no time", { expiresInMs: 0 }],
    ["too long", { expiresInMs: 900_001 }],
    ["a string time", { expiresInMs: "5" }],
    ["a missing signed header", { headers: {} }],
    ["another condition", { headers: { "if-none-match": "x" } }],
    [
      "a forbidden header",
      { headers: { "if-none-match": "*", authorization: "x" } },
    ],
    ["a number", { headers: { "if-none-match": "*", "x-amz-a": 1 } }],
  ])("refuses a presigned PUT with %s", (_name, patch) => {
    expect(decodePresigned({ ...put, ...patch }, 0)).toBeUndefined();
  });

  it("answers keys and withdraw ok or unreachable", () => {
    const refused = { kind: "refused", refused: { reason: "expired" } };
    expect(decodeKeys(refused)).toEqual(unreachable);
    expect(decodeWithdraw(refused)).toEqual(unreachable);
    expect(decodeWithdraw({ kind: "ok", more: 1 })).toEqual({ kind: "ok" });
  });
});
