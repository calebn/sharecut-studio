import { describe, expect, it } from "vitest";
import { initials, presenceColorVar } from "./colors";

describe("presence colors", () => {
  it("maps index onto CSS vars", () => {
    expect(presenceColorVar(3)).toBe("var(--color-presence-3)");
    expect(presenceColorVar(-1)).toBe("var(--color-presence-7)");
    expect(presenceColorVar(undefined)).toBe("var(--color-presence-0)");
  });

  it("builds initials", () => {
    expect(initials("Caleb Nelson")).toBe("CN");
    expect(initials("  ")).toBe("?");
    expect(initials("Agent")).toBe("A");
    expect(initials("Host ·2")).toBe("H");
    expect(initials("·2")).toBe("?");
  });

  it("takes whole characters, so an astral letter is not split in two", () => {
    expect(initials("𠮷野 家")).toBe("𠮷家");
    expect(initials("𝒜da")).toBe("𝒜");
  });
});
