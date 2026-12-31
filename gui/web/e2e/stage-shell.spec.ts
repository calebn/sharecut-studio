import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  type BrowserContext,
  expect,
  type Locator,
  type Page,
} from "@playwright/test";
import type { FeedEdit, FeedView, Served } from "../src/types/feedView";
import type { ProjectView } from "../src/types/project";
import { expectPageAxeClean, expectSurfaceAxeClean } from "./axe";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { cutsSavedText } from "./cutsSavedText";
import { postDocumentCommand, postHistoryMove } from "./documentCommand";
import { assertDisposableE2eProject, e2eProjectPath } from "./env";
import { fontsReady } from "./fontsReady";
import { createEpisodeFromHome, openHome } from "./home";
import { test } from "./isolatedProject";
import { liveLog, recordLiveLog, timedLiveLog } from "./liveLog";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { expectFitsViewport } from "./overlayReachability";
import { openPhoneMix } from "./phoneMix";
import { openPhoneTimeline } from "./phoneTimeline";
import { expectPausedClockToHold, expectPlaybackProgress } from "./playback";
import { readyPodcastListing } from "./podcastListingFixture";
import { setRootFontSize } from "./rootFontSize";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import {
  silenceWav,
  switchE2eProject,
  withShareableProject,
} from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import {
  altClickSplit,
  closeViewPopover,
  deliverPage,
  deliverRow,
  expandPlayer,
  goToStage,
  isPhoneShell,
  openDeliverOutput,
  openProjectDialog,
  openProjectMenu,
  openProject as openStageProject,
  openViewPopover,
  phone,
  reloadProject,
  type Stage,
  setAudition,
  showReadiness,
  stageTab,
  waitForLanding,
} from "./stageNav";
import { setTheme, withAppearance } from "./theme";
import { parseTimecodeSec } from "./timecode";
import { openScript } from "./transcriptEdit";
import { withBrowserPages, withTwoBrowserPages } from "./twoBrowserPages";

const diagnosticTest = test.extend<{}, { privateDiagnostic: void }>({
  trace: "off",
  screenshot: "off",
  video: "off",
  privateDiagnostic: [
    async ({ browserName }, runFixture) => {
      if (!browserName)
        throw new Error("Diagnostic browser configuration missing");
      const previous = process.env.PLAYWRIGHT_NO_COPY_PROMPT;
      process.env.PLAYWRIGHT_NO_COPY_PROMPT = "1";
      try {
        await runFixture();
      } finally {
        if (previous === undefined)
          delete process.env.PLAYWRIGHT_NO_COPY_PROMPT;
        else process.env.PLAYWRIGHT_NO_COPY_PROMPT = previous;
      }
    },
    { scope: "worker", auto: true },
  ],
});

const STAGES: readonly Stage[] = [
  "record",
  "prepare",
  "edit",
  "review",
  "deliver",
];

const player = (page: Page) => page.getByRole("group", { name: "Player" });

async function openProject(page: Page): Promise<void> {
  await openStageProject(page, e2eProjectPath);
}

test.describe("Script overview on a touch screen", () => {
  test.use({ hasTouch: true, viewport: { width: 1280, height: 800 } });

  test("the 32px overview seeks from its 44px touch target", async ({
    page,
  }) => {
    await openProject(page);
    await page.keyboard.press("Shift+T");

    const overview = page
      .locator(".edit-overview")
      .getByRole("slider", { name: "Episode overview" });
    await expect(overview).toBeVisible();
    const target = await overview.boundingBox();
    const face = await overview.locator(".sys-overview-face").boundingBox();
    expect(target).not.toBeNull();
    expect(face).not.toBeNull();
    expect(face!.height).toBe(32);
    expect(target!.height).toBeGreaterThanOrEqual(44);
    expect(face!.y - target!.y).toBeGreaterThan(2);

    const end = Number(await overview.getAttribute("aria-valuemax"));
    expect(end).toBeGreaterThan(0);
    await expect(overview).toHaveAttribute("aria-valuenow", "0");
    await page.touchscreen.tap(target!.x + target!.width / 2, target!.y + 2);
    await expect
      .poll(async () => Number(await overview.getAttribute("aria-valuenow")))
      .toBeCloseTo(end / 2, 0);
  });
});

/** Playback needs a rendered mix; the fixture ships none. */
async function renderPreview(page: Page, projectPath: string): Promise<void> {
  const started = await page.request.post("/api/pipeline/render-preview", {
    data: { path: projectPath },
  });
  expect(started.ok(), await started.text()).toBeTruthy();
  const jobId = ((await started.json()) as { job: { id: string } }).job.id;
  await expect
    .poll(
      async () => {
        const status = await page.request.get("/api/pipeline/status");
        const body = (await status.json()) as {
          jobs?: { id: string; status: string }[];
          job?: { id: string; status: string };
        };
        const jobs = body.jobs ?? (body.job ? [body.job] : []);
        return jobs.find((job) => job.id === jobId)?.status;
      },
      { timeout: 60_000 },
    )
    .toBe("ok");
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  const width = page.viewportSize()?.width ?? 0;
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(width);
}

