import { describe, expect, it } from "vitest";
import { pyStrip } from "./pyStrip";

describe("pyStrip", () => {
  it("strips U+001C-001F and U+0085 like Python str.strip(), while keeping U+FEFF", () => {
    expect(pyStrip("\u001c\u001d\u001e\u001f a \u0085")).toBe("a");
    expect(pyStrip("\u0085Show Kit\u001c")).toBe("Show Kit");
    expect(pyStrip("\u001c\u001d\u001e\u001f\u0085")).toBe("");
    expect(pyStrip("\ufeffa\ufeff")).toBe("\ufeffa\ufeff");
    expect(pyStrip("\u3000\u00a0a\u2028")).toBe("a");
  });
});
