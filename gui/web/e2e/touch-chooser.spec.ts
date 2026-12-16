import { AxeBuilder } from "@axe-core/playwright";
import {
  type BrowserContext,
  type CDPSession,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import { LONG_PRESS_MS } from "../src/hooks/gestureConstants";
import { STUDIO_AXE_DISABLED_RULES } from "./axe";
import { rulerWidthPx } from "./deepZoom";
import { postDocumentCommand } from "./documentCommand";
import { e2eProjectPath } from "./env";
import { pinFixedLaneHeight } from "./laneHeight";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { setRootFontSize } from "./rootFontSize";
import { switchE2eProject } from "./shareableProject";
import { openProject } from "./stageNav";
import type { Theme } from "./theme";
import {
  buildFixture as buildTouchFixture,
  centerOf,
  json,
  lane,
  newTouchPage,
  openTimeline as openTouchTimeline,
  type Point,
  pickState,
  projectJson as readProject,
  SESSION_SEC,
  selectedClipHit,
  setZoom,
  shot,
  TRACK as TRACK_NAME,
  touch,
  VIEWPORTS,
  type ViewportName,
  visiblePoint,
  watchCommands,
} from "./touchTimeline";

/*
 * Touch target chooser (#1051 candidate A) on the real
 * timeline: fixture clusters of 2-4 targets, CDP touch input at a phone and a
 * tablet size and three zoom levels. Measurements and screenshots go to the
 * test output, and also to TOUCH_CHOOSER_EVIDENCE_DIR when it is set.
 */

const CLIENT_ID = "e2e-touch-chooser";
/** A hold past the long press, with room for the frame that opens it. */
const HOLD_MS = LONG_PRESS_MS + 150;
/** `=` presses from Fit. */
const ZOOMS = [0, 3, 6] as const;
const CLUSTERS = ["edge", "join-point", "join", "pending"] as const;
type Cluster = (typeof CLUSTERS)[number];

test.use({ hasTouch: true, isMobile: true });
test.describe.configure({ timeout: 900_000 });

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-touch-chooser-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async ({ page }) => {
  await page.close();
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

const buildFixture = (page: Page) =>
  buildTouchFixture(page, projectPath, CLIENT_ID);
const projectJson = (page: Page) => readProject(page, projectPath);
/**
 * What a gesture could have edited: the clips and the pending edits. The rest of
 * the project file is bookkeeping the idle background pre-measure may touch when
 * it re-renders a stale stem (the render journal, saved-at stamps).
 */
const editedProject = async (page: Page) => {
  const { clips, pending_edits } = await projectJson(page);
  return { clips, pending_edits };
};
// Kept pinned: a cluster is targets within one touch radius of each other (a Seam diamond in a
// lane's top gutter, the trim strips below it), which only holds at the 104 px touch lane.
const clockInstalled = new WeakSet<BrowserContext>();
const openTimeline = async (
  page: Page,
  viewport: ViewportName,
  theme: Theme,
  size?: { width: number; height: number },
) => {
  await pinFixedLaneHeight(page);
  await openTouchTimeline(page, projectPath, viewport, theme, size);
  const context = page.context();
  if (!clockInstalled.has(context)) {
    await page.clock.install();
    clockInstalled.add(context);
  }
};

/** Chip label text → the target kind it names. */
const KIND_BY_LABEL: [string, string][] = [
  ["Envelope point", "envelope-point"],
  ["Pending start", "pending-start"],
  ["Pending end", "pending-end"],
  ["Pending split", "pending-flag"],
  ["Fade in", "fade-in"],
  ["Fade out", "fade-out"],
  ["Trim start", "trim-in"],
  ["Trim end", "trim-out"],
  ["Seam", "roll"],
  ["Chapter", "chapter"],
  ["Clip", "clip"],
];

function labelTarget(label: string): { kind: string; time: number } {
  const kind = KIND_BY_LABEL.find(
    ([name]) => label.startsWith(name) || label.includes(`, ${name}`),
  )?.[1];
  const [, mm, ss] = label.match(/(\d+):(\d+(?:\.\d+)?)(?:, selected)?$/) ?? [];
  if (!kind || mm == null) throw new Error(`unparsed chip label ${label}`);
  return { kind, time: Number(mm) * 60 + Number(ss) };
}

const chooser = (page: Page) => page.locator(".edit-target-chooser");
const chips = (page: Page) => chooser(page).getByRole("menuitem");

async function chipLabels(page: Page): Promise<string[]> {
  return chips(page).evaluateAll((els) =>
    els.map((e) => e.getAttribute("aria-label") ?? ""),
  );
}

async function preciseTargetLabel(
  chip: Locator,
  label: string,
): Promise<string> {
  const description = await chip.evaluate((el) => {
    const id = el.getAttribute("aria-describedby");
    return id ? document.getElementById(id)?.textContent : null;
  });
  return description ? `Envelope point, ${description}` : label;
}

/** Where a finger lands on each cluster. */
async function clusterPoint(page: Page, cluster: Cluster): Promise<Point> {
  if (cluster === "edge") {
    return centerOf(
      page,
      `${lane} [data-hit-kind="envelope-point"][data-hit-id="env-edge"]`,
    );
  }
  if (cluster === "pending") {
    const edits = (await projectJson(page)).pending_edits;
    const region = (start: number) =>
      `${lane} .pending-overlay[data-pending-id="${edits.find((e) => e.source_start === start)?.id}"] .pending-hit`;
    await page.locator(region(20)).first().click();
    const a = await centerOf(page, region(20));
    const first = (await page.locator(region(20)).first().boundingBox())!;
    const second = (await page.locator(region(24)).first().boundingBox())!;
    return { x: (first.x + first.width + second.x) / 2, y: a.y };
  }
  const time = cluster === "join-point" ? 40 : 50;
  const diamond = await centerOf(
    page,
    `${lane} [data-hit-kind="roll"][data-hit-time="${time}"]`,
  );
  return { x: diamond.x, y: diamond.y + 8 };
}

/** Holds still until the chooser opens, then lifts at the origin. */
async function openAt(
  cdp: CDPSession,
  page: Page,
  at: Point,
): Promise<boolean> {
  await touch(cdp, "touchStart", [at]);
  await page.clock.runFor(HOLD_MS);
  const opened = (await chooser(page).count()) > 0;
  await touch(cdp, "touchEnd");
  await page.clock.runFor(250);
  return opened;
}

async function closeChooser(page: Page): Promise<void> {
  await page.keyboard.press("Escape");
  await expect(chooser(page)).toHaveCount(0);
}

test("clusters open the chooser at every size and zoom", async ({
  page,
  context,
}, info) => {
  await openProject(page, projectPath);
  await buildFixture(page);
  const rows: unknown[] = [];
  for (const viewport of Object.keys(VIEWPORTS) as ViewportName[]) {
    const { page: p, cdp } = await newTouchPage(context);
    await openTimeline(p, viewport, "dark");
    for (const zoom of ZOOMS) {
      const pxPerSec = await setZoom(p, zoom);
      for (const cluster of CLUSTERS) {
        const at = await clusterPoint(p, cluster);
        const opened = await openAt(cdp, p, at);
        const labels = opened ? await chipLabels(p) : [];
        rows.push({
          viewport,
          zoom,
          pxPerSec,
          cluster,
          at,
          opened,
          chips: labels,
        });
        if (opened) {
          await shot(info, p, `${viewport}-z${zoom}-${cluster}-dark`);
          await closeChooser(p);
        }
        await p.keyboard.press("Escape");
      }
    }
    await p.close();
  }
  json(info, "clusters", rows);
  const opened = rows.filter((r) => (r as { opened: boolean }).opened);
  expect(opened.length).toBeGreaterThan(0);
});

test("the first ambiguous touch teaches the hold once without changing the tap", async ({
  page,
}, info) => {
  const cdp = await page.context().newCDPSession(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "dark", { width: 390, height: 844 });
  await setZoom(page, 0);
  const hint = page.getByRole("note").filter({
    hasText: "Hold to choose between overlapping items",
  });
  const key = "sharecut.coachTipSeen.holdToChoose";
  const at = await clusterPoint(page, "edge");
  const commands = watchCommands(page);
  const before = JSON.stringify(await editedProject(page));
  const tap = async (p: Point) => {
    await touch(cdp, "touchStart", [p]);
    await touch(cdp, "touchEnd");
    await page.clock.runFor(250);
  };
  await page.mouse.click(at.x, at.y);
  await expect(hint).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(hint).toHaveCount(0);
  await tap(at);
  await expect(hint).toBeVisible();
  await expect(chooser(page)).toHaveCount(0);
  expect(await page.evaluate((k) => localStorage.getItem(k), key)).toBeNull();
  const box = (await hint.boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(390);
  expect(box.y + box.height).toBeLessThanOrEqual(844);
  expect(box.width).toBeLessThanOrEqual(240);
  expect(at.y < box.y || at.y > box.y + box.height).toBe(true);
  const lanes = (await page.locator(".timeline-scroll").boundingBox())!;
  const corner = (await page.locator(".edit-corner").boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(lanes.x);
  expect(box.y).toBeGreaterThanOrEqual(lanes.y);
  expect(box.x + box.width).toBeLessThanOrEqual(lanes.x + lanes.width);
  expect(box.y + box.height).toBeLessThanOrEqual(lanes.y + lanes.height);
  expect(
    box.x + box.width <= corner.x ||
      box.x >= corner.x + corner.width ||
      box.y + box.height <= corner.y ||
      box.y >= corner.y + corner.height,
  ).toBe(true);
  const a11y = await new AxeBuilder({ page })
    .include(".sys-coach-tip")
    .analyze();
  expect(a11y.violations).toEqual([]);
  await shot(info, page, "hold-to-choose-coach-tip");
  await hint.getByRole("button", { name: "Dismiss hint" }).click();
  await expect(hint).toHaveCount(0);
  expect(await page.evaluate((k) => localStorage.getItem(k), key)).toBe("1");
  expect(
    await page.evaluate(() =>
      document.activeElement?.matches("[data-hit-kind]"),
    ),
  ).toBe(true);
  await tap(await clusterPoint(page, "edge"));
  await expect(hint).toHaveCount(0);
  expect(await openAt(cdp, page, await clusterPoint(page, "edge"))).toBe(true);
  await closeChooser(page);
  expect(JSON.stringify(await editedProject(page))).toBe(before);
  expect(commands).toEqual([]);
  await page.reload();
  await openTimeline(page, "phone", "dark", { width: 390, height: 844 });
  await setZoom(page, 0);
  await tap(await clusterPoint(page, "edge"));
  await expect(hint).toHaveCount(0);
  expect(await page.evaluate((k) => localStorage.getItem(k), key)).toBe("1");
});

test("unambiguous touches never open the chooser", async ({
  page,
  context,
}, info) => {
  await openProject(page, projectPath);
  await buildFixture(page);
  const rows: {
    viewport: string;
    zoom: number;
    at: Point;
    kind: string;
    opened: boolean;
  }[] = [];
  for (const viewport of Object.keys(VIEWPORTS) as ViewportName[]) {
    const { page: p, cdp } = await newTouchPage(context);
    await openTimeline(p, viewport, "dark");
    for (const zoom of ZOOMS) {
      await setZoom(p, zoom);
      // Clip bodies away from their edges, on both tracks, plus one lane gap.
      const spots = await p.evaluate(() => {
        const out: { x: number; y: number; kind: string }[] = [];
        for (const clip of document.querySelectorAll(".lane-row .clip-block")) {
          const r = clip.getBoundingClientRect();
          if (r.width < 120 || r.right < 0 || r.left > innerWidth) continue;
          const left = Math.max(r.left, 0);
          const right = Math.min(r.right, innerWidth);
          if (right - left < 120) continue;
          for (const t of [0.35, 0.5, 0.65]) {
            out.push({
              x: left + (right - left) * t,
              y: r.top + r.height * 0.75,
              kind: "clip body",
            });
          }
        }
        return out;
      });
      for (const spot of spots) {
        for (const gesture of ["hold", "tap"] as const) {
          await touch(cdp, "touchStart", [spot]);
          await p.clock.runFor(gesture === "hold" ? HOLD_MS : 60);
          const opened = (await chooser(p).count()) > 0;
          await touch(cdp, "touchEnd");
          rows.push({
            viewport,
            zoom,
            at: spot,
            kind: `${spot.kind} ${gesture}`,
            opened,
          });
          if (opened) await closeChooser(p);
          await p.keyboard.press("Escape");
        }
      }
    }
    await p.close();
  }
  json(info, "unambiguous", {
    touches: rows.length,
    opens: rows.filter((r) => r.opened).length,
    rows,
  });
  expect(rows.length).toBeGreaterThan(20);
  expect(rows.filter((r) => r.opened)).toEqual([]);
});

test("chips of different kinds draw different icons over a clip edge", async ({
  page,
}, info) => {
  const cdp = await page.context().newCDPSession(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "dark");
  type Chip = { kind: string; icon: string; size: number[] };
  const rows: { zoom: number; cluster: string; chips: Chip[] }[] = [];
  const iconOf = new Map<string, string>();
  for (const zoom of ZOOMS) {
    await setZoom(page, zoom);
    for (const cluster of ["edge", "join-point"] as const) {
      const at = await clusterPoint(page, cluster);
      await touch(cdp, "touchStart", [at]);
      await page.clock.runFor(HOLD_MS);
      const opened = (await chooser(page).count()) > 0;
      const read: Chip[] = opened
        ? await chips(page).evaluateAll((els) =>
            els.map((el) => ({
              kind: el.getAttribute("data-kind") ?? "",
              icon:
                [...(el.querySelector("svg")?.classList ?? [])].find((c) =>
                  c.startsWith("lucide-"),
                ) ?? "",
              size: [
                (el as HTMLElement).offsetWidth,
                (el as HTMLElement).offsetHeight,
              ],
            })),
          )
        : [];
      if (opened && zoom === 0 && cluster === "edge") {
        await shot(info, page, "phone-edge-distinct-chips-dark");
      }
      await touch(cdp, "touchEnd");
      await page.clock.runFor(250);
      await page.keyboard.press("Escape");
      rows.push({ zoom, cluster, chips: read });
      for (const chip of read) {
        const seen = iconOf.get(chip.kind);
        expect(seen === undefined || seen === chip.icon).toBe(true);
        iconOf.set(chip.kind, chip.icon);
      }
    }
  }
  json(info, "chip-icons", rows);
  const icons = [...iconOf.values()];
  expect(new Set(icons).size).toBe(icons.length);
  const edge = rows.find((r) => r.zoom === 0 && r.cluster === "edge");
  const edgeKinds = (edge?.chips ?? [])
    .map((chip) => chip.kind)
    .filter((kind) =>
      ["trim-start", "trim-end", "fade-in", "fade-out"].includes(kind),
    );
  expect(edgeKinds.length).toBeGreaterThanOrEqual(2);
  for (const row of rows) {
    for (const chip of row.chips) expect(chip.size).toEqual([44, 44]);
  }
});

/** What a pick changes: selection, selected join, focus. */
test("each chip picks its own target", async ({ page }, info) => {
  const cdp = await page.context().newCDPSession(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "dark");
  const results: {
    cluster: string;
    chip: string;
    target: { kind: string; id: string | null };
    after: Awaited<ReturnType<typeof pickState>>;
    picked: boolean;
  }[] = [];
  for (const cluster of ["edge", "join-point"] as const) {
    await setZoom(page, 0);
    const at = await clusterPoint(page, cluster);
    expect(await openAt(cdp, page, at)).toBe(true);
    const labels: string[] = [];
    for (;;) {
      labels.push(...(await targetChipsOnPage(page)).map((t) => t.label));
      if (!(await moreTargets(page).count())) break;
      await tapChooserControl(cdp, page, moreTargets(page));
    }
    expect(new Set(labels).size).toBe(labels.length);
    for (const label of labels) {
      await page.reload();
      await openTimeline(page, "phone", "dark");
      await setZoom(page, 0);
      expect(await openAt(cdp, page, await clusterPoint(page, cluster))).toBe(
        true,
      );
      const chip = chooser(page).getByRole("menuitem", {
        name: label,
        exact: true,
      });
      while (!(await chip.count())) {
        await expect(moreTargets(page)).toBeVisible();
        await tapChooserControl(cdp, page, moreTargets(page));
      }
      const want = labelTarget(await preciseTargetLabel(chip, label));
      const id = await page.evaluate(
        ({ kind, time }) =>
          [...document.querySelectorAll(`[data-hit-kind="${kind}"]`)]
            .find(
              (el) =>
                Math.abs(Number(el.getAttribute("data-hit-time")) - time) <
                0.001,
            )
            ?.getAttribute("data-hit-id") ?? null,
        want,
      );
      const box = (await chip.boundingBox())!;
      await touch(cdp, "touchStart", [
        { x: box.x + box.width / 2, y: box.y + box.height / 2 },
      ]);
      await touch(cdp, "touchEnd");
      await expect(chooser(page)).toHaveCount(0);
      await page.clock.runFor(300);
      const after = await pickState(page);
      const picked =
        want.kind === "envelope-point"
          ? after.pressedPointId === id
          : want.kind === "roll"
            ? after.selectedJoinId === id
            : after.selectedClips.includes(id);
      results.push({
        cluster,
        chip: label,
        target: { kind: want.kind, id },
        after,
        picked,
      });
    }
  }
  json(info, "selection", results);
  expect(results.length).toBeGreaterThan(3);
  expect(results.filter((r) => !r.picked)).toEqual([]);
});

test("cancel paths close with no change; an early move edits nothing", async ({
  page,
}, info) => {
  const cdp = await page.context().newCDPSession(page);
  const commands = watchCommands(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "dark");
  await setZoom(page, 0);
  const at = await clusterPoint(page, "edge");
  const before = JSON.stringify(await editedProject(page));
  commands.length = 0;
  const results: Record<string, unknown> = {};

  const holdChooser = async () => {
    await touch(cdp, "touchStart", [at]);
    await page.clock.runFor(HOLD_MS);
    await expect(chooser(page)).toBeVisible();
    await touch(cdp, "touchEnd");
    await expect(chooser(page)).toBeVisible();
  };

  await holdChooser();
  await page.keyboard.press("Escape");
  await expect(chooser(page)).toHaveCount(0);
  results.escape = true;

  await holdChooser();
  await touch(cdp, "touchStart", [{ x: 20, y: 760 }]);
  await touch(cdp, "touchEnd");
  await expect(chooser(page)).toHaveCount(0);
  results.tapOutside = true;

  // A second finger before the hold ends: a pinch, never a pick.
  await touch(cdp, "touchStart", [at]);
  await page.clock.runFor(LONG_PRESS_MS / 2);
  await touch(cdp, "touchStart", [at, { x: at.x + 60, y: at.y + 80 }]);
  await page.clock.runFor(HOLD_MS);
  results.secondFinger = (await chooser(page).count()) === 0;
  await touch(cdp, "touchEnd");

  await touch(cdp, "touchStart", [at]);
  await page.clock.runFor(LONG_PRESS_MS / 2);
  await touch(cdp, "touchCancel");
  await page.clock.runFor(HOLD_MS);
  results.pointercancel = (await chooser(page).count()) === 0;

  // Moving past the slop before the hold ends is a scroll: no chooser, no
  // edit, even where the timeline has no room left to scroll.
  await touch(cdp, "touchStart", [at]);
  await touch(cdp, "touchMove", [{ x: at.x, y: at.y - 6 }]);
  await touch(cdp, "touchMove", [{ x: at.x, y: at.y - 20 }]);
  await page.clock.runFor(HOLD_MS);
  results.earlyMoveOpened = (await chooser(page).count()) > 0;
  await touch(cdp, "touchEnd");
  await page.clock.runFor(600);

  results.commands = commands.map((c) => c.type);
  results.projectUnchanged =
    JSON.stringify(await editedProject(page)) === before;

  json(info, "cancel", results);
  expect(results).toMatchObject({
    escape: true,
    tapOutside: true,
    secondFinger: true,
    pointercancel: true,
    earlyMoveOpened: false,
    commands: [],
    projectUnchanged: true,
  });
});

test("a quick drag on a selected clip's trim edge trims it and Undo restores it; inside the edge it still pans; a hold opens the jog pad with its instruction", async ({
  page,
}) => {
  const cdp = await page.context().newCDPSession(page);
  const commands = watchCommands(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "light");
  await setZoom(page, 3);
  const lastClip = async () => {
    const found = (await projectJson(page)).clips.tracks[TRACK_NAME].find(
      (c) => c.timeline_start === 50,
    );
    if (!found) throw new Error("last clip missing");
    return found;
  };
  const last = await lastClip();
  const clip = `.clip-block[data-clip-id="${last.id}"]`;
  const scroller = page.locator(".timeline-scroll");
  const scrollLeft = () => scroller.evaluate((el) => el.scrollLeft);
  await centerOf(page, `${clip} .clip-hit`);
  const body = await visiblePoint(page, `${clip} .clip-hit`, 0.5, 0.5);
  if (!body) throw new Error("clip body not visible");
  await touch(cdp, "touchStart", [body]);
  await touch(cdp, "touchEnd");
  await page.clock.runFor(600);
  await expect(selectedClipHit(page, last.id)).toBeVisible();
  commands.length = 0;

  const strip = (await page.locator(`${clip} .trim-handle.out`).boundingBox())!;
  const stripRight = strip.x + strip.width;
  const stripY = strip.y + strip.height / 2;
  for (const inside of [6, 10, 14, 30]) {
    commands.length = 0;
    const from = { x: stripRight - inside, y: stripY };
    await touch(cdp, "touchStart", [from]);
    for (const dx of [-4, -12, -24, -36]) {
      await touch(cdp, "touchMove", [{ x: from.x + dx, y: from.y }]);
    }
    await expect(page.locator(".ui-toast-message")).toHaveCount(0);
    await touch(cdp, "touchEnd");
    await page.clock.runFor(600);
    await expect
      .poll(() => commands.filter((c) => c.type === "TrimClipEdge").length)
      .toBe(1);
    await expect
      .poll(async () => (await lastClip()).source_end)
      .toBeLessThan(last.source_end);
    await page.keyboard.press("ControlOrMeta+z");
    await expect
      .poll(async () => (await lastClip()).source_end)
      .toBe(last.source_end);
  }

  await scroller.evaluate((el) => {
    el.scrollLeft = Math.max(0, el.scrollLeft - 120);
  });
  const middle = (await page.locator(`${clip} .clip-hit`).boundingBox())!;
  const inside = {
    x: middle.x + middle.width / 2,
    y: middle.y + middle.height / 2,
  };
  const scrolled = await scrollLeft();
  const editedBefore = JSON.stringify(await editedProject(page));
  commands.length = 0;
  await touch(cdp, "touchStart", [inside]);
  for (const dx of [6, 16, 28, 40]) {
    await touch(cdp, "touchMove", [{ x: inside.x + dx, y: inside.y }]);
  }
  await touch(cdp, "touchEnd");
  await page.clock.runFor(600);
  expect(commands.filter((c) => c.type === "TrimClipEdge")).toEqual([]);
  expect(JSON.stringify(await editedProject(page))).toBe(editedBefore);
  expect(await scrollLeft()).not.toBe(scrolled);

  await page.keyboard.press("/");
  const palette = page.getByRole("dialog", { name: "Commands and shortcuts" });
  await expect(palette.getByRole("option").first()).toBeVisible();
  await expect(palette.locator("kbd")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(palette).toHaveCount(0);

  const grip = await centerOf(page, `${clip} .trim-handle.out`);
  await touch(cdp, "touchStart", [grip]);
  await page.clock.runFor(HOLD_MS);
  await touch(cdp, "touchEnd");
  const help = page.locator(".precision-jog-help");
  await expect(help).toHaveText(
    "Drag in the box below to trim. Slide up to go slower. Tap Done when finished.",
  );
  await expect(page.getByText(/Trim end armed/)).toHaveCount(0);
  const jog = (await page.locator(".precision-jog-pad").boundingBox())!;
  const note = (await help.boundingBox())!;
  expect(note.y + note.height).toBeLessThanOrEqual(jog.y);
});

test("a mostly vertical swipe from a selected clip's trim zone scrolls the lanes and trims nothing, while a mostly sideways drag with some drift still trims", async ({
  page,
}) => {
  const cdp = await page.context().newCDPSession(page);
  const commands = watchCommands(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "light", { width: 390, height: 260 });
  await setZoom(page, 3);
  const found = (await projectJson(page)).clips.tracks[TRACK_NAME].find(
    (c) => c.timeline_start === 50,
  );
  if (!found) throw new Error("last clip missing");
  const clip = `.clip-block[data-clip-id="${found.id}"]`;
  await centerOf(page, `${clip} .clip-hit`);
  const body = await visiblePoint(page, `${clip} .clip-hit`, 0.5, 0.5);
  if (!body) throw new Error("clip body not visible");
  await touch(cdp, "touchStart", [body]);
  await touch(cdp, "touchEnd");
  await page.clock.runFor(600);
  await expect(selectedClipHit(page, found.id)).toBeVisible();

  const strip = (await page.locator(`${clip} .trim-handle.out`).boundingBox())!;
  const from = { x: strip.x + strip.width - 20, y: strip.y + strip.height / 2 };
  const lanes = page.locator(".timeline-scroll");
  expect(
    await lanes.evaluate((el) => el.scrollHeight - el.clientHeight),
  ).toBeGreaterThan(20);
  const scrollTops = () => lanes.evaluate((el) => el.scrollTop);
  for (const drift of [4, 8, 16]) {
    commands.length = 0;
    const before = await scrollTops();
    await touch(cdp, "touchStart", [from]);
    for (const step of [-20, -40, -60, -80, -100]) {
      await touch(cdp, "touchMove", [
        { x: from.x - (drift * -step) / 100, y: from.y + step },
      ]);
    }
    await touch(cdp, "touchEnd");
    await page.clock.runFor(600);
    expect(commands.filter((c) => c.type === "TrimClipEdge")).toEqual([]);
    expect(await scrollTops()).not.toBe(before);
    await lanes.evaluate((el) => {
      el.scrollTop = 0;
    });
    await centerOf(page, `${clip} .clip-hit`);
  }

  const strip2 = (await page
    .locator(`${clip} .trim-handle.out`)
    .boundingBox())!;
  const start = {
    x: strip2.x + strip2.width - 20,
    y: strip2.y + strip2.height / 2,
  };
  commands.length = 0;
  await touch(cdp, "touchStart", [start]);
  for (const dx of [-8, -20, -36, -50]) {
    await touch(cdp, "touchMove", [{ x: start.x + dx, y: start.y + 6 }]);
  }
  await touch(cdp, "touchEnd");
  await page.clock.runFor(600);
  await expect
    .poll(() => commands.filter((c) => c.type === "TrimClipEdge").length)
    .toBe(1);
});

test("a quick drag that starts on the Seam beside a selected clip's trim strip trims nothing", async ({
  page,
}) => {
  const cdp = await page.context().newCDPSession(page);
  const commands = watchCommands(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "light");
  await setZoom(page, 3);
  const first = (await projectJson(page)).clips.tracks[TRACK_NAME].find(
    (c) => c.timeline_start === 0,
  );
  if (!first) throw new Error("first clip missing");
  const clip = `.clip-block[data-clip-id="${first.id}"]`;
  await centerOf(page, `${clip} .clip-hit`);
  const body = await visiblePoint(page, `${clip} .clip-hit`, 0.3, 0.5);
  if (!body) throw new Error("clip body not visible");
  await touch(cdp, "touchStart", [body]);
  await touch(cdp, "touchEnd");
  await page.clock.runFor(600);
  await expect(selectedClipHit(page, first.id)).toBeVisible();
  const before = JSON.stringify(await editedProject(page));
  commands.length = 0;

  const seam = await centerOf(
    page,
    `${lane} [data-hit-kind="roll"][data-hit-time="10"]`,
  );
  await touch(cdp, "touchStart", [seam]);
  for (const dx of [-4, -12, -24, -36]) {
    await touch(cdp, "touchMove", [{ x: seam.x + dx, y: seam.y }]);
  }
  await touch(cdp, "touchEnd");
  await page.clock.runFor(600);
  expect(commands.filter((c) => c.type === "TrimClipEdge")).toEqual([]);
  expect(JSON.stringify(await editedProject(page))).toBe(before);
});

test("the catch zone never covers the clip before it, and a tap in it acts like a tap on the clip body", async ({
  page,
}) => {
  const cdp = await page.context().newCDPSession(page);
  const commands = watchCommands(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "light");
  await setZoom(page, 3);
  const clips = (await projectJson(page)).clips.tracks[TRACK_NAME];
  const at = (start: number) => {
    const found = clips.find((c) => c.timeline_start === start);
    if (!found) throw new Error(`clip at ${start} missing`);
    return found;
  };
  const previous = at(40);
  const selected = at(50);
  const sel = `.clip-block[data-clip-id="${selected.id}"]`;
  const tap = async (point: Point) => {
    await touch(cdp, "touchStart", [point]);
    await touch(cdp, "touchEnd");
    await page.clock.runFor(600);
  };
  await centerOf(page, `${sel} .clip-hit`);
  const scroller = page.locator(".timeline-scroll");
  const scrollLeft = () => scroller.evaluate((el) => el.scrollLeft);
  const bodyPoint = async () => {
    await centerOf(page, `${sel} .clip-hit`);
    const found = await visiblePoint(page, `${sel} .clip-hit`, 0.5, 0.5);
    if (!found) throw new Error("clip body not visible");
    return found;
  };

  for (const before of [6, 12, 18]) {
    await tap(await bodyPoint());
    await expect(selectedClipHit(page, selected.id)).toBeVisible();
    const joinPoint = async () => {
      const join = (await page
        .locator(`${sel} .trim-handle.in`)
        .boundingBox())!;
      return { x: join.x - before, y: join.y + join.height / 2 };
    };
    await tap(await joinPoint());
    await expect(selectedClipHit(page, previous.id)).toBeVisible();

    await tap(await bodyPoint());
    const point = await joinPoint();
    commands.length = 0;
    const scrolled = await scrollLeft();
    await touch(cdp, "touchStart", [point]);
    for (const dx of [6, 16, 28, 40]) {
      await touch(cdp, "touchMove", [{ x: point.x + dx, y: point.y }]);
    }
    await touch(cdp, "touchEnd");
    await page.clock.runFor(600);
    expect(commands.filter((c) => c.type === "TrimClipEdge")).toEqual([]);
    expect(await scrollLeft()).not.toBe(scrolled);
  }

  await tap(await bodyPoint());
  await expect(selectedClipHit(page, selected.id)).toBeVisible();
  const strip = (await page.locator(`${sel} .trim-handle.in`).boundingBox())!;
  const inZone = {
    x: strip.x + strip.width + 14,
    y: strip.y + strip.height / 2,
  };
  await tap(inZone);
  await expect(selectedClipHit(page, selected.id)).toBeVisible();
  await expect(page.locator(`${sel} .trim-handle.in`)).not.toBeFocused();
  await expect(page.locator(".sys-inspector--phone")).toHaveCount(0);
  await touch(cdp, "touchStart", [inZone]);
  await touch(cdp, "touchEnd");
  await page.clock.runFor(60);
  await touch(cdp, "touchStart", [inZone]);
  await touch(cdp, "touchEnd");
  await page.clock.runFor(600);
  await expect(page.locator(".sys-inspector--phone")).toHaveCount(1);
});

test("a tap inside a keyboard-focused, unselected clip's edge selects it and leaves focus on its body", async ({
  page,
}) => {
  const cdp = await page.context().newCDPSession(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "light");
  await setZoom(page, 3);
  const clips = (await projectJson(page)).clips.tracks[TRACK_NAME];
  const clipAt = (start: number) => {
    const found = clips.find((c) => c.timeline_start === start);
    if (!found) throw new Error(`clip at ${start} missing`);
    return found;
  };
  const other = clipAt(50);
  const target = clipAt(40);
  const tap = async (point: Point) => {
    await touch(cdp, "touchStart", [point]);
    await touch(cdp, "touchEnd");
    await page.clock.runFor(600);
  };
  const block = (id: string) => `.clip-block[data-clip-id="${id}"]`;
  const body = async (id: string) => {
    await centerOf(page, `${block(id)} .clip-hit`);
    const found = await visiblePoint(page, `${block(id)} .clip-hit`, 0.5, 0.5);
    if (!found) throw new Error("clip body not visible");
    return found;
  };
  for (const inside of [12, 40]) {
    await tap(await body(other.id));
    await expect(selectedClipHit(page, other.id)).toBeVisible();
    await page.locator(`${block(target.id)} .clip-hit`).focus();
    await expect(page.locator(`${block(target.id)} .clip-hit`)).toBeFocused();
    await centerOf(page, `${block(target.id)} .clip-hit`);
    const strip = (await page
      .locator(`${block(target.id)} .trim-handle.in`)
      .boundingBox())!;
    await tap({ x: strip.x + inside, y: strip.y + strip.height / 2 });
    await expect(selectedClipHit(page, target.id)).toBeVisible();
    await expect(page.locator(`${block(target.id)} .clip-hit`)).toBeFocused();
    if (inside === 12) {
      await expect(page.locator(".sys-inspector--phone")).toHaveCount(0);
    }
  }
});

const LIFT_HINT = "Tap an item, or tap away";

test("a lift with no pick keeps the fan open with its hint, spoken once; a tap away closes it", async ({
  page,
}, info) => {
  const cdp = await page.context().newCDPSession(page);
  const commands = watchCommands(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "dark", { width: 390, height: 844 });
  await setZoom(page, 0);
  const at = await clusterPoint(page, "edge");
  const before = JSON.stringify(await editedProject(page));
  commands.length = 0;
  await page.evaluate((hint) => {
    const w = window as unknown as { __hintSpoken: number };
    w.__hintSpoken = 0;
    new MutationObserver((records) => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          const region = (
            node instanceof Element ? node : node.parentElement
          )?.closest("[role=status][aria-live=polite]");
          if (region && node.textContent === hint) w.__hintSpoken += 1;
        }
      }
    }).observe(document.body, { subtree: true, childList: true });
  }, LIFT_HINT);
  const spoken = () =>
    page.evaluate(
      () => (window as unknown as { __hintSpoken: number }).__hintSpoken,
    );
  const caption = page.locator(".edit-target-chooser-caption");
  const hinted = page.locator(".edit-target-chooser-caption[data-hint]");
  const hold = async () => {
    await touch(cdp, "touchStart", [at]);
    await page.clock.runFor(HOLD_MS);
    await expect(chooser(page)).toBeVisible();
  };
  const results: Record<string, unknown> = {};

  await hold();
  await expect(hinted).toHaveCount(0);
  await touch(cdp, "touchEnd");
  await page.clock.runFor(250);
  await expect(chooser(page)).toBeVisible();
  await expect(caption).toHaveText(LIFT_HINT);
  await expect(hinted).toHaveCount(1);
  await expect(page.locator(".edit-target-chooser-chip.is-over")).toHaveCount(
    0,
  );
  const viewport = page.viewportSize();
  results.hint = await caption.evaluate((el) => {
    const r = el.getBoundingClientRect();
    return {
      clipped: el.scrollWidth > el.clientWidth,
      left: r.left,
      right: r.right,
      top: r.top,
      bottom: r.bottom,
    };
  });
  const hint = results.hint as {
    clipped: boolean;
    left: number;
    right: number;
    top: number;
    bottom: number;
  };
  expect(hint.clipped).toBe(false);
  expect(hint.left).toBeGreaterThanOrEqual(0);
  expect(hint.top).toBeGreaterThanOrEqual(0);
  expect(hint.right).toBeLessThanOrEqual(viewport?.width ?? 0);
  expect(hint.bottom).toBeLessThanOrEqual(viewport?.height ?? 0);
  await shot(info, page, "iphone-lifted-hint-dark");
  // A key makes the first chip's focus ring eligible; it must still stay off beside the hint.
  await page.keyboard.press("ArrowDown");
  await expect(chips(page).first()).toBeFocused();
  expect(
    await chips(page)
      .first()
      .evaluate((el) => el.matches(":focus-visible")),
  ).toBe(true);
  results.ringStyles = await chips(page).evaluateAll((els) =>
    els.map((el) => getComputedStyle(el).outlineStyle),
  );
  expect(results.ringStyles).toEqual(
    Array(await chips(page).count()).fill("none"),
  );

  const boxes = await chips(page).evaluateAll((els) =>
    els.map((el) => {
      const r = el.getBoundingClientRect();
      return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    }),
  );
  const second = boxes[1];
  const name = await chips(page)
    .nth(1)
    .evaluate((el) => el.getAttribute("aria-label") ?? "");
  await touch(cdp, "touchStart", [second]);
  await page.clock.runFor(100);
  await expect(hinted).toHaveCount(0);
  const named = (await caption.textContent()) ?? "";
  expect(named).not.toBe("");
  expect(named).not.toBe(LIFT_HINT);
  expect(name.endsWith(named)).toBe(true);
  await touch(cdp, "touchMove", [
    {
      x: second.x,
      y: Math.min(second.y + 120, (viewport?.height ?? 800) - 20),
    },
  ]);
  await touch(cdp, "touchEnd");
  await page.clock.runFor(250);
  await expect(chooser(page)).toBeVisible();
  await expect(hinted).toHaveCount(1);

  await page.clock.runFor(1000);
  results.spokenAfterReturn = await spoken();
  expect(results.spokenAfterReturn).toBe(1);

  await touch(cdp, "touchStart", [{ x: 20, y: 760 }]);
  await touch(cdp, "touchEnd");
  await expect(chooser(page)).toHaveCount(0);
  expect(JSON.stringify(await editedProject(page))).toBe(before);
  expect(commands.map((c) => c.type)).toEqual([]);
  expect(await spoken()).toBe(1);

  await hold();
  await touch(cdp, "touchCancel");
  await expect(chooser(page)).toHaveCount(0);
  expect(await spoken()).toBe(1);

  await hold();
  await touch(cdp, "touchStart", [at, { x: at.x + 60, y: at.y + 80 }]);
  await page.clock.runFor(100);
  await expect(chooser(page)).toHaveCount(0);
  await touch(cdp, "touchEnd");
  await page.clock.runFor(300);
  results.spokenAfterCloses = await spoken();
  expect(results.spokenAfterCloses).toBe(1);

  // Once a key moves focus the hint is gone for this open and the focus ring is back.
  await hold();
  await touch(cdp, "touchEnd");
  await page.clock.runFor(250);
  await expect(hinted).toHaveCount(1);
  await page.keyboard.press("ArrowRight");
  await expect(hinted).toHaveCount(0);
  await expect(chips(page).nth(1)).toBeFocused();
  results.keyboardRing = await chips(page)
    .nth(1)
    .evaluate((el) => getComputedStyle(el).outlineStyle);
  expect(results.keyboardRing).not.toBe("none");
  await page.keyboard.press("Escape");
  await expect(chooser(page)).toHaveCount(0);

  json(info, "lifted-hint", results);
});

for (const { title, pending, latched } of [
  {
    title: "interrupted phone touches do not open or commit a chooser",
    pending: "blur",
    latched: "orientationchange",
  },
  {
    title: "pagehide cancels pending and latched phone chooser touches",
    pending: "pagehide",
    latched: "pagehide",
  },
  {
    title: "a hidden tab cancels pending and latched phone chooser touches",
    pending: "hidden",
    latched: "hidden",
  },
]) {
  test(title, async ({ page }) => {
    const cdp = await page.context().newCDPSession(page);
    const commands = watchCommands(page);
    await openProject(page, projectPath);
    await buildFixture(page);
    await openTimeline(page, "phone", "dark");
    await setZoom(page, 0);
    const at = await clusterPoint(page, "edge");
    const before = await editedProject(page);
    commands.length = 0;

    const interrupt = (kind: string) =>
      page.evaluate((event) => {
        if (event !== "hidden") {
          window.dispatchEvent(new Event(event));
          return;
        }
        Object.defineProperty(document, "visibilityState", {
          configurable: true,
          value: "hidden",
        });
        try {
          document.dispatchEvent(new Event("visibilitychange"));
        } finally {
          Reflect.deleteProperty(document, "visibilityState");
          document.dispatchEvent(new Event("visibilitychange"));
        }
      }, kind);

    await touch(cdp, "touchStart", [at]);
    await interrupt(pending);
    await page.clock.runFor(HOLD_MS);
    await expect(chooser(page)).toHaveCount(0);
    await touch(cdp, "touchEnd");
    await page.clock.runFor(HOLD_MS);
    await expect(chooser(page)).toHaveCount(0);

    await touch(cdp, "touchStart", [at]);
    await expect(chooser(page)).toBeVisible();
    await interrupt(latched);
    await expect(chooser(page)).toHaveCount(0);
    await touch(cdp, "touchEnd");
    await page.clock.runFor(HOLD_MS);
    await expect(chooser(page)).toHaveCount(0);

    expect(await openAt(cdp, page, at)).toBe(true);
    await page.keyboard.press("Escape");
    expect(commands.map((command) => command.type)).toEqual([]);
    expect(await editedProject(page)).toEqual(before);
  });
}

test("a right click on the dimmed timeline closes the fan and selects nothing under it", async ({
  page,
}, info) => {
  const cdp = await page.context().newCDPSession(page);
  const commands = watchCommands(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "dark");
  await setZoom(page, 0);
  const at = await clusterPoint(page, "edge");
  const clip = await page.evaluate(() => {
    const box = document
      .querySelector(".lane-row .clip-block")!
      .getBoundingClientRect();
    return { x: box.left + box.width * 0.8, y: box.top + box.height * 0.75 };
  });
  const results: Record<string, unknown> = {};
  for (const [name, point] of [
    ["scrim over a clip", clip],
    [
      "scrim over empty timeline",
      { x: 20, y: page.viewportSize()!.height - 40 },
    ],
  ] as const) {
    expect(await openAt(cdp, page, at)).toBe(true);
    const before = await pickState(page);
    commands.length = 0;
    await page.mouse.click(point.x, point.y, { button: "right" });
    await expect(chooser(page)).toHaveCount(0);
    const after = await pickState(page);
    results[name] = {
      closed: (await chooser(page).count()) === 0,
      selectedBefore: before.selectedClips,
      selectedAfter: after.selectedClips,
      commands: commands.map((c) => c.type),
      createMenu: await page.getByRole("menu", { name: /^Create at / }).count(),
    };
    await page.keyboard.press("Escape");
  }
  json(info, "right-click", results);
  for (const row of Object.values(results) as {
    closed: boolean;
    selectedBefore: unknown;
    selectedAfter: unknown;
    commands: string[];
    createMenu: number;
  }[]) {
    expect(row.closed).toBe(true);
    expect(row.selectedAfter).toEqual(row.selectedBefore);
    expect(row.commands).toEqual([]);
  }
});

test("resting on a chip never grabs it; a slide along the axis does", async ({
  page,
}, info) => {
  const cdp = await page.context().newCDPSession(page);
  const commands = watchCommands(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "dark");
  await setZoom(page, 0);
  const at = await clusterPoint(page, "edge");
  commands.length = 0;
  await touch(cdp, "touchStart", [at]);
  await page.clock.runFor(HOLD_MS + 250);
  const pointChips = chooser(page).getByRole("menuitem", {
    name: /^Envelope point, /,
  });
  const edgeChip = chooser(page).getByRole("menuitem", {
    name: /^Envelope point, .* at 00:10\.000/,
  });
  const chip = ((await edgeChip.count()) > 0 ? edgeChip : pointChips).first();
  const chipLabel = (await chip.getAttribute("aria-label")) ?? "";
  const [, gainText, minutes, seconds] =
    chipLabel.match(/^Envelope point, ([\d.]+)× at (\d+):(\d+\.\d+)/) ?? [];
  expect(gainText, chipLabel).toBeTruthy();
  const gain = Number(gainText);
  const pointTime = Number(minutes) * 60 + Number(seconds);
  const pointId = await page.evaluate(
    (time) =>
      [...document.querySelectorAll('[data-hit-kind="envelope-point"]')]
        .find(
          (el) =>
            Math.abs(Number(el.getAttribute("data-hit-time")) - time) < 0.001,
        )
        ?.getAttribute("data-hit-id") ?? null,
    pointTime,
  );
  expect(pointId).toBeTruthy();
  const box = (await chip.boundingBox())!;
  const onChip = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  await touch(cdp, "touchMove", [
    { x: (at.x + onChip.x) / 2, y: (at.y + onChip.y) / 2 },
  ]);
  await touch(cdp, "touchMove", [onChip]);
  await page.clock.runFor(LONG_PRESS_MS / 2);
  const caption = await page
    .locator(".edit-target-chooser-caption")
    .textContent();
  await shot(info, page, "phone-resting-on-chip-dark");
  await page.clock.runFor(LONG_PRESS_MS + 150);
  const openAfterRest = (await chooser(page).count()) === 1;
  expect(commands.some((c) => c.type === "SetEnvelope")).toBe(false);
  await touch(cdp, "touchMove", [{ x: onChip.x, y: onChip.y - 10 }]);
  await touch(cdp, "touchMove", [{ x: onChip.x, y: onChip.y - 20 }]);
  await expect(chooser(page)).toHaveCount(0);
  await touch(cdp, "touchMove", [{ x: onChip.x, y: onChip.y - 30 }]);
  await touch(cdp, "touchMove", [{ x: onChip.x, y: onChip.y - 40 }]);
  await touch(cdp, "touchEnd");
  await expect
    .poll(() => commands.some((c) => c.type === "SetEnvelope"))
    .toBe(true);
  const set = commands.find((c) => c.type === "SetEnvelope");
  const points = (set?.payload.points ?? []) as {
    id: string;
    time: number;
    value: number;
  }[];
  const edge = points.find((pt) => pt.id === pointId);
  const pxPerSec = Math.round((await rulerWidthPx(page)) / SESSION_SEC);
  json(info, "grab", {
    caption,
    openAfterRest,
    pxPerSec,
    commands,
    envEdge: edge,
  });
  expect(caption).toMatch(new RegExp(`^${gainText}× at `));
  expect(openAfterRest).toBe(true);
  // Grabbed from the chip 56 px away, the point keeps its time (to a pixel)
  // and rises with the drag instead of jumping to the finger.
  expect(Math.abs((edge?.time ?? 0) - pointTime)).toBeLessThan(1 / pxPerSec);
  expect(edge?.value).toBeGreaterThan(gain);
});

test("axe, themes and reduced motion with the chooser open", async ({
  browser,
}, info) => {
  const results: Record<string, unknown> = {};
  for (const reduced of [false, true]) {
    const context = await browser.newContext({
      hasTouch: true,
      isMobile: true,
      reducedMotion: reduced ? "reduce" : "no-preference",
    });
    const { page, cdp } = await newTouchPage(context);
    await openProject(page, projectPath);
    if (!reduced) await buildFixture(page);
    for (const viewport of Object.keys(VIEWPORTS) as ViewportName[]) {
      for (const theme of ["dark", "light"] as const) {
        if (reduced && (viewport !== "phone" || theme !== "dark")) continue;
        if (viewport === "tablet" && theme === "light") continue;
        await openTimeline(page, viewport, theme);
        await setZoom(page, 0);
        const at = await clusterPoint(page, "edge");
        await touch(cdp, "touchStart", [at]);
        await page.clock.runFor(LONG_PRESS_MS + 20);
        const animations = await page.evaluate(() =>
          [...document.querySelectorAll(".edit-target-chooser-chip")].reduce(
            (n, el) => n + el.getAnimations().length,
            0,
          ),
        );
        if (reduced) {
          await shot(info, page, "phone-reduced-motion-dark");
          results.reducedMotionChipAnimations = animations;
          const box = (await chips(page).first().boundingBox())!;
          await touch(cdp, "touchMove", [
            { x: box.x + box.width / 2, y: box.y + box.height / 2 },
          ]);
          await page.clock.runFor(100);
          await shot(info, page, "phone-reduced-motion-over-chip-dark");
          await touch(cdp, "touchEnd");
          await page.clock.runFor(300);
          await touch(cdp, "touchStart", [at]);
          await page.clock.runFor(LONG_PRESS_MS + 20);
          await expect(chooser(page)).toBeVisible();
          await touch(cdp, "touchEnd");
          await page.clock.runFor(250);
          const hint = page.locator(".edit-target-chooser-caption");
          await expect(hint).toHaveText(LIFT_HINT);
          await page.keyboard.press("Escape");
          await expect(chooser(page)).toHaveCount(0);
          continue;
        }
        await touch(cdp, "touchEnd");
        await page.clock.runFor(250);
        await shot(info, page, `${viewport}-edge-${theme}`);
        await expect(page.locator(".edit-target-chooser-caption")).toHaveText(
          LIFT_HINT,
        );
        const axe = await new AxeBuilder({ page })
          .include(".edit-target-chooser")
          .disableRules([...STUDIO_AXE_DISABLED_RULES])
          .analyze();
        const contrast = await new AxeBuilder({ page })
          .include(".edit-target-chooser-caption")
          .withRules(["color-contrast"])
          .analyze();
        results[`${viewport}-${theme}`] = {
          animationsWhileOpening: animations,
          axeViolations: axe.violations.map((v) => v.id),
          labelContrastViolations: contrast.violations.map((v) => v.id),
        };
        await closeChooser(page);
      }
    }
    await context.close();
  }
  json(info, "a11y-motion", results);
  expect(results.reducedMotionChipAnimations).toBe(0);
  for (const key of ["phone-dark", "phone-light", "tablet-dark"]) {
    expect(results[key]).toMatchObject({
      axeViolations: [],
      labelContrastViolations: [],
    });
  }
});

async function crowdedFixture(page: Page) {
  await buildFixture(page);
  const original = [
    { id: "env-a", time: 5, value: 1 },
    { id: "env-edge", time: 10, value: 0.8 },
    { id: "env-c", time: 16, value: 1 },
    { id: "env-join", time: 40, value: 1.2 },
  ];
  const crowded = [-0.3, -0.2, -0.1, 0.1, 0.2, 0.3].map((offset, i) => ({
    id: `env-crowd-${i}`,
    time: 10 + offset,
    value: 0.8,
  }));
  await postDocumentCommand(
    page,
    CLIENT_ID,
    "SetEnvelope",
    {
      track_id: "reference",
      expected_points: original,
      points: [...original, ...crowded].sort((a, b) => a.time - b.time),
    },
    projectPath,
  );
}

const moreTargets = (page: Page) =>
  chooser(page).getByRole("menuitem", { name: /^More targets/ });
const previousTargets = (page: Page) =>
  chooser(page).getByRole("menuitem", { name: "Back, previous targets" });
const realTargets = (page: Page) => chooser(page).locator("[data-target-id]");

async function tapChooserControl(
  cdp: CDPSession,
  page: Page,
  control: Locator,
) {
  const box = await control.boundingBox();
  if (!box) throw new Error("missing chooser control");
  const at = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  await touch(cdp, "touchStart", [at]);
  await touch(cdp, "touchEnd");
  await page.clock.runFor(250);
}
async function targetChipsOnPage(page: Page) {
  return realTargets(page).evaluateAll((els) =>
    els.map((e) => ({
      id: e.getAttribute("data-target-id")!,
      label: e.getAttribute("aria-label")!,
    })),
  );
}

test("overflow control has an explicit safe touch route", async ({
  page,
  context,
}, info) => {
  await openProject(page, projectPath);
  await crowdedFixture(page);
  const { page: p, cdp } = await newTouchPage(context);
  await openTimeline(p, "phone", "dark");
  await setZoom(p, 0);
  const at = await centerOf(
    p,
    `${lane} [data-hit-kind="envelope-point"][data-hit-id="env-edge"]`,
  );
  const before = await pickState(p);
  const writes = watchCommands(p);
  await touch(cdp, "touchStart", [at]);
  await p.clock.runFor(HOLD_MS);
  await expect(chooser(p)).toHaveAttribute(
    "aria-label",
    /Targets here, 12, page 1 of/,
  );
  await expect(moreTargets(p)).toHaveAttribute("aria-disabled", "true");
  const box = (await moreTargets(p).boundingBox())!;
  const nav = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  await touch(cdp, "touchMove", [nav]);
  await touch(cdp, "touchEnd");
  await p.clock.runFor(250);
  await expect(chooser(p)).toHaveAttribute("aria-label", /page 1 of/);
  await expect(moreTargets(p)).not.toHaveAttribute("aria-disabled", "true");
  const chip = (await realTargets(p).first().boundingBox())!;
  const target = { x: chip.x + chip.width / 2, y: chip.y + chip.height / 2 };
  await touch(cdp, "touchStart", [nav]);
  await touch(cdp, "touchMove", [target]);
  await touch(cdp, "touchEnd");
  await p.clock.runFor(250);
  await expect(chooser(p)).toHaveAttribute("aria-label", /page 1 of/);
  await expect
    .poll(async () => (await pickState(p)).selectedClips)
    .toEqual(before.selectedClips);
  const rows = [];
  for (let i = 1; ; i++) {
    rows.push(...(await targetChipsOnPage(p)));
    await shot(info, p, `overflow-page-${i}`);
    if (!(await moreTargets(p).count())) break;
    await tapChooserControl(cdp, p, moreTargets(p));
    await expect(chooser(p)).toHaveAttribute(
      "aria-label",
      new RegExp(`page ${i + 1} of`),
    );
  }
  json(info, "overflow-targets", rows);
  expect(rows).toHaveLength(12);
  expect(new Set(rows.map((r) => r.id)).size).toBe(rows.length);
  await tapChooserControl(cdp, p, previousTargets(p));
  await expect(chooser(p)).toHaveAttribute("aria-label", /page 3 of/);
  await closeChooser(p);
  expect(writes).toEqual([]);
  await p.close();
});

test("the fan at 360x844 and 200% text stays inside the screen, counts its targets and marks the selected one", async ({
  page,
  context,
}) => {
  const touchMin = 44;
  const clearance = 28;
  await openProject(page, projectPath);
  await buildFixture(page);
  const { page: p, cdp } = await newTouchPage(context);
  const writes = watchCommands(p);
  await openTimeline(p, "phone", "light", { width: 360, height: 844 });
  await setRootFontSize(p, 32);
  await setZoom(p, 0);
  const clip = await centerOf(p, `${lane} [data-hit-kind="clip"]`);
  await touch(cdp, "touchStart", [clip]);
  await touch(cdp, "touchEnd");
  await p.clock.runFor(300);
  await expect
    .poll(async () => (await pickState(p)).selectedClips)
    .toHaveLength(1);

  const at = await clusterPoint(p, "edge");
  await touch(cdp, "touchStart", [at]);
  await p.clock.runFor(HOLD_MS);
  await expect(chooser(p)).toBeVisible();

  const caption = p.locator(".edit-target-chooser-caption");
  await expect(caption).toHaveAttribute("data-count", "");
  const total = Number(
    (await chooser(p).getAttribute("aria-label"))?.match(
      /Targets here, (\d+)/,
    )?.[1],
  );
  expect(total).toBeGreaterThan(1);
  await expect(caption).toHaveText(`${total} targets here`);

  const fan = await chips(p).evaluateAll(
    (items, point) =>
      items.map((el) => {
        const rect = el.getBoundingClientRect();
        const dx = Math.max(rect.left - point.x, 0, point.x - rect.right);
        const dy = Math.max(rect.top - point.y, 0, point.y - rect.bottom);
        const hit = document.elementFromPoint(
          rect.x + rect.width / 2,
          rect.y + rect.height / 2,
        );
        return {
          label: el.getAttribute("aria-label") ?? "",
          width: rect.width,
          height: rect.height,
          inside:
            rect.left >= 0 &&
            rect.top >= 0 &&
            rect.right <= innerWidth &&
            rect.bottom <= innerHeight,
          gap: Math.hypot(dx, dy),
          reachable: hit !== null && el.contains(hit),
        };
      }),
    at,
  );
  expect(fan.length).toBeGreaterThan(1);
  for (const chip of fan) {
    expect(chip.inside, chip.label).toBe(true);
    expect(chip.width, chip.label).toBeGreaterThanOrEqual(touchMin);
    expect(chip.height, chip.label).toBeGreaterThanOrEqual(touchMin);
    expect(chip.gap, chip.label).toBeGreaterThanOrEqual(clearance - 1);
    expect(chip.reachable, chip.label).toBe(true);
  }

  const selected = chooser(p).locator("[data-selected]");
  const selectedLabels = fan
    .map((chip) => chip.label)
    .filter((label) => label.endsWith(", selected"));
  expect(selectedLabels.length).toBeGreaterThan(0);
  await expect(selected).toHaveCount(selectedLabels.length);
  for (const chip of await selected.all()) {
    await expect(chip).toHaveAttribute("aria-label", /, selected$/);
    const mark = chip.locator(".edit-target-chooser-mark");
    await expect(mark).toBeVisible();
    const markBox = (await mark.boundingBox())!;
    const chipBox = (await chip.boundingBox())!;
    expect(markBox.width).toBeGreaterThan(0);
    expect(markBox.x).toBeGreaterThanOrEqual(0);
    expect(markBox.x + markBox.width).toBeLessThanOrEqual(360);
    expect(markBox.y).toBeGreaterThanOrEqual(0);
    expect(markBox.y + markBox.height).toBeLessThanOrEqual(844);
    expect(markBox.x).toBeGreaterThanOrEqual(chipBox.x);
    expect(markBox.x + markBox.width).toBeLessThanOrEqual(
      chipBox.x + chipBox.width + 4,
    );
  }
  await expect(
    chooser(p)
      .locator(".edit-target-chooser-chip:not([data-selected])")
      .first(),
  ).not.toHaveAttribute("aria-label", /, selected$/);
  const captionBox = (await caption.boundingBox())!;
  expect(captionBox.x).toBeGreaterThanOrEqual(0);
  expect(captionBox.x + captionBox.width).toBeLessThanOrEqual(360);
  expect(captionBox.y).toBeGreaterThanOrEqual(0);
  expect(captionBox.y + captionBox.height).toBeLessThanOrEqual(844);
  await expectPageChooserAxe(p);

  await touch(cdp, "touchEnd");
  await p.clock.runFor(250);
  await closeChooser(p);

  let tapped = 0;
  for (let index = 0; index < fan.length; index++) {
    expect(await openAt(cdp, p, at)).toBe(true);
    const chip = chips(p).nth(index);
    if (await chip.getAttribute("data-chooser-control")) {
      await closeChooser(p);
      continue;
    }
    await tapChooserControl(cdp, p, chip);
    await expect(chooser(p)).toHaveCount(0);
    tapped += 1;
  }
  expect(tapped).toBeGreaterThan(1);
  expect(writes).toEqual([]);
  await p.close();
});

for (const cell of [
  {
    name: "phone",
    viewport: "phone",
    size: { width: 390, height: 844 },
    root: 16,
    theme: "light",
  },
  {
    name: "tablet",
    viewport: "tablet",
    size: { width: 820, height: 1180 },
    root: 16,
    theme: "dark",
  },
  {
    name: "short phone 200%",
    viewport: "phone",
    size: { width: 320, height: 568 },
    root: 32,
    theme: "dark",
  },
] as const) {
  test(`every overflow target is reachable by touch and keys at ${cell.name}`, async ({
    page,
    context,
  }, info) => {
    await openProject(page, projectPath);
    await crowdedFixture(page);
    const { page: p, cdp } = await newTouchPage(context);
    const writes = watchCommands(p);
    const openCrowded = async (reload: boolean) => {
      if (reload) await p.reload();
      await openTimeline(p, cell.viewport, cell.theme, cell.size);
      if (cell.root !== 16)
        await p.locator("html").evaluate((el, root) => {
          el.style.fontSize = `${root}px`;
        }, cell.root);
      await setZoom(p, 0);
      const at = await centerOf(
        p,
        `${lane} [data-hit-kind="envelope-point"][data-hit-id="env-edge"]`,
      );
      expect(await openAt(cdp, p, at)).toBe(true);
    };
    const nextPage = async (mode: "touch" | "keyboard") => {
      const more = moreTargets(p);
      await expect(more).toBeVisible();
      if (mode === "touch") await tapChooserControl(cdp, p, more);
      else {
        await p.keyboard.press("End");
        await expect(more).toBeFocused();
        await p.keyboard.press("Enter");
      }
      await expect(realTargets(p).first()).toBeFocused();
    };
    await openCrowded(false);
    const totalText = await chooser(p).getAttribute("aria-label");
    const total = Number(totalText?.match(/Targets here, (\d+), page/)?.[1]);
    expect(total).toBeGreaterThan(5);
    const reached: { id: string; label: string }[] = [];
    for (let n = 1; ; n++) {
      await expect(chooser(p)).toHaveAttribute(
        "aria-label",
        new RegExp(`page ${n} of`),
      );
      const geometry = await chips(p).evaluateAll((items) =>
        items.map((el) => {
          const rect = el.getBoundingClientRect();
          const hit = document.elementFromPoint(
            rect.x + rect.width / 2,
            rect.y + rect.height / 2,
          );
          const nav = el.getAttribute("data-chooser-control");
          const tag = nav ? el.querySelector(".edit-target-chooser-tag") : null;
          return {
            label: el.getAttribute("aria-label"),
            nav,
            navTag: tag?.textContent ?? null,
            navTagFits: !tag || tag.scrollWidth <= tag.clientWidth + 1,
            rect: rect.toJSON(),
            full:
              rect.left >= 0 &&
              rect.top >= 0 &&
              rect.right <= innerWidth &&
              rect.bottom <= innerHeight,
            hit: hit !== null && el.contains(hit),
          };
        }),
      );
      expect(
        geometry.every(
          (g) =>
            g.full &&
            g.hit &&
            g.rect.width >= 44 &&
            g.rect.height >= 44 &&
            g.navTagFits,
        ),
      ).toBe(true);
      for (const g of geometry) {
        if (g.nav === "more") expect(g.navTag).toMatch(/^\+\d+$/);
        if (g.nav === "previous")
          expect(g.navTag).toBe(g.rect.width >= 2 * cell.root ? "Back" : null);
      }
      json(info, `page-${n}-geometry`, geometry);
      await expectPageChooserAxe(p);
      await shot(info, p, `overflow-page-${n}`);
      reached.push(...(await targetChipsOnPage(p)));
      if (!(await moreTargets(p).count())) break;
      await nextPage("touch");
    }
    expect(reached).toHaveLength(total);
    expect(new Set(reached.map((t) => t.id)).size).toBe(total);
    expect(new Set(reached.map((t) => t.label)).size).toBe(total);
    await closeChooser(p);
    const results = [];
    for (const mode of ["touch", "keyboard"] as const) {
      for (const t of reached) {
        await openCrowded(true);
        const actual = chooser(p).getByRole("menuitem", {
          name: t.label,
          exact: true,
        });
        while (!(await actual.count())) {
          await nextPage(mode);
        }
        const want = labelTarget(await preciseTargetLabel(actual, t.label));
        const id = await p.evaluate(
          ({ kind, time }) =>
            [...document.querySelectorAll(`[data-hit-kind="${kind}"]`)]
              .find(
                (el) =>
                  Math.abs(Number(el.getAttribute("data-hit-time")) - time) <
                  0.001,
              )
              ?.getAttribute("data-hit-id") ?? null,
          want,
        );
        expect(id).not.toBeNull();
        if (mode === "touch") await tapChooserControl(cdp, p, actual);
        else {
          const index = (await chipLabels(p)).indexOf(t.label);
          expect(index).toBeGreaterThanOrEqual(0);
          await p.keyboard.press("Home");
          for (let i = 0; i < index; i++) await p.keyboard.press("ArrowRight");
          await expect(actual).toBeFocused();
          await p.keyboard.press("Enter");
        }
        await expect(chooser(p)).toHaveCount(0);
        await p.clock.runFor(300);
        const after = await pickState(p);
        const focused = await p.evaluate(() => ({
          kind: document.activeElement?.getAttribute("data-hit-kind"),
          id: document.activeElement?.getAttribute("data-hit-id"),
        }));
        const picked =
          mode === "keyboard"
            ? focused.kind === want.kind && focused.id === id
            : want.kind === "envelope-point"
              ? after.pressedPointId === id
              : want.kind === "roll"
                ? after.selectedJoinId === id
                : after.selectedClips.includes(id);
        results.push({ mode, label: t.label, id, picked, after, focused });
        if (!picked) json(info, "failed-target-picks", results);
        expect(picked, `${mode} ${t.label}`).toBe(true);
      }
    }
    json(info, "all-target-picks", results);
    expect(results).toHaveLength(total * 2);
    await openCrowded(true);
    await nextPage("keyboard");
    await p.keyboard.press("Home");
    await expect(previousTargets(p)).toBeFocused();
    await p.keyboard.press("Enter");
    await expect(chooser(p)).toHaveAttribute("aria-label", /page 1 of/);
    await expect(realTargets(p).first()).toBeFocused();
    await nextPage("touch");
    const scrim = p.locator(".timeline-create-scrim");
    await tapChooserControl(cdp, p, scrim);
    await expect(chooser(p)).toHaveCount(0);
    expect(writes).toEqual([]);
    await p.close();
  });
}

async function expectPageChooserAxe(page: Page) {
  const result = await new AxeBuilder({ page })
    .include(".edit-target-chooser")
    .disableRules([...STUDIO_AXE_DISABLED_RULES])
    .analyze();
  expect(
    result.violations.map((v) => ({
      id: v.id,
      nodes: v.nodes.map((n) => n.html),
    })),
  ).toEqual([]);
}

for (const cell of [
  { theme: "light", viewport: "phone", size: { width: 390, height: 844 } },
  { theme: "dark", viewport: "phone", size: { width: 390, height: 844 } },
  { theme: "dark", viewport: "tablet", size: VIEWPORTS.tablet },
] as const) {
  test(`ambiguous hold has an early neutral press ring in ${cell.theme} on ${cell.viewport}`, async ({
    page,
  }, info) => {
    const cdp = await page.context().newCDPSession(page);
    await openProject(page, projectPath);
    await buildFixture(page);
    await openTimeline(page, cell.viewport, cell.theme, cell.size);
    await setZoom(page, 0);
    const at = await clusterPoint(page, "edge");
    const before = JSON.stringify(await editedProject(page));
    const commands = watchCommands(page);
    const cue = page.locator(".timeline-prehold-ring");
    const snapshot = () =>
      page.evaluate(({ x, y }) => {
        const root = document.querySelector(".timeline-hit-root")!;
        const box = root.getBoundingClientRect().toJSON();
        const target = document
          .elementFromPoint(x, y)
          ?.closest("[data-hit-kind]");
        return {
          box,
          hit: target?.getAttribute("data-hit-id"),
          kind: target?.getAttribute("data-hit-kind"),
          targetBox: target?.getBoundingClientRect().toJSON(),
        };
      }, at);
    const beforePress = await snapshot();
    expect(beforePress.hit).toBeTruthy();
    await page.clock.pauseAt(
      new Date(await page.evaluate(() => Date.now() + 1000)),
    );
    await touch(cdp, "touchStart", [at]);
    await page.clock.runFor(119);
    expect(await cue.count()).toBe(0);
    expect(await chooser(page).count()).toBe(0);
    await page.clock.runFor(17);
    expect(await cue.count()).toBe(1);
    await expect(cue).toBeVisible();
    expect(await chooser(page).count()).toBe(0);
    const box = (await cue.boundingBox())!;
    const ring = await cue.evaluate((el) => {
      const style = getComputedStyle(el);
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 1;
      const ctx = canvas.getContext("2d")!;
      const alpha = (color: string) => {
        ctx.clearRect(0, 0, 1, 1);
        ctx.fillStyle = color;
        ctx.fillRect(0, 0, 1, 1);
        return ctx.getImageData(0, 0, 1, 1).data[3];
      };
      return {
        borderAlpha: alpha(style.borderTopColor),
        backgroundAlpha: alpha(style.backgroundColor),
        pointerEvents: style.pointerEvents,
        position: style.position,
        hidden: el.getAttribute("aria-hidden"),
        border: style.borderTopColor,
        background: style.backgroundColor,
      };
    });
    expect(ring).toMatchObject({
      pointerEvents: "none",
      position: "fixed",
      hidden: "true",
    });
    expect(ring.backgroundAlpha).toBeGreaterThan(0);
    expect(ring.borderAlpha).toBeGreaterThan(ring.backgroundAlpha);
    expect(ring.borderAlpha).toBeLessThan(255);
    expect(box.width).toBeGreaterThan(0);
    expect(box.height).toBeGreaterThan(0);
    expect(box.x + box.width / 2).toBeCloseTo(at.x, 0);
    expect(box.y + box.height / 2).toBeCloseTo(at.y, 0);
    expect(await snapshot()).toEqual(beforePress);
    await page.screenshot({ path: info.outputPath("held-136.png") });
    await page.clock.runFor(LONG_PRESS_MS - 136 - 1);
    expect(await cue.count()).toBe(1);
    expect(await chooser(page).count()).toBe(0);
    await page.clock.runFor(17);
    await expect(chooser(page)).toBeVisible();
    expect(await cue.count()).toBe(0);
    await page.screenshot({ path: info.outputPath("chooser-open.png") });
    await touch(cdp, "touchEnd");
    await page.clock.runFor(32);
    await closeChooser(page);
    expect(commands).toHaveLength(0);
    expect(JSON.stringify(await editedProject(page))).toBe(before);
    json(info, "prehold", { at, box, ring, beforePress });
  });
}

test("early press ring clears on release, movement, cancel and pinch", async ({
  page,
}, info) => {
  const cdp = await page.context().newCDPSession(page);
  await openProject(page, projectPath);
  await buildFixture(page);
  await openTimeline(page, "phone", "dark", { width: 390, height: 844 });
  await setZoom(page, 0);
  const before = JSON.stringify(await editedProject(page));
  const commands = watchCommands(page);
  const cue = page.locator(".timeline-prehold-ring");
  await page.clock.pauseAt(
    new Date(await page.evaluate(() => Date.now() + 1000)),
  );
  const start = async (ms: number) => {
    const at = await clusterPoint(page, "edge");
    await touch(cdp, "touchStart", [at]);
    await page.clock.runFor(ms);
    return at;
  };
  const checkGone = async () => {
    await page.clock.runFor(17);
    expect(await cue.count()).toBe(0);
    expect(await chooser(page).count()).toBe(0);
  };
  const finish = async () => {
    await touch(cdp, "touchEnd");
    await page.clock.runFor(LONG_PRESS_MS);
    expect(await cue.count()).toBe(0);
    expect(await chooser(page).count()).toBe(0);
  };
  await start(90);
  expect(await cue.count()).toBe(0);
  await finish();
  await start(136);
  await expect(cue).toBeVisible();
  await touch(cdp, "touchEnd");
  await checkGone();
  await page.clock.runFor(LONG_PRESS_MS);
  await expect(chooser(page)).toHaveCount(0);

  let at = await start(136);
  await expect(cue).toBeVisible();
  await touch(cdp, "touchMove", [{ x: at.x, y: at.y - 30 }]);
  await checkGone();
  await finish();

  at = await start(136);
  await expect(cue).toBeVisible();
  await touch(cdp, "touchCancel");
  await checkGone();
  await page.clock.runFor(LONG_PRESS_MS);
  expect(await cue.count()).toBe(0);

  expect(commands).toHaveLength(0);
  at = await start(136);
  await expect(cue).toBeVisible();
  await touch(cdp, "touchStart", [at, { x: at.x + 60, y: at.y + 80 }]);
  await checkGone();
  await touch(cdp, "touchMove", [
    { x: at.x - 16, y: at.y - 16 },
    { x: at.x + 80, y: at.y + 100 },
  ]);
  await checkGone();
  await finish();
  await page.screenshot({ path: info.outputPath("after-pinch.png") });
  expect(commands).toHaveLength(0);
  expect(JSON.stringify(await editedProject(page))).toBe(before);
});
