import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

describe("App styles", () => {
  it("imports daw.css so Home is styled before a project opens", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const src = readFileSync(join(here, "App.tsx"), "utf8");
    expect(src).toMatch(/import ["']\.\/styles\/daw\.css["']/);
  });

  it("sizes follow chrome with rem and @container, not viewport media", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const src = readFileSync(
      join(here, "styles/partials/presence.css"),
      "utf8",
    );
    expect(src).not.toMatch(/@media\s*\(/);
    const px = [...src.matchAll(/(?<![\d.])(\d+)px\b/g)].map((m) =>
      Number(m[1]),
    );
    expect(px.every((n) => n <= 1)).toBe(true);
  });

  it("sizes the presence faces with rem and the header @container, not viewport media", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const src = readFileSync(
      join(here, "styles/partials/stage-people.css"),
      "utf8",
    );
    expect(src).not.toMatch(/@media\s*\((?!pointer)/);
    expect(src).toMatch(/@container sys-app-header \(max-width: 40rem\)/);
    const px = [...src.matchAll(/(?<![\d.])(\d+)px\b/g)].map((m) =>
      Number(m[1]),
    );
    expect(px.every((n) => n <= 1)).toBe(true);
  });

  it("lets the Range sheet value fields shrink inside a narrow sheet", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const src = readFileSync(
      join(here, "styles/partials/inspector.css"),
      "utf8",
    );
    const rule = src.match(/\.range-field\s*\{[^}]*min-inline-size:[^;]*;/g);
    expect(rule?.at(-1)).toMatch(/min-inline-size:\s*min\(12rem,\s*100%\)/);
    expect(src).toMatch(
      /\.range-field \.sys-scrub-box\s*\{[^}]*min-inline-size:\s*0;/,
    );
  });

  it("caps Dialog and Menu overlays to dvh with internal scroll", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const palette = readFileSync(
      join(here, "styles/partials/command-palette.css"),
      "utf8",
    );
    expect(palette).toMatch(/max-height:\s*min\(\s*90dvh/);
    expect(palette).toMatch(
      /\.command-palette-body\s*\{[^}]*overflow-y:\s*auto/s,
    );
    expect(palette).not.toMatch(
      /\.share-dialog-body\s*\{[^}]*overflow-y:\s*auto/s,
    );
    const ui = readFileSync(join(here, "styles/partials/ui.css"), "utf8");
    expect(ui).toMatch(/\.ui-menu-panel\s*\{[^}]*overflow-y:\s*auto/s);
    expect(ui).toMatch(/--menu-available-height/);
    expect(ui).not.toMatch(/100dvh - var\(--player-height\)/);
  });

  it("holds the touch floor on dialog footer actions at every pointer", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const palette = readFileSync(
      join(here, "styles/partials/command-palette.css"),
      "utf8",
    );
    expect(palette).toMatch(
      /\.share-dialog-actions \.ui-control\s*\{[^}]*min-block-size:\s*var\(--touch-min\)/s,
    );
  });

  it("keeps badge content on one line", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const src = readFileSync(join(here, "styles/partials/layout.css"), "utf8");
    const badgeRule = src.match(/\.badge\s*\{(?<declarations>[^}]*)\}/);

    expect(badgeRule?.groups?.declarations).toMatch(/white-space:\s*nowrap/);
  });

  it("makes FocusPull reduced motion an instant visual cut", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const ui = readFileSync(join(here, "styles/partials/ui.css"), "utf8");

    expect(ui).toMatch(/@media \(prefers-reduced-motion: reduce\)/);
    expect(ui).toMatch(/\.focus-pull-exit\s*\{[^}]*display:\s*none/s);
    expect(ui).toMatch(
      /\.focus-pull-pending,[\s\S]*?\.focus-pull-enter\s*\{[^}]*opacity:\s*1/s,
    );
    expect(ui).toMatch(/\.focus-pull-pending\s*\{[^}]*visibility:\s*hidden/s);
    expect(ui).toMatch(
      /\.focus-pull-pending,[\s\S]*?\.focus-pull-enter\s*\{[^}]*visibility:\s*visible/s,
    );
  });

  it("paints menu focus rings inside scrolling panels", () => {
    // .ui-menu-panel scrolls (overflow-y: auto); a focus outline with a
    // positive offset would clip at the scrollport edge (#184), so the
    // focus-visible rule must paint the ring inside the item instead.
    const here = dirname(fileURLToPath(import.meta.url));
    const src = readFileSync(join(here, "styles/partials/ui.css"), "utf8");
    const rule = src.match(/\.ui-menu-panel[^{]*:focus-visible\s*{([^}]*)}/);
    expect(rule).toBeTruthy();
    const body = rule![1] ?? "";
    expect(body).toMatch(/box-shadow:\s*inset/);
    expect(body).not.toMatch(/outline-offset/);
  });

  it("gives the lane header's Mute and Solo the touch target on a coarse pointer (#1028)", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const src = readFileSync(join(here, "styles/partials/layout.css"), "utf8");
    const coarse = src.match(
      /@media \(pointer: coarse\) \{\s*\.track-transport-btns \.trk-btn \{([^}]*)\}/,
    );
    expect(coarse).toBeTruthy();
    const body = coarse![1] ?? "";
    expect(body).toMatch(/min-inline-size:\s*var\(--touch-min\)/);
    expect(body).toMatch(/min-block-size:\s*var\(--touch-min\)/);
  });

  it("gives every ui-control variant, segment and action pill the touch target on a coarse pointer (#1315, #1388, #6910)", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const src = readFileSync(join(here, "styles/partials/ui.css"), "utf8");
    const coarse = src.match(
      /@media \(pointer: coarse\) \{\s*\.ui-control,\s*\.ui-segmented > \.ui-control,\s*button\.pill\.pill--action \{([^}]*)\}/,
    );
    expect(coarse).toBeTruthy();
    const body = coarse![1] ?? "";
    expect(body).toMatch(/min-block-size:\s*var\(--touch-min\)/);
    expect(body).toMatch(/min-inline-size:\s*var\(--touch-min\)/);
    expect(
      src.indexOf("@media (pointer: coarse) {\n  .ui-control,"),
    ).toBeGreaterThan(src.indexOf(".ui-control--compact {"));
  });

  it("wraps and grows the segmented track cleanly at every pointer and marks active controls in forced colors (#1388, #6910)", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const read = (f: string) => readFileSync(join(here, f), "utf8");
    const ui = read("styles/partials/ui.css");
    const playerAb = read("styles/partials/system-player-ab.css");
    const track = ui.match(/\.ui-segmented \{([^}]*)\}/);
    expect(track).toBeTruthy();
    expect(track![1]).toMatch(/flex-wrap:\s*wrap/);
    expect(track![1]).toMatch(/max-inline-size:\s*100%/);
    expect(track![1]).toMatch(/block-size:\s*auto/);
    expect(track![1]).toMatch(/min-block-size:\s*var\(--control-height\)/);
    const forced = ui.match(/@media \(forced-colors: active\) \{[\s\S]*?\n\}/);
    expect(forced?.[0]).toMatch(/forced-color-adjust:\s*none/);
    expect(forced?.[0]).toMatch(/Highlight/);
    expect(forced?.[0]).toMatch(/HighlightText/);
    expect(forced?.[0]).toMatch(/:hover/);
    expect(ui.indexOf("@media (forced-colors: active)")).toBeGreaterThan(
      ui.indexOf("@media (hover: hover) and (pointer: fine)"),
    );
    expect(playerAb).toMatch(
      /\.sys-player:not\(\.sys-player--expanded\)\s+\.sys-player-ab\.ui-segmented\s*\{[^}]*flex-wrap:\s*nowrap/s,
    );
  });

  it("keeps the native text selection out of the Script on touch (#1029)", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const css = readFileSync(join(here, "styles/partials/system.css"), "utf8");
    const at = css.indexOf(".sys-script-body {");
    expect(at).toBeGreaterThan(-1);
    const body = css.slice(at, css.indexOf("\n}", at));
    expect(body).toMatch(/-webkit-user-select:\s*none/);
    expect(body).toMatch(/(?<!-webkit-)user-select:\s*none/);
    expect(body).toMatch(/-webkit-touch-callout:\s*none/);
  });

  it("paints dialog focus rings inside the scrolling body", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const src = readFileSync(
      join(here, "styles/partials/command-palette.css"),
      "utf8",
    );
    const rule = src.match(
      /\.command-palette-body\s+:is\([^)]*\):focus-visible\s*\{([^}]*)}/,
    );
    expect(rule).toBeTruthy();
    const body = rule![1] ?? "";
    expect(body).toMatch(/box-shadow:\s*inset/);
    expect(body).not.toMatch(/outline-offset/);
  });

  it("rests Home sheets and toasts on the screen edge, not phantom frame chrome", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const frame = readFileSync(
      join(here, "styles/partials/stage-frame.css"),
      "utf8",
    );
    const home = frame.match(
      /html\[data-surface="home"\]\[data-shell\]\s*\{([^}]*)}/,
    );
    expect(home).toBeTruthy();
    expect(home![1]).toMatch(
      /--frame-bottom-chrome:\s*env\(safe-area-inset-bottom\)/,
    );
    expect(home![1]).toMatch(
      /--frame-header-end:\s*env\(safe-area-inset-top\)/,
    );
    // It must come after every rule that sets the variable from the shell.
    const reset = frame.indexOf('html[data-surface="home"][data-shell]');
    const lastShell = frame.lastIndexOf("--frame-bottom-chrome: calc(");
    expect(reset).toBeGreaterThan(lastShell);
  });

  it("Home clears the status bar with the top inset, wide and narrow", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const css = readFileSync(join(here, "styles/partials/system.css"), "utf8");
    const rule = (selector: string) =>
      css.match(new RegExp(`${selector}\\s*\\{([^}]*)}`))?.[1];
    expect(rule("\\.sys-home-column")).toMatch(
      /padding-block-start:\s*max\(var\(--space-8\),\s*env\(safe-area-inset-top\)\)/,
    );
    expect(rule("\\.sys-home\\[data-narrow\\] \\.sys-home-column")).toMatch(
      /padding-block-start:\s*env\(safe-area-inset-top\)/,
    );
    expect(rule("\\.sys-home-hint")).toMatch(/text-wrap:\s*balance/);
    expect(rule("\\.sys-home-nowrap")).toMatch(/white-space:\s*nowrap/);
  });

  it("draws Home's loading skeleton at the card list's columns, gaps and heights", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const css = readFileSync(join(here, "styles/partials/system.css"), "utf8");
    const columns = [
      ...css.matchAll(
        /\.sys-home \.sys-project-list--card,\s*\.sys-home \.sys-skeleton-blocks--cards\s*\{\s*grid-template-columns:\s*repeat\((\d), minmax\(0, 1fr\)\);/g,
      ),
    ].map((found) => Number(found[1]));
    expect(columns).toEqual([2, 3, 4]);
    const rule = (selector: string) =>
      [...css.matchAll(new RegExp(`\\n${selector}\\s*\\{([^}]*)}`, "g"))]
        .map((found) => found[1])
        .join("\n");
    expect(rule("\\.sys-home \\.sys-skeleton")).toMatch(/padding:\s*0;/);
    expect(rule("\\.sys-home \\.sys-skeleton-blocks--cards")).toMatch(
      /gap:\s*var\(--space-5\)/,
    );
    expect(rule("\\.sys-home \\.sys-skeleton-blocks--list")).toMatch(
      /gap:\s*var\(--space-3\)/,
    );
    const card = rule("\\.sys-project--card").match(
      /block-size:\s*([\d.]+rem)/,
    )?.[1];
    expect(card).toBe("9.5rem");
    expect(
      rule("\\.sys-home \\.sys-skeleton-blocks--cards \\.sys-skeleton-block"),
    ).toContain(`block-size: ${card}`);
    expect(
      rule("\\.sys-home \\.sys-skeleton-blocks--list \\.sys-skeleton-block"),
    ).toContain("block-size: 4.625rem");
  });

  it("gives Dismiss all its 44 px for every pointer, and wraps the group head instead of pushing it off the edge", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const css = readFileSync(
      join(here, "styles/partials/review-stage.css"),
      "utf8",
    );
    const rule = (selector: string) =>
      css.match(new RegExp(`(?:^|\\n)${selector}\\s*\\{([^}]*)}`))?.[1];
    const bulk = rule("\\.rv-bulk-action");
    expect(bulk).toMatch(/min-block-size:\s*var\(--touch-min\)/);
    expect(bulk).toMatch(/min-inline-size:\s*var\(--touch-min\)/);
    expect(bulk).toMatch(/flex:\s*none/);
    expect(bulk).toMatch(/white-space:\s*nowrap/);
    // The rule sits at the top level, not inside a pointer media query.
    const before = css.slice(0, css.indexOf(".rv-bulk-action"));
    const depth = [...before].reduce(
      (n, c) => n + (c === "{" ? 1 : c === "}" ? -1 : 0),
      0,
    );
    expect(depth).toBe(0);
    expect(css).toMatch(
      /\.rv-group-head\s*\{[^}]*flex-wrap:\s*wrap;[^}]*row-gap:/,
    );
  });

  it("lets the Listen dock grow and wrap its Comment button under the transport at large text", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const css = readFileSync(join(here, "styles/partials/system.css"), "utf8");
    const rule = (selector: string) =>
      css.match(new RegExp(`\\n${selector}\\s*\\{([^}]*)}`))?.[1];
    const dock = rule("\\.sys-listen-dock");
    expect(dock).toMatch(/block-size:\s*auto/);
    expect(dock).toMatch(/min-block-size:\s*var\(--player-dock-height\)/);
    expect(dock).toMatch(
      /grid-template-rows:\s*var\(--touch-min\) var\(--control-height\)\s+auto;/,
    );
    expect(rule("\\.sys-listen-dock-transport")).toMatch(/flex-wrap:\s*wrap/);
    expect(rule("\\.sys-listen-dock-cluster")).toMatch(/flex-wrap:\s*nowrap/);
  });

  it("rests the room's sheets on the dock with rules keyed on its panel and the keyboard, and keeps the notch padding in row mode", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const css = readFileSync(
      join(here, "styles/partials/bottom-sheet.css"),
      "utf8",
    );
    const rule = (mode: string) =>
      css.match(
        new RegExp(
          `html\\[data-room-sheet="${mode}"\\]:not\\(\\[data-keyboard="open"\\]\\)\\s+\\.bottom-sheet-root:has\\(> \\.bottom-sheet\\.sys-room-docked\\)\\s*\\{([^}]*)}`,
        ),
      )?.[1];
    const row = rule("bottom");
    const column = rule("end");
    expect(row).toBeTruthy();
    expect(column).toBeTruthy();
    expect(row).toMatch(/bottom:\s*var\(--room-sheet-bottom\)/);
    expect(row).not.toMatch(/padding/);
    expect(row).not.toMatch(/height|margin/);
    expect(column).toMatch(/inset-inline-end:\s*var\(--room-sheet-end\)/);
    expect(column).toMatch(/padding-inline-end:\s*0/);
    expect(column).not.toMatch(/height|margin/);
  });

  it("adds the Safari viewport pan to the host Room sheet's top under a coarse pointer (#4660)", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const css = readFileSync(
      join(here, "styles/partials/bottom-sheet.css"),
      "utf8",
    );
    const coarse = css.match(
      /@media \(pointer: coarse\)\s*\{\s*html\[data-viewport-pan\]\[data-room-sheet\]\[data-shell="phone"\]:not\(\s*\[data-keyboard="open"\]\s*\)\s+\.bottom-sheet-root:has\(> \.bottom-sheet\.sys-room-comments\)\s*\{([^}]*)}/,
    )?.[1];
    expect(coarse, "a coarse pan rule on the room sheet's root").toBeTruthy();
    expect(coarse).toMatch(/top:\s*calc\(/);
    expect(coarse).toContain("--room-sheet-top");
    expect(coarse).toContain("--frame-header-end");
    expect(coarse).toMatch(/\+\s*var\(--viewport-pan-top\)/);
  });

  describe("the host phone peek's unread badge (#4660)", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const css = [
      "styles/partials/system-record.css",
      "styles/partials/system-record-room.css",
    ]
      .map((path) => readFileSync(join(here, path), "utf8"))
      .join("\n");
    const body = (selector: string) =>
      css.match(new RegExp(`${selector}\\s*\\{([^}]*)}`))?.[1] ?? "";

    it("keeps the touch floor on the peek and gives the inline badge a token radius, no px", () => {
      expect(body("\\.sys-room-view-peek")).toMatch(
        /min-block-size:\s*var\(--touch-min\)/,
      );
      const inline = body("\\.sys-dock-badge--inline");
      expect(inline).toMatch(/position:\s*static/);
      expect(inline).toMatch(/border-radius:\s*var\(--radius-xl\)/);
      expect(inline).not.toMatch(/\dpx/);
    });
  });
  describe("the phone Mix track name", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const css = readFileSync(
      join(here, "styles/partials/track-mix.css"),
      "utf8",
    );
    const name = css.match(/\.track-mix-name\s*\{([^}]*)}/)?.[1] ?? "";

    it("wraps to two lines, breaks long words and no longer forces one line", () => {
      expect(name).toMatch(/line-clamp:\s*2/);
      expect(name).toMatch(/overflow-wrap:\s*anywhere/);
      expect(name).not.toMatch(/nowrap/);
    });

    it("stacks the name above M, S and Volume on phones and moves Volume to a third line when very narrow", () => {
      expect(css).not.toMatch(/max-width:\s*16rem/);
      const stacked = css.match(
        /@container track-mix \(max-width: 28rem\)\s*\{([\s\S]*?)\n\}/,
      )?.[1];
      expect(stacked).toMatch(/grid-row:\s*1 \/ span 2/);
      expect(stacked).toMatch(/grid-column:\s*2 \/ -1/);
      expect(stacked).toMatch(/line-clamp:\s*3/);
      expect(stacked).not.toMatch(/nowrap/);
      expect(
        css.match(
          /@container track-mix \(max-width: 14rem\)\s*\{([\s\S]*?)\n\}/,
        )?.[1],
      ).toMatch(/grid-row:\s*3/);
    });
  });

  it("keeps short-frame header, player, and stacked lanes compact under 200% text", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const shortCss = readFileSync(
      join(here, "styles/partials/system-short-frame.css"),
      "utf8",
    );
    const editCss = readFileSync(
      join(here, "styles/partials/stage-edit-stacked.css"),
      "utf8",
    );
    const dawCss = readFileSync(join(here, "styles/daw.css"), "utf8");
    expect(dawCss).toMatch(
      /@import "\.\/partials\/stage-edit-stacked\.css";\s*@import "\.\/partials\/stage-edit\.css";/,
    );
    expect(shortCss).toMatch(/html\[data-frame-short\] \.sys-app-header/);
    expect(shortCss).toMatch(/min-block-size:\s*var\(--touch-fixed\)/);
    expect(shortCss).toMatch(
      /html\[data-frame-short\]\s+\.sys-player-host\s+>\s+\.sys-player:not\(\.sys-player--expanded\)/,
    );
    expect(shortCss).toMatch(/html\[data-frame-short\] \.sys-script-chrome/);
    expect(editCss).toMatch(
      /\.edit-workspace--stacked \.edit-timeline-col\s*\{\s*min-block-size:\s*min\(\s*100%,/,
    );
    expect(editCss).toMatch(
      /html\[data-frame-short\] \.edit-workspace--stacked \.edit-timeline-col\s*\{\s*flex:\s*0 1 auto;\s*min-block-size:\s*min\(\s*var\(--stage-stacked-lanes-min\),\s*calc\(100% - var\(--stage-stacked-script-folded-min\)\)\s*\)/,
    );
    expect(editCss).toMatch(
      /html\[data-frame-short\] \.edit-workspace--stacked \.edit-script\s*\{\s*flex:\s*1 1 0;\s*min-block-size:\s*var\(--stage-stacked-script-folded-min\)/,
    );
    expect(editCss).toMatch(
      /@container app \(max-height:\s*15rem\)\s*\{[^{}]*\.edit-timeline-col,[^{}]*\.edit-script\s*\{\s*flex:\s*1 1 0;\s*min-block-size:\s*0;/,
    );
  });

  it("clears the phone Action bar dock and floating corner on VideoStudioHost using theme tokens (#6366)", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const videoCss = readFileSync(
      join(here, "styles/partials/video-workspace.css"),
      "utf8",
    );
    expect(videoCss).toMatch(
      /\.video-studio-host > \.ui-control\s*\{[^}]*background:\s*var\(--color-bg-elevated\)/,
    );
    expect(videoCss).toMatch(
      /html\[data-shell="phone"\] \.video-studio-host > \.ui-control\s*\{[^}]*min-inline-size:\s*var\(--touch-min\)[^}]*min-block-size:\s*var\(--touch-min\)/,
    );
    // Over the host's Record dock it isn't shown at all (#6929).
    expect(videoCss).toMatch(
      /:has\(\.sys-dock\[data-seat="host"\]\)\s*~ \.video-studio-host\s*> \.ui-control\[aria-haspopup="dialog"\]\s*\{\s*display:\s*none/,
    );
    expect(videoCss).toContain("--action-dock-height");
    expect(videoCss).toContain("--phone-edit-corner-height");
    expect(videoCss).not.toMatch(
      /(?:^|[^0-9.])(?:0|[2-9]|\d{2,})(?:\.\d+)?px\b/,
    );
  });

  it("lets .sys-scrub-row wrap inside narrow 200% containers while keeping non-cyclic min-inline-size (#6933)", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const systemCss = readFileSync(
      join(here, "styles/partials/system.css"),
      "utf8",
    );
    expect(systemCss).toMatch(
      /\.sys-scrub-row\s*\{[^}]*flex-wrap:\s*wrap;[^}]*max-inline-size:\s*100%;/s,
    );
    expect(systemCss).toMatch(
      /\.sys-scrub-box\s*\{[^}]*min-inline-size:\s*5\.5rem;/s,
    );
  });
});
