import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { expectFeedback } from "./feedback";
import { expectNoHorizontalScroll, expectTouchTargets } from "./modelsMock";
import { openPhoneTimeline } from "./phoneTimeline";
import { setRootFontSize } from "./rootFontSize";
import {
  expectActionsInBody,
  expectActionsPinned,
  expectFullWithoutResizeButtons,
  expectResizes,
} from "./segmentSheet";
import { openProject, openToolsIfFolded } from "./stageNav";
import { setTheme, type Theme, withAppearance } from "./theme";

const CELLS = [
  {
    name: "390x844",
    width: 390,
    height: 844,
    fontPx: null,
    resize: true,
    detent: "half",
    cramped: false,
    fits: true,
  },
  {
    name: "320x740",
    width: 320,
    height: 740,
    fontPx: null,
    resize: true,
    detent: "half",
    cramped: false,
    fits: false,
  },
  {
    name: "320x568-200pct",
    width: 320,
    height: 568,
    fontPx: 32,
    resize: false,
    detent: "full",
    cramped: true,
    fits: false,
  },
] as const;

const LIBRARY = [
  {
    id: "intro-9f3a",
    name: "Cold open",
    kind: "intro",
    version: 1,
    versions: [1],
    clips: [{ audio: "intro.flac", offset_sec: 0, duration_sec: 22 }],
  },
  {
    id: "bed-5c1d",
    name: "Warm bed",
    kind: "other",
    role: "music",
    duck_under_dialogue: true,
    version: 1,
    versions: [1],
    clips: [{ audio: "bed.flac", offset_sec: 0, duration_sec: 90 }],
  },
  {
    id: "read-3e8b",
    name: "Host read",
    kind: "other",
    role: "dialogue",
    version: 1,
    versions: [1],
    clips: [{ audio: "read.flac", offset_sec: 0, duration_sec: 30 }],
  },
  {
    id: "outro-77de",
    version: 2,
    damaged: true,
    problem: "Version 2 has no readable audio: clips/outro.flac is missing.",
    code: "segment_media_invalid",
  },
];

const PREVIEW = {
  dry_run: true,
  timeline_revision: "tl-0123456789abcdef",
  segment_id: "intro-9f3a",
  segment_version: 1,
  at: 0,
  duration_sec: 22,
  timeline_duration_before_sec: 60,
  timeline_duration_after_sec: 82,
  clips_moved: 3,
  clips_added: 1,
  clips_from_segment: 1,
  chapters_moved: [],
  chapter_added: null,
  comments_moved: [],
  pending_edits_moved: 0,
  tracks_added: [],
  tracks: {},
};

const APPLIED = {
  operation: "insert_segment",
  affected_tracks: [],
  clip_count: 1,
  timeline_duration_sec: 82,
  segment_id: "intro-9f3a",
  segment_version: 1,
  at: 0,
  duration_sec: 22,
  tracks: {},
};

const FILLER = Array.from({ length: 10 }, (_, index) => ({
  id: `fill-${index}`,
  name: `Filler ${index + 1}`,
  kind: "intro",
  version: 1,
  versions: [1],
  clips: [{ audio: "intro.flac", offset_sec: 0, duration_sec: 22 }],
}));

type Mocked = { previews: string[]; commands: Record<string, unknown>[] };

async function mockInsert(
  page: Page,
  library: readonly object[] = LIBRARY,
): Promise<Mocked> {
  const mocked: Mocked = { previews: [], commands: [] };
  await page.route(
    (url) => url.pathname === "/api/segments",
    async (route) => {
      if (route.request().method() !== "GET") {
        await route.fallback();
        return;
      }
      await route.fulfill({ json: library });
    },
  );
  await page.route(
    (url) => /^\/api\/segments\/[^/]+\/insert-preview$/.test(url.pathname),
    async (route) => {
      const url = new URL(route.request().url());
      mocked.previews.push(url.search);
      const own = url.searchParams.get("placement") === "own_lane";
      const segmentId = url.pathname.split("/")[3];
      await route.fulfill({
        json: own
          ? {
              ...PREVIEW,
              segment_id: "bed-5c1d",
              clips_moved: 0,
              timeline_duration_after_sec: 60,
              tracks_added: ["trk_bed"],
              placement: "own_lane",
            }
          : segmentId === "read-3e8b"
            ? {
                ...PREVIEW,
                segment_id: "read-3e8b",
                duration_sec: 30,
                timeline_duration_after_sec: 90,
              }
            : PREVIEW,
      });
    },
  );
  await page.route(
    (url) => url.pathname === "/api/document/command",
    async (route) => {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      if (body.type !== "InsertSegment") {
        await route.fallback();
        return;
      }
      mocked.commands.push(body);
      await route.fulfill({
        json: {
          history_head_id: "hist_e2e_insert",
          command: { payload: { result: APPLIED } },
        },
      });
    },
  );
  return mocked;
}

