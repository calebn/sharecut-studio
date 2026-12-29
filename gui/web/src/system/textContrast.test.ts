import { describe, expect, it } from "vitest";
import {
  paintedPairs,
  rulesPaintingTextAndGround,
} from "../test/cssColorPairs";
import {
  contrastRatio,
  resolveToken,
  type ThemeName,
  themeTokens,
} from "../test/themeTokens";

const THEMES: readonly ThemeName[] = ["dark", "light", "light-auto"];
const GROUNDS = [
  "--color-field",
  "--color-bg-canvas",
  "--color-bg-base",
  "--color-bg-raised",
  "--color-bg-overlay",
  "--color-bg-sunken",
] as const;

/** The studio's axe runs switch color-contrast off (e2e/axe.ts), so the text inks are held here. */
describe("body text contrast (WCAG 1.4.3)", () => {
  it.each(THEMES)(
    "keeps primary and secondary text at 4.5:1 on every ground in %s",
    (theme) => {
      const tokens = themeTokens(theme);
      for (const ink of ["--color-text-primary", "--color-text-secondary"]) {
        for (const ground of GROUNDS) {
          expect(
            contrastRatio(
              resolveToken(tokens, ink),
              resolveToken(tokens, ground),
            ),
            `${theme}: ${ink} on ${ground}`,
          ).toBeGreaterThanOrEqual(4.5);
        }
      }
    },
  );
});

/**
 * Where a translucent fill sits, for rules whose host is one known surface.
 * Every other translucent fill is held over all of them.
 */
const PLAYER_AB = ".sys-player-ab.ui-segmented > .ui-control";
const HOSTS: Readonly<Record<string, readonly string[]>> = {
  // The Player card (`.sys-player`).
  [`${PLAYER_AB}[aria-pressed="true"]`]: ["--color-bg-raised"],
  [`${PLAYER_AB}--quiet[aria-pressed="true"]:hover:not( :where(:disabled, [aria-disabled="true"]) )`]:
    ["--color-bg-raised"],
  // The app header.
  ".sys-version-pill": ["--color-bg-canvas"],
  // Exported file rows on the Deliver stage, never in a sheet.
  '.dv-file-row[data-kind="audio"] .dv-file-tile': [
    "--color-bg-canvas",
    "--color-bg-raised",
  ],
};

/** Rules whose colours a person picks, so no token decides them. */
const USER_COLOURS = [".video-colors-sample"];

const CLIP_INKS = [
  "--color-clip-dialogue-0",
  "--color-clip-dialogue-1",
  "--color-clip-dialogue-2",
  "--color-clip-music",
  "--color-clip-sfx",
];
const SURFACES = GROUNDS.map((name) => `var(${name})`);

/** Text and ground that different rules set: [ink, grounds]. */
const LISTED: readonly (readonly [string, readonly string[]])[] = [
  // Links, errors and warnings written straight on a surface.
  ["--color-accent-fg", SURFACES],
  ["--color-danger", SURFACES],
  ["--color-warning", SURFACES],
  [
    "--color-timeline-text",
    [
      "var(--color-timeline-well)",
      "var(--color-timeline-lane)",
      "var(--color-timeline-lane-muted)",
    ],
  ],
  // The fixed-dark transport strip.
  [
    "--color-transport-text",
    [
      "var(--color-transport-top)",
      "var(--color-transport-bottom)",
      "var(--color-transport-control)",
      "var(--color-transport-chip)",
    ],
  ],
  [
    "--color-transport-muted",
    [
      "var(--color-transport-top)",
      "var(--color-transport-bottom)",
      "var(--color-transport-control)",
    ],
  ],
  ...["warning", "ok", "danger", "audition"].map(
    (role) =>
      [
        `--color-transport-${role}`,
        ["var(--color-transport-top)", "var(--color-transport-bottom)"],
      ] as const,
  ),
  // Timeline clip names (`.clip-label`).
  ["--color-clip-label", CLIP_INKS.map((name) => `var(${name})`)],
];

/**
 * Pairs below 4.5:1 today, with their worst ratio. Fix the CSS, then delete the
 * row; the test fails on a row that no longer matches.
 */
const KNOWN: Readonly<Record<ThemeName, readonly string[]>> = (() => {
  const abPressed = ".sys-ab .ui-segmented > .ui-control";
  // The A/B row of a seam sits in the Inspector sheet, on the overlay rung.
  const ab = [
    `${abPressed}[aria-pressed="true"] 4.16`,
    `${abPressed}--quiet[aria-pressed="true"]:hover:not( :where(:disabled, [aria-disabled="true"]) ) 4.16`,
  ];
  // The M of a muted track.
  const mute = ".trk-btn.active.mute, .trk-btn.mute.active";
  const light = [
    `${mute} 3.57`,
    // No element carries `.badge` today.
    ".badge.mute 3.96",
    // The label's text shadow is not counted.
    "--color-clip-label on var(--color-clip-dialogue-1) 3.34",
    "--color-clip-label on var(--color-clip-dialogue-2) 3.86",
  ];
  return {
    dark: [...ab, `${mute} 2.88`, ".badge.mute 3.41"],
    light,
    "light-auto": light,
  };
})();

function worst(
  ink: string,
  ground: string,
  theme: ThemeName,
  surfaces?: readonly string[],
): number {
  return Math.min(
    ...paintedPairs(ink, ground, theme, surfaces).map((pair) =>
      contrastRatio(pair.ink, pair.ground),
    ),
  );
}

describe("component colour pairs (WCAG 1.4.3)", () => {
  const rules = rulesPaintingTextAndGround().filter(
    (rule) => !USER_COLOURS.includes(rule.selector),
  );

  it("reads the rules it judges", () => {
    expect(rules.length).toBeGreaterThan(150);
    const selectors = rules.map((rule) => rule.selector);
    expect(selectors).toEqual(expect.arrayContaining(Object.keys(HOSTS)));
  });

  it.each(THEMES)("keeps text at 4.5:1 on its own fill in %s", (theme) => {
    const low: string[] = [];
    const judge = (name: string, ratio: number) => {
      if (ratio < 4.5) low.push(`${name} ${ratio.toFixed(2)}`);
    };
    for (const { selector, color, background } of rules) {
      judge(selector, worst(color, background, theme, HOSTS[selector]));
    }
    for (const [ink, grounds] of LISTED) {
      for (const ground of grounds) {
        judge(`${ink} on ${ground}`, worst(`var(${ink})`, ground, theme));
      }
    }
    expect(low.sort()).toEqual([...KNOWN[theme]].sort());
  });
});
