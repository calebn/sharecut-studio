import fs from "node:fs";
import path from "node:path";
import {
  type BrowserContext,
  type CDPSession,
  expect,
  type Page,
  type PlaywrightTestArgs,
  type PlaywrightWorkerOptions,
  type TestInfo,
} from "@playwright/test";
import { timelineCanvasSize } from "../src/utils/timelineViewport";
import {
  clampZoomPxPerSec,
  fitZoomPxPerSec,
  ZOOM_STEP,
} from "../src/utils/zoom";
import { rulerWidthPx } from "./deepZoom";
import { postDocumentCommand } from "./documentCommand";
import { layer } from "./lifecycleAudit";
import { openPhoneTimeline } from "./phoneTimeline";
import { openProject } from "./stageNav";
import { setTheme, type Theme } from "./theme";

/*
 * Shared real-timeline touch harness for the #1051 specs: a fixture of
 * crowded and lone targets on the reference track, CDP touch input, and
 * evidence written to the test output and to TOUCH_CHOOSER_EVIDENCE_DIR.
 */

export const TRACK = "reference";
export const SESSION_SEC = 60;
const EVIDENCE_DIR = process.env.TOUCH_CHOOSER_EVIDENCE_DIR;

export const VIEWPORTS = {
  phone: { width: 360, height: 800 },
  tablet: { width: 820, height: 1180 },
} as const;
export type ViewportName = keyof typeof VIEWPORTS;

export type Point = { x: number; y: number };

/**
 * Clusters on the reference track:
 * - edge (t=10): a clip join with a 300 ms fade-in and an envelope point on
 *   the edge, its neighbours and the Seam diamond;
 * - join-point (t=40): a Seam diamond and an envelope point;
 * - join (t=50): a Seam diamond over its clips' trim strips;
 * - pending (t=24): two adjacent pending cuts.
 * env-c (t=16) is a lone envelope point.
 */
export async function buildFixture(
  page: Page,
  projectPath: string,
  clientId: string,
): Promise<void> {
  const run = (type: string, payload: Record<string, unknown>) =>
    postDocumentCommand(page, clientId, type, payload, projectPath);
  for (const at_time of [10, 40, 50]) {
    await run("SplitAtTime", { at_time, track_ids: [TRACK] });
  }
  const right = (await projectJson(page, projectPath)).clips.tracks[TRACK].find(
    (c) => c.timeline_start === 10,
  );
  if (!right) throw new Error("split at 10 s missing");
  await run("SetClipFade", {
    clip_id: right.id,
    fade_in_ms: 300,
    fade_out_ms: 0,
    expected: {
      fade_in_ms: right.fade_in_ms,
      fade_out_ms: right.fade_out_ms,
    },
  });
  await run("SetEnvelope", {
    track_id: TRACK,
    expected_points: [],
    points: [
      { id: "env-a", time: 5, value: 1 },
      { id: "env-edge", time: 10, value: 0.8 },
      { id: "env-c", time: 16, value: 1 },
      { id: "env-join", time: 40, value: 1.2 },
    ],
  });
  await run("SuggestPendingEdit", { track_id: TRACK, start: 20, end: 24 });
  await run("SuggestPendingEdit", { track_id: TRACK, start: 24, end: 28 });
}

export type ProjectJson = {
  clips: {
    tracks: Record<
      string,
      {
        id: string;
        timeline_start: number;
        source_start: number;
        source_end: number;
        fade_in_ms: number;
        fade_out_ms: number;
      }[]
    >;
  };
  pending_edits: { id: string; source_start: number }[];
};

export function selectedClipHit(page: Page, id: string) {
  return page.locator(
    `.clip-block[data-clip-id="${id}"] .clip-hit[aria-pressed="true"]`,
  );
}

