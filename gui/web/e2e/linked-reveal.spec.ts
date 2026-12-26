import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { USER_SCROLL_INTENT_MS } from "../src/utils/userScrollIntent";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { postDocumentCommand } from "./documentCommand";
import { e2eProjectPath, repoRoot } from "./env";
import { followUntilPillVisible } from "./follow";
import { playButton } from "./playback";
import { scrollTimelineBy } from "./scroll";
import { switchE2eProject } from "./shareableProject";
import { armRange, openProject, phone, setAudition } from "./stageNav";
import { parseTimecodeSec } from "./timecode";
import { zoomTimelineIn } from "./timelineZoom";
import { SCRIPT_SELECTED, SCRIPT_WORD, selectWord } from "./transcriptEdit";
import { withTwoBrowserPages } from "./twoBrowserPages";

const LAPTOP = { width: 1280, height: 800 };
const PHONE = { width: 390, height: 844 };
const HAND_SCROLL_WINDOW_MS = USER_SCROLL_INTENT_MS + 100;
const FREEZE_LEAD_MS = 1000;
const FRAME_STEP_MS = 16;
const WITHIN_WINDOW_MS = USER_SCROLL_INTENT_MS / 2;
const OBSERVE_MS = 1500;
const HOLD_MS = 1000;
const TOLERANCE_PX = 2;
const LONG_TASK_BUDGET_MS = 100;
const FRAME_SEC = 1 / 30;
const PROJECT_SEC = 3600;
const UTTERANCES = 6706;
const SLOT_SEC = PROJECT_SEC / UTTERANCES;
const FAR = 60;
const NEAR = 62;
const NEXT = 61;
const PLAY_OBSERVE_MS = 5000;
const python = process.env.CI
  ? "python"
  : path.join(repoRoot, ".venv/bin/python");
const BACK_TO_PLAYHEAD = "Back to playhead in timeline";

test.use({ viewport: LAPTOP });

let shared = "";

function generateLongProject(): string {
  const workspaceDir = fs.mkdtempSync(
    path.join(os.tmpdir(), "sharecut-e2e-linked-reveal-"),
  );
  registerE2eCleanupWorkspace(workspaceDir);
  const printed = execFileSync(
    python,
    [
      "scripts/build_large_project_fixture.py",
      "--out",
      path.join(workspaceDir, "project"),
      "--duration",
      String(PROJECT_SEC),
      "--tracks",
      "2",
      "--clips",
      "120",
      "--utterances",
      String(UTTERANCES),
      "--waveform",
      "silent",
      "--history",
      "0",
    ],
    { cwd: repoRoot, encoding: "utf8" },
  );
  return printed.trim().split("\n").at(-1)!;
}

test.beforeAll(() => {
  shared = generateLongProject();
});

test.afterAll(async () => {
  await switchE2eProject(e2eProjectPath);
});

const wordSec = (text: string) =>
  Number(text.replace("benchmark-", "")) * SLOT_SEC;

type TimelineReading = {
  scrollLeft: number;
  viewLeft: number;
  viewRight: number;
  playheadX: number | null;
  overlayLeft: number | null;
  overlayRight: number | null;
};

type ScriptReading = {
  scrollTop: number;
  bodyTop: number;
  bodyBottom: number;
  selected: { top: number; bottom: number }[];
};

type Reading = {
  timeline: TimelineReading;
  script: ScriptReading;
  zoomRulerPx: number;
  followPressed: string | null;
  playheadSec: string;
};

function readAll(page: Page): Promise<Reading> {
  return page.evaluate(
    ({ selectedSelector }) => {
      const scroller = document.querySelector<HTMLElement>(".timeline-scroll");
      const header =
        document.querySelector(".track-headers-chrome")?.getBoundingClientRect()
          .width ?? 0;
      const view = scroller?.getBoundingClientRect();
      const playhead = document.querySelector(".playhead");
      const overlay = document.querySelector(".range-overlay");
      const body = document.querySelector<HTMLElement>(".sys-script-body");
      const bodyRect = body?.getBoundingClientRect();
      const ruler = document.querySelector(".timeline-ruler");
      const follow = document.querySelector(
        '[aria-label="Follow the playhead"]',
      );
      return {
        timeline: {
          scrollLeft: scroller?.scrollLeft ?? Number.NaN,
          viewLeft: (view?.left ?? 0) + header,
          viewRight: view?.right ?? 0,
          playheadX: playhead ? playhead.getBoundingClientRect().left : null,
          overlayLeft: overlay ? overlay.getBoundingClientRect().left : null,
          overlayRight: overlay ? overlay.getBoundingClientRect().right : null,
        },
        script: {
          scrollTop: body?.scrollTop ?? Number.NaN,
          bodyTop: bodyRect?.top ?? 0,
          bodyBottom: bodyRect?.bottom ?? 0,
          selected: [...document.querySelectorAll(selectedSelector)].map(
            (word) => {
              const rect = word.getBoundingClientRect();
              return { top: rect.top, bottom: rect.bottom };
            },
          ),
        },
        zoomRulerPx: ruler?.scrollWidth ?? 0,
        followPressed: follow?.getAttribute("aria-pressed") ?? null,
        playheadSec:
          document.querySelector(".sys-player-now")?.textContent ?? "",
      };
    },
    { selectedSelector: SCRIPT_SELECTED },
  );
}