test.describe("Stage shell on desktop", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  for (const moveFocus of [false, true]) {
    const outcome = moveFocus ? "respects a new focus target" : "focuses Find";
    test(`slow Script hydration ${outcome}`, async ({ page }) => {
      const detail = (url: URL) =>
        url.pathname === "/api/document/state" &&
        url.searchParams.get("phase") === "detail";
      let releaseWords: () => void = () => undefined;
      const wordsReady = new Promise<void>((resolve) => {
        releaseWords = resolve;
      });
      await page.route(detail, async (route) => {
        await wordsReady;
        await route.continue();
      });
      try {
        await page.clock.install();
        await openProject(page);
        const pane = page.locator(".edit-script");
        const find = pane.getByRole("button", { name: "Find in transcript" });
        const loading = pane.locator(".sys-skeleton");
        await expect(loading).toBeVisible();
        const popover = await openViewPopover(page);
        await popover
          .getByRole("button", { name: "Prosody", exact: true })
          .focus();
        await page.keyboard.press("Shift+T");
        await expect(popover).toHaveCount(0);
        await expect(pane).toBeFocused();
        await expect(find).toHaveCount(0);

        const editTab = stageTab(page, "edit");
        if (moveFocus) await editTab.focus();
        await page.clock.fastForward(5_100);
        releaseWords();
        await expect(find).toBeVisible();
        await expect(moveFocus ? editTab : find).toBeFocused();
      } finally {
        releaseWords();
      }
    });
  }

  for (const actor of ["Script focus", "frame folding"] as const) {
    test(`dismisses View when ${actor} hides its eye`, async ({ page }) => {
      await openProject(page);
      const timeline = page.locator(".edit-timeline-main");
      const retained = await timeline.elementHandle();
      const popover = await openViewPopover(page);
      await popover
        .getByRole("button", { name: "Prosody", exact: true })
        .focus();
      const eye = page.getByRole("button", {
        name: "View options",
        exact: true,
      });
      if (actor === "Script focus") {
        await page.keyboard.press("Shift+T");
        await expect(page.locator(".edit-timeline-col")).toBeHidden();
        await expect(
          page.getByRole("button", { name: "Find in transcript", exact: true }),
        ).toBeFocused();
      } else {
        await page.setViewportSize({ width: 1280, height: 220 });
        await expect(page.locator("html")).toHaveAttribute(
          "data-frame-short",
          "",
        );
        await expect(
          page.getByRole("button", { name: "Tools", exact: true }),
        ).toBeFocused();
      }
      await expect(eye).toBeHidden();
      await expect(popover).toHaveCount(0);
      expect(await retained?.evaluate((el) => el.isConnected)).toBe(true);
      if (actor === "Script focus") await page.keyboard.press("Shift+T");
      else await page.setViewportSize({ width: 1280, height: 800 });
      await expect(eye).toBeVisible();
      await expect(eye).toHaveAttribute("aria-expanded", "false");
      await expect(
        page.getByRole("dialog", { name: "View options" }),
      ).toHaveCount(0);
      await eye.click();
      await expect(
        page.getByRole("dialog", { name: "View options" }),
      ).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(eye).toBeFocused();
    });
  }

  test("keeps the Tools corner independent when folding and Script focus overlap", async ({
    page,
  }) => {
    await openProject(page);
    const popover = await openViewPopover(page);
    await popover.getByRole("button", { name: "Prosody", exact: true }).focus();
    await page.keyboard.press("Shift+T");
    await expect(popover).toHaveCount(0);
    await page.setViewportSize({ width: 1280, height: 220 });
    const tools = page.getByRole("button", { name: "Tools", exact: true });
    await expect(tools).toBeVisible();
    await tools.click();
    const sheet = page.getByRole("dialog", { name: "Tools", exact: true });
    await expect(sheet).toBeVisible();
    const eye = sheet.getByRole("button", {
      name: "View options",
      exact: true,
    });
    await eye.click();
    await expect(
      page.getByRole("dialog", { name: "View options" }),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(
      page.getByRole("dialog", { name: "View options" }),
    ).toHaveCount(0);
    await expect(sheet).toBeVisible();
    await expect(eye).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(sheet).toHaveCount(0);
    await expect(tools).toBeFocused();
  });

  test("hides the Player's Comment when a desktop frame folds", async ({
    page,
  }) => {
    await openProject(page);
    await expect(
      player(page).getByRole("button", { name: "Comment" }),
    ).toBeVisible();
    await page.setViewportSize({ width: 1280, height: 220 });
    await expect(page.locator("html")).toHaveAttribute("data-frame-short", "");
    await expect(
      player(page).getByRole("button", { name: "Play", exact: true }),
    ).toBeVisible();
    await expect(
      player(page).getByRole("button", { name: "Comment" }),
    ).toBeHidden();
  });

  test("opens a project into Edit and is axe-clean", async ({ page }) => {
    await openProject(page);
    await expect(page.getByRole("heading", { level: 1 })).toContainText(
      /aligned dialogue/i,
    );
    await expect(
      page.getByRole("tablist", { name: "Stages" }).getByRole("tab"),
    ).toHaveCount(5);
    await expect(
      page.getByRole("group", { name: "Timeline view" }),
    ).toBeVisible();
    await expect(player(page)).toBeVisible();
    await expectPageAxeClean(page);
  });

  test("switches stages from the Stage bar and the keys", async ({ page }) => {
    await openProject(page);
    for (const stage of STAGES) {
      await goToStage(page, stage);
      if (stage === "record") {
        await expect(player(page)).toBeHidden();
      } else {
        await expect(player(page)).toBeVisible();
      }
    }
    await page.keyboard.press("ControlOrMeta+4");
    await expect(page.getByRole("main", { name: "Review" })).toBeVisible();
    await page.keyboard.press("ControlOrMeta+3");
    await expect(page.getByRole("main", { name: "Edit" })).toBeVisible();
  });

  test("announces a stage shortcut after a StageBar padding click without duplicating tab announcements", async ({
    page,
  }) => {
    await openProject(page);
    const edit = stageTab(page, "edit");
    const review = stageTab(page, "review");
    const tablist = page.getByRole("tablist", { name: "Stages" });
    const live = page.locator(
      '[role="status"][aria-live="polite"][aria-atomic="true"]',
    );

    const padding = await tablist.evaluate((element) => {
      const box = element.getBoundingClientRect();
      const y = box.y + box.height / 2;
      for (let x = box.x + 1; x < box.right; x += 1) {
        if (document.elementFromPoint(x, y) === element) return { x, y };
      }
      throw new Error("Expected an empty part of the StageBar");
    });
    await page.mouse.click(padding.x, padding.y);
    await expect(edit).toBeFocused();

    await page.keyboard.press("ControlOrMeta+4");
    await expect(review).toHaveAttribute("aria-selected", "true");
    await expect(live).toHaveText("Review stage");
    await expect(page.locator("#stage-body")).toBeFocused();

    // Chromium focuses a directly clicked tab. Safari can keep focus elsewhere,
    // so the live-region check below is the cross-browser assertion.
    await edit.click();
    await expect(edit).toHaveAttribute("aria-selected", "true");
    await expect(live).toHaveText("Review stage");
  });

  test("saves a chapter added in Deliver to the project", async ({
    page,
    isolatedProject,
  }) => {
    const chapterCount = async () => {
      const response = await page.request.get(
        `/api/project?path=${encodeURIComponent(isolatedProject)}&phase=full`,
      );
      expect(response.ok()).toBe(true);
      return ((await response.json()) as ProjectView).chapters.length;
    };
    const before = await chapterCount();
    await recordLiveLog(page);
    await openStageProject(page, isolatedProject);
    await goToStage(page, "deliver");
    await openDeliverOutput(page, "Chapters");
    await page.getByRole("button", { name: "Add at playhead" }).click();
    await page.waitForFunction(() => {
      const log = (
        window as unknown as { __timedLiveLog: { text: string; at: number }[] }
      ).__timedLiveLog;
      const confirmation = log.find(
        (entry) => entry.text === "Added Chapter 1 at 0:00",
      );
      return confirmation && performance.now() - confirmation.at >= 3500;
    });
    const events = await timedLiveLog(page);
    const confirmation = events.find(
      (entry) => entry.text === "Added Chapter 1 at 0:00",
    );
    expect(confirmation).toBeDefined();
    const relevant = events.filter(
      (entry) =>
        entry.at >= confirmation!.at && entry.at < confirmation!.at + 3500,
    );
    expect(
      relevant.filter((entry) =>
        /^Needs attention\. \d+ pending$/.test(entry.text),
      ),
    ).toEqual([]);
    await expect.poll(chapterCount).toBe(before + 1);
    await page.getByRole("button", { name: /^Remove Chapter/ }).click();
    await expect.poll(chapterCount).toBe(before);
  });

  test("Deliver reports saved ripple cuts after a phone-width reload and Undo", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const editsSaved = deliverPage(page)
        .getByRole("listitem")
        .filter({ hasText: "Edits saved" });
      const removedSeconds = async () => {
        const response = await page.request.get(
          `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
        );
        expect(response.ok()).toBe(true);
        return ((await response.json()) as ProjectView).edit_impact
          .total_removed_sec;
      };

      await openStageProject(page, projectPath, { stage: "deliver" });
      await showReadiness(page);
      await expect(
        editsSaved.getByText("No cuts yet", { exact: true }),
      ).toBeVisible();
      expect(await removedSeconds()).toBe(0);
      await page.request.post("/api/transcript/refine/waive", {
        data: { path: projectPath, reason: "e2e Deliver edit impact" },
      });
      await postDocumentCommand(
        page,
        "e2e-deliver-impact",
        "CutRange",
        { start: 5, end: 15, mode: "ripple" },
        projectPath,
      );
      expect(await removedSeconds()).toBeCloseTo(10);

      await page.setViewportSize({ width: 390, height: 844 });
      await reloadProject(page);
      await goToStage(page, "deliver");
      await showReadiness(page);
      await expect(
        editsSaved.getByText("10 s shorter", { exact: true }),
      ).toBeVisible();

      await postHistoryMove(
        page,
        "e2e-deliver-impact",
        "UndoHistory",
        projectPath,
      );
      expect(await removedSeconds()).toBe(0);
      await reloadProject(page);
      await goToStage(page, "deliver");
      await showReadiness(page);
      await expect(
        editsSaved.getByText("No cuts yet", { exact: true }),
      ).toBeVisible();
    });
  });

  test("keeps the timeline zoom across a stage round trip", async ({
    page,
  }) => {
    await openProject(page);
    const popover = await openViewPopover(page);
    await expect(popover).toBeVisible();
    await closeViewPopover(page, popover);
    await page.getByRole("button", { name: /^Zoom in/ }).click();
    const ruler = page.getByRole("slider", { name: /ime/ }).first();
    const before = await ruler.getAttribute("aria-valuemax");
    await goToStage(page, "review");
    await goToStage(page, "edit");
    await expect(ruler).toHaveAttribute("aria-valuemax", before ?? "");
  });

  test("plays and pauses from the Player and picks what it plays", async ({
    page,
    isolatedProject,
  }) => {
    await renderPreview(page, isolatedProject);
    await openStageProject(page, isolatedProject);
    const play = player(page).getByRole("button", { name: /^(Play|Pause)$/ });
    await play.click();
    await expect(play).toHaveAttribute("aria-label", /Pause/);
    await play.click();
    await expect(play).toHaveAttribute("aria-label", /Play/);
    await setAudition(page, "raw");
    await setAudition(page, "mix");
  });

  test("shows Solo in the Player on every stage and clears it from there", async ({
    page,
  }) => {
    await openProject(page);
    await goToStage(page, "edit");
    const soloButton = page
      .locator(".track-headers")
      .getByRole("button", { name: /^Solo / })
      .first();
    const soloName = (await soloButton.getAttribute("aria-label")) ?? "";
    expect(soloName).toMatch(/^Solo .+/);
    const soloToggle = page
      .locator(".track-headers")
      .getByRole("button", { name: soloName, exact: true });
    await page.locator(".track-headers .sys-track").first().hover();
    await soloToggle.click();
    await expect(soloToggle).toHaveAttribute("aria-pressed", "true");
    const pill = player(page).locator(".sys-player-solo");
    await expect(pill).toHaveCount(1);
    await expect(pill).toHaveAttribute("data-tip", /^Solo .+\. Other tracks/);
    await goToStage(page, "review");
    await expect(pill).toHaveCount(1);
    await expectPageAxeClean(page);
    await goToStage(page, "deliver");
    await expect(pill).toHaveCount(1);
    const undo = page
      .locator(".sys-header-history")
      .getByRole("button", { name: /^Undo/ });
    const undoWasDisabled = await undo.isDisabled();
    await player(page).getByRole("button", { name: "Clear solo" }).click();
    await expect(pill).toHaveCount(0);
    await expect(
      player(page).getByRole("button", { name: /^(Play|Pause)$/ }),
    ).toBeFocused();
    await expect(
      page
        .locator('.sr-only[role="status"]')
        .filter({ hasText: "Solo off" })
        .first(),
    ).toHaveText(/Solo off/);
    if (undoWasDisabled) {
      await expect(undo).toBeDisabled();
    } else {
      await expect(undo).toBeEnabled();
    }
    await goToStage(page, "edit");
    await expect(
      page.getByRole("button", { name: "Solo on · Clear solo" }),
    ).toHaveCount(0);
    await expect(soloToggle).toHaveAttribute("aria-pressed", "false");
  });

  test("adds a comment from the Player and sees it in Review", async ({
    page,
    isolatedProject,
  }) => {
    await openStageProject(page, isolatedProject);
    const reviewTab = page
      .getByRole("tablist", { name: "Stages" })
      .getByRole("tab", { name: /Review/ });
    const waiting = async () =>
      Number(
        /Review\s*(\d+)/.exec((await reviewTab.textContent()) ?? "")?.[1] ?? 0,
      );
    await goToStage(page, "review");
    await player(page).getByRole("button", { name: "Comment" }).click();
    const review = page.getByRole("main", { name: "Review" });
    await expect(review).toBeVisible();
    const compose = page.locator(".rv-compose");
    await compose
      .getByRole("textbox", { name: "Comment", exact: true })
      .fill("Stage shell comment");
    await compose.getByRole("button", { name: "Post", exact: true }).click();
    await expect(review.getByText("Stage shell comment").first()).toBeVisible();
    // The posted comment waits for review, so the tab badge counts it.
    await expect.poll(waiting).toBeGreaterThan(0);
  });

  test("Comment from the Player on Edit keeps Edit and focuses the comment field", async ({
    page,
  }) => {
    await openProject(page);
    await expect(
      page.getByRole("tablist", { name: "Stages" }).getByRole("tab", {
        name: /Edit/,
      }),
    ).toHaveAttribute("aria-selected", "true");
    await player(page).getByRole("button", { name: "Comment" }).click();
    const field = page.getByRole("textbox", { name: "Comment", exact: true });
    await expect(field).toBeVisible();
    await expect(field).toBeFocused();
    await expect(
      page.getByRole("tablist", { name: "Stages" }).getByRole("tab", {
        name: /Edit/,
      }),
    ).toHaveAttribute("aria-selected", "true");
    await expect(page.getByRole("main", { name: "Review" })).toHaveCount(0);
  });

  test("opens the Record stage from where it lives, and Export is on Deliver while Bounce is not", async ({
    page,
  }) => {
    await openProject(page);
    await goToStage(page, "deliver");
    await expect(
      deliverPage(page).getByRole("button", { name: "Export", exact: true }),
    ).toBeVisible();
    await expect(
      deliverPage(page).getByRole("button", { name: "Bounce", exact: true }),
    ).toHaveCount(0);
    await openProjectDialog(page, "record");
    await expect(stageTab(page, "record")).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  test("the Project menu goes Home and carries Appearance", async ({
    page,
  }) => {
    await openProject(page);
    const menu = await openProjectMenu(page);
    await expect(
      menu.getByRole("menuitemradio", { name: "Dark" }),
    ).toBeVisible();
    await menu.getByRole("menuitem", { name: "All projects" }).click();
    await expect(page).not.toHaveURL(/project=/);
  });

  test("Skip to player is Tab stop 1, focuses Playback controls for Space and Tab, stays axe-clean, and hides on Record", async ({
    page,
    isolatedProject,
  }) => {
    await renderPreview(page, isolatedProject);
    await page.goto(`/?project=${encodeURIComponent(isolatedProject)}`);
    await waitForLanding(page);
    const playback = page.getByRole("region", { name: "Playback controls" });
    await expect(playback).toBeVisible();

    await page.keyboard.press("Tab");
    const skipLink = page.getByRole("link", { name: "Skip to player" });
    await expect(skipLink).toBeFocused();
    await expect(skipLink).toBeVisible();

    const box = await skipLink.boundingBox();
    expect(box).not.toBeNull();
    expect(box!.width).toBeGreaterThan(10);
    expect(box!.height).toBeGreaterThan(10);
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.y).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(1280);
    expect(box!.y + box!.height).toBeLessThanOrEqual(800);

    await setTheme(page, "light");
    await expect(skipLink).toBeFocused();
    await expectPageAxeClean(page);
    await expectSurfaceAxeClean(page, ".stage-skip-link");

    await setTheme(page, "dark");
    await expect(skipLink).toBeFocused();
    await expectPageAxeClean(page);
    await expectSurfaceAxeClean(page, ".stage-skip-link");

    await page.keyboard.press("Enter");
    const stagePlayer = page.locator("#stage-player");
    await expect(stagePlayer).toBeFocused();
    expect(await page.evaluate(() => window.location.hash)).toBe("");

    const play = player(page).getByRole("button", { name: /^(Play|Pause)$/ });
    await expect(play).toHaveAttribute("aria-label", /Play/);
    await page.keyboard.press("Space");
    await expect(play).toHaveAttribute("aria-label", /Pause/);
    await page.keyboard.press("Space");
    await expect(play).toHaveAttribute("aria-label", /Play/);

    await page.keyboard.press("Tab");
    expect(
      await page.evaluate(() => {
        const active = document.activeElement;
        return (
          active !== null &&
          active.id !== "stage-player" &&
          active.closest(".stage-frame-player") !== null
        );
      }),
    ).toBe(true);

    await goToStage(page, "record");
    await expect(
      page.getByRole("link", { name: "Skip to player" }),
    ).toHaveCount(0);
  });

  test("pressing / or ? on desktop Edit opens Commands and shortcuts, and typing / searches without closing it", async ({
    page,
  }) => {
    await openProject(page);
    await goToStage(page, "edit");
    const palette = page.getByRole("dialog", {
      name: "Commands and shortcuts",
    });
    const search = palette.getByRole("combobox", { name: "Search commands" });

    await page.keyboard.press("/");
    await expect(palette).toBeVisible();
    await expect(search).toBeFocused();

    await page.keyboard.type("/");
    await expect(palette).toBeVisible();
    await expect(search).toHaveValue("/");

    await page.keyboard.press("Escape");
    await expect(palette).toBeHidden();

    await page.keyboard.press("?");
    await expect(palette).toBeVisible();
    await expect(search).toBeFocused();

    await page.keyboard.press("Escape");
    await expect(palette).toBeHidden();
  });
});

for (const width of [1024, 1440]) {
  test.describe(`Alt-click Split at ${width}`, () => {
    test.use({ viewport: { width, height: 900 } });

    // The cut stays in the project, so it runs on a copy: a cut left in the
    // shared fixture shows up as joins and short clips in every later spec.
    let projectPath: string;
    let workspaceDir: string;

    test.beforeEach(async () => {
      const fixture = createRelocatedE2eProject("sharecut-e2e-alt-split-");
      projectPath = fixture.projectPath;
      workspaceDir = fixture.workspaceDir;
      await switchE2eProject(projectPath);
    });

    test.afterEach(async () => {
      await switchE2eProject(e2eProjectPath);
      if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
    });

    const clipCounter = (page: Page) => async () => {
      const res = await page.request.get(
        `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
      );
      const body = (await res.json()) as {
        clips: { tracks: Record<string, unknown[]> };
      };
      return Object.values(body.clips.tracks).reduce(
        (sum, clips) => sum + clips.length,
        0,
      );
    };

    test("a plain click on a clip selects it and never splits", async ({
      page,
    }) => {
      await openStageProject(page, projectPath);
      const clipCount = clipCounter(page);
      const before = await clipCount();
      const clip = page.locator(".clip-hit").first();
      await clip.click();
      await expect(clip).toHaveAttribute("aria-pressed", "true");
      await expect(page.locator(".split-guide")).toHaveCount(0);
      await expect(page.getByRole("dialog", { name: /^Cut at/ })).toHaveCount(
        0,
      );
      expect(await clipCount()).toBe(before);
    });

    test("holding Alt over the lanes shows the split guide, and releasing Alt takes it away", async ({
      page,
    }) => {
      await openStageProject(page, projectPath);
      const clip = page.locator(".clip-hit").first();
      await clip.hover();
      await expect(page.locator(".split-guide")).toHaveCount(0);
      await page.keyboard.down("Alt");
      const guide = page.locator(".split-guide").first();
      await expect(guide).toBeVisible();
      const box = (await clip.boundingBox())!;
      const guideBox = (await guide.boundingBox())!;
      expect(guideBox.x).toBeGreaterThanOrEqual(box.x - 2);
      expect(guideBox.x).toBeLessThanOrEqual(box.x + box.width + 2);
      await page.keyboard.up("Alt");
      await expect(page.locator(".split-guide")).toHaveCount(0);
    });

    test("an Alt drag across the lanes never splits at the release point", async ({
      page,
    }) => {
      await openStageProject(page, projectPath);
      const clipCount = clipCounter(page);
      const before = await clipCount();
      const box = (await page.locator(".clip-hit").first().boundingBox())!;
      const y = box.y + box.height / 2;
      await page.keyboard.down("Alt");
      await page.mouse.move(box.x + 20, y);
      await page.mouse.down();
      await page.mouse.move(box.x + 120, y, { steps: 6 });
      await page.mouse.up();
      await page.keyboard.up("Alt");
      await expect(page.getByRole("dialog", { name: /^Cut at/ })).toHaveCount(
        0,
      );
      expect(await clipCount()).toBe(before);
    });

    test("the split guide stays visible under forced colors", async ({
      page,
    }) => {
      await page.emulateMedia({ forcedColors: "active" });
      await openStageProject(page, projectPath);
      await page.locator(".clip-hit").first().hover();
      await page.keyboard.down("Alt");
      const guide = page.locator(".split-guide").first();
      await expect(guide).toBeVisible();
      const paint = await guide.evaluate((el) => {
        const style = getComputedStyle(el);
        return {
          width: Number.parseFloat(style.borderLeftWidth),
          color: style.borderLeftColor,
        };
      });
      const canvas = await page.evaluate(() => {
        const probe = document.createElement("div");
        probe.style.backgroundColor = "Canvas";
        document.body.append(probe);
        const color = getComputedStyle(probe).backgroundColor;
        probe.remove();
        return color;
      });
      expect(paint.width).toBeGreaterThan(0);
      expect(paint.color).not.toBe(canvas);
      await page.keyboard.up("Alt");
    });

    test("takes a real Alt-click on a clip and adds a clip", async ({
      page,
    }) => {
      await openStageProject(page, projectPath);
      const clipCount = clipCounter(page);
      const before = await clipCount();
      const clip = page.locator(".clip-hit").first();
      await altClickSplit(page, clip);
      await expect.poll(clipCount).toBeGreaterThan(before);
      await expect(page.locator(".clip-hit").first()).toHaveAttribute(
        "aria-pressed",
        "false",
      );
    });
  });
}

