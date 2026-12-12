import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { type Appearance, withAppearance } from "./theme";

const here = path.dirname(fileURLToPath(import.meta.url));
const specDirectories = [here, path.join(here, "..", "e2e-compat")];

/**
 * Appearance axes (theme, motion, root text size) are not crossed with
 * viewport cells: a spec gets its appearance from `withAppearance`. A `for`
 * loop over one of these axes is allowed only where the loop is the subject of
 * the check, and the file, the number of loops and the reason are written here
 * (docs/testing.md, "Appearance grids").
 */
const AXIS_LOOPS: Record<string, { loops: number; reason: string }> = {
  "brand-forced-colors.spec.ts": {
    loops: 1,
    reason:
      "the forced light and dark palettes resolve CanvasText differently, so both are the subject",
  },
  "design-polish.spec.ts": {
    loops: 5,
    reason: "each test reads computed colors, which differ per theme",
  },
  "modelNeed.spec.ts": {
    loops: 1,
    reason:
      "the Model need row acceptance asks for contrast-enabled axe on the row at three viewports in both themes (#2046)",
  },
  "linked-reveal.spec.ts": {
    loops: 1,
    reason:
      "the reduced-motion case asks whether a reveal lands without animation, so both motion preferences are the subject (#5061)",
  },
  "home-states.spec.ts": {
    loops: 3,
    reason:
      "the moved Recent card holds its name, meta, chip and the Remove from list and Find… band at 100% and at a 32 px root with a fine and a coarse pointer, and grows instead of clipping when the fluid grid gives it less than 15rem, so both root sizes are the subject (#5034); the Home Setup retry records before, pending and result screenshots in both laptop themes, with a single compact light profile (#4025)",
  },
  "guest-boot-name.spec.ts": {
    loops: 1,
    reason:
      "the header the server writes is painted by the stylesheet alone before any script has chosen a theme, so its colors, boxes and axe contrast are asked in both themes (#3891)",
  },
  "guest-header-fit.spec.ts": {
    loops: 2,
    reason:
      "the axe check of the landed guest header reads color, so it runs in both themes; the second loop only files the optional pictures, which are skipped unless a folder is named",
  },
  "guest-link-away.spec.ts": {
    loops: 1,
    reason:
      "axe contrast on the away light reads color, so it runs in both themes (#3891)",
  },
  "guest-link-offline.spec.ts": {
    loops: 1,
    reason:
      "axe contrast on the offline cover reads color, so it runs in both themes (#3891)",
  },
  "guest-loading-hold.spec.ts": {
    loops: 1,
    reason:
      "the loading header and its grey blocks are drawn from theme colors, and the holds-still check (boxes, shift, shell) is asked in both themes (#3891)",
  },
  "edit-action-bar.spec.ts": {
    loops: 1,
    reason:
      "the More menu height is a function of the text size, so 100% and 200% are the subject",
  },
  "editor-player-history.spec.ts": {
    loops: 2,
    reason:
      "#4042 checks Player target geometry and load shift at 100%, 150% and 200% text with both inputs at two widths. The relocated Undo tip is checked at default and 200% text.",
  },
  "record-lobby.spec.ts": {
    loops: 1,
    reason:
      "the Join sheet scroll shadow uses each theme's overlay color, so one short viewport checks the painted edge and its disappearance in both themes (#3834)",
  },
  "record-guest-leave.spec.ts": {
    loops: 1,
    reason:
      "the proof screenshots of the unsent cover with Join again are filed per theme, so both are the subject (#3834)",
  },
  "record-join-edges.spec.ts": {
    loops: 2,
    reason:
      "the invalid invite cover review captures both themes per viewport; the full-room cover pairs one theme with each viewport (#3834)",
  },
  "guest-seek.spec.ts": {
    loops: 1,
    reason:
      "the proof screenshots of the seek strip are filed per size and theme, so both are the subject (#3486)",
  },
  "guest-name.spec.ts": {
    loops: 1,
    reason:
      "the name field must fit and read in both themes at each of four phone sizes, screenshots and axe included (#2164)",
  },
  "marker-inspector-a11y.spec.ts": {
    loops: 1,
    reason:
      "the Quality meter contrast reads its actual colors in light, dark and forced colors (#3537)",
  },
  "models.spec.ts": {
    loops: 2,
    reason:
      "the models acceptance asks for screenshots and contrast-enabled axe at three viewports in both themes (#2046)",
  },
  "phone-grip-contrast.spec.ts": {
    loops: 1,
    reason:
      "the three phone grip bars must retain 3:1 non-text contrast against their actual dock and sheet surfaces in dark, light and automatic light; forced dark and light also check system ink and focus (#4947)",
  },
  "review-surface.spec.ts": {
    loops: 1,
    reason: "axe contrast for two different screens, each in both themes",
  },
  "theme-semantic-equivalence.spec.ts": {
    loops: 2,
    reason: "the theme equivalence is the subject",
  },
  "touch-chooser.spec.ts": {
    loops: 4,
    reason:
      "axe contrast on the chooser, reduced motion on its own cell, three paired overflow reachability cells for phone, tablet and short phone at 200%, and the painted pre-hold ring in both themes on phone plus a tablet cell (#4947)",
  },
  "touch-grammar.spec.ts": {
    loops: 2,
    reason: "the create-menu sweep over text sizes is the subject",
  },
  "compact-feedback-detents.spec.ts": {
    loops: 1,
    reason: "16 and 32 px root text are the two boundary sizes",
  },
  "compact-history-persistence.spec.ts": {
    loops: 1,
    reason: "16 and 32 px root text are the two boundary sizes",
  },
  "touch-drawer.spec.ts": {
    loops: 1,
    reason: "16 and 32 px root text are the two boundary sizes",
  },
  "envelope-creation.spec.ts": {
    loops: 2,
    reason: "hand-picked viewport and theme profiles, one per boundary cell",
  },
  "feedback-gesture.spec.ts": {
    loops: 1,
    reason: "the armed card is themed, so both looks of it are checked",
  },
  "inventory-audit.spec.ts": {
    loops: 1,
    reason: "hand-picked viewport and theme profiles, one per boundary cell",
  },
  "prepare.spec.ts": {
    loops: 1,
    reason:
      "#2908 requires readable desktop and phone screenshot receipts in light and dark for real selected processing and sound-action/session preferences",
  },
  "record-comments-collapsed.spec.ts": {
    loops: 1,
    reason:
      "axe contrast of the unread badge in the host phone's peek bar differs per theme, so both are the subject (#4660)",
  },
  "record-comments-sheet-dock.spec.ts": {
    loops: 1,
    reason:
      "axe contrast of the open Comments sheet differs per theme, so both are the subject (#4660)",
  },
  "record-host-landscape.spec.ts": {
    loops: 1,
    reason:
      "axe contrast of the saved room at 568x320 differs per theme, so both are the subject (#4660)",
  },
  "record-stop-hint.spec.ts": {
    loops: 1,
    reason:
      "axe contrast of the secondary-colour Hold to stop caption, the primary-colour nudge and the busy slot differ per theme, so both are the subject (#4660)",
  },
  "record-timeline-layering.spec.ts": {
    loops: 1,
    reason:
      "the recording tint and chapter glyph colors differ by theme, so each palette must keep the take label opaque over the marker (#3462)",
  },
  "share-deliver-phone.spec.ts": {
    loops: 5,
    reason:
      "the busy Making link label's contrast differs per theme and per text size, and the Deliver page must wrap at 200, 250 and 300% text, so both are the subject; the huge-text loops run the Invite sheet at 200%, 250% and 300% on two phones, where the root size and the viewport are the subject; the link target sweep runs the Invite sheet at the 16 and 32 px roots because the record note link wraps to a taller line at 200% text (#3787)",
  },
  "snap-magnet.spec.ts": {
    loops: 3,
    reason:
      "all three loops are text-size loops, on the touch phones, on the folded landscape phones and on desktop, that measure the magnet's side (44 px on touch at every size, 32 px on a mouse at 100% and 44 px at 150% and 200%), its fit inside the corner cell and its clearance from track 1 at the 16, 24 and 32 px roots, where the root size is the subject (#4947)",
  },
  "stage-shell.spec.ts": {
    loops: 1,
    reason:
      "dynamic root font-size transitions (16px to 24px/32px and back) without a viewport resize are the subject of the phone header overflow check (#5205)",
  },
};