async function observe<T>(
  page: Page,
  durationMs: number,
  pick: (reading: Reading) => T,
): Promise<T[]> {
  const samples = [pick(await readAll(page))];
  for (let ran = 0; ran < durationMs; ran += FRAME_STEP_MS) {
    await page.clock.runFor(FRAME_STEP_MS);
    samples.push(pick(await readAll(page)));
  }
  return samples;
}

async function holds<T>(
  page: Page,
  durationMs: number,
  pick: (reading: Reading) => T,
): Promise<void> {
  const samples = await observe(page, durationMs, pick);
  expect(new Set(samples.map((s) => JSON.stringify(s))).size).toBe(1);
}

async function afterHandScrollWindow(page: Page): Promise<void> {
  await page.clock.fastForward(HAND_SCROLL_WINDOW_MS);
}

async function freezeClock(page: Page): Promise<number> {
  const now = await page.evaluate(() => Date.now());
  await page.clock.pauseAt(now + FREEZE_LEAD_MS);
  return page.evaluate(() => performance.now());
}

async function clockSince(page: Page, since: number): Promise<number> {
  return (await page.evaluate(() => performance.now())) - since;
}

async function advanceUntil<T>(page: Page, read: () => Promise<T>): Promise<T> {
  await page.clock.runFor(FRAME_STEP_MS);
  return read();
}

async function settledScroll(
  page: Page,
  pick: (reading: Reading) => number,
  from: number,
): Promise<number> {
  let last = from;
  await expect
    .poll(
      async () => {
        const previous = last;
        last = pick(await readAll(page));
        return last !== from && last === previous;
      },
      { intervals: [16] },
    )
    .toBe(true);
  return last;
}

async function zoomLong(page: Page): Promise<void> {
  await zoomTimelineIn(page, { maxSteps: 40, minRangePx: 400_000 });
}

async function openFrame(
  page: Page,
  projectPath: string = shared,
  waitForWords = true,
): Promise<void> {
  await switchE2eProject(projectPath);
  await page.clock.install();
  await openProject(page, projectPath, { stage: "edit" });
  if (waitForWords) {
    await expect(page.locator(SCRIPT_WORD).nth(FAR + 4)).toBeAttached();
  }
}

async function openLong(
  page: Page,
  projectPath: string = shared,
): Promise<void> {
  await openFrame(page, projectPath);
  await zoomLong(page);
}

async function startPlaying(page: Page, audition = true): Promise<void> {
  if (audition) await setAudition(page, "raw");
  await playButton(page).click();
  await expect(page.getByRole("button", { name: "Pause" })).toBeVisible();
}

async function unpinScript(page: Page): Promise<void> {
  await page.locator(".sys-script-body").hover();
  await page.mouse.wheel(0, 40);
  await afterHandScrollWindow(page);
}

async function parkTimeline(page: Page, scrollLeft: number): Promise<void> {
  await page.locator(".timeline-scroll").evaluate((el, left) => {
    el.scrollLeft = left;
    el.dispatchEvent(new Event("scroll"));
  }, scrollLeft);
  await expect
    .poll(() =>
      page.locator(".timeline-scroll").evaluate((el) => el.scrollLeft),
    )
    .toBeCloseTo(scrollLeft, 0);
  await afterHandScrollWindow(page);
}

async function parkTimelineAway(page: Page): Promise<void> {
  const half = await page
    .locator(".timeline-scroll")
    .evaluate((el) => Math.floor(el.scrollWidth / 2));
  await parkTimeline(page, half);
}

async function parkScript(page: Page, scrollTop: number): Promise<void> {
  await page.locator(".sys-script-body").evaluate((el, top) => {
    el.scrollTop = top;
  }, scrollTop);
  await expect
    .poll(() => page.locator(".sys-script-body").evaluate((el) => el.scrollTop))
    .toBe(scrollTop);
  await afterHandScrollWindow(page);
}

async function clickScriptWord(page: Page, index: number): Promise<string> {
  const word = page.locator(SCRIPT_WORD).nth(index);
  await word.scrollIntoViewIfNeeded();
  await afterHandScrollWindow(page);
  const text = (await word.textContent()) ?? "";
  await selectWord(page, word);
  return text;
}

async function dragScriptWords(
  page: Page,
  from: number,
  to: number,
): Promise<string> {
  const first = page.locator(SCRIPT_WORD).nth(from);
  await first.scrollIntoViewIfNeeded();
  await afterHandScrollWindow(page);
  const text = (await first.textContent()) ?? "";
  const start = (await first.boundingBox())!;
  const end = (await page.locator(SCRIPT_WORD).nth(to).boundingBox())!;
  await page.mouse.move(start.x + 2, start.y + start.height / 2);
  await page.mouse.down();
  await page.mouse.move(end.x + end.width - 2, end.y + end.height / 2, {
    steps: 6,
  });
  await page.mouse.up();
  return text;
}