test.describe("Stage shell on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("edited podcast title actions stay reachable by touch and keyboard at enlarged text", async ({
    page,
    isolatedProject,
    baseURL,
  }) => {
    const origin = new URL(baseURL!).origin;
    const ready = readyPodcastListing;
    let served: Served = { view: ready, itemXml: "" };
    const edits: string[] = [];
    let unexpectedFeedRequests = 0;
    await page.route("**/*", async (route) => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === "/api/feed" && route.request().method() === "GET") {
        return route.fulfill({ json: served });
      }
      if (
        url.pathname === "/api/feed/grounded-copy" &&
        route.request().method() === "GET"
      ) {
        return route.fulfill({
          json: {
            show_notes: [],
            clip_copy: [],
            link_callouts_detected: [],
            approved_clips: [],
            notes_pinned: false,
            intro_pinned: false,
          },
        });
      }
      if (
        url.pathname === "/api/feed/edit" &&
        route.request().method() === "POST"
      ) {
        const { edit } = route.request().postDataJSON() as { edit: FeedEdit };
        expect(edit.key).toBe("item.title");
        edits.push(edit.op);
        served = {
          ...served,
          view: {
            ...served.view,
            item: {
              ...served.view.item,
              "item.title":
                edit.op === "set"
                  ? {
                      value: edit.value,
                      source: { kind: "pinned", by: "person", drifted: false },
                    }
                  : ready.item["item.title"],
            },
            file: "stale",
          },
        };
        return route.fulfill({ json: served });
      }
      if (url.pathname.startsWith("/api/feed")) {
        unexpectedFeedRequests += 1;
        return route.abort();
      }
      return route.continue();
    });

    await openStageProject(page, isolatedProject, { stage: "deliver" });
    await openDeliverOutput(page, "Show notes and feed");
    const listing = page.getByRole("article", {
      name: "How it will look in a podcast app",
    });
    const title = listing.locator('[data-field="item.title"] .fd-value');
    const field = listing.getByRole("textbox", { name: "Edit episode title" });
    const reset = listing.getByRole("button", { name: "Use auto" });
    const done = listing.getByRole("button", { name: "Done" });
    const original = "Nobody asked the river";
    await expect(title).toHaveText(original);
    await title.focus();
    await title.press("Enter");
    await field.fill("Rivers and old roads");
    await field.press("Enter");
    await expect(title).toHaveText("Rivers and old roads");
    await expect(title).toBeFocused();
    await expect.poll(() => edits).toEqual(["set"]);

    for (const [width, height] of [
      [320, 568],
      [360, 640],
      [390, 844],
    ]) {
      await page.setViewportSize({ width, height });
      for (const fontSize of [32, 16, 20, 24, 28]) {
        await setRootFontSize(page, fontSize);
        await fontsReady(page);
        await title.focus();
        await title.press("Enter");
        await expect(field).toBeFocused();
        await expect
          .poll(
            () =>
              listing.locator(".fd-editing").evaluate((element) => {
                const bounds = element.getBoundingClientRect();
                const stage = document.querySelector(".dv-page")!;
                const buttons = [...element.querySelectorAll("button")];
                const boxes = buttons
                  .map((button) => button.getBoundingClientRect())
                  .filter((box) => box.width > 0 && box.height > 0);
                return {
                  panelFits: stage.scrollWidth <= stage.clientWidth + 1,
                  actionsFit:
                    boxes.length === 2 &&
                    boxes.every(
                      (box) =>
                        box.left >= bounds.left - 0.5 &&
                        box.right <= bounds.right + 0.5 &&
                        box.width >= 44 &&
                        box.height >= 44,
                    ),
                  separate: boxes.every((a, i) =>
                    boxes
                      .slice(i + 1)
                      .every(
                        (b) =>
                          Math.min(a.right, b.right) -
                            Math.max(a.left, b.left) <=
                            0.5 ||
                          Math.min(a.bottom, b.bottom) -
                            Math.max(a.top, b.top) <=
                            0.5,
                      ),
                  ),
                };
              }),
            {
              message: `Podcast title actions at ${width}px and ${fontSize}px text`,
            },
          )
          .toEqual({ panelFits: true, actionsFit: true, separate: true });

        for (const button of [reset, done]) {
          await button.evaluate((element) =>
            element.scrollIntoView({ block: "center", inline: "nearest" }),
          );
          await button.tap({ trial: true });
        }
        await field.fill("Discard this draft");
        await field.press("Escape");
        await expect(title).toHaveText("Rivers and old roads");
        await expect(title).toBeFocused();
      }
    }

    await title.press("Enter");
    await field.fill("Another chapter of the river");
    await done.tap();
    await expect(title).toHaveText("Another chapter of the river");
    await expect.poll(() => edits).toEqual(["set", "set"]);
    await title.focus();
    await title.press("Enter");
    await reset.tap();
    await expect(title).toHaveText(original);
    await expect.poll(() => edits).toEqual(["set", "set", "unset"]);

    await title.focus();
    await title.press("Enter");
    await field.fill("Keyboard pinned title");
    await field.press("Enter");
    await expect(title).toHaveText("Keyboard pinned title");
    await title.press("Enter");
    await field.fill("Draft to discard");
    await page.keyboard.press("Tab");
    await expect(reset).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(done).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await expect(reset).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await expect(field).toBeFocused();
    await expect(field).toHaveValue("Draft to discard");
    await expect.poll(() => edits).toEqual(["set", "set", "unset", "set"]);
    await page.keyboard.press("Escape");
    await expect(title).toHaveText("Keyboard pinned title");
    await expect(title).toBeFocused();
    await expect.poll(() => edits).toEqual(["set", "set", "unset", "set"]);
    await title.press("Enter");
    await field.fill("Draft to discard");
    await page.keyboard.press("Tab");
    await expect(reset).toBeFocused();
    await page.keyboard.press("Space");
    await expect(title).toHaveText(original);
    await expect(title).toBeFocused();
    await expect
      .poll(() => edits)
      .toEqual(["set", "set", "unset", "set", "unset"]);

    await title.press("Enter");
    await field.fill("Keyboard saved title");
    await page.keyboard.press("Tab");
    await expect(done).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(title).toHaveText("Keyboard saved title");
    await expect(title).toBeFocused();
    await expect
      .poll(() => edits)
      .toEqual(["set", "set", "unset", "set", "unset", "set"]);

    await title.press("Enter");
    await field.fill("Save on leaving the group");
    await page.keyboard.press("Tab");
    await expect(reset).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(done).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(title).toHaveText("Save on leaving the group");
    await expect(
      listing.getByRole("button", {
        name: "Transcript SRT · VTT. Open transcript",
      }),
    ).toBeFocused();
    await expect
      .poll(() => edits)
      .toEqual(["set", "set", "unset", "set", "unset", "set", "set"]);
    expect(unexpectedFeedRequests).toBe(0);
  });

  test("Approved clip actions fit and stay reachable at enlarged text", async ({
    page,
    baseURL,
  }) => {
    const origin = new URL(baseURL!).origin;
    let clipCommands = 0;
    await page.route("**/*", async (route) => {
      const request = route.request();
      if (new URL(request.url()).origin !== origin) return route.abort();
      if (
        request.method() === "POST" &&
        /UpdateSocialClip|ProposeSocialClips|DeleteSocialClip/.test(
          request.postData() ?? "",
        )
      ) {
        clipCommands += 1;
        return route.abort();
      }
      return route.continue();
    });
    await withShareableProject(
      async (projectPath) => {
        await openStageProject(page, projectPath, { stage: "deliver" });
        await openDeliverOutput(page, "Clips");
        const clips = page.getByRole("region", { name: "Clips", exact: true });
        const approved = clips.locator(".dv-clip[data-approved]");
        const suggested = clips.locator(".dv-clip:not([data-approved])");
        const unapprove = approved.getByRole("button", { name: /^Don't use / });
        const approve = suggested.getByRole("button", { name: /^Use clip / });
        const actions = [
          approve,
          suggested.getByRole("button", { name: /^More for / }),
          unapprove,
          approved.getByRole("button", { name: /^More for / }),
        ];
        await expect(approved.getByText("Used", { exact: true })).toBeVisible();
        for (const [width, height] of [
          [320, 568],
          [360, 640],
          [390, 844],
        ]) {
          await page.setViewportSize({ width, height });
          for (const fontSize of [32, 16]) {
            await setRootFontSize(page, fontSize);
            await fontsReady(page);
            await expect
              .poll(
                () =>
                  clips.evaluate((section) => {
                    const stage = document.querySelector(".dv-page")!;
                    const rows = [...section.querySelectorAll(".dv-clip")];
                    return {
                      pageFits: stage.scrollWidth <= stage.clientWidth + 1,
                      rowsFit: rows.every((card) => {
                        const row = card.querySelector(".dv-clip-actions")!;
                        const bounds = row.getBoundingClientRect();
                        const cardBounds = card.getBoundingClientRect();
                        const items = [...row.children];
                        const boxes = items.map((item) =>
                          item.getBoundingClientRect(),
                        );
                        return (
                          row.scrollWidth <= row.clientWidth + 1 &&
                          boxes.every(
                            (box) =>
                              box.left >= bounds.left - 0.5 &&
                              box.right <= bounds.right + 0.5 &&
                              box.left >= cardBounds.left - 0.5 &&
                              box.right <= cardBounds.right + 0.5,
                          ) &&
                          items.every(
                            (item, i) =>
                              item.scrollWidth <= item.clientWidth + 1 &&
                              (item.tagName !== "BUTTON" ||
                                (boxes[i].width >= 44 &&
                                  boxes[i].height >= 44)),
                          ) &&
                          boxes.every((a, i) =>
                            boxes
                              .slice(i + 1)
                              .every(
                                (b) =>
                                  Math.min(a.right, b.right) -
                                    Math.max(a.left, b.left) <=
                                    0.5 ||
                                  Math.min(a.bottom, b.bottom) -
                                    Math.max(a.top, b.top) <=
                                    0.5,
                              ),
                          )
                        );
                      }),
                    };
                  }),
                {
                  message: `Clip actions at ${width}px and ${fontSize}px text`,
                },
              )
              .toEqual({ pageFits: true, rowsFit: true });
            for (const action of actions) {
              await action.evaluate((element) =>
                element.scrollIntoView({ block: "center", inline: "nearest" }),
              );
              await action.tap({ trial: true });
            }
            await expect
              .poll(() =>
                page
                  .locator(".dv-page")
                  .evaluate((element) => element.scrollLeft),
              )
              .toBe(0);
          }
        }
        await setRootFontSize(page, 32);
        const title = suggested.getByRole("textbox");
        const original = await title.inputValue();
        await title.focus();
        await title.fill("Discard this draft");
        await title.press("Escape");
        await expect(title).toHaveValue(original);
        await expect(title).toBeFocused();
        await page.keyboard.press("Tab");
        await expect(approve).toBeFocused();
        await page.keyboard.press("Tab");
        await expect(actions[1]).toBeFocused();
        expect(clipCommands).toBe(0);
      },
      (projectPath) => switchE2eProject(projectPath, baseURL),
      (prefix) => {
        const fixture = createRelocatedE2eProject(prefix);
        const project = JSON.parse(
          fs.readFileSync(fixture.projectPath, "utf8"),
        ) as {
          timeline: { tracks: { id: string }[] };
          social: { clip_candidates: Record<string, unknown>[] };
        };
        const track = project.timeline.tracks[0].id;
        project.social.clip_candidates = [
          {
            id: "layout-suggested",
            track_id: track,
            start: 18,
            end: 24,
            score: 0.74,
            title_suggestion:
              "A conversation about the old mill and the memories of our neighborhood",
            approved: false,
          },
          {
            id: "layout-approved",
            track_id: track,
            start: 30,
            end: 35,
            score: 0.92,
            title_suggestion: "The last walk by the river",
            approved: true,
            review_required: false,
          },
        ];
        fs.writeFileSync(
          fixture.projectPath,
          `${JSON.stringify(project, null, 2)}\n`,
        );
        return fixture;
      },
    );
  });

  test("Deliver chapter fields and actions fit and stay reachable at enlarged text", async ({
    page,
    isolatedProject,
  }) => {
    await openStageProject(page, isolatedProject, { stage: "deliver" });
    await openDeliverOutput(page, "Chapters");
    const chapters = page.getByRole("region", {
      name: "Chapters",
      exact: true,
    });
    await chapters.getByRole("button", { name: "Add at playhead" }).click();
    const row = chapters.locator(".dv-chapter").first();
    const time = row.getByRole("spinbutton");
    const title = row.getByRole("textbox");
    const play = row.getByRole("button", { name: /^Play from/ });
    const remove = row.getByRole("button", { name: /^Remove/ });
    const controls = [time, title, play, remove];
    await expect(row).toBeVisible();

    for (const [width, height] of [
      [320, 568],
      [360, 640],
      [390, 844],
    ]) {
      await page.setViewportSize({ width, height });
      for (const fontSize of [32, 16, 20, 24, 28]) {
        await setRootFontSize(page, fontSize);
        await fontsReady(page);
        await expect
          .poll(
            () =>
              row.evaluate((element) => {
                const r = element.getBoundingClientRect();
                const fields = [
                  element.querySelector('[role="spinbutton"]')!,
                  element.querySelector("input")!,
                  ...element.querySelectorAll("button"),
                ];
                const boxes = fields.map((field) =>
                  field.getBoundingClientRect(),
                );
                const title = fields[1];
                const titleStyle = getComputedStyle(title);
                return {
                  withinRow: boxes.every(
                    (box) =>
                      box.left >= r.left - 0.5 && box.right <= r.right + 0.5,
                  ),
                  touchSize: boxes.every(
                    (box) => box.width >= 44 && box.height >= 44,
                  ),
                  titleSpace:
                    title.clientWidth -
                      parseFloat(titleStyle.paddingInlineStart) -
                      parseFloat(titleStyle.paddingInlineEnd) >=
                    parseFloat(titleStyle.fontSize) * 2,
                  separate: boxes.every((a, i) =>
                    boxes
                      .slice(i + 1)
                      .every(
                        (b) =>
                          Math.min(a.right, b.right) -
                            Math.max(a.left, b.left) <=
                            0.5 ||
                          Math.min(a.bottom, b.bottom) -
                            Math.max(a.top, b.top) <=
                            0.5,
                      ),
                  ),
                };
              }),
            { message: `Chapter row at ${width}px and ${fontSize}px text` },
          )
          .toEqual({
            withinRow: true,
            touchSize: true,
            titleSpace: true,
            separate: true,
          });

        for (const control of controls) {
          await control.evaluate((element) =>
            element.scrollIntoView({ block: "center", inline: "nearest" }),
          );
          await control.tap({ trial: true });
        }
      }
    }

    await setRootFontSize(page, 32);
    await time.focus();
    for (const control of controls) {
      await expect(control).toBeFocused();
      if (control !== remove) await page.keyboard.press("Tab");
    }
    const original = await title.inputValue();
    await title.fill("Discard this draft");
    await title.press("Escape");
    await expect(title).toHaveValue(original);
    await expect(title).toBeFocused();
    await title.fill("A longer chapter title");
    await title.press("Enter");
    await expect(title).toHaveValue("A longer chapter title");
    await remove.tap();
    await expect(row).toHaveCount(0);
  });

  test("Deliver reports a phone-width Script cut before and after reopening", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await openStageProject(page, projectPath, { stage: "edit" });
      const removedSeconds = async () => {
        const response = await page.request.get(
          `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
        );
        expect(response.ok()).toBe(true);
        return ((await response.json()) as ProjectView).edit_impact
          .total_removed_sec;
      };
      expect(await removedSeconds()).toBe(0);
      const script = await openScript(page);
      const words = script.locator(
        '.sys-script-word[data-word-key^="reference:"]',
      );
      await words.nth(2).click();
      await words.nth(8).click({ modifiers: ["Shift"] });
      await expect(words.nth(8)).toHaveAttribute("data-selected");
      const cut = page.getByRole("button", { name: "Cut", exact: true });
      await expect(cut).toBeVisible();
      await cut.click();

      await expect.poll(removedSeconds).toBeGreaterThan(0);
      const savedSeconds = await removedSeconds();
      expect(Number(savedSeconds.toFixed(1))).toBeGreaterThan(0);
      await goToStage(page, "deliver");
      await showReadiness(page);
      const editsSaved = deliverPage(page)
        .getByRole("listitem")
        .filter({ hasText: "Edits saved" });
      await expect(
        editsSaved.getByText(cutsSavedText(savedSeconds), { exact: true }),
      ).toBeVisible();

      await openHome(page, { dismissSetup: false });
      await openStageProject(page, projectPath, { stage: "deliver" });
      await showReadiness(page);
      expect(await removedSeconds()).toBeCloseTo(savedSeconds);
      await expect(
        editsSaved.getByText(cutsSavedText(savedSeconds), { exact: true }),
      ).toBeVisible();

      await page.keyboard.press("ControlOrMeta+z");
      await expect.poll(removedSeconds).toBe(0);
      await expect(
        editsSaved.getByText("No cuts yet", { exact: true }),
      ).toBeVisible();
    });
  });

  test("keeps the tab bar on every stage, Record included", async ({
    page,
  }) => {
    await openProject(page);
    for (const stage of STAGES) {
      await stageTab(page, stage).click();
      await expect(page.getByRole("main", { name: /./ }).first()).toBeVisible();
      await expect(page.locator("html")).not.toHaveAttribute(
        "data-frame-short",
        /.*/,
      );
      await expect(
        page
          .locator(".stage-frame-tabs")
          .getByRole("tab", { name: new RegExp(`^${stage}`, "i") }),
      ).toHaveAttribute("aria-selected", "true");
      await expect(page.locator(".stage-frame-tabs")).toBeVisible();
    }
  });

  test("a host's folded phone frame has no Comment in the Player bar", async ({
    page,
  }) => {
    await openProject(page);
    await page.setViewportSize({ width: 667, height: 375 });
    await expect(page.locator("html")).toHaveAttribute("data-frame-short", "");
    await expect(page.locator("html")).toHaveAttribute("data-shell", "phone");
    await expect(
      player(page).getByRole("button", { name: "Play", exact: true }),
    ).toBeVisible();
    await expect(
      player(page).getByRole("button", { name: "Comment" }),
    ).toBeHidden();
  });

  test("a folded phone Player indicates the audio error and opens labeled actions (#4569)", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      fs.writeFileSync(
        path.join(path.dirname(projectPath), "raw", "reference.wav"),
        "not audio",
      );
      for (const [width, height] of [
        [360, 780],
        [390, 844],
      ]) {
        await page.setViewportSize({ width, height });
        await openHostShare(page, projectPath);
        await openPhoneTimeline(page);
        await page.evaluate(() => {
          document.documentElement.style.fontSize = "32px";
        });
        const bar = player(page);
        const expand = bar.getByRole("button", { name: /Expand player/ });
        await expect(expand.locator(".sys-player-error-mark")).toBeVisible();
        await expect(bar.getByRole("button", { name: "Retry" })).toBeHidden();
        const errorLabel = (
          await bar
            .locator(".sys-pill--danger .sys-player-pill-text")
            .textContent()
        )?.trim();
        expect(errorLabel).toBeTruthy();
        expect(await expand.getAttribute("aria-label")).toContain(errorLabel);
        await expand.tap();
        const expanded = page.locator(".sys-player--expanded");
        await expect(expanded).toBeVisible();
        await expect(
          expanded.locator(".sys-pill--danger .sys-player-pill-text"),
        ).toHaveText(errorLabel!);
        for (const label of ["Retry", "Comment"]) {
          const action = expanded.getByRole("button", { name: label });
          await expect(action).toHaveText(label);
          await action.scrollIntoViewIfNeeded();
          expect((await action.boundingBox())?.height).toBeGreaterThanOrEqual(
            88,
          );
          await action.tap({ trial: true });
        }
        const collapse = expanded.getByRole("button", {
          name: "Collapse player",
        });
        await collapse.scrollIntoViewIfNeeded();
        await collapse.press("Enter");
        await expect(expand).toBeFocused();
      }
    });
  });

  for (const frame of [
    { width: 320, height: 568 },
    { width: 390, height: 500 },
  ]) {
    test(`Comment on Edit at 200% text in ${frame.width}x${frame.height} keeps Post and the field clear of the Player`, async ({
      page,
    }) => {
      await page.setViewportSize(frame);
      await openProject(page);
      await page.evaluate(() => {
        document.documentElement.style.fontSize = "32px";
      });
      await expect(page.locator("html")).toHaveAttribute(
        "data-frame-short",
        "",
      );
      await expect(page.locator(".edit-workspace")).toBeVisible();
      await expect(
        player(page).getByRole("button", { name: "Comment" }),
      ).toBeHidden();
      await page.locator(".timeline-scroll").first().focus();
      await page.keyboard.press("c");
      const field = page.getByRole("textbox", { name: "Comment", exact: true });
      await expect(field).toBeVisible();
      await expect(field).toBeFocused();
      await expect(page.locator(".edit-workspace")).toBeVisible();
      await expect(page.getByRole("main", { name: "Review" })).toHaveCount(0);
      await field.fill("Tighten this");
      const dock = page.getByRole("region", { name: "New comment" });
      const post = dock.getByRole("button", { name: "Post", exact: true });
      await expect(post).toBeVisible();
      const playerBox = await player(page).boundingBox();
      expect(playerBox).not.toBeNull();
      for (const control of [field, post]) {
        const box = await control.boundingBox();
        expect(box).not.toBeNull();
        expect(box!.y).toBeGreaterThanOrEqual(0);
        expect(box!.y + box!.height).toBeLessThanOrEqual(playerBox!.y);
        expect(box!.x).toBeGreaterThanOrEqual(0);
        expect(box!.x + box!.width).toBeLessThanOrEqual(frame.width);
      }
      const add = dock.getByRole("button", { name: /Add action item/ });
      await add.scrollIntoViewIfNeeded();
      const addBox = await add.boundingBox();
      expect(addBox!.y + addBox!.height).toBeLessThanOrEqual(playerBox!.y);
      await add.click();
    });
  }

  test("a host's phone sheet keeps the Expand button's link colour", async ({
    page,
  }) => {
    await openProject(page);
    await openProjectDialog(page, "share");
    const sheet = page.getByRole("dialog", { name: "Invite", exact: true });
    await expect(sheet).toBeVisible();
    const resize = sheet.locator(".bottom-sheet-resize-action").first();
    await expect(resize).toBeVisible();
    const colours = await resize.evaluate((button) => {
      const probe = document.createElement("span");
      probe.style.color = "var(--color-accent-fg)";
      document.body.append(probe);
      const link = getComputedStyle(probe).color;
      probe.remove();
      return { button: getComputedStyle(button).color, link };
    });
    expect(colours.button).toBe(colours.link);
  });

  test("a soloed phone host clears it from the expanded Player", async ({
    page,
  }) => {
    await openProject(page);
    const mix = await openPhoneMix(page);
    const soloButton = mix.getByRole("button", { name: /^Solo / }).first();
    const soloName = (await soloButton.getAttribute("aria-label")) ?? "";
    await soloButton.click();
    await expect(
      mix.getByRole("button", { name: soloName, exact: true }),
    ).toHaveAttribute("aria-pressed", "true");
    await mix.getByRole("button", { name: "Close" }).click();
    await expect(page.getByRole("dialog", { name: "Mix" })).toHaveCount(0);
    await goToStage(page, "review");
    await expect(
      player(page).getByRole("button", { name: /^Play/ }),
    ).toHaveAccessibleDescription(/Solo/);
    const expanded = await expandPlayer(page);
    await expect(expanded.getByText(soloName, { exact: true })).toBeVisible();
    await expanded.getByRole("button", { name: "Clear solo" }).click();
    await expect(expanded.locator(".sys-player-solo")).toHaveCount(0);
    await expect(page.locator(".sys-player-solo")).toHaveCount(0);
  });

  test("shows the tab bar and switches Edit surfaces", async ({ page }) => {
    await openProject(page);
    await expect(page.locator(".stage-frame--phone")).toBeVisible();
    await expect(
      page
        .locator(".stage-frame-tabs")
        .getByRole("tablist", { name: "Stages" }),
    ).toBeVisible();
    await phone.showText(page);
    await phone.showTimeline(page);
    for (const stage of STAGES) {
      await goToStage(page, stage);
    }
    await expectNoHorizontalScroll(page);
    await goToStage(page, "edit");
    await expectPageAxeClean(page);
  });

  test("a tapped tab highlights during playback before its stage mounts", async ({
    page,
    isolatedProject,
  }) => {
    await renderPreview(page, isolatedProject);
    await openStageProject(page, isolatedProject);
    const play = player(page).getByRole("button", { name: /^(Play|Pause)$/ });
    const clock = page.locator(".sys-player-now").first();
    await play.tap();
    await expect(play).toHaveAttribute("aria-label", /Pause/);
    await expectPlaybackProgress(clock, 0);
    const seen = await page.evaluateHandle(() => {
      const states = new Set<string>();
      const sample = () => {
        const tabs = document.querySelector(
          '.stage-frame-tabs [role="tablist"]',
        );
        const body = document.getElementById("stage-body");
        const host =
          body
            ?.querySelector("[data-stage-host]")
            ?.getAttribute("data-stage-host") ??
          (body?.querySelector(".edit-workspace") ? "edit" : "none");
        states.add(
          [
            tabs?.querySelector("[data-current] .sys-stage-label")?.textContent,
            tabs?.querySelector('[aria-selected="true"] .sys-stage-label')
              ?.textContent,
            host,
          ].join(" "),
        );
      };
      new MutationObserver(sample).observe(document.body, {
        subtree: true,
        childList: true,
        attributes: true,
      });
      return states;
    });

    await stageTab(page, "review").tap();
    await expect(stageTab(page, "review")).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await expect(
      page.locator('#stage-body [data-stage-host="review"]'),
    ).toBeVisible();

    const states = await seen.evaluate((set) => [...set]);
    expect(states).toContain("Review Edit edit");
    expect(states).toContain("Review Review review");
    expect(states.filter((state) => state.endsWith(" none"))).toEqual([]);
    await expect(play).toHaveAttribute("aria-label", /Pause/);
    await expectPlaybackProgress(
      clock,
      parseTimecodeSec(await clock.innerText()),
    );

    await stageTab(page, "edit").tap();
    await expect(stageTab(page, "edit")).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await expect(page.locator(".edit-workspace")).toBeVisible();
    await expectPlaybackProgress(
      clock,
      parseTimecodeSec(await clock.innerText()),
    );
    await play.tap();
    await expect(play).toHaveAttribute("aria-label", /Play/);
    await expectPausedClockToHold(clock);
  });

  test("a second Deliver tap that beats the switch returns to the list", async ({
    page,
    isolatedProject,
  }) => {
    await page.clock.install();
    await renderPreview(page, isolatedProject);
    await openStageProject(page, isolatedProject);
    await goToStage(page, "deliver");
    await openDeliverOutput(page, "Listen link");
    await goToStage(page, "edit");
    const play = player(page).getByRole("button", { name: /^(Play|Pause)$/ });
    await play.tap();
    await expect(play).toHaveAttribute("aria-label", /Pause/);
    await expectPlaybackProgress(page.locator(".sys-player-now").first(), 0);

    const color = (stage: "edit" | "deliver") =>
      stageTab(page, stage).evaluate((tab) => getComputedStyle(tab).color);
    const selected = await color("edit");
    const idle = await color("deliver");
    expect(selected).not.toBe(idle);

    // No frame or timer runs while the clock is paused, so the switch waits.
    await page.clock.pauseAt((await page.evaluate(() => Date.now())) + 500);
    await stageTab(page, "deliver").tap();
    await expect(stageTab(page, "deliver")).toHaveAttribute("data-current", "");
    await expect(stageTab(page, "edit")).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await expect(stageTab(page, "deliver")).toHaveCSS("color", selected);
    await expect(stageTab(page, "edit")).toHaveCSS("color", idle);
    await stageTab(page, "deliver").tap();
    await page.clock.resume();

    await expect(deliverRow(page, "Episode file")).toBeVisible();
    await expect(deliverPage(page).locator(".dv-back-btn")).toBeHidden();
    await expect(play).toHaveAttribute("aria-label", /Pause/);
  });

  test("Skip to player works without shifting layout or clipping", async ({
    page,
  }) => {
    await page.goto(`/?project=${encodeURIComponent(e2eProjectPath)}`);
    await waitForLanding(page);
    await expect(
      page.getByRole("region", { name: "Playback controls" }),
    ).toBeVisible();

    const layoutBefore = await page.evaluate(() => {
      const header = document
        .querySelector(".stage-frame-header")!
        .getBoundingClientRect();
      const body = document
        .querySelector(".stage-frame-body")!
        .getBoundingClientRect();
      return {
        headerTop: header.top,
        headerHeight: header.height,
        bodyTop: body.top,
        bodyHeight: body.height,
      };
    });

    await page.keyboard.press("Tab");
    const skipLink = page.getByRole("link", { name: "Skip to player" });
    await expect(skipLink).toBeFocused();
    await expect(skipLink).toBeVisible();

    const skipBox = await skipLink.boundingBox();
    expect(skipBox).not.toBeNull();
    expect(skipBox!.x).toBeGreaterThanOrEqual(0);
    expect(skipBox!.y).toBeGreaterThanOrEqual(0);
    expect(skipBox!.x + skipBox!.width).toBeLessThanOrEqual(390);
    expect(skipBox!.y + skipBox!.height).toBeLessThanOrEqual(844);

    const layoutFocused = await page.evaluate(() => {
      const header = document
        .querySelector(".stage-frame-header")!
        .getBoundingClientRect();
      const body = document
        .querySelector(".stage-frame-body")!
        .getBoundingClientRect();
      return {
        headerTop: header.top,
        headerHeight: header.height,
        bodyTop: body.top,
        bodyHeight: body.height,
      };
    });
    expect(layoutFocused).toEqual(layoutBefore);

    await page.keyboard.press("Enter");
    await expect(page.locator("#stage-player")).toBeFocused();
    expect(await page.evaluate(() => window.location.hash)).toBe("");

    await page.keyboard.press("Tab");
    expect(
      await page.evaluate(() => {
        const active = document.activeElement;
        return (
          active !== null &&
          active.id !== "stage-player" &&
          active.closest(".stage-frame-player") !== null
        );
      }),
    ).toBe(true);

    await goToStage(page, "record");
    await expect(
      page.getByRole("link", { name: "Skip to player" }),
    ).toHaveCount(0);
  });

  async function expectCleanOverflowHeader(
    page: Page,
    viewportWidth: number,
  ): Promise<void> {
    await expectNoHorizontalScroll(page);
    const header = page.locator(".sys-app-header-host");
    await expect(header.getByRole("button", { name: "Invite" })).toHaveCount(0);
    await expect(
      header.getByRole("button", {
        name: "Commands and shortcuts",
        exact: true,
      }),
    ).toHaveCount(0);

    const geometry = await page.evaluate((maxWidth) => {
      const host = document.querySelector(".sys-app-header-host");
      const bar = document.querySelector<HTMLElement>(".sys-app-header");
      if (!host || !bar) return { error: "missing header" };
      const hostRect = host.getBoundingClientRect();
      const buttons = [...host.querySelectorAll<HTMLButtonElement>("button")]
        .filter((el) => {
          const r = el.getBoundingClientRect();
          return (
            r.width > 0.5 &&
            r.height > 0.5 &&
            getComputedStyle(el).display !== "none"
          );
        })
        .map((el) => ({
          name:
            el.getAttribute("aria-label") || el.textContent?.trim() || "button",
          rect: el.getBoundingClientRect(),
        }));
      const tooSmall = buttons
        .filter((b) => b.rect.width < 43.5 || b.rect.height < 43.5)
        .map((b) => `${b.name}:${b.rect.width}x${b.rect.height}`);
      const outOfBounds = buttons
        .filter(
          (b) =>
            b.rect.left < hostRect.left - 0.5 ||
            b.rect.right > Math.min(hostRect.right, maxWidth) + 0.5 ||
            b.rect.top < hostRect.top - 0.5 ||
            b.rect.bottom > hostRect.bottom + 0.5,
        )
        .map((b) => b.name);
      const overlaps: string[] = [];
      for (let i = 0; i < buttons.length; i += 1) {
        for (let j = i + 1; j < buttons.length; j += 1) {
          const a = buttons[i]!.rect;
          const b = buttons[j]!.rect;
          const w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
          const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
          if (w > 0.5 && h > 0.5) {
            overlaps.push(`${buttons[i]!.name}<->${buttons[j]!.name}`);
          }
        }
      }
      return {
        headerScrollOverflow: bar.scrollWidth > bar.clientWidth + 0.5,
        tooSmall,
        outOfBounds,
        overlaps,
      };
    }, viewportWidth);
    expect(geometry).toEqual({
      headerScrollOverflow: false,
      tooSmall: [],
      outOfBounds: [],
      overlaps: [],
    });

    const overflowButton = header.getByRole("button", {
      name: /^(More|Stage menu, )/,
    });
    await expect(overflowButton).toBeVisible();
    await overflowButton.click();
    const overflowMenu = page.getByRole("menu", { name: /^(More|Stages)$/ });
    await expect(overflowMenu).toBeVisible();
    await overflowMenu
      .getByRole("menuitem", { name: "Invite", exact: true })
      .click();
    const inviteSheet = page.getByRole("dialog", { name: "Invite" });
    await expect(inviteSheet).toBeVisible();
    await inviteSheet
      .getByRole("button", { name: "Close", exact: true })
      .click();
    await expect(inviteSheet).toBeHidden();

    await overflowButton.click();
    await expect(overflowMenu).toBeVisible();
    await overflowMenu
      .getByRole("menuitem", { name: "Commands and shortcuts", exact: true })
      .click();
    const palette = page.getByRole("dialog", {
      name: "Commands and shortcuts",
    });
    await expect(palette).toBeVisible();
    await palette.getByRole("button", { name: "Close", exact: true }).click();
    await expect(palette).toBeHidden();

    const projectMenu = await openProjectMenu(page);
    await expect(
      projectMenu.getByRole("menuitem", { name: "All projects" }),
    ).toBeVisible();
    await expectNoHorizontalScroll(page);
    await page.keyboard.press("Escape");
    await expect(projectMenu).toBeHidden();
  }

  for (const viewport of [
    { width: 390, height: 844 },
    { width: 320, height: 640 },
  ]) {
    test(`phone header keeps Share, Search, and Project reachable at 150% and 200% text on dynamic bump at ${viewport.width}x${viewport.height}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await openStageProject(page, e2eProjectPath, { stage: "review" });
      await setRootFontSize(page, 16);
      const header = page.locator(".sys-app-header-host");
      if (viewport.width === 390) {
        await expect(
          header.getByRole("button", { name: "Invite" }),
        ).toHaveCount(0);
        await expect(
          header.getByRole("button", { name: "Commands and shortcuts" }),
        ).toHaveCount(0);
        await header.locator(".sys-header-project").click();
        await expect(
          page.getByRole("menuitem", { name: "Invite", exact: true }),
        ).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(header.getByRole("button", { name: "More" })).toHaveCount(
          0,
        );
      }

      for (const rootPx of [24, 32]) {
        await setRootFontSize(page, rootPx);
        await goToStage(page, "review");
        await expectCleanOverflowHeader(page, viewport.width);
        await goToStage(page, "edit");
        await expectCleanOverflowHeader(page, viewport.width);
      }

      if (viewport.width === 390) {
        await setRootFontSize(page, 16);
        await goToStage(page, "review");
        await expect(
          header.getByRole("button", { name: "Invite" }),
        ).toHaveCount(0);
        await expect(
          header.getByRole("button", { name: "Commands and shortcuts" }),
        ).toHaveCount(0);
        await header.locator(".sys-header-project").click();
        await expect(
          page.getByRole("menuitem", { name: "Invite", exact: true }),
        ).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(header.getByRole("button", { name: "More" })).toHaveCount(
          0,
        );
      }
    });
  }

  for (const {
    cell: { viewport, rootPx },
    theme,
    reducedMotion,
  } of withAppearance([
    { viewport: { width: 320, height: 640 }, rootPx: 24 },
    { viewport: { width: 320, height: 640 }, rootPx: 32 },
    { viewport: { width: 390, height: 844 }, rootPx: 24 },
    { viewport: { width: 390, height: 844 }, rootPx: 32 },
  ])) {
    test(`phone header keeps Share, Search, and Project reachable and axe-clean on initial load at ${rootPx}px text on ${viewport.width}x${viewport.height} (${theme})`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.emulateMedia({
        reducedMotion: reducedMotion ? "reduce" : "no-preference",
      });
      await page.addInitScript((size) => {
        document.addEventListener("DOMContentLoaded", () => {
          document.documentElement.style.fontSize = `${size}px`;
        });
      }, rootPx);
      await openStageProject(page, e2eProjectPath, { stage: "review" });
      await setTheme(page, theme);
      await expectCleanOverflowHeader(page, viewport.width);
      await expectPageAxeClean(page);
      await goToStage(page, "edit");
      await expectCleanOverflowHeader(page, viewport.width);
      await expectPageAxeClean(page);
    });
  }
});