async function expectInsideBody(sheet: Locator, radios: Locator[]) {
  const body = await sheet.locator(".sys-sheet-scroll").boundingBox();
  if (!body) throw new Error("no sheet body box");
  for (const radio of radios) {
    const rect = await radio.locator("xpath=ancestor::label[1]").boundingBox();
    if (!rect) throw new Error("no radio box");
    expect(rect.y).toBeGreaterThanOrEqual(body.y - 1);
    expect(rect.y + rect.height).toBeLessThanOrEqual(body.y + body.height + 1);
  }
}

async function expectPlacementShown(sheet: Locator, fits: boolean) {
  const group = sheet.getByRole("group", {
    name: "What happens to the episode",
  });
  if (fits) {
    await expectInsideBody(sheet, await group.getByRole("radio").all());
    return;
  }
  const body = await sheet.locator(".sys-sheet-scroll").boundingBox();
  const rect = await group.boundingBox();
  if (!body || !rect) throw new Error("no box");
  expect(rect.y).toBeGreaterThanOrEqual(body.y - 1);
  expect(rect.y).toBeLessThan(body.y + body.height);
}

const bodyTop = (sheet: Locator) =>
  sheet.locator(".sys-sheet-scroll").evaluate((el) => el.scrollTop);

async function openCard(
  page: Page,
  theme: Theme,
  size: { width: number; height: number } | null,
) {
  await openProject(page, e2eProjectPath);
  if (size) await page.setViewportSize(size);
  await setTheme(page, theme);
  await openPhoneTimeline(page);
  return openInsert(page);
}

async function openInsert(page: Page) {
  const insert = page
    .getByRole("toolbar", { name: "Edit actions" })
    .getByRole("button", { name: "Insert segment", exact: true });
  await openToolsIfFolded(page, insert);
  const onBar = await insert.waitFor({ state: "visible", timeout: 1500 }).then(
    () => true,
    () => false,
  );
  if (onBar) {
    await insert.tap();
  } else {
    await page
      .getByRole("toolbar", { name: "Edit actions" })
      .getByRole("button", { name: "More", exact: true })
      .tap();
    await page
      .getByRole("menuitem", { name: "Insert segment", exact: true })
      .tap();
  }
  const sheet = page.getByRole("dialog", { name: "Insert segment" });
  await expect(sheet).toBeVisible();
  return sheet;
}