async function dragLane(
  page: Page,
  fromX: number,
  toX: number,
  onMove?: () => Promise<void>,
  yOffset = 4,
): Promise<void> {
  const lane = (await page.locator(".lane-row").nth(0).boundingBox())!;
  const y = lane.y + yOffset;
  await page.mouse.move(fromX, y);
  await page.mouse.down();
  const steps = 8;
  for (let i = 1; i <= steps; i += 1) {
    await page.mouse.move(fromX + ((toX - fromX) * i) / steps, y);
    await onMove?.();
  }
  await page.mouse.up();
}

const centreOf = (t: TimelineReading) => (t.viewLeft + t.viewRight) / 2;
const insideMargins = (t: TimelineReading, x: number | null) =>
  x !== null && x >= t.viewLeft && x <= t.viewRight;
const scriptShowsSelection = (r: Reading) =>
  r.script.selected.some(
    (s) => s.bottom > r.script.bodyTop && s.top < r.script.bodyBottom,
  );

async function bothShowSelection(page: Page) {
  const r = await readAll(page);
  return {
    timeline: insideMargins(r.timeline, r.timeline.overlayLeft),
    script: scriptShowsSelection(r),
  };
}

async function postAgentSelection(
  page: Page,
  projectPath: string,
  wordIndex: number,
): Promise<void> {
  const trackId = await page
    .locator(".lane-row")
    .first()
    .getAttribute("data-track-id");
  const response = await page.request.post(
    `/api/session/command?path=${encodeURIComponent(projectPath)}`,
    {
      data: {
        type: "SetSelection",
        payload: {
          selection: {
            kind: "transcriptRange",
            track_id: trackId,
            word_index: wordIndex,
            word_end: wordIndex + 6,
          },
        },
        client_id: `e2e-linked-reveal-agent-${Date.now()}`,
        client_seq: 1,
        role: "agent",
      },
    },
  );
  expect(response.ok(), await response.text()).toBe(true);
}

test("A: a Script click on a far word centres the playhead and leaves zoom, pin and the Script alone", async ({
  page,
}) => {
  await openLong(page);
  await parkTimelineAway(page);
  const before = await readAll(page);
  const word = page.locator(SCRIPT_WORD).nth(FAR);
  await word.scrollIntoViewIfNeeded();
  await afterHandScrollWindow(page);
  const scriptTop = (await readAll(page)).script.scrollTop;
  await selectWord(page, word);
  await expect
    .poll(async () => (await readAll(page)).timeline.scrollLeft)
    .not.toBe(before.timeline.scrollLeft);
  await holds(page, HOLD_MS, (r) => r.timeline.scrollLeft);
  const after = await readAll(page);
  expect(insideMargins(after.timeline, after.timeline.playheadX)).toBe(true);
  expect(
    Math.abs((after.timeline.playheadX ?? 0) - centreOf(after.timeline)),
  ).toBeLessThanOrEqual(TOLERANCE_PX);
  expect(after.zoomRulerPx).toBe(before.zoomRulerPx);
  expect(after.script.scrollTop).toBe(scriptTop);
  await expect(page.locator(`${SCRIPT_WORD}:focus`)).toHaveCount(1);
  await expect(
    page.getByRole("button", { name: BACK_TO_PLAYHEAD }),
  ).toHaveCount(0);
});

test("A: the same click with the Follow pin on leaves the pin on", async ({
  page,
}) => {
  await openLong(page);
  const before = await readAll(page);
  expect(before.followPressed === null || before.followPressed === "true").toBe(
    true,
  );
  await clickScriptWord(page, FAR);
  await expect
    .poll(async () => {
      const r = await readAll(page);
      return insideMargins(r.timeline, r.timeline.playheadX);
    })
    .toBe(true);
  await expect(
    page.getByRole("button", { name: BACK_TO_PLAYHEAD }),
  ).toHaveCount(0);
  expect(await page.getByRole("button", { name: "Pause" }).count()).toBe(0);
});

test("B: a lane drag leaves the Script alone until release and then centres the words", async ({
  page,
}) => {
  await openLong(page);
  await page.locator(".sys-script-body").evaluate((el) => {
    el.scrollTop = 0;
  });
  await page.locator(".timeline-scroll").evaluate((el) => {
    el.scrollLeft = el.scrollWidth / 2;
    el.dispatchEvent(new Event("scroll"));
  });
  await afterHandScrollWindow(page);
  const before = await readAll(page);
  const x0 = before.timeline.viewLeft + 200;
  const scrollTops: number[] = [];
  await dragLane(page, x0, x0 + 300, async () => {
    scrollTops.push((await readAll(page)).script.scrollTop);
  });
  expect(new Set(scrollTops)).toEqual(new Set([before.script.scrollTop]));
  await expect
    .poll(async () => (await readAll(page)).script.scrollTop)
    .not.toBe(before.script.scrollTop);
  await holds(page, HOLD_MS, (r) => r.script.scrollTop);
  const after = await readAll(page);
  expect(after.script.selected.length).toBeGreaterThan(0);
  const first = after.script.selected[0]!;
  const last = after.script.selected.at(-1)!;
  const bodyCentre = (after.script.bodyTop + after.script.bodyBottom) / 2;
  expect(
    Math.abs((first.top + last.bottom) / 2 - bodyCentre),
  ).toBeLessThanOrEqual(26);
  expect(after.timeline.scrollLeft).toBe(before.timeline.scrollLeft);
});