test.describe("Stage shell on a guest link", () => {
  test("a commenter link opens Review only", async ({ browser }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [{}, { viewport: { width: 1280, height: 800 } }],
        async ([host, guest]) => {
          await openHostShare(host, projectPath);
          const token = await createReviewShare(host, projectPath, "commenter");
          await openGuestShare(guest, token);
          await expect(
            guest.getByRole("main", { name: "Review" }),
          ).toBeVisible();
          await expect(
            guest.getByRole("tablist", { name: "Stages" }),
          ).toHaveCount(0);
          await expect(
            guest.getByRole("button", { name: "Invite" }),
          ).toHaveCount(0);
          await expect(
            guest.getByRole("button", { name: "Hear options" }),
          ).toHaveCount(0);
          await expectPageAxeClean(guest);
        },
      );
    });
  });
});

test("an Editor's stalled document load recovers when its loading Retry requests the shell again", async ({
  browser,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await withTwoBrowserPages(
        browser,
        {},
        { viewport: { width: 1280, height: 800 } },
        async (host, guest) => {
          await openHostShare(host, projectPath);
          const token = await createReviewShare(host, projectPath, "editor");
          const shellPath = `/api/review/${token}/daw/document/state`;
          let held = true;
          let shellRequests = 0;
          await guest.route(`**${shellPath}*`, (route) => {
            const url = new URL(route.request().url());
            if (url.searchParams.get("phase") !== "shell")
              return route.continue();
            shellRequests += 1;
            if (held) return;
            return route.continue();
          });
          await guest.routeWebSocket(
            (url) => url.pathname === `/api/review/${token}/daw/ws`,
            () => {},
          );
          await guest.goto(`/r/${token}`, { waitUntil: "domcontentloaded" });
          await expect.poll(() => shellRequests).toBe(1);
          const editor = guest.locator(".stage-host");
          await expect(editor).toHaveAttribute("aria-busy", "true");
          const retry = editor.getByRole("button", {
            name: "Retry",
            exact: true,
          });
          await expect(retry).toBeVisible();
          const answer = guest.waitForResponse((response) => {
            const url = new URL(response.url());
            return (
              url.pathname === shellPath &&
              url.searchParams.get("phase") === "shell"
            );
          });
          held = false;
          await retry.click();
          const response = await answer;
          expect(response.status()).toBe(200);
          expect(await response.json()).toMatchObject({
            project: { meta: { name: "Recording identity QA" } },
          });
          await expect.poll(() => shellRequests).toBe(2);
          await expect(
            guest.locator('.stage-host[aria-busy="true"]'),
          ).toHaveCount(0);
          await expect(guest.locator(".stage-frame--guest")).toBeVisible();
          await expect(retry).toHaveCount(0);
          await goToStage(guest, "edit");
          expect(new URL(guest.url()).pathname).toBe(`/r/${token}`);
        },
      );
    },
    undefined,
    createScriptRecordingIdentityProject,
  );
  process.stdout.write("sharecut-guest-retry-bootstrap: case completed\n");
});

