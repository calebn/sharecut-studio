import { expect, type Page, type TestInfo, test } from "@playwright/test";
import { rulerWidthPx } from "../e2e/deepZoom";
import { e2eProjectPath } from "../e2e/env";
import { newFinger, type TwoFingers, twoFingers } from "../e2e/finger";
import { waitForSettledLayout } from "../e2e/inspectorResponsiveEvidence";
import { layer } from "../e2e/lifecycleAudit";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "../e2e/liveProject";
import { openPhoneTimeline } from "../e2e/phoneTimeline";
import { switchE2eProject } from "../e2e/shareableProject";
import { openProject } from "../e2e/stageNav";
import {
  buildFixture,
  type CaseFixtures,
  centerOf,
  json,
  lane,
  type Point,
  projectJson,
  selectedClipHit,
  setZoom,
  shot,
  visiblePoint,
  watchCommands,
} from "../e2e/touchTimeline";

/*
 * #1051 round 4: pinch never edits. One finger moves on a fade or trim (or
 * presses a clip body), a second finger lands and the two pinch apart. The
 * move never starts a drag (#1051 round 4b). There is no document command, the selection is what it
 * was before the first finger, and the timeline zooms. Chromium drives two
 * real CDP touch points. WebKit has no touch input in Playwright, so there
 * the fingers are touch-typed pointer events (e2e/finger.ts) plus the touch
 * events a pinch also fires, carrying both fingers. PINCH_RUN names the
 * build the evidence comes from (before/after).
 */

const CLIENT_ID = "e2e-touch-pinch";
const RUN = process.env.PINCH_RUN ?? "after";

const SIZES = {
  "portrait-360": { width: 360, height: 800 },
  "landscape-844": { width: 844, height: 390 },
} as const;

test.use({ hasTouch: true });
test.describe.configure({ timeout: 300_000 });

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-touch-pinch-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

type Clip = {
  id: string;
  timeline_start: number;
  source_start: number;
  source_end: number;
  fade_in_ms: number;
  fade_out_ms: number;
};

async function clips(page: Page): Promise<Clip[]> {
  const project = (await projectJson(page, projectPath)) as unknown as {
    clips: { tracks: Record<string, Clip[]> };
  };
  return Object.values(project.clips.tracks).flat();
}

/** A point low on the clip's body, with its start scrolled into view. */
async function clipBody(page: Page, clip: Clip): Promise<Point> {
  await centerOf(page, `${lane} [data-clip-id="${clip.id}"] .fade-corner.in`);
  const at = await visiblePoint(
    page,
    `${lane} .clip-block[data-clip-id="${clip.id}"]`,
    0.6,
  );
  if (!at) throw new Error("clip body not on screen");
  return at;
}

async function envelopeLine(page: Page): Promise<Point> {
  const at = await page.evaluate(() => {
    const path = document.querySelector<SVGPathElement>(
      `.lane-row[data-track-id="reference"] .sys-env-line`,
    );
    const scroller = document.querySelector(".timeline-scroll");
    const headers = scroller?.querySelector(".track-headers");
    const matrix = path?.getScreenCTM();
    if (!path || !scroller || !matrix) return null;
    const view = scroller.getBoundingClientRect();
    const left = (headers?.getBoundingClientRect().right ?? view.left) + 40;
    const right = view.left + scroller.clientWidth - 90;
    const total = path.getTotalLength();
    for (let at = 0; at <= total; at += 1) {
      const p = path.getPointAtLength(at).matrixTransform(matrix);
      if (
        p.x >= left &&
        p.x <= right &&
        p.y >= view.top &&
        p.y <= view.bottom &&
        document.elementFromPoint(p.x, p.y)?.matches(".sys-env-band")
      ) {
        return { x: p.x, y: p.y };
      }
    }
    return null;
  });
  if (!at) throw new Error("envelope line not in view");
  return at;
}

/**
 * Where the first finger starts (on the clip that starts at `clipAt` s, which
 * is selected first when `select`), and how far it drags alone (px) before
 * the second finger lands. A clip body is pinched at once: there the press
 * waits for the press layer.
 */
