import fs from "node:fs";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import {
  openEnvelopePoint,
  showEnvelope,
} from "../e2e/envelopeCreationEvidence";
import { fontsReady } from "../e2e/fontsReady";
import { createRelocatedE2eProject } from "../e2e/liveProject";
import { openHostProject } from "../e2e/overlayReachability";
import { openSuggestedPendingEdit } from "../e2e/pendingEdit";
import {
  openPhoneTimeline,
  rememberInspectorDetent,
} from "../e2e/phoneTimeline";
import {
  describeReach,
  type Reach,
  type ReachScan,
  reachFailures,
} from "../e2e/reachability";
import { withShareableProject } from "../e2e/shareableProject";
import { openHostShare } from "../e2e/shareNavigation";
import {
  armRange,
  disarmRange,
  inspectSelection,
  openPanel,
  phone as stagePhone,
} from "../e2e/stageNav";
import { setTheme, type Theme, withAppearance } from "../e2e/theme";
import { inspectTrack } from "../e2e/trackHeader";
import { selectWord } from "../e2e/transcriptEdit";

test.use({ hasTouch: true, actionTimeout: 15_000 });
test.describe.configure({ timeout: 600_000 });

/**
 * One sweep over the touch surfaces at the shell boundaries and two text
 * scales: every interactive control is at least 44 CSS px, sits inside the
 * visual viewport once scrolled to, and is not under another element or a
 * scrim. Sizes are layout boxes, so a transition cannot shrink one (#1418).
 *
 * The selection surfaces (sheet, armed range), the shell chrome, Review and the
 * Script and Prepare stages are swept whole, at every cell. A control inside a
 * closed <details> is not a control until it opens. Transcript words are inline
 * text and wait on the dense-target decision (DENSE).
 *
 * At phone widths every stop also holds that nothing scrolls sideways, the page
 * or a pane, outside the surfaces that pan by design.
 */
type Cell = {
  name: string;
  width: number;
  height: number;
  rootPx: number;
};

const PHONES: readonly Cell[] = [
  { name: "phone 360", width: 360, height: 780, rootPx: 16 },
  {
    name: "phone 360, 200% text",
    width: 360,
    height: 780,
    rootPx: 32,
  },
  { name: "phone 390", width: 390, height: 844, rootPx: 16 },
  {
    name: "phone 390, 200% text",
    width: 390,
    height: 844,
    rootPx: 32,
  },
  { name: "phone max 767", width: 767, height: 1000, rootPx: 16 },
];

const TABLETS: readonly Cell[] = [
  { name: "tablet min 768", width: 768, height: 1024, rootPx: 16 },
  { name: "tablet 820", width: 820, height: 1180, rootPx: 16 },
  {
    name: "tablet 820, 200% text",
    width: 820,
    height: 1180,
    rootPx: 32,
  },
  { name: "tablet max 1194", width: 1194, height: 800, rootPx: 16 },
  {
    name: "desktop min 1195",
    width: 1195,
    height: 800,
    rootPx: 16,
  },
];

const LANDSCAPES: readonly Cell[] = [
  {
    name: "phone landscape 844",
    width: 844,
    height: 390,
    rootPx: 16,
  },
  {
    name: "iPad landscape 1180",
    width: 1180,
    height: 834,
    rootPx: 16,
  },
  {
    name: "iPad Pro 11 landscape 1194",
    width: 1194,
    height: 834,
    rootPx: 16,
  },
  {
    name: "iPad landscape short Safari",
    width: 1180,
    height: 620,
    rootPx: 16,
  },
];

const REACHABILITY_CELLS = [...PHONES, ...TABLETS, ...LANDSCAPES];

/**
 * Canvas targets reach 44 px through the dense-target pattern
 * (docs/communication-philosophy.md): their hit area grows invisibly and the
 * selected target is editable from 44 px inspector controls. The tab strip
 * carries the same actions.
 */
