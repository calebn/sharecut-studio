import { describe, expect, it } from "vitest";
import { at, first, last, recordAt } from "./at";

describe("test/at helpers", () => {
  it("returns positive and negative indexed items, including falsy values", () => {
    const values = [0, false, "", null, "tail"] as const;
    expect(first(values)).toBe(0);
    expect(at(values, 1)).toBe(false);
    expect(at(values, 2)).toBe("");
    expect(at(values, 3)).toBeNull();
    expect(last(values)).toBe("tail");
    expect(at(values, -1)).toBe("tail");
    expect(at(values, -5)).toBe(0);
  });

  it("supports ArrayLike inputs such as Float32Array and strings", () => {
    const samples = new Float32Array([0.25, -0.5]);
    expect(first(samples)).toBe(0.25);
    expect(last(samples)).toBe(-0.5);
    expect(at("abc", 1)).toBe("b");
  });

  it("throws on empty, out-of-bounds, non-integer, sparse, or undefined entries", () => {
    expect(() => first([])).toThrow(/Expected item at index 0/);
    expect(() => last([])).toThrow(/Expected item at index -1/);
    expect(() => at([1, 2], 2)).toThrow(/index 2/);
    expect(() => at([1, 2], -3)).toThrow(/index -3/);
    expect(() => at([1, 2], Number.NaN)).toThrow(/index NaN/);
    expect(() => at([1, 2], 0.5)).toThrow(/index 0\.5/);
    const sparse: Array<number | undefined> = [undefined];
    expect(() => at(sparse, 0)).toThrow(/index 0/);
  });

  it("looks up own record entries and rejects missing, undefined, or prototype keys", () => {
    const rec: Record<string, number | null | undefined> = {
      zero: 0,
      empty: null,
      undef: undefined,
    };
    expect(recordAt(rec, "zero")).toBe(0);
    expect(recordAt(rec, "empty")).toBeNull();
    expect(() => recordAt(rec, "missing")).toThrow(/missing/);
    expect(() => recordAt(rec, "undef")).toThrow(/undef/);
    expect(() => recordAt(rec, "toString")).toThrow(/toString/);
  });
});