test("C: at Fit a long range puts its first word at the body top plus the margin", async ({
  page,
}) => {
  await openFrame(page);
  await page.keyboard.press("Shift+F");
  await armRange(page);
  const before = await readAll(page);
  const span = before.timeline.viewRight - before.timeline.viewLeft;
  const x0 = before.timeline.viewLeft + span * (25 / 60);
  await dragLane(page, x0, x0 + span * (2.5 / 60), undefined, 100);
  await expect
    .poll(async () => (await readAll(page)).script.selected.length)
    .toBeGreaterThan(20);
  await holds(page, HOLD_MS, (r) => r.script.scrollTop);
  const after = await readAll(page);
  const margin = Math.min(
    120,
    Math.max(48, 0.15 * (after.script.bodyBottom - after.script.bodyTop)),
  );
  expect(
    Math.abs(after.script.selected[0]!.top - (after.script.bodyTop + margin)),
  ).toBeLessThanOrEqual(4);
});

test("D: a nearby selection slides in with its end on the right margin", async ({
  page,
}) => {
  await openLong(page);
  await parkTimelineAway(page);
  const before = await readAll(page);
  const word = page.locator(SCRIPT_WORD).nth(FAR);
  await word.scrollIntoViewIfNeeded();
  await afterHandScrollWindow(page);
  await selectWord(page, word);
  await expect
    .poll(async () => (await readAll(page)).timeline.scrollLeft)
    .not.toBe(before.timeline.scrollLeft);
  const parked = await readAll(page);
  const viewWidth = parked.timeline.viewRight - parked.timeline.viewLeft;
  await parkTimeline(page, parked.timeline.scrollLeft - viewWidth * 0.6);
  await clickScriptWord(page, NEAR);
  await expect
    .poll(async () => {
      const r = await readAll(page);
      return r.timeline.overlayRight;
    })
    .not.toBeNull();
  await holds(page, HOLD_MS, (r) => r.timeline.scrollLeft);
  const after = await readAll(page);
  const margin = Math.min(96, Math.max(32, 0.08 * viewWidth));
  expect(
    Math.abs(
      (after.timeline.overlayRight ?? 0) - (after.timeline.viewRight - margin),
    ),
  ).toBeLessThanOrEqual(TOLERANCE_PX);
});

test("E: a selection already in view leaves the timeline exactly where it was", async ({
  page,
}) => {
  await openLong(page);
  await clickScriptWord(page, FAR);
  await expect
    .poll(async () => {
      const r = await readAll(page);
      return insideMargins(r.timeline, r.timeline.playheadX);
    })
    .toBe(true);
  await holds(page, HOLD_MS, (r) => r.timeline.scrollLeft);
  const settled = (await readAll(page)).timeline.scrollLeft;
  await clickScriptWord(page, NEXT);
  const samples = await observe(page, HOLD_MS, (r) => r.timeline.scrollLeft);
  expect(samples.every((left) => left === settled)).toBe(true);
});

test("F: a wheel scroll protects the surface for the moment after it", async ({
  page,
}) => {
  await openLong(page);
  await parkTimelineAway(page);
  const word = page.locator(SCRIPT_WORD).nth(FAR);
  await word.scrollIntoViewIfNeeded();
  await afterHandScrollWindow(page);
  const parked = (await readAll(page)).timeline.scrollLeft;
  const frozenAt = await freezeClock(page);
  await page.locator(".timeline-scroll").hover();
  await page.mouse.wheel(300, 0);
  const wheeled = await settledScroll(
    page,
    (r) => r.timeline.scrollLeft,
    parked,
  );
  await selectWord(page, word);
  await expect(page.locator(`${SCRIPT_WORD}:focus`)).toHaveCount(1);
  const samples = await observe(
    page,
    WITHIN_WINDOW_MS,
    (r) => r.timeline.scrollLeft,
  );
  expect(await clockSince(page, frozenAt)).toBeLessThan(USER_SCROLL_INTENT_MS);
  expect(new Set(samples)).toEqual(new Set([wheeled]));

  await afterHandScrollWindow(page);
  await page
    .locator(SCRIPT_WORD)
    .nth(FAR + 2)
    .click();
  await expect
    .poll(() =>
      advanceUntil(page, async () => {
        const r = await readAll(page);
        return insideMargins(r.timeline, r.timeline.playheadX);
      }),
    )
    .toBe(true);
  expect((await readAll(page)).timeline.scrollLeft).not.toBe(wheeled);
});