const DENSE = [
  ".fade-corner",
  ".trim-handle",
  ".clip-hit",
  ".sys-ruler-body",
  ".track-headers-well",
  // Transcript text: inline words in running text, where a taller hit area would take
  // the neighbouring line's taps (docs/communication-philosophy.md, #1602). Speaker
  // and timestamp buttons keep their 44 px touch targets.
  ".sys-script-word",
  // The Inspector sheet's grip is a 44 px hit; its bar is a 36 x 5 px pill.
  ".sys-inspector-grip-bar",
];

/** Every selection surface on the phone is the Inspector sheet. */
const SHEET = ".sys-inspector";
const SHEET_BODY = ".sys-inspector-scroll";

const SIZE_EXEMPT = [".sys-marker-hit"];

/** Surfaces that pan sideways by design. */
const PANS_SIDEWAYS = [".timeline-scroll"];

/**
 * Panes that pan sideways today at 200% text. Fix the layout, then delete the
 * row. The Prepare stage's Import audio tile and the track Inspector's note row
 * are each wider than a 360 or 390 px phone.
 */
const KNOWN_SIDEWAYS_200 = [
  ".stage-host:has(.sys-prepare .sys-start-pair)",
  ".sys-inspector-scroll:has(.sys-inspector-note)",
];

/** The page and every scroll pane wider than its box. */
async function sidewaysScroll(page: Page): Promise<Reach[]> {
  return page.evaluate(
    ({ pans, known }) => {
      const out: Reach[] = [];
      const root = document.documentElement;
      const allowed =
        root.style.fontSize === "32px" ? `${pans},${known}` : pans;
      for (const el of [
        root,
        ...document.body.querySelectorAll<HTMLElement>("*"),
      ]) {
        if (el !== root) {
          if (!/auto|scroll/.test(getComputedStyle(el).overflowX)) continue;
          if (el.matches(allowed) || !el.checkVisibility()) continue;
          // A text field scrolls its own value.
          if (el.matches("input, textarea, select")) continue;
        }
        // One pixel of slack for subpixel layout.
        if (el.scrollWidth <= el.clientWidth + 1) continue;
        const box = el.getBoundingClientRect();
        out.push({
          failure: "scrolls-sideways",
          control: `${el.tagName.toLowerCase()}.${el.classList[0] ?? ""} by ${el.scrollWidth - el.clientWidth}px`,
          layout: { width: el.clientWidth, height: el.clientHeight },
          rect: {
            left: box.left,
            top: box.top,
            right: box.right,
            bottom: box.bottom,
          },
        });
      }
      return out;
    },
    {
      pans: PANS_SIDEWAYS.join(","),
      known: KNOWN_SIDEWAYS_200.join(","),
    },
  );
}

/** The control scan, with the sideways check where the viewport is a phone's. */
async function scanStop(page: Page, scan: ReachScan): Promise<Reach[]> {
  const phone = (page.viewportSize()?.width ?? 0) <= 767;
  const sideways = phone ? await sidewaysScroll(page) : [];
  return [...sideways, ...(await reachFailures(page, scan))];
}

/** The Script pane, which the Edit stage's own scan leaves to its own sweep. */
const PANELS = [".edit-script", ".phone-edit-script"];

/** What a stage other than Edit shows between the header and the Player. */
const STAGE_BODY = ".stage-frame-body";

async function arrive(
  page: Page,
  cell: Cell,
  open: (page: Page) => Promise<void> = openHostProject,
) {
  await page.setViewportSize({ width: cell.width, height: cell.height });
  await open(page);
  if (cell.width <= 767) await openPhoneTimeline(page);
  await page.evaluate((px) => {
    document.documentElement.style.fontSize = `${px}px`;
  }, cell.rootPx);
  await expect
    .poll(() => page.evaluate(() => matchMedia("(pointer: coarse)").matches))
    .toBe(true);
}

async function settle(page: Page) {
  await expect
    .poll(() =>
      page.evaluate(() =>
        document
          .getAnimations()
          .every((a) => a.playState === "finished" || a.playState === "idle"),
      ),
    )
    .toBe(true);
}

/** Close from the keyboard so the touch reachability sweep keeps its input mode. */
async function closeSheet(page: Page) {
  const close = page.locator(SHEET).getByRole("button", { name: "Close" });
  await close.focus();
  await close.press("Enter");
  await expect(page.locator(SHEET)).toHaveCount(0);
}

