import { describe, expect, it } from "vitest";
import { plainNumberText } from "./typedNumber";

describe("plainNumberText", () => {
  it.each([
    [" 90,5 ", "90.5"],
    ["1:02,5", "1:02.5"],
    ["\u22123", "-3"],
    ["\uff0d\uff13\uff0c\uff15 \uff44\uff22", "-3.5 dB"],
    ["\uff11\uff1a\uff10\uff12\uff0e\uff15", "1:02.5"],
  ])("writes %j as %j", (typed, plain) => {
    expect(plainNumberText(typed)).toBe(plain);
  });

  it.each(["1,500.5", "1.500,5", "1,500,000", "1,500", "1,500 ms"])(
    "leaves %j for the parser to refuse",
    (typed) => {
      expect(plainNumberText(typed, "ms")).toBe(typed);
    },
  );

  it("reads a lone comma in seconds as the decimal point", () => {
    expect(plainNumberText("12,345", "s")).toBe("12.345");
    expect(plainNumberText("1,500.5", "s")).toBe("1,500.5");
  });
});