test("F: a wheel on the Script protects the Script from a timeline drag", async ({
  page,
}) => {
  await openLong(page);
  await page.locator(".timeline-scroll").evaluate((el) => {
    el.scrollLeft = el.scrollWidth / 2;
    el.dispatchEvent(new Event("scroll"));
  });
  await afterHandScrollWindow(page);
  const before = await readAll(page);
  const frozenAt = await freezeClock(page);
  await page.locator(".sys-script-body").hover();
  await page.mouse.wheel(0, 120);
  const wheeled = await settledScroll(
    page,
    (r) => r.script.scrollTop,
    before.script.scrollTop,
  );
  expect(wheeled).toBeGreaterThan(before.script.scrollTop);
  const x0 = before.timeline.viewLeft + 400;
  await dragLane(page, x0, x0 + 300);
  const samples = await observe(
    page,
    WITHIN_WINDOW_MS,
    (r) => r.script.scrollTop,
  );
  expect((await readAll(page)).timeline.overlayLeft).not.toBeNull();
  expect(await clockSince(page, frozenAt)).toBeLessThan(USER_SCROLL_INTENT_MS);
  expect(new Set(samples)).toEqual(new Set([wheeled]));

  await afterHandScrollWindow(page);
  const x1 = before.timeline.viewLeft + 40;
  await dragLane(page, x1, x1 + 300);
  await expect
    .poll(() =>
      advanceUntil(page, async () => scriptShowsSelection(await readAll(page))),
    )
    .toBe(true);
});

test("G: while playing, a pinned timeline stays with the playhead and an unpinned one reveals the selection", async ({
  page,
}) => {
  await openLong(page);
  await clickScriptWord(page, FAR);
  await startPlaying(page);
  const inView = await observe(page, HOLD_MS, (r) =>
    insideMargins(r.timeline, r.timeline.playheadX),
  );
  expect(inView.every(Boolean)).toBe(true);
  await scrollTimelineBy(page, 30_000);
  await expect(
    page.getByRole("button", { name: BACK_TO_PLAYHEAD }),
  ).toBeVisible();
  await afterHandScrollWindow(page);
  await postAgentSelection(page, shared, FAR + 40);
  await expect
    .poll(async () => {
      const r = await readAll(page);
      return insideMargins(r.timeline, r.timeline.overlayLeft);
    })
    .toBe(true);
  await expect(
    page.getByRole("button", { name: BACK_TO_PLAYHEAD }),
  ).toBeVisible();
});

test("H: Show selection reveals both surfaces even right after a wheel", async ({
  page,
}) => {
  await openLong(page);
  await clickScriptWord(page, FAR);
  await parkTimeline(page, 0);
  await parkScript(page, 0);
  await expect(
    page.getByRole("button", { name: "Show selection" }),
  ).toBeVisible();
  const hint = page.locator(".ui-toast-message", {
    hasText: "Show selection to return to it",
  });
  await expect(hint).toBeVisible();
  const frozenAt = await freezeClock(page);
  await page.locator(".sys-script-body").hover();
  await page.mouse.wheel(0, 40);
  await settledScroll(page, (r) => r.script.scrollTop, 0);
  await page.getByRole("button", { name: "Show selection" }).click();
  await expect
    .poll(() => advanceUntil(page, () => bothShowSelection(page)))
    .toEqual({
      timeline: true,
      script: true,
    });
  expect(await clockSince(page, frozenAt)).toBeLessThan(USER_SCROLL_INTENT_MS);
  await expect.poll(() => advanceUntil(page, () => hint.count())).toBe(0);
});

test("H: Show selection while playing reveals both surfaces and unpins both", async ({
  page,
}) => {
  test.slow();
  await openLong(page);
  await clickScriptWord(page, FAR);
  await startPlaying(page);
  const startedAt = (await readAll(page)).playheadSec;
  await expect
    .poll(async () => (await readAll(page)).playheadSec, { timeout: 75_000 })
    .not.toBe(startedAt);
  await freezeClock(page);
  await parkTimelineAway(page);
  const show = page.getByRole("button", { name: "Show selection" });
  const script = page.locator(".sys-script-body");
  await expect
    .poll(
      async () => {
        await script.evaluate((el) => {
          el.scrollTop = 0;
        });
        await page.clock.runFor(FRAME_STEP_MS);
        return (
          (await script.evaluate((el) => el.scrollTop)) === 0 &&
          (await show.count()) === 1 &&
          (await centreHitsItself(show))
        );
      },
      { intervals: [FRAME_STEP_MS] },
    )
    .toBe(true);
  await show.click();
  await expect
    .poll(() => advanceUntil(page, () => bothShowSelection(page)))
    .toEqual({
      timeline: true,
      script: true,
    });
  await expect(page.getByRole("button", { name: "Pause" })).toBeVisible();
  await expect(
    page.getByRole("button", { name: BACK_TO_PLAYHEAD }),
  ).toBeVisible();
  await holds(page, HOLD_MS, (r) => [
    r.timeline.scrollLeft,
    r.script.scrollTop,
  ]);
});