/** Select the first clip with a tap and sweep the surface that opens for it. */
async function clipSurface(page: Page, sheet: boolean): Promise<Reach[]> {
  const hit = page.locator(".lane-row .clip-hit").first();
  await hit.scrollIntoViewIfNeeded();
  const point = await hit.evaluate((el) => {
    const box = el.getBoundingClientRect();
    const scroll = el.closest(".timeline-scroll")!.getBoundingClientRect();
    const left = Math.max(box.left, scroll.left);
    const right = Math.min(box.right, scroll.right, innerWidth);
    const top = Math.max(box.top, scroll.top);
    const bottom = Math.min(box.bottom, scroll.bottom, innerHeight);
    return { x: (left + right) / 2, y: (top + bottom) / 2 };
  });
  await page.touchscreen.tap(point.x, point.y);
  await inspectSelection(page);
  const sourceStart = page.getByRole("spinbutton", {
    name: "Source start",
    exact: true,
  });
  // A phone selection opens the sheet at half height; the rest of its body shows at full.
  const grip = page.getByRole("slider", { name: "Sheet height" });
  if (!(await sourceStart.isVisible()) && (await grip.count())) {
    await grip.focus();
    await page.keyboard.press("End");
    await settle(page);
  }
  await expect(sourceStart).toBeVisible();
  const surface = SHEET;
  await expect(page.locator(surface)).toBeVisible();
  await settle(page);
  const failures = await scanStop(page, {
    scope: surface,
    dense: DENSE,
    sizeExempt: SIZE_EXEMPT,
  });
  if (sheet) {
    await closeSheet(page);
  }
  return failures;
}

async function sweepCell(
  page: Page,
  cell: Cell,
  theme: Theme,
  projectPath: string,
): Promise<string> {
  const phone = cell.width <= 767;
  const sheet = cell.width <= 1194;
  const found: Record<string, Reach[]> = {};
  await arrive(page, cell, (p) => openHostShare(p, projectPath));
  await setTheme(page, theme);
  await fontsReady(page);
  await settle(page);

  found["shell chrome"] = await scanStop(page, {
    skip: [".bottom-sheet-root", ...PANELS],
    dense: DENSE,
    sizeExempt: SIZE_EXEMPT,
  });

  await inspectTrack(page, page.locator(".sys-track-main").first(), "enter");
  const surface = SHEET;
  await expect(page.locator(surface)).toBeVisible();
  await settle(page);
  found["track surface"] = await scanStop(page, {
    scope: surface,
    dense: DENSE,
    sizeExempt: SIZE_EXEMPT,
  });
  await closeSheet(page);

  found["clip surface"] = await clipSurface(page, sheet);

  if (sheet) {
    await armRange(page);
    await settle(page);
    found["armed range"] = await scanStop(page, {
      scope: ".range-actions",
      dense: DENSE,
      sizeExempt: SIZE_EXEMPT,
    });
    found["armed range"].push(...(await rangeFieldOverflow(page)));
    // Nothing waits in a sheet once armed; the same toggle disarms.
    await disarmRange(page);
  }

  if (phone) {
    await stagePhone.showListen(page);
    await expect(page.getByRole("main", { name: "Review" })).toBeVisible();
    found.review = await scanStop(page, {
      skip: [".bottom-sheet-root"],
      dense: DENSE,
      sizeExempt: SIZE_EXEMPT,
    });
  }

  await stagePhone.showText(page);
  await page
    .getByRole("button", { name: "Find in transcript" })
    .first()
    .click();
  await expect(
    page.getByRole("search", { name: "Find in transcript" }),
  ).toBeVisible();
  found["transcript panel"] = await scanStop(page, {
    scope: PANELS.join(","),
    skip: [".bottom-sheet-root"],
    dense: DENSE,
    sizeExempt: SIZE_EXEMPT,
  });

  await openPanel(page, "pipeline");
  await expect(page.locator(".sys-prepare")).toBeVisible();
  found["prepare stage"] = await scanStop(page, {
    scope: STAGE_BODY,
    skip: [".bottom-sheet-root"],
    dense: DENSE,
    sizeExempt: SIZE_EXEMPT,
  });

  // Phones comment from the Review stage, swept above. The Review comment
  // field opens with C and holds the name line.
  if (!phone) {
    await openPanel(page, "comments");
    await page.keyboard.press("c");
    const body = page
      .locator(".rv-compose")
      .getByRole("textbox", { name: "Comment", exact: true });
    await body.fill("Check this join");
    await expect(page.getByRole("textbox", { name: "Your name" })).toHaveCount(
      0,
    );
    await settle(page);
    found["review comment field"] = await scanStop(page, {
      scope: STAGE_BODY,
      skip: [".bottom-sheet-root"],
      dense: DENSE,
      sizeExempt: SIZE_EXEMPT,
    });
  }

  const report = Object.entries(found)
    .filter(([, failures]) => failures.length > 0)
    .map(([state, failures]) => `${state}\n${describeReach(failures)}`)
    .join("\n");
  return report ? `${cell.name}\n${report}` : "";
}

