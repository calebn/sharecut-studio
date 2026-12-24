import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { at } from "../test/at";
import { FROZEN } from "../test/frozenTokens";
import { themeTokens } from "../test/themeTokens";

const dir = join(dirname(fileURLToPath(import.meta.url)), "../styles/theme");
const stages = join(
  dirname(fileURLToPath(import.meta.url)),
  "../../../../docs/design/stages",
);
const spec = readFileSync(join(stages, "design-system.md"), "utf8");
const editSpec = readFileSync(join(stages, "spec-edit.md"), "utf8");

/** A pixel size written in a stage spec, as rem at a 16px root. */
function specRem(
  pattern: RegExp,
  text = spec,
  file = "design-system.md",
): string {
  const match = pattern.exec(text);
  if (!match) throw new Error(`${file} no longer says ${pattern}`);
  return `${Number(match[1]) / 16}rem`;
}

/** How selection looks (design system 4.8), read from the spec, not from the CSS. */
const SELECTION_FROM_SPEC: Readonly<Record<string, string>> = {
  "--selection-outline-width": specRem(
    /Selected object[^|]*\|\s*(\d+) px accent outline/,
  ),
  "--selection-row-edge-width": specRem(
    /accent-subtle fill[^|]*? with (\d+) px accent edges/,
  ),
  "--selection-remote-width": specRem(
    /Remote person's selection \|\s*(\d+) px outline/,
  ),
};