export async function projectJson(
  page: Page,
  projectPath: string,
): Promise<ProjectJson> {
  const res = await page.request.get(
    `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
  );
  return (await res.json()) as ProjectJson;
}

export type Command = { type: string; payload: Record<string, unknown> };

/** Document commands the page posts. */
export function watchCommands(page: Page): Command[] {
  const seen: Command[] = [];
  page.on("request", (req) => {
    if (
      req.url().includes("/api/document/command") &&
      req.method() === "POST"
    ) {
      const body = req.postDataJSON() as Partial<Command> | null;
      if (body?.type)
        seen.push({ type: body.type, payload: body.payload ?? {} });
    }
  });
  return seen;
}

export async function touch(
  cdp: CDPSession,
  type: "touchStart" | "touchMove" | "touchEnd" | "touchCancel",
  points: Point[] = [],
): Promise<void> {
  await cdp.send("Input.dispatchTouchEvent", {
    type,
    touchPoints: points.map((p, id) => ({ x: p.x, y: p.y, id })),
  });
}

/** One finger from `from` by `delta`, in `steps` moves `stepMs` apart. */
export async function touchDrag(
  cdp: CDPSession,
  page: Page,
  from: Point,
  delta: Point,
  { steps = 12, stepMs = 16, holdMs = 0 } = {},
): Promise<void> {
  await touch(cdp, "touchStart", [from]);
  if (holdMs) await page.waitForTimeout(holdMs);
  for (let k = 1; k <= steps; k += 1) {
    await touch(cdp, "touchMove", [
      { x: from.x + (delta.x * k) / steps, y: from.y + (delta.y * k) / steps },
    ]);
    await page.waitForTimeout(stepMs);
  }
  await touch(cdp, "touchEnd");
}

export function save(info: TestInfo, name: string, data: string | Buffer) {
  const file = info.outputPath(name);
  fs.writeFileSync(file, data);
  if (EVIDENCE_DIR) {
    fs.mkdirSync(EVIDENCE_DIR, { recursive: true });
    fs.copyFileSync(file, path.join(EVIDENCE_DIR, name));
  }
}

export async function shot(info: TestInfo, page: Page, name: string) {
  save(info, `${name}.png`, await page.screenshot());
}

export function json(info: TestInfo, name: string, value: unknown): void {
  save(info, `${name}.json`, `${JSON.stringify(value, null, 2)}\n`);
}

export async function newTouchPage(
  context: BrowserContext,
): Promise<{ page: Page; cdp: CDPSession }> {
  const page = await context.newPage();
  return { page, cdp: await context.newCDPSession(page) };
}

/** The fixtures a touch case function takes from its literal-titled test. */
export type CaseFixtures = Pick<PlaywrightTestArgs, "page" | "context"> &
  Pick<PlaywrightWorkerOptions, "browserName">;

/** Opens the project's timeline. */
export async function openTimeline(
  page: Page,
  projectPath: string,
  viewport: ViewportName,
  theme: Theme,
  size?: { width: number; height: number },
): Promise<void> {
  await page.setViewportSize(size ?? VIEWPORTS[viewport]);
  await openProject(page, projectPath);
  await expect(page.locator(".stage-frame")).toBeVisible();
  if (viewport === "phone") await openPhoneTimeline(page);
  await layer(page, "Volume envelope", true);
  await setTheme(page, theme);
  await expect(
    page.getByRole("slider", { name: "Envelope point 2", exact: true }),
  ).toBeVisible();
}

/** Fit, then `steps` zoom-ins; returns px per second. */
export async function setZoom(
  page: Page,
  steps: number,
  via: "pointer" | "keyboard" = "pointer",
): Promise<number> {
  const ruler = page.locator(".sys-ruler-body").first();
  if (via === "keyboard") {
    await ruler.focus();
    await expect(ruler).toBeFocused();
  } else {
    // A timeline scrolled sideways slides the ruler's start under the pinned
    // track headers, and a presence flag sits over its start, so click just past
    // both and seek back to the start.
    const clear = await ruler.evaluate((el) => {
      const left = el.getBoundingClientRect().left;
      const covers = [
        document.querySelector(".track-headers"),
        ...document.querySelectorAll(".sys-presence-hit"),
      ];
      const edge = Math.max(
        left,
        ...covers.map((cover) => cover?.getBoundingClientRect().right ?? left),
      );
      return edge - left;
    });
    await ruler.click({ position: { x: Math.max(4, clear + 4), y: 4 } });
  }
  await page.keyboard.press("Home");
  const { viewportPx, fixedPlayhead } = await page
    .locator(".timeline-scroll")
    .evaluate((el) => ({
      viewportPx:
        el.clientWidth -
        (el.querySelector<HTMLElement>(".track-headers")?.offsetWidth ?? 0),
      fixedPlayhead: !!el.closest(".timeline-area--fixed-playhead"),
    }));
  await page.keyboard.press("\\");
  for (let i = 0; i < steps; i += 1) await page.keyboard.press("=");
  await page.keyboard.press("Escape");
  const fit = fitZoomPxPerSec(viewportPx, SESSION_SEC);
  const zoom = clampZoomPxPerSec(fit * ZOOM_STEP ** steps, SESSION_SEC);
  const expectedWidth = fixedPlayhead
    ? SESSION_SEC * zoom
    : timelineCanvasSize(SESSION_SEC, zoom, viewportPx).widthPx;
  const width = () => rulerWidthPx(page);
  await expect
    .poll(async () => Math.abs((await width()) - expectedWidth), {
      message: `ruler width after Fit and ${steps} zoom-in presses (expected ${expectedWidth}px)`,
    })
    .toBeLessThan(1); // CSS layout can round fractional pixels.
  return Math.round((await width()) / SESSION_SEC);
}

export async function centerOf(page: Page, selector: string): Promise<Point> {
  const el = page.locator(selector).first();
  await el.evaluate((node) =>
    node.scrollIntoView({
      behavior: "instant",
      block: "center",
      inline: "center",
    }),
  );
  const box = await el.boundingBox();
  if (!box) throw new Error(`${selector} has no box`);
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}

/**
 * A point on `selector`'s box inside the timeline's visible time column
 * (clear of the track headers and 20 px of scrollbar), at `fx` of the visible
 * part's width and `fy` of the box's height; null if none of it shows.
 */
export async function visiblePoint(
  page: Page,
  selector: string,
  fx = 0.5,
  fy = 0.8,
): Promise<Point | null> {
  return page.evaluate(
    ({ selector, fx, fy }) => {
      const el = document.querySelector(selector);
      const scroller = document.querySelector(".timeline-scroll");
      if (!el || !scroller) return null;
      const box = el.getBoundingClientRect();
      const view = scroller.getBoundingClientRect();
      const headers = scroller.querySelector(".track-headers");
      const left = Math.max(
        box.left,
        headers?.getBoundingClientRect().right ?? view.left,
      );
      const right = Math.min(box.right, view.left + scroller.clientWidth - 20);
      const bottom = Math.min(
        box.bottom,
        view.top + scroller.clientHeight - 20,
      );
      if (right - left < 8 || bottom - box.top < 8) return null;
      return {
        x: left + (right - left) * fx,
        y: box.top + (bottom - box.top) * fy,
      };
    },
    { selector, fx, fy },
  );
}

export const lane = `.lane-row[data-track-id="${TRACK}"]`;

/** What a press changes: selection, selected join, focus, sheets. */
export async function pickState(page: Page) {
  return page.evaluate(() => ({
    pressedPoint:
      document
        .querySelector('.sys-env-point[aria-current="true"]')
        ?.getAttribute("aria-label") ?? null,
    pressedPointId:
      document
        .querySelector('.sys-env-point[aria-current="true"]')
        ?.getAttribute("data-hit-id") ?? null,
    selectedJoinId:
      document
        .querySelector('.seam-mark .sys-seam-hit[aria-pressed="true"]')
        ?.getAttribute("data-hit-id") ?? null,
    selectedClips: [...document.querySelectorAll(".clip-block.selected")].map(
      (el) => el.getAttribute("data-clip-id"),
    ),
    selectedJoin:
      document
        .querySelector('.seam-mark .sys-seam-hit[aria-pressed="true"]')
        ?.getAttribute("aria-label") ?? null,
    focused: document.activeElement?.getAttribute("aria-label") ?? null,
    sheet: document.querySelector(".bottom-sheet-root") != null,
    textSelection: document.getSelection()?.toString() ?? "",
  }));
}