async function rangeFieldOverflow(page: Page): Promise<Reach[]> {
  return page.evaluate(() => {
    const out: Reach[] = [];
    for (const root of document.querySelectorAll<HTMLElement>(
      ".range-actions",
    )) {
      const held = root.getBoundingClientRect();
      for (const field of root.querySelectorAll<HTMLElement>(".range-field")) {
        const inner = field.querySelector(".sys-scrub-box") ?? field;
        const box = inner.getBoundingClientRect();
        if (!box.width || box.right <= held.right + 1) continue;
        out.push({
          failure: "overflows-container",
          control: `label.range-field "${field.textContent?.trim().slice(0, 20)}"`,
          layout: { width: field.offsetWidth, height: field.offsetHeight },
          rect: {
            left: box.left,
            top: box.top,
            right: box.right,
            bottom: box.bottom,
          },
        });
      }
    }
    return out;
  });
}

/**
 * A copy of the fixture whose first track carries a volume envelope and an effect
 * chain, so the track surface shows the effect switches and its first point opens in the Inspector.
 */
function seededProject(prefix: string) {
  const fixture = createRelocatedE2eProject(prefix);
  const project = JSON.parse(fs.readFileSync(fixture.projectPath, "utf8"));
  const trackId = project.timeline.tracks[0].id;
  project.mix.automation_envelopes = [
    {
      track_id: trackId,
      parameter: "volume",
      points: [
        { id: "sweep-first", time: 2, value: 0.6 },
        { id: "sweep-second", time: 10, value: 1.4 },
      ],
    },
  ];
  project.mix.processing_chains = [
    {
      track_id: trackId,
      effects: [
        { effect: "highpass", params: { frequency: 80 }, bypass: false },
        { effect: "afftdn", params: {}, bypass: true },
      ],
    },
  ];
  fs.writeFileSync(
    fixture.projectPath,
    `${JSON.stringify(project, null, 2)}\n`,
  );
  return fixture;
}

async function sweepSeededTrack(
  page: Page,
  projectPath: string,
  cells: readonly Cell[],
): Promise<string> {
  const reports: string[] = [];
  await rememberInspectorDetent(page, "half");
  for (const { cell, theme, reducedMotion } of withAppearance(cells)) {
    await page.emulateMedia({
      reducedMotion: reducedMotion ? "reduce" : "no-preference",
    });
    await arrive(page, cell, (p) => openHostShare(p, projectPath));
    await setTheme(page, theme);
    await inspectTrack(page, page.locator(".sys-track-main").first(), "enter");
    const surface = SHEET;
    await expect(page.locator(surface)).toBeVisible();
    await expect(page.getByRole("switch").first()).toBeVisible();
    await settle(page);
    const track = await scanStop(page, {
      scope: surface,
      dense: DENSE,
      sizeExempt: SIZE_EXEMPT,
    });
    await showEnvelope(page);
    await openEnvelopePoint(page, 1);
    await settle(page);
    const envelope = await scanStop(page, {
      scope: cell.width <= 1194 ? SHEET : ".sys-inspector",
      dense: DENSE,
      sizeExempt: SIZE_EXEMPT,
    });
    const failures = [...track, ...envelope];
    if (failures.length > 0) {
      reports.push(`${cell.name}\n${describeReach(failures)}`);
    }
  }
  return reports.join("\n\n");
}