/** A loop is over an axis when its binding is named for one or its list holds the axis values. */
const AXIS_BINDING =
  /\b(?:themes?|motions?|reduced|reducedMotion|rootFont|rootPx)\b/;
const AXIS_VALUES =
  /["'](?:light|dark|reduce|no-preference)["']|\[\s*16\s*,\s*32\s*\]/;

type Loop = { binding: string; iterable: string };

/** The `for (const <binding> of <iterable>)` headers in a source file. */
function forOfLoops(source: string): Loop[] {
  const loops: Loop[] = [];
  for (const start of source.matchAll(/\bfor \((?:const|let) /g)) {
    const from = start.index + start[0].length;
    let depth = 1;
    let end = from;
    while (depth > 0 && end < source.length) {
      const char = source[end++];
      if (char === "(") depth++;
      else if (char === ")") depth--;
    }
    const parts = /^([\s\S]*?)\s+of\s+([\s\S]*)$/.exec(
      source.slice(from, end - 1),
    );
    if (parts) loops.push({ binding: parts[1]!, iterable: parts[2]! });
  }
  return loops;
}

/** Follow a bare constant name to its declaration, so `of themes` is read as its list. */
function iterableText(source: string, iterable: string): string {
  const name = /^[A-Za-z_]\w*$/.exec(iterable.trim())?.[0];
  if (!name) return iterable;
  const declaration = new RegExp(
    `\\b(?:const|let) ${name}\\b[^=]*=([\\s\\S]*?);`,
  ).exec(source);
  return declaration?.[1] ?? iterable;
}

function isAxisLoop(source: string, loop: Loop): boolean {
  if (loop.iterable.trim().startsWith("withAppearance(")) return false;
  return (
    AXIS_BINDING.test(loop.binding) ||
    AXIS_VALUES.test(iterableText(source, loop.iterable))
  );
}

function axisLoopCounts(): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const directory of specDirectories) {
    for (const name of fs.readdirSync(directory)) {
      if (!name.endsWith(".spec.ts")) continue;
      const source = fs.readFileSync(path.join(directory, name), "utf8");
      const count = forOfLoops(source).filter((loop) =>
        isAxisLoop(source, loop),
      ).length;
      if (count) counts[name] = count;
    }
  }
  return counts;
}