diagnosticTest(
  "an Editor's comment survives a normal reload-derived save and Undo/Redo restores only that comment",
  async ({ page, browser }) => {
    let workspaceDir = "";
    let projectPath = "";
    let guestContext: BrowserContext | undefined;
    const digest = (value: string | Buffer) =>
      createHash("sha256").update(value).digest("hex");
    type Saved = {
      history: {
        cursor: number;
        entries: { id: string; author?: string | null }[];
      };
      review: { comments: { id: string; body: string }[] };
      timeline: { tracks: { media?: { path?: string } | null }[] };
      render: {
        proxy_manifests?: {
          revision: string;
          project_basis: { history_head_id: string };
          tracks: Record<string, unknown>;
        }[];
      };
    };
    const read = () => {
      const bytes = fs.readFileSync(projectPath);
      const project = JSON.parse(bytes.toString("utf8")) as Saved;
      const stat = fs.statSync(projectPath, { bigint: true });
      return {
        project,
        bytes: digest(bytes),
        history: digest(JSON.stringify(project.history)),
        index: digest(
          fs.readFileSync(path.join(workspaceDir, "history", "index.json")),
        ),
        certificate: `${stat.dev}:${stat.ino}:${stat.size}:${stat.mtimeNs}:${stat.ctimeNs}`,
      };
    };
    const messageOf = (error: unknown): string => {
      try {
        return String(error instanceof Error ? error.message : error);
      } catch {
        return "unprintable error";
      }
    };
    let phase = "fixture-setup";
    let bodyFailed = false;
    let bodyError: unknown;
    const cleanupErrors: Error[] = [];
    try {
      workspaceDir = fs.mkdtempSync(
        path.join(os.tmpdir(), "sharecut-e2e-derived-"),
      );
      if (!registerE2eCleanupWorkspace(workspaceDir))
        throw new Error("Owned cleanup registration required");
      projectPath = path.join(workspaceDir, "episode.sharecut");
      assertDisposableE2eProject(projectPath);
      guestContext = await browser.newContext({
        viewport: { width: 1280, height: 800 },
      });
      phase = "open-home";
      await openHome(page);
      phase = "create-episode";
      await createEpisodeFromHome(page, {
        name: "Derived save QA",
        workspaceDir,
      });
      phase = "wait-record-invite";
      await expect(page.getByRole("dialog", { name: "Invite" })).toBeVisible();
      phase = "dismiss-record-invite";
      await page.keyboard.press("Escape");
      await expect(page.getByRole("dialog", { name: "Invite" })).toBeHidden();
      phase = "open-prepare";
      await goToStage(page, "prepare");
      phase = "choose-audio";
      const chooser = page.waitForEvent("filechooser");
      await page
        .getByRole("button", { name: /^Import audio/ })
        .first()
        .click();
      phase = "import-audio";
      await (await chooser).setFiles({
        name: "synthetic.wav",
        mimeType: "audio/wav",
        buffer: silenceWav(2),
      });
      phase = "open-host-edit";
      await goToStage(page, "edit");
      phase = "wait-imported-clip";
      await expect(page.locator(".clip-block").first()).toBeVisible();

      phase = "open-review-invite";
      await openProjectDialog(page, "share");
      phase = "choose-editor-role";
      await page
        .getByRole("button", { name: "Editor: can edit", exact: true })
        .click();
      phase = "copy-editor-link";
      await page
        .getByRole("button", { name: "Copy new Editor link", exact: true })
        .click();
      phase = "refresh-mix";
      await page
        .getByRole("button", { name: "Refresh mix", exact: true })
        .click();
      phase = "wait-ui-mix-recovery";
      // The completed UI invitation witnesses actual mix recovery. Its public
      // relay address is not the isolated GUI's navigation address.
      const made = page.locator(".sys-link").filter({
        has: page.getByRole("img", { name: "Editor: can edit", exact: true }),
      });
      await expect(made).toBeVisible();
      await page.keyboard.press("Escape");

      phase = "create-local-editor-role";
      // Use the established host-authorized fixture on this same application.
      // The UI-created invitation stays unused; neither address is forwarded.
      const token = await createReviewShare(page, projectPath, "editor");
      phase = "open-local-editor-role";
      const guest = await guestContext.newPage();
      const servedManifest = () =>
        guest
          .waitForResponse(
            (candidate) =>
              candidate.url().endsWith("/daw/proxy/manifest") && candidate.ok(),
          )
          .then(
            (response) =>
              response.json() as Promise<{
                revision: string;
                project_basis: { history_head_id: string };
              }>,
          );
      const firstManifest = servedManifest();
      await openGuestShare(guest, token);
      await guest.getByRole("tab", { name: "Edit", exact: true }).click();
      const initial = await firstManifest;
      await expect
        .poll(
          () =>
            Object.keys(
              read().project.render.proxy_manifests?.[0]?.tracks ?? {},
            ).length,
        )
        .toBeGreaterThan(0);
      phase = "observe-initial-manifest";
      const originalComments = digest(
        JSON.stringify(read().project.review.comments),
      );
      const commentBody = "Derived save authorship QA";
      const comment = guest
        .locator('.sys-queue-row[data-kind="comment"]')
        .filter({ hasText: commentBody });
      phase = "post-editor-comment";
      await guest.getByRole("tab", { name: "Review", exact: true }).click();
      const composer = guest.locator(".rv-compose");
      await composer
        .getByRole("textbox", { name: "Comment", exact: true })
        .fill(commentBody);
      await composer
        .getByRole("textbox", { name: "Your name", exact: true })
        .fill("Synthetic editor");
      await composer.getByRole("button", { name: "Post", exact: true }).click();
      await expect(comment).toHaveCount(1);
      await expect
        .poll(
          () =>
            read().project.review.comments.filter(
              (row) => row.body === commentBody,
            ).length,
        )
        .toBe(1);
      await expect(
        guest.getByRole("button", { name: "Undo", exact: true }),
      ).toBeEnabled();
      phase = "capture-before-reload";
      const before = read();
      const own = before.project.history.entries[before.project.history.cursor];
      expect(
        typeof own?.author === "string" && own.author.startsWith("share:"),
      ).toBe(true);

      const previousGeneration = before.project.render.proxy_manifests?.[0];
      expect(typeof previousGeneration?.revision === "string").toBe(true);
      expect(
        previousGeneration?.project_basis.history_head_id === own?.id,
      ).toBe(false);

      const reloadFromManifest = async () => {
        const manifest = servedManifest();
        await guest.reload();
        await expect(guest.locator(".stage-frame--guest")).toBeVisible();
        return manifest;
      };
      phase = "reload-after-comment";
      const unchanged = await reloadFromManifest();
      expect(unchanged.revision).toBe(initial.revision);
      expect(unchanged.project_basis.history_head_id).toBe(
        previousGeneration?.project_basis.history_head_id,
      );
      expect(read().bytes).toBe(before.bytes);

      phase = "change-fixture-media";
      const source = before.project.timeline.tracks.find(
        (track) => track.media?.path,
      )?.media?.path;
      if (!source) throw new Error("The synthetic imported track has no media");
      const mediaPath = fs.realpathSync(path.resolve(workspaceDir, source));
      if (!mediaPath.startsWith(`${fs.realpathSync(workspaceDir)}${path.sep}`))
        throw new Error(
          "The synthetic media must be inside the test workspace",
        );
      const media = fs.readFileSync(mediaPath);
      expect(media.byteLength).toBeGreaterThan(44);
      media[media.length - 1] ^= 1;
      fs.writeFileSync(mediaPath, media);

      phase = "reload-after-media-change";
      const rebuilt = await reloadFromManifest();
      expect(rebuilt.revision).not.toBe(unchanged.revision);
      await expect
        .poll(
          () =>
            read().project.render.proxy_manifests?.[0]?.project_basis
              .history_head_id,
        )
        .toBe(own?.id);
      phase = "assert-derived-save-preserved-history";
      const after = read();
      expect(
        after.project.render.proxy_manifests?.[0]?.revision ===
          previousGeneration?.revision,
      ).toBe(false);
      expect(after.bytes === before.bytes).toBe(false);
      expect(after.certificate === before.certificate).toBe(false);
      expect(after.history === before.history).toBe(true);
      expect(after.index === before.index).toBe(true);
      await goToStage(guest, "review");
      await expect(comment).toHaveCount(1);
      phase = "undo-editor-comment";
      await guest.getByRole("button", { name: "Undo", exact: true }).click();
      await expect(comment).toHaveCount(0);
      await expect
        .poll(() => digest(JSON.stringify(read().project.review.comments)))
        .toBe(originalComments);
      phase = "redo-editor-comment";
      await guest.getByRole("button", { name: "Redo", exact: true }).click();
      await expect(comment).toHaveCount(1);
      await expect
        .poll(() => digest(JSON.stringify(read().project.review.comments)))
        .toBe(digest(JSON.stringify(before.project.review.comments)));
    } catch (error) {
      bodyFailed = true;
      bodyError = error;
    }
    try {
      if (guestContext) await guestContext.close();
    } catch (error) {
      cleanupErrors.push(
        new Error(`Guest context cleanup failed: ${messageOf(error)}`, {
          cause: error,
        }),
      );
    }
    try {
      await page.close();
    } catch (error) {
      cleanupErrors.push(
        new Error(`Host page cleanup failed: ${messageOf(error)}`, {
          cause: error,
        }),
      );
    }
    try {
      await switchE2eProject(e2eProjectPath);
    } catch (error) {
      cleanupErrors.push(
        new Error(`Host project restoration failed: ${messageOf(error)}`, {
          cause: error,
        }),
      );
    }
    const errors = bodyFailed
      ? [
          new Error(`Scenario failed at ${phase}: ${messageOf(bodyError)}`, {
            cause: bodyError,
          }),
          ...cleanupErrors,
        ]
      : cleanupErrors;
    if (errors.length > 0)
      throw new AggregateError(
        errors,
        "Guest derived-save scenario or cleanup failed",
      );
    process.stdout.write("sharecut-3923-ui-derived-save: case completed\n");
  },
);