test("I: undoing a far cut reveals the restored range on both surfaces", async ({
  page,
}) => {
  await openLong(page, generateLongProject());
  await page.locator(".timeline-scroll").evaluate((el) => {
    el.scrollLeft = el.scrollWidth / 2;
    el.dispatchEvent(new Event("scroll"));
  });
  await afterHandScrollWindow(page);
  const before = await readAll(page);
  const x0 = before.timeline.viewLeft + 200;
  await dragLane(page, x0, x0 + 300);
  await expect
    .poll(async () => (await readAll(page)).script.selected.length)
    .toBeGreaterThan(0);
  await page.keyboard.press("Backspace");
  await expect
    .poll(async () => (await readAll(page)).script.selected.length)
    .toBe(0);
  await parkTimeline(page, 0);
  await parkScript(page, 0);
  await page.keyboard.press("ControlOrMeta+z");
  await expect
    .poll(() => bothShowSelection(page))
    .toEqual({
      timeline: true,
      script: true,
    });
});

test("J: an agent selection of far words reveals both surfaces", async ({
  page,
}) => {
  await openLong(page);
  await postAgentSelection(page, shared, 2400);
  await expect
    .poll(() => bothShowSelection(page))
    .toEqual({
      timeline: true,
      script: true,
    });
});

test("J: an agent selection is not shown while following another client", async ({
  browser,
}) => {
  await withTwoBrowserPages(
    browser,
    { viewport: LAPTOP },
    { viewport: LAPTOP },
    async (leader, follower) => {
      await switchE2eProject(shared);
      for (const page of [leader, follower]) {
        await page.clock.install();
        await openProject(page, shared, { stage: "edit" });
        await expect(page.locator(SCRIPT_WORD).nth(FAR + 4)).toBeAttached();
        await zoomLong(page);
      }
      await followUntilPillVisible(follower);
      const before = await readAll(follower);
      await postAgentSelection(leader, shared, 2400);
      await expect
        .poll(() => bothShowSelection(leader))
        .toEqual({
          timeline: true,
          script: true,
        });
      await expect
        .poll(async () => (await readAll(follower)).timeline.overlayLeft)
        .not.toBeNull();
      const mirrored = (await readAll(leader)).timeline.scrollLeft;
      const samples = await observe(follower, OBSERVE_MS, (r) => [
        r.timeline.scrollLeft,
        r.script.scrollTop,
      ]);
      expect(
        samples.every(
          ([left, top]) =>
            (left === before.timeline.scrollLeft || left === mirrored) &&
            top === before.script.scrollTop,
        ),
      ).toBe(true);
    },
  );
});

test("K: the target is reached on the first frame with reduced motion on or off", async ({
  browser,
}) => {
  for (const reducedMotion of ["reduce", "no-preference"] as const) {
    const context = await browser.newContext({
      viewport: LAPTOP,
      reducedMotion,
    });
    const page = await context.newPage();
    await openLong(page);
    await parkTimelineAway(page);
    await page.evaluate(() => {
      const scroller = document.querySelector(".timeline-scroll")!;
      const seen: number[] = [];
      (window as unknown as { __seen: number[] }).__seen = seen;
      scroller.addEventListener("scroll", () =>
        seen.push((scroller as HTMLElement).scrollLeft),
      );
    });
    await clickScriptWord(page, FAR);
    await expect
      .poll(() =>
        page.evaluate(
          () => (window as unknown as { __seen: number[] }).__seen.length,
        ),
      )
      .toBeGreaterThan(0);
    await holds(page, HOLD_MS, (r) => r.timeline.scrollLeft);
    const seen = await page.evaluate(
      () => (window as unknown as { __seen: number[] }).__seen,
    );
    expect(new Set(seen).size).toBe(1);
    await context.close();
  }
});

test("L: on the phone a lane range shows its first word, and a Script drag moves the lanes only while paused", async ({
  page,
}) => {
  await openFrame(page);
  await setAudition(page, "raw");
  await page.setViewportSize(PHONE);
  await phone.showTimeline(page);
  await armRange(page);
  const lane = (await page.locator(".lane-row").nth(0).boundingBox())!;
  await dragLane(page, lane.x + 120, lane.x + 240, undefined, 100);
  await phone.showText(page);
  await expect
    .poll(async () => scriptShowsSelection(await readAll(page)))
    .toBe(true);

  await clickScriptWord(page, NEAR + 8);
  const first = await dragScriptWords(page, FAR, FAR + 3);
  await phone.showTimeline(page);
  const clock = page.locator(".sys-player-now");
  await expect
    .poll(async () => parseTimecodeSec(await clock.innerText()))
    .toBeCloseTo(wordSec(first), 1);
  expect(
    Math.abs(parseTimecodeSec(await clock.innerText()) - wordSec(first)),
  ).toBeLessThanOrEqual(FRAME_SEC);
  await expect
    .poll(async () => (await readAll(page)).timeline.overlayLeft !== null)
    .toBe(true);

  await phone.showText(page);
  await clickScriptWord(page, NEAR + 8);
  await startPlaying(page, false);
  const playing = parseTimecodeSec(await clock.innerText());
  await unpinScript(page);
  const earlier = await dragScriptWords(page, FAR, FAR + 2);
  await phone.showTimeline(page);
  const afterSwitch = parseTimecodeSec(await clock.innerText());
  expect(afterSwitch).toBeGreaterThanOrEqual(playing);
  expect(afterSwitch - wordSec(earlier)).toBeGreaterThan(1);
});