describe("withAppearance", () => {
  const key = (a: Appearance) => `${a.theme}/${a.reducedMotion}`;

  it("gives a single cell the light, full-motion appearance", () => {
    expect(withAppearance(["only"]).map(key)).toEqual(["light/false"]);
  });

  it("runs both themes and both motion settings on two cells", () => {
    const cells = withAppearance(["a", "b"]);
    expect(cells.map((c) => c.cell)).toEqual(["a", "b"]);
    expect(cells.map(key)).toEqual(["light/false", "dark/true"]);
  });

  it("runs every theme and motion pairing on four cells", () => {
    expect(new Set(withAppearance([1, 2, 3, 4]).map(key))).toEqual(
      new Set(["light/false", "dark/true", "light/true", "dark/false"]),
    );
  });

  it("does not tie a second axis to the theme", () => {
    const sizes = withAppearance(
      [16, 32].flatMap((root) => [1, 2, 3, 4, 5].map(() => root)),
    );
    for (const root of [16, 32]) {
      const themes = sizes.filter((c) => c.cell === root).map((c) => c.theme);
      expect(new Set(themes)).toEqual(new Set(["light", "dark"]));
    }
  });

  it("rotates the cycle with an offset", () => {
    expect(withAppearance(["x"], 1).map(key)).toEqual(["dark/true"]);
  });
});

describe("browser spec appearance grids", () => {
  it("loops over a theme, motion or text-size list only where the reason is recorded", () => {
    const allowed = Object.fromEntries(
      Object.entries(AXIS_LOOPS).map(([file, { loops }]) => [file, loops]),
    );
    expect(axisLoopCounts()).toEqual(allowed);
  });

  it("recognizes literal, named and differently named axis loops", () => {
    const source = `
      const sizes = [16, 32];
      const themes = ["dark", "light"] as const;
      for (const motion of [false, true]) {}
      for (const t of themes) {}
      for (const px of sizes) {}
      for (const mode of ["reduce", "no-preference"]) {}
      for (const { theme } of withAppearance([1, 2])) {}
      for (const width of [1280, 390]) {}`;
    expect(
      forOfLoops(source)
        .filter((loop) => isAxisLoop(source, loop))
        .map((loop) => loop.binding),
    ).toEqual(["motion", "t", "px", "mode"]);
  });
});