const STARTS: Record<
  string,
  {
    clipAt: number;
    select: boolean;
    envelope?: boolean;
    dragPx: number;
    locate: (page: Page, clip: Clip) => Promise<Point>;
  }
> = {
  "fade corner": {
    clipAt: 10,
    select: true,
    dragPx: 30,
    locate: async (page, clip) => {
      const selector = `${lane} [data-clip-id="${clip.id}"] .fade-corner.in`;
      const at = await centerOf(page, selector);
      // A nearby seam can be the browser's top hit while the routed fade
      // remains a candidate. The actual top hit is checked below as well.
      const hits = await page.locator(selector).evaluate(
        (element, point) => ({
          target: element.getBoundingClientRect().toJSON(),
          stack: document.elementsFromPoint(point.x, point.y).map((hit) => ({
            name: hit.getAttribute("class"),
            hit: hit === element || element.contains(hit),
          })),
        }),
        at,
      );
      expect(
        hits.stack.some((hit) => hit.hit),
        JSON.stringify({ at, ...hits }),
      ).toBe(true);
      return at;
    },
  },
  "trim handle": {
    clipAt: 50,
    select: true,
    dragPx: -30,
    locate: async (page, clip) => {
      const selector = `${lane} [data-clip-id="${clip.id}"] .trim-handle.out`;
      const center = await centerOf(page, selector);
      const handle = page.locator(selector);
      const box = await handle.boundingBox();
      if (!box) throw new Error("trim handle not on screen");
      const at = { x: center.x, y: box.y + box.height - 2 };
      await expect(
        handle.evaluate(
          (element, point) =>
            element.contains(document.elementFromPoint(point.x, point.y)),
          at,
        ),
        "first touch must target the requested trim handle",
      ).resolves.toBe(true);
      return at;
    },
  },
  "envelope line": {
    clipAt: 10,
    select: false,
    envelope: true,
    dragPx: 30,
    locate: envelopeLine,
  },
  "clip body": {
    clipAt: 10,
    select: false,
    dragPx: 0,
    locate: clipBody,
  },
};

async function state(page: Page) {
  return page.evaluate(() => ({
    selected: [...document.querySelectorAll(".clip-block.selected")].map((el) =>
      el.getAttribute("data-clip-id"),
    ),
    preview:
      document.querySelector(
        ".clip-block.fade-dragging, .clip-block.trim-dragging, .clip-block.clip-moving",
      ) != null,
  }));
}

/** First finger drags `dragPx`, a second lands 90 px away, and both spread. */
async function dragThenPinch(
  fingers: TwoFingers,
  page: Page,
  at: Point,
  dragPx: number,
  frame: (step: string) => Promise<void>,
) {
  const firstHitIsTimeline = await page.evaluate(({ x, y }) => {
    const hit = document.elementFromPoint(x, y);
    return (
      hit?.closest(".lane-row") != null &&
      hit.closest(
        ".track-headers, .ui-control, [role='dialog'], [data-overlay]",
      ) == null
    );
  }, at);
  expect(firstHitIsTimeline, "first touch must hit the timeline").toBe(true);
  await frame("0-first-target");
  await fingers.down(at);
  await page.waitForTimeout(32);
  const one = { ...at };
  for (let k = 1; k <= 6 && dragPx !== 0; k += 1) {
    one.x = at.x + (dragPx * k) / 6;
    await fingers.move(one);
    await page.waitForTimeout(16);
  }
  await frame("1-one-finger");
  const mid = await state(page);
  // The second finger lands on the roomier side; both then spread apart.
  const side = one.x < (page.viewportSize()?.width ?? 0) / 2 ? 1 : -1;
  const two = { x: one.x + 90 * side, y: one.y };
  const pinchHitsAreTimeline = await page.evaluate(
    (points) =>
      points.every(({ x, y }) => {
        const hit = document.elementFromPoint(x, y);
        return (
          hit?.closest(".lane-row") != null &&
          hit.closest(
            ".track-headers, .ui-control, [role='dialog'], [data-overlay]",
          ) == null
        );
      }),
    [one, two, { x: (one.x + two.x) / 2, y: (one.y + two.y) / 2 }],
  );
  expect(pinchHitsAreTimeline, "pinch points must hit the timeline").toBe(true);
  await fingers.join(one, two);
  await page.waitForTimeout(32);
  await frame("2-second-finger");
  for (let k = 1; k <= 10; k += 1) {
    await fingers.both(
      { x: one.x - 6 * k * side, y: one.y },
      { x: two.x + 6 * k * side, y: two.y },
    );
    await page.waitForTimeout(16);
  }
  await frame("3-pinched");
  await fingers.up();
  return mid;
}

