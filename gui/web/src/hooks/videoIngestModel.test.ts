import { expect, it } from "vitest";
import { parseLipOffset, parseManualOffset } from "./videoIngestModel";

it("reads a typed offset with a decimal comma or a minus sign", () => {
  expect(parseManualOffset("1,5")).toBe(1.5);
  expect(parseManualOffset("\u22120,125")).toBe(-0.125);
  expect(parseLipOffset("\u221240")).toBe(-40);
});

it("refuses a lip-sync offset that may hold a thousands comma", () => {
  expect(() => parseLipOffset("1,500")).toThrow(/milliseconds/);
});