test("M: a far reveal settles in at most one move and adds no scroll while playing unpinned", async ({
  page,
}) => {
  await openLong(page);
  await parkTimelineAway(page);
  const word = page.locator(SCRIPT_WORD).nth(FAR);
  await word.scrollIntoViewIfNeeded();
  await afterHandScrollWindow(page);
  await page.evaluate(() => {
    const moves: number[] = [];
    const scroller = document.querySelector(".timeline-scroll")!;
    (window as unknown as { __moves: number[] }).__moves = moves;
    scroller.addEventListener("scroll", () =>
      moves.push((scroller as HTMLElement).scrollLeft),
    );
  });
  await selectWord(page, word);
  await expect
    .poll(async () => {
      const r = await readAll(page);
      return insideMargins(r.timeline, r.timeline.playheadX);
    })
    .toBe(true);
  await holds(page, HOLD_MS, (r) => r.timeline.scrollLeft);
  const landed = (await readAll(page)).timeline.scrollLeft;
  const moves = await page.evaluate(
    () => (window as unknown as { __moves: number[] }).__moves,
  );
  expect(new Set(moves).size).toBe(1);

  await startPlaying(page);
  await scrollTimelineBy(page, 30_000);
  await expect(
    page.getByRole("button", { name: BACK_TO_PLAYHEAD }),
  ).toBeVisible();
  const away = (await readAll(page)).timeline.scrollLeft;
  expect(away).not.toBe(landed);
  await afterHandScrollWindow(page);
  const played = await observe(
    page,
    PLAY_OBSERVE_MS,
    (r) => r.timeline.scrollLeft,
  );
  expect(new Set(played).size).toBe(1);
});

test("M: a far reveal adds no long task beyond the click itself", async ({
  page,
}) => {
  test.skip(
    !process.env.DAW_BENCHMARK_PROJECT,
    "the long-task budget is a perf benchmark: set DAW_BENCHMARK_PROJECT=1",
  );
  await openLong(page);
  await parkTimelineAway(page);
  const word = page.locator(SCRIPT_WORD).nth(FAR);
  await word.scrollIntoViewIfNeeded();
  await afterHandScrollWindow(page);
  await page.evaluate(() => {
    const longTasks: number[] = [];
    (window as unknown as { __long: number[] }).__long = longTasks;
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) longTasks.push(entry.duration);
    }).observe({ entryTypes: ["longtask"] });
  });
  await selectWord(page, word);
  await expect
    .poll(async () => {
      const r = await readAll(page);
      return insideMargins(r.timeline, r.timeline.playheadX);
    })
    .toBe(true);
  await holds(page, HOLD_MS, (r) => r.timeline.scrollLeft);
  const longTasks = await page.evaluate(
    () => (window as unknown as { __long: number[] }).__long,
  );
  expect(Math.max(0, ...longTasks)).toBeLessThanOrEqual(LONG_TASK_BUDGET_MS);
});

test("N: Shift+Right past the right edge keeps the end at the margin while the span fits", async ({
  page,
}) => {
  await openLong(page);
  await clickScriptWord(page, FAR);
  await expect
    .poll(async () => {
      const r = await readAll(page);
      return insideMargins(r.timeline, r.timeline.playheadX);
    })
    .toBe(true);
  await afterHandScrollWindow(page);
  const { timeline: shown } = await readAll(page);
  const viewWidth = shown.viewRight - shown.viewLeft;
  const margin = Math.min(96, Math.max(32, 0.08 * viewWidth));
  const gapToMargin = async () => {
    const r = await readAll(page);
    return Math.abs(
      (r.timeline.overlayRight ?? Number.NaN) - (r.timeline.viewRight - margin),
    );
  };
  for (let i = 0; i < 60; i += 1) {
    await page.keyboard.press("Shift+ArrowRight");
    await page.evaluate(
      () =>
        new Promise<void>((done) =>
          requestAnimationFrame(() => requestAnimationFrame(() => done())),
        ),
    );
    const r = await readAll(page);
    if (
      (r.timeline.overlayRight ?? 0) >=
      r.timeline.viewRight - margin - TOLERANCE_PX
    )
      break;
  }
  await expect.poll(gapToMargin).toBeLessThanOrEqual(TOLERANCE_PX);
  await page.keyboard.press("Shift+ArrowRight");
  await expect.poll(gapToMargin).toBeLessThanOrEqual(TOLERANCE_PX);
});

test("O: a lane drag with the Script hidden shows its first word once when the Script returns", async ({
  page,
}) => {
  await openLong(page);
  await page.keyboard.press("t");
  await expect(page.locator(".sys-script-body")).toHaveCount(0);
  await page.locator(".timeline-scroll").evaluate((el) => {
    el.scrollLeft = el.scrollWidth / 2;
    el.dispatchEvent(new Event("scroll"));
  });
  await afterHandScrollWindow(page);
  const before = await readAll(page);
  const x0 = before.timeline.viewLeft + 400;
  await dragLane(page, x0, x0 + 300);
  await page.keyboard.press("t");
  await expect(page.locator(".sys-script-body")).toBeVisible();
  await expect
    .poll(async () => scriptShowsSelection(await readAll(page)))
    .toBe(true);
  const landed = (await readAll(page)).script.scrollTop;
  expect(landed).toBeGreaterThan(0);
  await parkScript(page, 0);
  await page.keyboard.press("t");
  await page.keyboard.press("t");
  const samples = await observe(page, HOLD_MS, (r) => r.script.scrollTop);
  expect(samples.every((top) => top === 0)).toBe(true);
});