async function sweep(page: Page, cells: readonly Cell[]): Promise<string> {
  return withShareableProject(async (projectPath) => {
    const reports: string[] = [];
    for (const { cell, theme, reducedMotion } of withAppearance(cells)) {
      await page.emulateMedia({
        reducedMotion: reducedMotion ? "reduce" : "no-preference",
      });
      reports.push(await sweepCell(page, cell, theme, projectPath));
    }
    return reports.filter(Boolean).join("\n\n");
  });
}

test("phone shells keep every control a finger can use at 360, 390 and 767 wide", async ({
  page,
}) => {
  expect(await sweep(page, PHONES), "controls a finger cannot use").toBe("");
});

/**
 * Phones where the Audio error pill and Retry are drawn beside Play, the clock
 * and the hear menu's chevron: 100% text on each phone, 150% text on the two
 * narrow ones, and 200% text on the widest only. A 360 or 390 px phone at 200%
 * text folds to Play, the clock and the chevron, and Retry is in the expanded
 * Player (tap the time).
 */
const RETRY_CELLS: readonly Cell[] = [
  ...PHONES.filter((phone) => phone.rootPx === 16),
  { name: "phone 360, 150% text", width: 360, height: 780, rootPx: 24 },
  { name: "phone 390, 150% text", width: 390, height: 844, rootPx: 24 },
  { name: "phone max 767, 200% text", width: 767, height: 1000, rootPx: 32 },
];

test("phone shells keep the Audio error pill and Retry a finger can use at 360, 390 and 767 wide at 100% text, at 360 and 390 at 150% text and at 767 at 200% text", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    // Corrupting a source recording makes /api/proxy/manifest fail so the Player
    // enters its real error state without depending on HTMLAudio premix fallback.
    fs.writeFileSync(
      path.join(path.dirname(projectPath), "raw", "reference.wav"),
      "not audio",
    );
    const reports: string[] = [];
    for (const cell of RETRY_CELLS) {
      await arrive(page, cell, (p) => openHostShare(p, projectPath));
      await expect(page.locator(".sys-pill--danger")).toBeVisible();
      await expect(page.getByRole("button", { name: "Retry" })).toBeVisible();
      await settle(page);
      const failures = await scanStop(page, {
        scope: ".stage-frame-player",
        dense: DENSE,
        sizeExempt: SIZE_EXEMPT,
      });
      if (failures.length > 0) {
        reports.push(`${cell.name}\n${describeReach(failures)}`);
      }
    }
    expect(reports.join("\n\n"), "controls a finger cannot use").toBe("");
  });
});

test("loaded tablet Player stays reachable at 200% text", async ({ page }) => {
  await arrive(page, {
    name: "tablet 820, 200% text",
    width: 820,
    height: 1180,
    rootPx: 32,
  });
  await settle(page);
  const play = await page
    .getByRole("button", { name: "Play", exact: true })
    .boundingBox();
  expect(play).not.toBeNull();
  expect(
    describeReach(
      await scanStop(page, { scope: ".stage-frame-player", dense: DENSE }),
    ),
  ).toBe("");
  await page.getByRole("button", { name: "Expand player" }).tap();
  await expect(page.locator(".sys-player--expanded")).toBeVisible();
  await settle(page);
  expect(
    describeReach(
      await scanStop(page, { scope: ".stage-frame-player", dense: DENSE }),
    ),
  ).toBe("");
  const hear = page
    .locator(".sys-player--expanded")
    .getByRole("button", { name: "Hear options" });
  await expect(hear).toBeVisible();
  await hear.tap();
  await expect(page.getByRole("menuitemradio")).toHaveCount(3);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("menuitemradio")).toHaveCount(0);
});