for (const { cell, theme, reducedMotion } of withAppearance(CELLS)) {
  test.describe(`insert segment iphone ${cell.name}`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: true,
      isMobile: true,
      deviceScaleFactor: 1,
    });
    if (cell.resize) test.use({ viewport: { width: 1280, height: 800 } });

    test.beforeEach(async ({ page }) => {
      await page.emulateMedia({
        reducedMotion: reducedMotion ? "reduce" : "no-preference",
      });
    });

    test("the sheet has 44 px controls, never scrolls sideways, previews and inserts with a toast", async ({
      page,
    }) => {
      const mocked = await mockInsert(page);
      const size = cell.resize
        ? { width: cell.width, height: cell.height }
        : null;
      const sheet = await openCard(page, theme, size);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      const option = sheet.getByRole("radio", { name: /Cold open/ });
      await expect(option).toBeVisible();
      await expect(
        sheet.getByRole("radio", { name: /outro-77de/ }),
      ).toBeDisabled();
      await expect(
        sheet.getByRole("button", { name: "Insert" }),
      ).toBeDisabled();
      await option.check({ force: true });
      await expect(sheet.getByText("Adds 0:22 at 0:00.")).toBeVisible();
      await expect(
        sheet.getByRole("combobox", { name: "Position" }),
      ).toHaveValue("start");
      await expectTouchTargets(sheet);
      const row = await option
        .locator("xpath=ancestor::label[1]")
        .boundingBox();
      expect(row?.height ?? 0).toBeGreaterThanOrEqual(43);
      await expectNoHorizontalScroll(page);
      expect(mocked.previews.at(-1)).toContain("at=start");
      await sheet.getByRole("button", { name: "Insert" }).tap();
      await expect(sheet).toHaveCount(0);
      await expectFeedback(page, "Inserted Cold open: 0:22 at 0:00");
      expect(mocked.commands).toHaveLength(1);
      expect(mocked.commands[0]).toMatchObject({
        type: "InsertSegment",
        payload: {
          segment_id: "intro-9f3a",
          at: "start",
          version: 1,
          expected_revision: PREVIEW.timeline_revision,
        },
      });
      expect(mocked.commands[0]?.payload).not.toHaveProperty("placement");
    });

    test("a music segment can play over the episode, with 44 px choice rows", async ({
      page,
    }) => {
      const mocked = await mockInsert(page);
      const size = cell.resize
        ? { width: cell.width, height: cell.height }
        : null;
      const sheet = await openCard(page, theme, size);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      await sheet
        .getByRole("radio", { name: /Warm bed/ })
        .check({ force: true });
      const rest = sheet.getByRole("radio", { name: /Move the rest later/ });
      const over = sheet.getByRole("radio", { name: /Play over the episode/ });
      await expect(over).toBeChecked();
      await expectPlacementShown(sheet, cell.fits);
      await expect(rest).not.toBeChecked();
      await expect(
        sheet.getByText("Adds 0:22 at 0:00 on a new track."),
      ).toBeVisible();
      await expect(
        sheet.getByText("Nothing already in the episode moves."),
      ).toBeVisible();
      expect(mocked.previews.at(-1)).toContain("placement=own_lane");
      for (const radio of [rest, over]) {
        const box = await radio
          .locator("xpath=ancestor::label[1]")
          .boundingBox();
        expect(box?.height ?? 0).toBeGreaterThanOrEqual(43);
      }
      await expectTouchTargets(sheet);
      await expectNoHorizontalScroll(page);
      await sheet.getByRole("button", { name: "Insert" }).tap();
      await expect(sheet).toHaveCount(0);
      expect(mocked.commands).toHaveLength(1);
      expect(mocked.commands[0]).toMatchObject({
        type: "InsertSegment",
        payload: {
          segment_id: "bed-5c1d",
          version: 1,
          expected_revision: PREVIEW.timeline_revision,
          placement: "own_lane",
        },
      });
    });

    test("a dialogue segment disables own lane and shows why above the fold", async ({
      page,
    }) => {
      await mockInsert(page);
      const size = cell.resize
        ? { width: cell.width, height: cell.height }
        : null;
      const sheet = await openCard(page, theme, size);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      const readRadio = sheet.getByRole("radio", { name: /Host read/ });
      await readRadio.locator("xpath=ancestor::label[1]").tap();
      await expect(readRadio).toBeChecked();
      const rest = sheet.getByRole("radio", { name: /Move the rest later/ });
      const over = sheet.getByRole("radio", { name: /Play over the episode/ });
      await expect(rest).toBeChecked();
      await expect(over).toBeDisabled();
      const hint = sheet.getByText(
        "Dialogue segments always move later content. They cannot have their own lane.",
      );
      await expect(hint).toBeVisible();
      const hintId = await hint.getAttribute("id");
      expect(hintId).toBeTruthy();
      await expect(over).toHaveAttribute("aria-describedby", hintId as string);
      if (cell.fits) {
        const body = await sheet.locator(".sys-sheet-scroll").boundingBox();
        const rect = await hint.boundingBox();
        if (!body || !rect) throw new Error("no hint or sheet body box");
        expect(rect.y).toBeGreaterThanOrEqual(body.y - 1);
        expect(rect.y + rect.height).toBeLessThanOrEqual(
          body.y + body.height + 1,
        );
        await expect(hint).toBeInViewport({ ratio: 1 });
      }
      await expectTouchTargets(sheet);
      await expectNoHorizontalScroll(page);
    });

    test("the first tap in a long list shows the placement choice, later taps and arrow keys keep the scroll", async ({
      page,
    }) => {
      await mockInsert(page, [...FILLER, ...LIBRARY]);
      const size = cell.resize
        ? { width: cell.width, height: cell.height }
        : null;
      const sheet = await openCard(page, theme, size);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      const rows = sheet.getByRole("radio", { name: /Filler/ });
      await rows.first().locator("xpath=ancestor::label[1]").tap();
      await expect(rows.first()).toBeChecked();
      const placement = sheet.getByRole("group", {
        name: "What happens to the episode",
      });
      await expect(placement).toBeVisible();
      await expect.poll(() => bodyTop(sheet)).toBeGreaterThan(0);
      await expectPlacementShown(sheet, cell.fits);
      if (cell.cramped) return;
      const last = rows.nth(FILLER.length - 1);
      const before = rows.nth(FILLER.length - 2);
      await before
        .locator("xpath=ancestor::label[1]")
        .evaluate((el) => el.scrollIntoView({ block: "start" }));
      const settled = await bodyTop(sheet);
      const target = await last
        .locator("xpath=ancestor::label[1]")
        .boundingBox();
      if (!target) throw new Error("no row box");
      await page.touchscreen.tap(
        target.x + target.width / 2,
        target.y + target.height / 2,
      );
      await expect(last).toBeChecked();
      expect(await bodyTop(sheet)).toBe(settled);
      await last.focus();
      expect(await bodyTop(sheet)).toBe(settled);
      await page.keyboard.press("ArrowUp");
      await expect(before).toBeChecked();
      expect(await bodyTop(sheet)).toBe(settled);
      await page.keyboard.press("ArrowDown");
      await expect(last).toBeChecked();
      expect(await bodyTop(sheet)).toBe(settled);
    });

    test("keeps Cancel and Insert pinned, and Expand and Collapse resize the sheet", async ({
      page,
    }) => {
      await mockInsert(page);
      const size = cell.resize
        ? { width: cell.width, height: cell.height }
        : null;
      const sheet = await openCard(page, theme, size);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      await expect(sheet).toHaveClass(
        new RegExp(`bottom-sheet--${cell.detent}`),
      );
      const names = ["Cancel", "Insert"] as const;
      const scroll = sheet.locator(".sys-sheet-scroll");
      if (!cell.cramped)
        expect(await scroll.evaluate((el) => el.scrollTop)).toBe(0);
      expect(
        await scroll.evaluate((el) => el.clientHeight),
      ).toBeGreaterThanOrEqual(64);
      if (cell.cramped) await expectActionsInBody(sheet, names);
      else await expectActionsPinned(sheet, names);
      await expectResizes(sheet, names, cell.cramped ? "body" : "footer");
      await expectNoHorizontalScroll(page);
    });

    test("Cancel closes the sheet and every open starts at the default height", async ({
      page,
    }) => {
      await mockInsert(page);
      const size = cell.resize
        ? { width: cell.width, height: cell.height }
        : null;
      const sheet = await openCard(page, theme, size);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      await sheet.getByRole("button", { name: "Cancel", exact: true }).tap();
      await expect(sheet).toHaveCount(0);
      const again = await openInsert(page);
      await expect(again).toHaveClass(
        new RegExp(`bottom-sheet--${cell.detent}`),
      );
      if (cell.cramped) {
        await expectFullWithoutResizeButtons(again);
      } else {
        await again
          .getByRole("button", {
            name:
              cell.detent === "half"
                ? "Expand to full height"
                : "Collapse to strip",
            exact: true,
          })
          .tap();
        await expect(again).not.toHaveClass(
          new RegExp(`bottom-sheet--${cell.detent}`),
        );
      }
      await again.getByRole("button", { name: "Close", exact: true }).tap();
      await expect(again).toHaveCount(0);
      const third = await openInsert(page);
      await expect(third).toHaveClass(
        new RegExp(`bottom-sheet--${cell.detent}`),
      );
    });
  });
}