/** The word timing waveform's height (spec-edit CMP-WORDBAR), read from the spec. */
const WORDBAR_FROM_SPEC: Readonly<Record<string, string>> = {
  "--wordbar-waveform-height": specRem(
    /CMP-WORDBAR[^#]*?shows a (\d+) px zoomed waveform/,
    editSpec,
    "spec-edit.md",
  ),
};

function declarations(file: string): Map<string, string[]> {
  const text = readFileSync(join(dir, file), "utf8").replace(
    /\/\*[\s\S]*?\*\//g,
    "",
  );
  const out = new Map<string, string[]>();
  for (const m of text.matchAll(/(--[\w-]+)\s*:\s*([^;{}]+);/g)) {
    const name = at(m, 1);
    const values = out.get(name) ?? [];
    values.push(at(m, 2).trim().replace(/\s+/g, " "));
    out.set(name, values);
  }
  return out;
}

const STAGE_LAYOUT: Readonly<Record<string, string>> = {
  "--shot-lane-height": "0rem",
  "--follow-ring-width": "0.1875rem",
  "--presence-ring-width": "0.125rem",
  "--presence-ring-gap": "0.0625rem",
  "--app-header-height": "3rem",
  "--app-header-height-phone": "2.75rem",
  "--app-header-left-min": "15.5rem",
  "--alert-slot-height": "2.75rem",
  "--player-dock-height": "9.8125rem",
  "--script-pane-width": "25rem",
  "--script-pane-width-min": "20rem",
  "--script-pane-width-max": "40rem",
  "--script-pane-width-wide": "30rem",
  "--action-bar-height": "2.5rem",
  "--action-bar-height-touch": "2.75rem",
  "--action-dock-height": "4rem",
  "--tab-bar-height": "3.5rem",
  "--stage-tab-width": "6rem",
  "--stage-tab-width-tablet": "5.5rem",
  "--space-7": "2rem",
  "--space-8": "3rem",
  "--content-max-wide": "65rem",
  "--content-max-narrow": "47.5rem",
  "--sheet-peek-min": "4rem",
  "--sheet-peek-max": "7.5rem",
  "--sheet-detent-half": "50%",
  "--sheet-detent-full": "92%",
  "--sheet-grip-width": "2.25rem",
  "--sheet-grip-height": "0.3125rem",
  "--menu-width": "17.5rem",
  "--anchored-card-width": "20rem",
  "--side-panel-width": "25rem",
  "--centered-card-width": "25rem",
  "--palette-width": "35rem",
  "--target-dock-button": "3rem",
  "--target-dock-primary": "4rem",
  "--target-primary-phone": "3rem",
  "--target-primary-desktop": "2.25rem",
  "--target-primary-page": "2.5rem",
  "--handle-visual-width": "0.375rem",
  "--handle-visual-height": "1.5rem",
  "--font-size-card-title": "1.25rem",
  "--font-size-page-title": "1.75rem",
  "--font-size-reading-phone": "1.0625rem",
  ...SELECTION_FROM_SPEC,
  ...WORDBAR_FROM_SPEC,
};

const SHEET_GRIP_TOKENS = ["--color-sheet-grip", "--color-sheet-grip-active"];

const SHEET_CLEARANCE_TOKENS = [
  "--sheet-header-clearance",
  "--lane-height-touch",
  "--sheet-edit-row",
  "--sheet-chrome-clearance",
  "--sheet-lane-extra",
  "--sheet-lane-clearance",
];

const STACKED_EDIT_TOKENS = [
  "--stage-stacked-lanes-min",
  "--stage-stacked-lanes-want",
  "--stage-stacked-script-floor",
  "--stage-stacked-script-folded-min",
];

const PREPARE_TOKENS = ["--prepare-list-min"];
const DELIVER_TOKENS = ["--deliver-list-min"];
// The host Record room's floor for the frame fit (useShortFrame).
const RECORD_ROOM_TOKENS = ["--stage-record-room-min"];

const PHONE_EDIT_TOKENS = [
  "--phone-edit-bar-stacked-height",
  "--phone-edit-rows-height",
  "--phone-edit-corner-height",
];

const TOUCH_FIXED_TOKENS = ["--touch-fixed", "--target-min"];

describe("theme tokens.css", () => {
  const current = declarations("tokens.css");

  it("keeps every existing declaration unchanged", () => {
    const changed = FROZEN.filter(
      ([name, values]) =>
        JSON.stringify(current.get(name)) !== JSON.stringify(values),
    ).map(([name]) => name);
    expect(changed).toEqual([]);
  });

  it("sizes the selection look as design system 4.8 says: 2, 2 and 1 px", () => {
    expect(SELECTION_FROM_SPEC).toEqual({
      "--selection-outline-width": "0.125rem",
      "--selection-row-edge-width": "0.125rem",
      "--selection-remote-width": "0.0625rem",
    });
    for (const [name, value] of Object.entries(SELECTION_FROM_SPEC)) {
      expect(current.get(name), name).toEqual([value]);
    }
  });

  it("sizes the word timing waveform as spec-edit CMP-WORDBAR says: 120 px", () => {
    expect(WORDBAR_FROM_SPEC).toEqual({
      "--wordbar-waveform-height": "7.5rem",
    });
    expect(current.get("--wordbar-waveform-height")).toEqual(["7.5rem"]);
  });

  it("declares each stage layout token once, in rem or percent", () => {
    for (const [name, value] of Object.entries(STAGE_LAYOUT)) {
      expect(current.get(name), name).toEqual([value]);
      expect(value, name).toMatch(/^[\d.]+(rem|%)$/);
    }
  });

  it("keeps the fixed touch target in CSS px, which text size never scales", () => {
    expect(current.get("--touch-fixed")).toEqual(["calc(44 * 1px)"]);
  });

  it("only adds the declared stage layout and paint tokens", () => {
    const known = new Set([
      ...FROZEN.map(([name]) => name),
      ...Object.keys(STAGE_LAYOUT),
      ...SHEET_CLEARANCE_TOKENS,
      ...SHEET_GRIP_TOKENS,
      ...STACKED_EDIT_TOKENS,
      ...RECORD_ROOM_TOKENS,
      ...PHONE_EDIT_TOKENS,
      ...TOUCH_FIXED_TOKENS,
      ...PREPARE_TOKENS,
      ...DELIVER_TOKENS,
    ]);
    expect([...current.keys()].filter((name) => !known.has(name))).toEqual([]);
  });

  it("reserves the phone Edit rows from the dock and touch tokens, not from px", () => {
    const value = (name: string) =>
      (current.get(name)?.[0] ?? "")
        .replace(/\s+/g, " ")
        .replace(/\( | \)/g, (m) => m.trim());
    expect(value("--phone-edit-rows-height")).toBe("var(--action-dock-height)");
    expect(value("--phone-edit-corner-height")).toMatch(
      /^calc\(var\(--touch-min\) \+ 2 \* var\(--space-1\) \+ 0.125rem\)$/,
    );
    expect(value("--phone-edit-bar-stacked-height")).toContain(
      "var(--touch-min)",
    );
  });

  it("keeps a ruler, a marker row, the camera shots and two lanes for the stacked Edit timeline", () => {
    const value = current.get("--stage-stacked-lanes-min")?.[0] ?? "";
    expect(value.replace(/\s+/g, " ")).toMatch(
      /2 \* var\(--ruler-height\) \+ var\(--shot-lane-height\) \+ 2 \* var\(--lane-height\)/,
    );
  });

  it("keeps Prepare's list floor in rem, so it grows with the text", () => {
    expect(current.get("--prepare-list-min")).toEqual(["22rem"]);
  });

  it("keeps Deliver's list floor in rem, so it grows with the text", () => {
    expect(current.get("--deliver-list-min")).toEqual(["20rem"]);
  });

  it("sums the phone chrome budget to 176px at a 16px root", () => {
    const rem = (name: string) =>
      Number.parseFloat(current.get(name)?.[0] ?? "NaN");
    const chrome =
      rem("--action-dock-height") +
      rem("--player-height") +
      rem("--tab-bar-height");
    expect(chrome * 16).toBe(176);
  });
});

describe("--sheet-lane-clearance", () => {
  const current = declarations("tokens.css");
  const px = (name: string) => {
    const value = current.get(name)?.[0] ?? "";
    return Number.parseFloat(value) * (value.endsWith("rem") ? 16 : 1);
  };

  it("is 17rem at the default size with the Edit rows shared, summed from the row tokens", () => {
    const row = px("--control-height") + 2 * px("--space-1");
    const clearance =
      px("--app-header-height") +
      row +
      px("--ruler-height") +
      px("--marker-lane-height") +
      px("--lane-height") +
      px("--control-height") +
      px("--space-3");
    expect(clearance).toBe(17 * 16);
  });

  it("counts the app header unless a phone's sheet starts below it", () => {
    expect(current.get("--sheet-header-clearance")?.[0]).toBe(
      "var(--app-header-height)",
    );
    expect(current.get("--sheet-chrome-clearance")?.[0]).toMatch(
      /^calc\(\s*var\(--sheet-header-clearance\)/,
    );
  });

  it("builds the clearance from the chrome clearance plus one lane", () => {
    expect(current.get("--sheet-lane-clearance")?.[0]).toMatch(
      /var\(--sheet-chrome-clearance\)\s*\+\s*var\(--sheet-lane-extra\)/,
    );
  });
});

describe("--color-record", () => {
  it.each(["dark", "light", "light-auto"] as const)(
    "is declared in the %s view on the danger primitive",
    (theme) => {
      const tokens = themeTokens(theme);
      expect(tokens.get("--color-record")).toBe(tokens.get("--color-danger"));
      expect(tokens.get("--color-record")).toMatch(/^var\(--primitive-red-/);
    },
  );
});

describe("--color-record-subtle", () => {
  it.each(["dark", "light", "light-auto"] as const)(
    "is declared in the %s view as a mix of --color-record",
    (theme) => {
      expect(themeTokens(theme).get("--color-record-subtle")).toMatch(
        /^color-mix\(\s*in srgb,\s*var\(--color-record\) \d+%,\s*transparent\s*\)$/,
      );
    },
  );
});
