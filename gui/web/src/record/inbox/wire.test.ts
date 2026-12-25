import { describe, expect, it } from "vitest";
import { fixture, vector } from "../../test/inbox/fixtures";
import {
  concatBytes,
  encodeFragment,
  encodeHeader,
  FRAGMENT_LEN,
  fromHex,
  HEADER_LEN_2,
  InboxFormatError,
  MAX_WAV_BYTES,
  parseFragment,
  parseHeader,
  parseManifest,
  partBounds,
  partCiphertextLen,
  partCount,
  partNonce,
  toHex,
} from "./wire";

type Rejects = {
  fragments: { name: string; text: string; code: string }[];
  headers: { name: string; hex: string; code: string }[];
  manifests: { name: string; hex: string; parts: number; code: string }[];
};

const rejects = fixture<Rejects>("wire_rejects.json");

function codeOf(run: () => unknown): string {
  try {
    run();
  } catch (error) {
    if (error instanceof InboxFormatError) return error.code;
    throw error;
  }
  return "accepted";
}

describe("inbox wire format", () => {
  it.each(rejects.fragments)("refuses the $name fragment", ({ text, code }) => {
    expect(codeOf(() => parseFragment(text))).toBe(code);
  });

  it.each(rejects.headers)("refuses a $name header", ({ hex, code }) => {
    expect(codeOf(() => parseHeader(fromHex(hex)))).toBe(code);
  });

  it.each(rejects.manifests)(
    "refuses a $name manifest",
    ({ hex, parts, code }) => {
      expect(codeOf(() => parseManifest(fromHex(hex), parts))).toBe(code);
    },
  );

  it("round-trips the vector header byte for byte", () => {
    const raw = fromHex(vector().header_hex);
    expect(raw).toHaveLength(HEADER_LEN_2);
    expect(toHex(encodeHeader(parseHeader(raw)))).toBe(vector().header_hex);
  });

  it("round-trips a link fragment and refuses version 1", () => {
    const fragment = {
      linkSecret: new Uint8Array(32).fill(7),
      capabilityId: new Uint8Array(16).fill(8),
      inboxPkSha256: new Uint8Array(32).fill(9),
      recoveryPkSha256: new Uint8Array(32).fill(10),
    };
    const text = encodeFragment(fragment);
    expect(text).toHaveLength(151);
    expect(text.startsWith("Ag")).toBe(true);
    expect(parseFragment(text)).toEqual(fragment);
    expect(FRAGMENT_LEN).toBe(113);
    expect(codeOf(() => parseFragment(`AQ${text.slice(2)}`))).toBe(
      "inbox_bad_fragment",
    );
  });

  it("refuses a header of the removed suite 1", () => {
    const raw = fromHex(vector().header_hex);
    const suite1 = raw.slice();
    suite1[5] = 1;
    expect(codeOf(() => parseHeader(suite1))).toBe("inbox_unknown_suite");
    expect(codeOf(() => parseHeader(raw.slice(0, 276)))).toBe(
      "inbox_bad_header",
    );
  });

  it("cuts a WAV the way the engine does", () => {
    const length = 44 + 2 * 2_880_000 + 1;
    expect(partCount(length)).toBe(3);
    expect(partBounds(length, 2)).toEqual([5_760_000, 5_760_001]);
    expect(partCiphertextLen(length, 0)).toBe(2_880_016);
    expect(codeOf(() => partCount(44))).toBe("inbox_bad_length");
    expect(codeOf(() => partCount(MAX_WAV_BYTES + 1))).toBe("inbox_bad_length");
    expect(toHex(partNonce(1, true))).toBe("000000000000000000000101");
    expect(concatBytes(partNonce(0, false))).toHaveLength(12);
  });
});
