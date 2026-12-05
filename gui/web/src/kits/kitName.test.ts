import { describe, expect, it } from "vitest";
import { HEALTHY, MULTI_VERSION } from "./fixtures";
import {
  KIT_NAME_MAX,
  KIT_NAME_NO_LETTER,
  KIT_NAME_REQUIRED,
  KIT_NAME_TOO_LONG,
  kitNameKey,
  kitNameProblem,
  matchKitName,
  nameHint,
  pyStrip,
} from "./kitName";

describe("kitNameProblem", () => {
  // The same cases the server's kit_id_for answers (tests/test_kit_save_route.py).
  it.each([
    ["", KIT_NAME_REQUIRED],
    ["   ", KIT_NAME_REQUIRED],
    ["!!! ???", KIT_NAME_NO_LETTER],
    ["\u200b", KIT_NAME_NO_LETTER],
    ["。。。", KIT_NAME_NO_LETTER],
    ["日本", null],
    ["イントロ", null],
    ["ｲﾝﾄﾛ", null],
    ["مقدمة", null],
    ["🎵", null],
    ["x".repeat(201), KIT_NAME_TOO_LONG],
    [`${"x".repeat(200)}  `, null],
    ["Show", null],
    ["  Show Kit  ", null],
    ["7", null],
    ["Café", null],
    ["ｓｈｏｗ", null],
    ["日本 show", null],
  ])("%j -> %j", (name, problem) => {
    expect(kitNameProblem(name)).toBe(problem);
  });

  it("matches the server's 200-character limit", () => {
    expect(KIT_NAME_MAX).toBe(200);
  });

  it("counts characters the way the server does, not UTF-16 units", () => {
    expect(kitNameProblem(`a${"😀".repeat(199)}`)).toBeNull();
    expect(kitNameProblem(`a${"😀".repeat(200)}`)).toBe(KIT_NAME_TOO_LONG);
  });
});

// The server's kit_id_for answers the same list (tests/test_kits.py, SHARED_NAMES).
const SHARED_NAMES: readonly [string, boolean][] = [
  ["Show", true],
  ["\u65e5\u672c", true],
  ["\uff72\uff9d\uff84\uff9b", true],
  ["\ud83c\udfb5", true],
  ["\u00df", true],
  ["\u3164", true],
  ["$", true],
  ["\u3002\u3002\u3002", false],
  ["\u200b", false],
  ["\u0301", false],
  ["\u00a0", false],
  ["\u2028", false],
  ["\ue000", false],
  ["\u0378", false],
  ["...", false],
];

describe("kitNameProblem against the shared list", () => {
  it.each(SHARED_NAMES)("%j accepted: %s", (name, accepted) => {
    expect(kitNameProblem(name) === null).toBe(accepted);
  });
});

describe("matchKitName", () => {
  const rows = [HEALTHY, MULTI_VERSION];

  it("is a new kit when no name matches, or the library is not loaded", () => {
    expect(matchKitName("Other", rows)).toEqual({ kind: "new" });
    expect(matchKitName("Show Kit", null)).toEqual({ kind: "new" });
  });

  it("is the next version for the same trimmed name", () => {
    expect(matchKitName("  Summer series ", rows)).toEqual({
      kind: "version",
      name: "Summer series",
    });
  });

  it("warns that a name differing only in case makes a separate kit", () => {
    const match = matchKitName("show kit", rows);
    expect(match).toEqual({ kind: "lookalike", name: "Show Kit" });
    expect(nameHint(match)).toBe(
      "A kit called Show Kit exists. This saves a separate kit.",
    );
  });

  it("treats the same name typed two ways as the same kit", () => {
    const row = { ...HEALTHY, name: "\u30ac\u30a4\u30c9" };
    const match = matchKitName("\uff76\uff9e\uff72\uff84\uff9e", [row]);
    expect(match).toEqual({ kind: "version", name: "\u30ac\u30a4\u30c9" });
    expect(nameHint(match)).toContain("Saves to the existing kit");
  });

  it.each([
    ["Caf\u00e9", "Cafe\u0301"],
    ["ABC", "\uff21\uff22\uff23"],
    ["fi", "\ufb01"],
    ["1", "\u2460"],
  ])("files %j and %j as two kits, as the server does", (saved, typed) => {
    const row = { ...HEALTHY, name: saved };
    expect(matchKitName(typed, [row])).toEqual({ kind: "new" });
    expect(matchKitName(saved, [row])).toEqual({
      kind: "version",
      name: saved,
    });
  });

  it("treats half and full width katakana as one kit", () => {
    const row = { ...HEALTHY, name: "\uff72\uff9d\uff84\uff9b" };
    expect(matchKitName("\u30a4\u30f3\u30c8\u30ed", [row])).toEqual({
      kind: "version",
      name: "\uff72\uff9d\uff84\uff9b",
    });
  });

  it("folds a leading character whose NFKC form is a space, then strips", () => {
    const row = { ...HEALTHY, name: "\u00a8\u65e5\u672c" };
    expect(matchKitName("\u0308\u65e5\u672c", [row]).kind).toBe("version");
  });

  it("strips the edges as Python does", () => {
    const row = { ...HEALTHY, name: "\u65e5\u672c" };
    expect(matchKitName("\x1f\u65e5\u672c", [row]).kind).toBe("version");
    expect(matchKitName("\u0085\u65e5\u672c\u0085", [row]).kind).toBe(
      "version",
    );
    expect(matchKitName("\ufeff\u65e5\u672c", [row]).kind).toBe("new");
    expect(
      matchKitName("\u65e5\u672c", [{ ...HEALTHY, name: "\ufeff\u65e5\u672c" }])
        .kind,
    ).toBe("new");
  });

  it("says what each match does", () => {
    expect(nameHint({ kind: "new" })).toBe("Saves a new kit.");
    expect(nameHint({ kind: "version", name: "Show Kit" })).toBe(
      "Saves to the existing kit Show Kit if anything changed. The earlier version is kept.",
    );
  });
});

describe("pyStrip and kitNameKey", () => {
  it("strips U+001C-001F and U+0085 but not U+FEFF", () => {
    expect(pyStrip("\x1c\x1f a \u0085")).toBe("a");
    expect(pyStrip("\ufeffa\ufeff")).toBe("\ufeffa\ufeff");
    expect(pyStrip("\u3000\u00a0a\u2028")).toBe("a");
  });

  it("keeps the exact text for a name with a slug and folds one without", () => {
    expect(kitNameKey(" Caf\u00e9 ")).toBe("Caf\u00e9");
    expect(kitNameKey("Cafe\u0301")).toBe("Cafe\u0301");
    expect(kitNameKey("\uff72\uff9d")).toBe("\u30a4\u30f3");
  });
});