const pendingHosting: FeedView = {
  ...readyPodcastListing,
  item: {
    ...readyPodcastListing.item,
    "item.enclosure.url": {
      value: null,
      source: {
        kind: "pending",
        why: "Where will this be hosted?",
        fix: { kind: "input", key: "item.enclosure.url" },
      },
    },
  },
  findings: [
    {
      key: "item.enclosure.url",
      severity: "blocker",
      platform: null,
      message: "Where will this be hosted?",
      fix: { kind: "input", key: "item.enclosure.url" },
    },
  ],
};
const driftedNotes: FeedView = {
  ...readyPodcastListing,
  item: {
    ...readyPodcastListing.item,
    "item.notes": {
      value: "Synthetic notes from the earlier draft",
      source: { kind: "pinned", by: "person", drifted: true },
    },
  },
  findings: [
    {
      key: "item.notes",
      severity: "info",
      platform: null,
      message: "The chapter changed.",
      fix: null,
    },
  ],
  driftDetail: { "item.notes": "A chapter was renamed." },
};
test.describe("Podcast listing correction from XML", () => {
  test.use({ viewport: { width: 1280, height: 900 } });
  for (const scenario of [
    {
      label: "Add address",
      view: pendingHosting,
      control: "Edit episode hosting address",
      role: "textbox",
    },
    {
      label: "Review",
      view: driftedNotes,
      control: "Keep mine",
      role: "button",
    },
  ] as const) {
    test(`${scenario.label} reveals and focuses the Listing correction`, async ({
      page,
      isolatedProject,
      baseURL,
    }) => {
      const origin = new URL(baseURL!).origin;
      const writes: string[] = [];
      await page.route("**/*", async (route) => {
        const url = new URL(route.request().url());
        if (url.origin !== origin) return route.abort();
        if (url.pathname === "/api/feed" && route.request().method() === "GET")
          return route.fulfill({
            json: { view: scenario.view, itemXml: "<item/>" } satisfies Served,
          });
        if (
          url.pathname.startsWith("/api/feed") &&
          route.request().method() !== "GET"
        ) {
          writes.push(url.pathname);
          return route.abort();
        }
        return route.continue();
      });
      await openStageProject(page, isolatedProject, { stage: "deliver" });
      await openDeliverOutput(page, "Show notes and feed");
      const section = page.getByRole("region", { name: "Show notes and feed" });
      await section
        .getByRole("button", { name: "More for Show notes and feed" })
        .click();
      await page.getByRole("menuitem", { name: "XML", exact: true }).click();
      await expect(
        section.getByRole("region", { name: "Item XML" }),
      ).toBeVisible();
      await section
        .getByRole("button", { name: scenario.label, exact: true })
        .click();
      await expect(
        section.getByRole("region", { name: "Item XML" }),
      ).toHaveCount(0);
      await expect(
        section.getByRole("article", {
          name: "How it will look in a podcast app",
        }),
      ).toBeVisible();
      const target = section.getByRole(scenario.role, {
        name: scenario.control,
      });
      await expect(target).toBeFocused();
      await expect(target).toBeInViewport();
      expect(writes).toEqual([]);
    });
  }

  test("names what the feed file needs under Write feed file", async ({
    page,
    isolatedProject,
    baseURL,
  }) => {
    const origin = new URL(baseURL!).origin;
    const writes: string[] = [];
    const unwritten: FeedView = { ...pendingHosting, file: "none" };
    await page.route("**/*", async (route) => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === "/api/feed" && route.request().method() === "GET")
        return route.fulfill({
          json: { view: unwritten, itemXml: "<item/>" } satisfies Served,
        });
      if (
        url.pathname.startsWith("/api/feed") &&
        route.request().method() !== "GET"
      ) {
        writes.push(url.pathname);
        return route.abort();
      }
      return route.continue();
    });
    await openStageProject(page, isolatedProject, { stage: "deliver" });
    await openDeliverOutput(page, "Show notes and feed");
    const section = page.getByRole("region", { name: "Show notes and feed" });
    const write = section.getByRole("button", { name: "Write feed file" });
    await expect(write).toBeDisabled();
    const needs = section.getByRole("list", {
      name: "Needed for the feed file",
    });
    await expect(needs).toBeVisible();
    await expect(needs.getByRole("listitem")).toHaveText([
      /Episode hosting address/,
    ]);
    const writeBox = await write.boundingBox();
    const needsBox = await needs.boundingBox();
    expect(needsBox!.y).toBeLessThan(writeBox!.y);
    await expectSurfaceAxeClean(page, ".fd-foot");
    await needs
      .getByRole("button", { name: "Add address: Episode hosting address" })
      .click();
    const field = section.getByRole("textbox", {
      name: "Edit episode hosting address",
    });
    await expect(field).toBeFocused();
    await expect(field).toBeInViewport();
    expect(writes).toEqual([]);
  });
});

