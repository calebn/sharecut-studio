import { describe, expect, it, vi } from "vitest";
import type { GlossaryListEntryResponse } from "../../types/api.generated";
import {
  filterWordRows,
  foldText,
  keyWordRows,
  orderWordRows,
} from "./wordListView";

vi.hoisted(() => {
  const Native = Intl.Collator;
  Intl.Collator = class extends Native {
    constructor(_locales?: string | string[], options?: Intl.CollatorOptions) {
      super("en", options);
    }
  } as typeof Intl.Collator;
});

const word = (
  id: string,
  match: string,
  replace: string,
  over: Partial<GlossaryListEntryResponse> = {},
): GlossaryListEntryResponse => ({
  id,
  match,
  replace,
  match_type: "word",
  scope: "episode",
  added_at: "2026-01-01T00:00:00Z",
  active: true,
  ...over,
});

const ids = (rows: readonly { row: { id: string } }[]) =>
  rows.map(({ row }) => row.id);

describe("foldText", () => {
  it("ignores case, accents and inner whitespace", () => {
    expect(foldText("  Café   AU\tlait ")).toBe("cafe au lait");
  });

  it("keeps Indic and Thai marks and whole Hangul", () => {
    expect(foldText("कि")).toBe("कि");
    expect(foldText("กิน")).toBe("กิน");
    expect(foldText("한국")).toBe("한국");
  });
});

describe("foldText letters without a decomposition", () => {
  it("folds Ł Ø Đ Ð Þ ß Æ Œ to plain letters", () => {
    expect(foldText("Łódź Ørsted Đorđe Þor Straße Æon Œuvre")).toBe(
      "lodz orsted dorde thor strasse aeon oeuvre",
    );
    expect(foldText("Ð ẞ")).toBe("d ss");
  });
});

describe("filterWordRows", () => {
  const keyed = keyWordRows([
    word("a", "zor", "Zorro Tom"),
    word("b", "cafay", "Café"),
    word("c", "wazoo", "Wazzu", { active: false }),
    word("d", "alpha", "beta"),
  ]);

  it("returns the same reference for a blank query", () => {
    expect(filterWordRows(keyed, "")).toBe(keyed);
    expect(filterWordRows(keyed, "   ")).toBe(keyed);
  });

  it("finds an accented word from plain letters, whatever the case", () => {
    expect(ids(filterWordRows(keyed, "CAFE"))).toEqual(["b"]);
  });

  it("matches the heard and the corrected spelling", () => {
    expect(ids(filterWordRows(keyed, "wazoo"))).toEqual(["c"]);
    expect(ids(filterWordRows(keyed, "wazzu"))).toEqual(["c"]);
  });

  it("needs every token, each in either field", () => {
    expect(ids(filterWordRows(keyed, "zor tom"))).toEqual(["a"]);
    expect(ids(filterWordRows(keyed, "zor beta"))).toEqual([]);
  });

  it("never matches one token across heard and corrected", () => {
    expect(ids(filterWordRows(keyed, "alphabeta"))).toEqual([]);
    expect(ids(filterWordRows(keyed, "orzorro"))).toEqual([]);
  });

  it("keeps Indic and Thai vowel signs significant", () => {
    const marked = keyWordRows([word("a", "का", "x"), word("b", "กน", "y")]);
    expect(ids(filterWordRows(marked, "कि"))).toEqual([]);
    expect(ids(filterWordRows(marked, "กิน"))).toEqual([]);
  });

  it("folds a dotted capital I and plain accents", () => {
    const rows = keyWordRows([
      word("a", "x", "İstanbul"),
      word("b", "y", "Café"),
    ]);
    expect(ids(filterWordRows(rows, "istanbul"))).toEqual(["a"]);
    expect(ids(filterWordRows(rows, "cafe"))).toEqual(["b"]);
  });

  it("finds Ł Ø Đ ß Æ Œ words from plain letters and from the letter itself", () => {
    const rows = keyWordRows([
      word("a", "lodz", "Łódź"),
      word("b", "orsted", "Ørsted"),
      word("c", "dorde", "Đorđe"),
      word("d", "strasse", "Straße"),
      word("e", "eon", "Æon"),
      word("f", "oeuvre", "Œuvre"),
    ]);
    expect(ids(filterWordRows(rows, "lodz"))).toEqual(["a"]);
    expect(ids(filterWordRows(rows, "ORSTED"))).toEqual(["b"]);
    expect(ids(filterWordRows(rows, "dorde"))).toEqual(["c"]);
    expect(ids(filterWordRows(rows, "strasse"))).toEqual(["d"]);
    expect(ids(filterWordRows(rows, "aeon"))).toEqual(["e"]);
    expect(ids(filterWordRows(rows, "oeuvre"))).toEqual(["f"]);
    expect(ids(filterWordRows(rows, "Łódź"))).toEqual(["a"]);
    expect(ids(filterWordRows(rows, "ł"))).toEqual(["a"]);
    expect(ids(filterWordRows(rows, "Straße"))).toEqual(["d"]);
  });

  it("matches rows that are not used", () => {
    expect(ids(filterWordRows(keyed, "wazzu"))).toContain("c");
  });
});

describe("search and A to Z agree on letters without a decomposition", () => {
  it.each([
    ["ł", "l"],
    ["ø", "o"],
    ["đ", "d"],
    ["ð", "d"],
    ["ß", "ss"],
    ["æ", "ae"],
    ["œ", "oe"],
  ])("treats %s and %s as the same", (a, b) => {
    expect(foldText(a)).toBe(foldText(b));
    const rows = [word("a", "x", `${a}x`), word("b", "x", `${b}x`)];
    expect(orderWordRows(rows, "az").map((row) => row.id)).toEqual(["a", "b"]);
    const reversed = [word("b", "x", `${b}x`), word("a", "x", `${a}x`)];
    expect(orderWordRows(reversed, "az").map((row) => row.id)).toEqual([
      "b",
      "a",
    ]);
  });
});

describe("orderWordRows", () => {
  it("returns the rows as given for newest first", () => {
    const rows = [word("a", "x", "B"), word("b", "y", "A")];
    expect(orderWordRows(rows, "newest")).toBe(rows);
  });

  it("sorts A to Z by corrected spelling, ignoring case and accents", () => {
    const rows = [
      word("a", "x", "banana"),
      word("b", "y", "Apple"),
      word("c", "z", "cherry"),
      word("d", "w", "Éclair"),
    ];
    expect(orderWordRows(rows, "az").map((row) => row.id)).toEqual([
      "b",
      "a",
      "c",
      "d",
    ]);
  });

  it("breaks ties by heard spelling, then by original position", () => {
    const rows = [
      word("a", "same", "Same"),
      word("b", "alpha", "Same"),
      word("c", "same", "Same"),
    ];
    expect(orderWordRows(rows, "az").map((row) => row.id)).toEqual([
      "b",
      "a",
      "c",
    ]);
  });

  it("treats an accented capital as the same letter, so ties fall to heard", () => {
    const rows = [word("a", "b", "apple"), word("b", "a", "Äpple")];
    expect(orderWordRows(rows, "az").map((row) => row.id)).toEqual(["b", "a"]);
  });

  it("orders numbers by value", () => {
    const rows = [word("a", "x", "Track 10"), word("b", "y", "Track 2")];
    expect(orderWordRows(rows, "az").map((row) => row.id)).toEqual(["b", "a"]);
  });
});
