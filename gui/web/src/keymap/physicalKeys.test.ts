import { describe, expect, it } from "vitest";
import { keyFromCode, physicalKey } from "./physicalKeys";

describe("physicalKey", () => {
  it("names a digit row by position on every layout", () => {
    expect(physicalKey({ key: "&", code: "Digit1" })).toBe("1");
    expect(physicalKey({ key: "é", code: "Digit2" })).toBe("2");
    expect(physicalKey({ key: "¡", code: "Digit1" })).toBe("1");
    expect(physicalKey({ key: "!", code: "Digit1" })).toBe("1");
    expect(physicalKey({ key: "0", code: "Digit0" })).toBe("0");
  });

  it("names a number pad key only while it types a digit", () => {
    expect(physicalKey({ key: "3", code: "Numpad3" })).toBe("3");
    expect(physicalKey({ key: "End", code: "Numpad1" })).toBeNull();
    expect(physicalKey({ key: "ArrowDown", code: "Numpad2" })).toBeNull();
  });

  it("ignores letters, punctuation and a missing code", () => {
    expect(physicalKey({ key: "w", code: "KeyZ" })).toBeNull();
    expect(physicalKey({ key: "=", code: "Equal" })).toBeNull();
    expect(physicalKey({ key: "1", code: "" })).toBeNull();
  });
});

describe("keyFromCode", () => {
  it("maps letters, digits, the number pad and US punctuation", () => {
    expect(keyFromCode("KeyA")).toBe("A");
    expect(keyFromCode("Digit4")).toBe("4");
    expect(keyFromCode("Numpad7")).toBe("7");
    expect(keyFromCode("Equal")).toBe("=");
    expect(keyFromCode("F1")).toBeNull();
    expect(keyFromCode(undefined)).toBeNull();
  });
});