test("O: a Script drag with the timeline folded shows its range once when the timeline returns", async ({
  page,
}) => {
  await openLong(page);
  await page.keyboard.press("Shift+T");
  await expect(page.locator(".timeline-scroll")).toBeHidden();
  await dragScriptWords(page, FAR, FAR + 3);
  await page.keyboard.press("Shift+T");
  await expect(page.locator(".timeline-scroll")).toBeVisible();
  await expect
    .poll(async () => {
      const r = await readAll(page);
      return insideMargins(r.timeline, r.timeline.overlayLeft);
    })
    .toBe(true);
  await holds(page, HOLD_MS, (r) => r.timeline.scrollLeft);
  await parkTimeline(page, 0);
  await page.keyboard.press("Shift+T");
  await page.keyboard.press("Shift+T");
  const samples = await observe(page, HOLD_MS, (r) => r.timeline.scrollLeft);
  expect(samples.every((left) => left === 0)).toBe(true);
});

test("P: a chapter marker click shows the Script word at the marker with the pins off", async ({
  page,
}) => {
  const projectPath = generateLongProject();
  const word = 4468;
  await switchE2eProject(projectPath);
  await postDocumentCommand(
    page,
    `e2e-linked-reveal-${Date.now()}`,
    "AddChapter",
    { time: word * SLOT_SEC, title: "Far chapter" },
    projectPath,
  );
  await openLong(page, projectPath);
  const follow = page.getByRole("button", { name: "Follow the playhead" });
  if ((await follow.getAttribute("aria-pressed")) === "true") {
    await follow.click();
  }
  await parkScript(page, 0);
  const { zoomRulerPx } = await readAll(page);
  await parkTimeline(
    page,
    Math.floor((word * SLOT_SEC * zoomRulerPx) / PROJECT_SEC) - 300,
  );
  const marker = page.locator(
    '.sys-marker[data-kind="chapter"] .sys-marker-hit',
  );
  await expect(marker).toBeVisible();
  const parked = (await readAll(page)).timeline.scrollLeft;
  await marker.click();
  await expect
    .poll(async () => {
      const r = await readAll(page);
      const target = page
        .locator(SCRIPT_WORD)
        .filter({ hasText: `benchmark-${String(word).padStart(5, "0")}` });
      if ((await target.count()) === 0) return false;
      const box = await target.first().boundingBox();
      return (
        box !== null &&
        box.y + box.height > r.script.bodyTop &&
        box.y < r.script.bodyBottom
      );
    })
    .toBe(true);
  await holds(page, HOLD_MS, (r) => r.timeline.scrollLeft);
  expect((await readAll(page)).timeline.scrollLeft).toBe(parked);
});

async function settled(toast: Locator): Promise<void> {
  await toast.evaluate((el) =>
    Promise.all(
      (el.closest(".ui-toast") ?? el)
        .getAnimations({ subtree: true })
        .map((animation) => animation.finished),
    ),
  );
}

async function centreHitsItself(target: Locator): Promise<boolean> {
  return target.evaluate((el) => {
    const rect = el.getBoundingClientRect();
    const hit = document.elementFromPoint(
      rect.left + rect.width / 2,
      rect.top + rect.height / 2,
    );
    return hit !== null && el.contains(hit);
  });
}

test("Q: the hint toast leaves the Show selection button it names in reach on a laptop", async ({
  page,
}) => {
  await openLong(page);
  await clickScriptWord(page, FAR);
  await parkTimeline(page, 0);
  await parkScript(page, 0);
  const show = page.getByRole("button", { name: "Show selection" });
  const hint = page.locator(".ui-toast-message", {
    hasText: "Show selection to return to it",
  });
  await expect(show).toBeVisible();
  await expect(hint).toBeVisible();
  await settled(hint);
  await expect
    .poll(async () => ({
      toast: await hint.isVisible(),
      button: await centreHitsItself(show),
    }))
    .toEqual({ toast: true, button: true });
});

test("Q: a toast leaves the dock's Show selection button in reach on the phone", async ({
  page,
}) => {
  await openFrame(page);
  await page.setViewportSize(PHONE);
  await phone.showTimeline(page);
  await armRange(page);
  const lane = (await page.locator(".lane-row").nth(0).boundingBox())!;
  await dragLane(page, lane.x + 120, lane.x + 240, undefined, 100);
  const show = page.getByRole("button", { name: "Show selection" });
  await expect(show).toBeVisible();
  await page.getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Copy", exact: true }).click();
  const toast = page.locator(".ui-toast-region--app .ui-toast");
  await expect(toast).toBeVisible();
  await settled(toast);
  await expect
    .poll(async () => ({
      toast: await toast.isVisible(),
      button: await centreHitsItself(show),
    }))
    .toEqual({ toast: true, button: true });
});