async function secondFingerCancels(
  size: keyof typeof SIZES,
  { page, context, browserName }: CaseFixtures,
  info: TestInfo,
): Promise<void> {
  const viewport = SIZES[size];
  await openProject(page, projectPath);
  await buildFixture(page, projectPath, CLIENT_ID);
  const rows: Record<string, unknown>[] = [];
  for (const [
    start,
    { clipAt, select, envelope = false, dragPx, locate },
  ] of Object.entries(STARTS)) {
    const p = await context.newPage();
    await p.clock.install();
    await p.setViewportSize(viewport);
    await openProject(p, projectPath);
    await expect(p.locator(".stage-frame")).toBeVisible();
    if (viewport.width < 768) await openPhoneTimeline(p);
    await setZoom(p, 4);
    await layer(p, "Volume envelope", envelope);
    const fingers = await twoFingers(context, p, browserName);
    const clip = (await clips(p)).find((c) => c.timeline_start === clipAt);
    if (!clip) throw new Error(`clip at ${clipAt} s missing`);
    if (select) {
      const finger = await newFinger(context, p, browserName);
      await finger.tap(await clipBody(p, clip));
      await expect(selectedClipHit(p, clip.id)).toBeVisible();
    }
    const before = await state(p);
    const saved = (await clips(p)).find((c) => c.id === clip.id);
    const zoomBefore = await rulerWidthPx(p);
    const commands = watchCommands(p);
    const slug = `pinch-${RUN}-${size}-${browserName}-${start.replaceAll(" ", "-")}`;
    const mid = await dragThenPinch(
      fingers,
      p,
      await locate(p, clip),
      dragPx,
      (step) => shot(info, p, `${slug}-${step}`),
    );
    await expect.poll(() => rulerWidthPx(p)).toBeGreaterThan(zoomBefore * 1.2);
    await waitForSettledLayout(p.locator(".timeline-ruler"));
    await waitForSettledLayout(p.locator(".timeline-scroll"));
    await p.clock.runFor(700);
    await shot(info, p, `${slug}-4-released`);
    rows.push({
      start,
      before,
      mid,
      after: await state(p),
      commands: commands.map((c) => c.type),
      savedBefore: saved,
      savedAfter: (await clips(p)).find((c) => c.id === clip.id),
      zoomBefore: Math.round(zoomBefore),
      zoomAfter: Math.round(await rulerWidthPx(p)),
    });
    await p.close();
  }
  json(info, `pinch-${RUN}-${size}-${browserName}`, rows);
  for (const row of rows as {
    start: string;
    before: { selected: string[] };
    mid: { preview: boolean; selected: string[] };
    after: { selected: string[]; preview: boolean };
    commands: string[];
    savedBefore: Clip;
    savedAfter: Clip;
    zoomBefore: number;
    zoomAfter: number;
  }[]) {
    // One finger moving never edits (#1051 round 4b): nothing previews
    // until a long press arms a target (touch-grammar.spec.ts).
    expect(row.mid.preview).toBe(row.start === "trim handle");
    expect(row.commands).toEqual([]);
    expect(row.savedAfter).toEqual(row.savedBefore);
    expect(row.after).toEqual({ ...row.before, preview: false });
    expect(row.zoomAfter).toBeGreaterThan(row.zoomBefore * 1.2);
  }
}

test("a second finger cancels the drag and pinches (portrait-360)", ({
  page,
  context,
  browserName,
}, info) =>
  secondFingerCancels("portrait-360", { page, context, browserName }, info));

test("a second finger cancels the drag and pinches (landscape-844)", ({
  page,
  context,
  browserName,
}, info) =>
  secondFingerCancels("landscape-844", { page, context, browserName }, info));