test("the first mouse press closes the tablet Inspector when switching from touch mode", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await arrive(page, TABLETS[0], (p) => openHostShare(p, projectPath));
    const opener = page.locator(".sys-track-main").first();
    await inspectTrack(page, opener, "enter");
    const inspector = page.getByRole("dialog", {
      name: "Inspector",
      exact: true,
    });
    const person = inspector
      .getByRole("radiogroup", { name: "Person" })
      .getByRole("radio", { checked: true });
    await expect(person).toBeFocused();
    await fontsReady(page);
    await settle(page);
    const range = page.getByRole("button", {
      name: "Select range",
      exact: true,
    });
    await expect(range).toBeVisible();

    const close = inspector.getByRole("button", { name: "Close", exact: true });
    const target = await close.boundingBox();
    if (!target) throw new Error("The Inspector Close button has no box");
    const x = target.x + target.width / 2;
    const y = target.y + target.height / 2;

    await page.mouse.move(x, y);
    await expect(range).toHaveCount(0);
    await expect.poll(() => close.boundingBox()).toEqual(target);
    await page.mouse.down();
    await page.mouse.up();
    await expect(inspector).toHaveCount(0);
    await expect(opener).toBeFocused();
  });
});

test("tablet and desktop shells keep every control a finger can use across 768 to 1195 wide", async ({
  page,
}) => {
  expect(await sweep(page, TABLETS), "controls a finger cannot use").toBe("");
});

test("a phone held sideways and an iPad keep every control a finger can use", async ({
  page,
}) => {
  expect(await sweep(page, LANDSCAPES), "controls a finger cannot use").toBe(
    "",
  );
});

test("a track with an envelope and an effect chain keeps every control a finger can use", async ({
  page,
}) => {
  const report = await withShareableProject(
    (projectPath) =>
      sweepSeededTrack(page, projectPath, [...REACHABILITY_CELLS]),
    undefined,
    seededProject,
  );
  expect(report, "controls a finger cannot use").toBe("");
});

test("pending-edit and transcript-word Inspector bodies keep every control reachable", async ({
  page,
}) => {
  const report = await withShareableProject(async (projectPath) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await openSuggestedPendingEdit(page, projectPath);
    const reports: string[] = [];
    const scanSelection = async (
      label: string,
      selectionScreen: "impact" | "text",
    ) => {
      // The surface switch folds into the Tools sheet in the narrow cells,
      // and the selection sheet covers the header there, so the surface is set
      // once, while the switch is still on the screen.
      await page.setViewportSize({ width: 390, height: 844 });
      await page.evaluate(() => {
        document.documentElement.style.fontSize = "";
      });
      if (selectionScreen === "impact") {
        await stagePhone.showTimeline(page);
      } else {
        await stagePhone.showText(page);
      }
      for (const cell of PHONES) {
        await page.setViewportSize({ width: cell.width, height: cell.height });
        await page.evaluate((px) => {
          document.documentElement.style.fontSize = `${px}px`;
        }, cell.rootPx);
        const surface = SHEET_BODY;
        const grip = page.getByRole("slider", { name: "Sheet height" });
        if (await grip.count()) {
          await grip.focus();
          await page.keyboard.press("End");
          await settle(page);
        }
        const body = page.locator(surface);
        await expect(body).toBeVisible();
        await expect(body, `${cell.name} ${label} body`).toContainText(label);
        await settle(page);
        const failures = await scanStop(page, {
          scope: surface,
          dense: DENSE,
          sizeExempt: SIZE_EXEMPT,
        });
        if (failures.length > 0) {
          reports.push(`${cell.name}\n${describeReach(failures)}`);
        }
      }
    };

    await scanSelection("Ask", "impact");

    await page.setViewportSize({ width: 390, height: 844 });
    await stagePhone.showText(page);
    const word = page.locator(".sys-script-body .sys-script-word").first();
    await expect(word).toBeVisible();
    await selectWord(page, word);
    await inspectSelection(page);
    await scanSelection("Suppress", "text");
    return reports.join("\n\n");
  });
  expect(report, "controls a finger cannot use").toBe("");
});