type ChapterPress = (target: Locator) => Promise<void>;

const chapterToast = (page: Page, text: string) =>
  page.locator(".ui-toast").filter({
    has: page.locator(".ui-toast-message", { hasText: text }),
  });

const chaptersRegion = (page: Page) =>
  page.getByRole("region", { name: "Chapters", exact: true });

async function focusedOutsideDeliverStage(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const active = document.activeElement;
    return (
      active !== null &&
      active !== document.body &&
      !active.classList.contains("dv-stage")
    );
  });
}

async function inputSelection(target: Locator): Promise<[number, number]> {
  return target.evaluate((el) => {
    const input = el as HTMLInputElement;
    return [input.selectionStart ?? -1, input.selectionEnd ?? -1];
  });
}

async function heldLabel(page: Page): Promise<string | null> {
  return page.evaluate(
    () => document.activeElement?.getAttribute("aria-label") ?? null,
  );
}

async function savedChapters(
  page: Page,
  projectPath: string,
): Promise<[number, string][] | null> {
  const response = await page.request.get(
    `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
  );
  if (!response.ok()) return null;
  return ((await response.json()) as ProjectView).chapters.map((c) => [
    c.time,
    c.title,
  ]);
}

async function insideViewport(page: Page, target: Locator): Promise<boolean> {
  const box = await target.boundingBox();
  const size = page.viewportSize();
  if (!box || !size) return false;
  return (
    box.y >= 0 &&
    box.y + box.height <= size.height &&
    box.x >= 0 &&
    box.x + box.width <= size.width
  );
}

async function chapterGuardScenario(
  page: Page,
  projectPath: string,
  press: ChapterPress,
  withShiftC: boolean,
): Promise<void> {
  await recordLiveLog(page);
  let releaseFeed!: () => void;
  const feedHeld = new Promise<void>((resolve) => {
    releaseFeed = resolve;
  });
  await page.route(
    /\/api\/feed\?/,
    async (route) => {
      if (route.request().method() === "GET") await feedHeld;
      await route.continue();
    },
    { times: 1 },
  );
  const feedDone = page.waitForResponse(
    (res) =>
      res.url().includes("/api/feed?") && res.request().method() === "GET",
  );
  await openStageProject(page, projectPath, { stage: "deliver" });
  await openDeliverOutput(page, "Chapters");
  const region = chaptersRegion(page);
  const addButton = region.getByRole("button", { name: "Add at playhead" });

  await press(addButton);
  const firstTitle = region.getByRole("textbox", {
    name: "Title of Chapter 1",
  });
  await expect(firstTitle).toBeFocused();
  releaseFeed();
  if (await isPhoneShell(page)) {
    await feedDone;
  } else {
    await expect(
      deliverRow(page, "Show notes and feed"),
    ).not.toHaveAccessibleName(/Loading the listing/);
  }
  await expect(page.locator(".fd-loading")).toHaveCount(0);
  expect(await inputSelection(firstTitle)).toEqual([0, 9]);
  await expect.poll(() => insideViewport(page, firstTitle)).toBe(true);
  await expect
    .poll(async () =>
      (await liveLog(page)).some((t) => t.includes("Added Chapter 1 at 0:00")),
    )
    .toBe(true);
  const firstTime = region.getByRole("spinbutton", {
    name: "Time of Chapter 1",
  });
  await expect(firstTime).toHaveText("0:00.0");
  await expect(firstTime).toHaveAttribute("aria-valuetext", "0:00.0");

  await page.keyboard.type("Intro");
  await page.keyboard.press("Enter");
  const introTitle = region.getByRole("textbox", { name: "Title of Intro" });
  await expect(introTitle).toHaveValue("Intro");
  await expect
    .poll(() => savedChapters(page, projectPath), { timeout: 15_000 })
    .toEqual([[0, "Intro"]]);

  const size = page.viewportSize();
  if (!size) throw new Error("No viewport size");
  const flipped =
    size.width > 767
      ? { width: 700, height: size.height }
      : { width: size.height, height: size.width };
  const stage = page.locator(".dv-stage");
  const layoutOf = (box: { width: number }) =>
    box.width > 767 ? "wide" : "phone";
  const playFromIntro = region.getByRole("button", {
    name: "Play from Intro",
  });
  for (const box of [flipped, size]) {
    await playFromIntro.focus();
    await expect(playFromIntro).toBeFocused();
    await page.setViewportSize(box);
    await expect(stage).toHaveAttribute("data-layout", layoutOf(box));
    if (layoutOf(box) === "wide") await openDeliverOutput(page, "Chapters");
    await expect(playFromIntro).toBeVisible();
    await expect(introTitle).not.toBeFocused();
    expect(await heldLabel(page)).not.toBe("Title of Intro");
  }

  await press(addButton);
  await expect(region.locator(".dv-chapter")).toHaveCount(1);
  const introTime = region.getByRole("spinbutton", { name: "Time of Intro" });
  await expect(introTime).toBeFocused();
  const taken = chapterToast(page, "Intro already starts at 0:00");
  await expect(taken).toBeVisible();
  await expectFitsViewport(page, taken);
  await expect
    .poll(() => liveLog(page))
    .toContain("Intro already starts at 0:00");

  await introTitle.fill("");
  await introTitle.press("Enter");
  await expect(introTitle).toHaveValue("Intro");
  await expect(
    chapterToast(page, "A chapter needs a title. Kept Intro"),
  ).toBeVisible();
  await expect
    .poll(() => liveLog(page))
    .toContain("A chapter needs a title. Kept Intro");

  if (withShiftC) {
    const before = (await liveLog(page)).length;
    await addButton.focus();
    await page.keyboard.press("Shift+C");
    await expect
      .poll(async () => (await liveLog(page)).slice(before))
      .toContain("Intro already starts at 0:00");
    await expect(introTime).toBeFocused();
    await expect(region.locator(".dv-chapter")).toHaveCount(1);
    await expect(
      chapterToast(page, "Intro already starts at 0:00"),
    ).toBeVisible();
  }

  await press(region.getByRole("button", { name: "Remove Intro" }));
  await expect(region.locator(".dv-chapter")).toHaveCount(0);
  await press(
    chapterToast(page, "Removed Intro").getByRole("button", { name: "Undo" }),
  );
  await expect(introTime).toBeFocused();
  await expect
    .poll(async () => {
      const log = await liveLog(page);
      return (
        log.includes("Removed Intro") &&
        log.lastIndexOf("Restored Intro") > log.lastIndexOf("Removed Intro")
      );
    })
    .toBe(true);
  expect(await focusedOutsideDeliverStage(page)).toBe(true);

  await expect
    .poll(() => savedChapters(page, projectPath), { timeout: 15_000 })
    .toEqual([[0, "Intro"]]);
  await expect(introTime).toBeFocused();

  await expectPageAxeClean(page, ".dv-stage");
}

test.describe("Deliver chapter guards on desktop", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("refuses a taken second and a blank title, and Undo lands on the time", async ({
    page,
    isolatedProject,
  }) => {
    await chapterGuardScenario(
      page,
      isolatedProject,
      (target) => target.click(),
      true,
    );
  });
});

test.describe("Deliver chapter guards on a phone", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
  });

  test("refuses a taken second and a blank title, and Undo lands on the time", async ({
    page,
    isolatedProject,
  }) => {
    await chapterGuardScenario(
      page,
      isolatedProject,
      (target) => target.tap(),
      false,
    );
  });
});

async function startAtRootFont(page: Page, px: number): Promise<void> {
  await page.addInitScript((font) => {
    const apply = () => {
      if (!document.documentElement) return false;
      document.documentElement.style.fontSize = font;
      return true;
    };
    if (apply()) return;
    const observer = new MutationObserver(() => {
      if (apply()) observer.disconnect();
    });
    observer.observe(document, { childList: true });
  }, `${px}px`);
}

async function expectToastClearOfPlayer(
  page: Page,
  toast: Locator,
  maxShare: number,
): Promise<void> {
  const size = page.viewportSize();
  if (!size) throw new Error("No viewport size");
  await toast.evaluate((el) =>
    Promise.allSettled(
      el.getAnimations({ subtree: true }).map((a) => a.finished),
    ),
  );
  const bar = await page.locator(".stage-frame-player").boundingBox();
  const box = await toast.boundingBox();
  if (!bar || !box) throw new Error("No toast or Player box");
  expect(box.height).toBeLessThanOrEqual(size.height * maxShare);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.y + box.height).toBeLessThanOrEqual(bar.y + 1);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(size.width);
}

test.describe("Deliver chapter toasts on a 320x568 phone", () => {
  test.use({
    viewport: { width: 320, height: 568 },
    hasTouch: true,
    isMobile: true,
  });

  for (const fontSize of [32, 16]) {
    test(`fit above the Player with Undo in reach at ${fontSize}px root text`, async ({
      page,
      isolatedProject,
    }) => {
      const large = fontSize === 32;
      await recordLiveLog(page);
      await startAtRootFont(page, fontSize);
      await openStageProject(page, isolatedProject, { stage: "deliver" });
      await openDeliverOutput(page, "Chapters");
      const region = chaptersRegion(page);
      const addButton = region.getByRole("button", { name: "Add at playhead" });
      await addButton.tap();
      await expect(
        region.getByRole("textbox", { name: "Title of Chapter 1" }),
      ).toBeFocused();
      await page.keyboard.type("Closing thoughts");
      await page.keyboard.press("Enter");
      const title = region.getByRole("textbox", {
        name: "Title of Closing thoughts",
      });
      await expect(title).toHaveValue("Closing thoughts");
      await expect
        .poll(() => savedChapters(page, isolatedProject), { timeout: 15_000 })
        .toEqual([[0, "Closing thoughts"]]);

      await addButton.tap();
      const taken = chapterToast(
        page,
        "Closing thoughts already starts at 0:00",
      );
      await expect(taken).toBeVisible();
      await expectToastClearOfPlayer(page, taken, large ? 0.25 : 1);
      const takenDismiss = taken.getByRole("button", { name: "Dismiss" });
      await expect(takenDismiss).toBeVisible();
      if (large) {
        expect(await insideViewport(page, takenDismiss)).toBe(true);
        const rootPx = await page.evaluate(() =>
          Number.parseFloat(
            getComputedStyle(document.documentElement).fontSize,
          ),
        );
        expect(
          (await takenDismiss.boundingBox())?.height,
        ).toBeGreaterThanOrEqual(2.75 * rootPx - 0.5);
      }
      await takenDismiss.tap();
      await expect(taken).toBeHidden();

      await title.fill("");
      await title.press("Enter");
      const blank = chapterToast(
        page,
        "A chapter needs a title. Kept Closing thoughts",
      );
      await expect(blank).toBeVisible();
      await expectToastClearOfPlayer(page, blank, large ? 0.25 : 1);
      const blankMessage = blank.locator(".ui-toast-message");
      const blankDismiss = blank.getByRole("button", { name: "Dismiss" });
      await expect(blankDismiss).toBeVisible();
      expect(await insideViewport(page, blankDismiss)).toBe(true);
      if (large) {
        expect(
          await blankMessage.evaluate((el) => {
            const style = getComputedStyle(el);
            const line =
              Number.parseFloat(style.lineHeight) ||
              1.2 * Number.parseFloat(style.fontSize);
            return el.clientHeight - line;
          }),
        ).toBeGreaterThanOrEqual(0);
      } else {
        expect(
          await blankMessage.evaluate(
            (el) => el.scrollHeight - el.clientHeight,
          ),
        ).toBeLessThanOrEqual(1);
      }

      await region
        .getByRole("button", { name: "Remove Closing thoughts" })
        .tap();
      const removed = chapterToast(page, "Removed Closing thoughts");
      await expect(removed).toBeVisible();
      await expectToastClearOfPlayer(page, removed, large ? 0.25 : 1);
      const undo = removed.getByRole("button", { name: "Undo" });
      await expect(undo).toBeVisible();
      expect(await insideViewport(page, undo)).toBe(true);
      await expect(
        removed.getByRole("button", { name: "Dismiss" }),
      ).toBeVisible();
      await undo.tap();
      await expect
        .poll(async () => {
          const log = await liveLog(page);
          return (
            log.includes("Removed Closing thoughts") &&
            log.lastIndexOf("Restored Closing thoughts") >
              log.lastIndexOf("Removed Closing thoughts")
          );
        })
        .toBe(true);
      await expect(region.locator(".dv-chapter")).toHaveCount(1);
    });
  }
});

for (const phone of [false, true]) {
  test(`${phone ? "phone" : "wide"} host feed chapter warning opens and focuses Chapters`, async ({
    page,
    isolatedProject,
    baseURL,
  }) => {
    if (phone) await page.setViewportSize({ width: 390, height: 844 });
    const origin = new URL(baseURL!).origin;
    const view: FeedView = {
      ...readyPodcastListing,
      findings: [
        {
          key: "item.chapters",
          severity: "warn",
          platform: null,
          message: "A chapter has no title",
          fix: null,
        },
      ],
    };
    await page.route("**/api/feed*", async (route) => {
      const url = new URL(route.request().url());
      if (
        url.origin === origin &&
        url.pathname === "/api/feed" &&
        route.request().method() === "GET"
      )
        return route.fulfill({
          json: { view, itemXml: "<item/>" } satisfies Served,
        });
      return route.continue();
    });
    await openStageProject(page, isolatedProject, { stage: "deliver" });
    await openDeliverOutput(page, "Show notes and feed");
    const feed = page.getByRole("region", {
      name: "Show notes and feed",
    });
    await feed
      .getByRole("button", { name: /^Edit chapters/ })
      .first()
      .click();
    const region = page.getByRole("region", {
      name: "Chapters",
      exact: true,
    });
    const chapters = region.getByRole("heading", {
      name: "Chapters",
      exact: true,
    });
    await expect(chapters).toBeVisible();
    await expect(chapters).toBeFocused();
    if (phone) {
      await expect(
        page.getByRole("button", { name: "Back to Show notes and feed" }),
      ).toBeVisible();
    } else {
      await expect(deliverRow(page, "Chapters")).toHaveAttribute(
        "aria-current",
        "true",
      );
    }
    await expect(
      page.getByRole("region", { name: "Deliver", exact: true }),
    ).toBeVisible();
  });
}
