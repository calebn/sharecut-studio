import {
  devices,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { e2eProjectPath } from "../e2e/env";
import { openHostProject } from "../e2e/overlayReachability";
import { openProjectWithPreparedPlayback, setAudition } from "../e2e/stageNav";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";
import {
  buildGridProgram,
  CAMERA_COUNT,
  stubNineCameraVideoStudio,
} from "./videoGrid9upFixtures";

// Borrow phone viewport and touch traits without overriding each project's pinned engine.
const { defaultBrowserType: _phoneEngine, ...phone } = devices["iPhone 13"];

/** Subpixel rounding can place a right edge a fraction past the viewport. */
const SUBPIXEL_TOLERANCE = 1;

async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const dims = await page.evaluate(() => {
    const sheets = [
      ...document.querySelectorAll<HTMLElement>(".sys-sheet-scroll"),
    ];
    return [document.documentElement, ...sheets].map((el) => ({
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }));
  });
  for (const box of dims) {
    expect(box.scrollWidth).toBeLessThanOrEqual(
      box.clientWidth + SUBPIXEL_TOLERANCE,
    );
  }
}

type Rect = {
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
};

function groupRows(boxes: readonly Rect[]): Rect[][] {
  const sorted = [...boxes].sort((a, b) => a.y - b.y || a.x - b.x);
  const rows: Rect[][] = [];
  for (const box of sorted) {
    const row = rows.find((group) => Math.abs(group[0]!.y - box.y) <= 4);
    if (row) {
      row.push(box);
      row.sort((a, b) => a.x - b.x);
    } else {
      rows.push([box]);
    }
  }
  return rows;
}

function rectsOverlap(a: Rect, b: Rect): boolean {
  const margin = 1;
  return (
    a.x + margin < b.x + b.width &&
    a.x + a.width - margin > b.x &&
    a.y + margin < b.y + b.height &&
    a.y + a.height - margin > b.y
  );
}

async function expectGridGeometry(
  stage: Locator,
  expectedCount: number,
  expectedRowCounts: readonly number[],
): Promise<void> {
  const slots = stage.locator('.video-monitor-slot[data-slot-kind="camera"]');
  await expect(slots).toHaveCount(expectedCount);
  await expect(
    stage.locator('.video-monitor-slot[data-slot-kind="slate"]'),
  ).toHaveCount(0);

  const stageBox = await stage.boundingBox();
  expect(stageBox).not.toBeNull();
  const boxes: Rect[] = [];
  for (let i = 0; i < expectedCount; i += 1) {
    const box = await slots.nth(i).boundingBox();
    expect(box).not.toBeNull();
    expect(box!.width).toBeGreaterThan(20);
    expect(box!.height).toBeGreaterThan(15);
    expect(box!.x).toBeGreaterThanOrEqual(stageBox!.x - SUBPIXEL_TOLERANCE);
    expect(box!.y).toBeGreaterThanOrEqual(stageBox!.y - SUBPIXEL_TOLERANCE);
    expect(box!.x + box!.width).toBeLessThanOrEqual(
      stageBox!.x + stageBox!.width + SUBPIXEL_TOLERANCE,
    );
    expect(box!.y + box!.height).toBeLessThanOrEqual(
      stageBox!.y + stageBox!.height + SUBPIXEL_TOLERANCE,
    );
    boxes.push(box!);
  }

  for (let i = 0; i < boxes.length; i += 1) {
    for (let j = i + 1; j < boxes.length; j += 1) {
      expect(rectsOverlap(boxes[i]!, boxes[j]!)).toBe(false);
    }
  }

  const rows = groupRows(boxes);
  expect(rows.map((row) => row.length)).toEqual([...expectedRowCounts]);

  // Verify centered short last row when count isn't divisible by 3 (e.g. 5-up).
  if (expectedCount === 5 && rows[0] && rows[1]) {
    const firstRowMid = (rows[0][0]!.x + rows[0][2]!.x + rows[0][2]!.width) / 2;
    const secondRowMid =
      (rows[1][0]!.x + rows[1][1]!.x + rows[1][1]!.width) / 2;
    expect(Math.abs(firstRowMid - secondRowMid)).toBeLessThanOrEqual(4);
  }
}

type SlotVideoSnapshot = {
  readonly activeSrc: string | null;
  readonly readyState: number;
  readonly hasError: boolean;
  readonly videoWidth: number;
  readonly upcomingAutoSrc: string | null;
};

async function readSlotVideos(stage: Locator): Promise<SlotVideoSnapshot[]> {
  return stage
    .locator('.video-monitor-slot[data-slot-kind="camera"]')
    .evaluateAll((slots) =>
      slots.map((slot) => {
        const videos = [...slot.querySelectorAll("video")];
        const active =
          videos.find((video) => !video.hasAttribute("data-pending")) ?? null;
        const upcoming =
          videos.find(
            (video) =>
              video !== active && video.getAttribute("preload") === "auto",
          ) ?? null;
        return {
          activeSrc: active?.getAttribute("src") ?? null,
          readyState: active?.readyState ?? 0,
          hasError: active?.error != null,
          videoWidth: active?.videoWidth ?? 0,
          upcomingAutoSrc: upcoming?.getAttribute("src") ?? null,
        };
      }),
    );
}

type PrefetchState = { urls: Set<string>; observer: MutationObserver };

async function installPrefetchObserver(stage: Locator): Promise<void> {
  await stage.evaluate((root) => {
    const win = window as unknown as { __l4Prefetch?: PrefetchState };
    win.__l4Prefetch?.observer.disconnect();
    const urls = new Set<string>();
    const scan = () => {
      for (const slot of root.querySelectorAll(
        '.video-monitor-slot[data-slot-kind="camera"]',
      )) {
        const videos = [...slot.querySelectorAll("video")];
        const active = videos.find((v) => !v.hasAttribute("data-pending"));
        const upcoming = videos.find(
          (v) => v !== active && v.getAttribute("preload") === "auto",
        );
        const activeSrc = active?.getAttribute("src") ?? "";
        const upcomingSrc = upcoming?.getAttribute("src") ?? "";
        if (
          activeSrc.includes("/360p/0000.mp4") &&
          upcomingSrc.includes("/360p/0001.mp4")
        ) {
          urls.add(upcomingSrc);
        }
      }
    };
    scan();
    const observer = new MutationObserver(scan);
    observer.observe(root, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["src", "preload", "data-pending"],
    });
    win.__l4Prefetch = { urls, observer };
  });
}

async function readPrefetchedUrls(
  page: Page,
  disconnect = false,
): Promise<string[]> {
  return page.evaluate((shouldDisconnect) => {
    const win = window as unknown as { __l4Prefetch?: PrefetchState };
    const state = win.__l4Prefetch;
    if (!state) return [];
    if (shouldDisconnect) state.observer.disconnect();
    return [...state.urls].sort();
  }, disconnect);
}

async function collectBoxes(locator: Locator): Promise<Rect[]> {
  const count = await locator.count();
  const boxes: Rect[] = [];
  for (let i = 0; i < count; i += 1) {
    const box = await locator.nth(i).boundingBox();
    expect(box).not.toBeNull();
    boxes.push(box!);
  }
  return boxes;
}

test.describe("5-up to 9-up grid compat (Chromium & WebKit)", () => {
  test("renders 5-up, 6-up, and 9-up grid layouts in VideoMonitor with expected row geometry, zero overflow, and axe clean on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    await stubNineCameraVideoStudio(page, buildGridProgram(CAMERA_COUNT));
    await openHostProject(page);

    await page.getByRole("button", { name: "Video", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await expect(dialog).toBeVisible();

    const monitor = dialog.getByRole("region", { name: "Video monitor" });
    await expect(monitor).toBeVisible();
    const layoutGroup = monitor.getByRole("group", { name: "Monitor layout" });
    const stage = monitor.locator(".video-monitor-stage");

    for (const [label, layoutAttr, count, rows] of [
      ["5-up", "grid_5up", 5, [3, 2]],
      ["6-up", "grid_6up", 6, [3, 3]],
      ["9-up", "grid_9up", 9, [3, 3, 3]],
    ] as const) {
      await layoutGroup
        .getByRole("button", { name: label, exact: true })
        .click();
      await expect(stage).toHaveAttribute("data-layout", layoutAttr);
      await expectGridGeometry(stage, count, rows);
      await expectNoHorizontalOverflow(page);
    }

    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }
    expect(pageErrors).toEqual([]);
  });

  test("advances 9-up grid playback across a proxy piece boundary with early-next-piece fetch, zero slates, and zero blank tiles on Chromium and WebKit", async ({
    page,
  }, testInfo) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    const badResponses: string[] = [];
    page.on("response", (res) => {
      if (res.status() >= 400) {
        badResponses.push(
          `${res.status()} ${new URL(res.url()).pathname}${new URL(res.url()).search}`,
        );
      }
    });
    page.on("requestfailed", (req) => {
      const reason = req.failure()?.errorText ?? "?";
      if (/ERR_ABORTED|cancell?ed/i.test(reason)) return;
      badResponses.push(`FAILED(${reason}) ${new URL(req.url()).pathname}`);
    });

    const stub = await stubNineCameraVideoStudio(page, null);
    await openProjectWithPreparedPlayback(page, e2eProjectPath);
    const originalManifest = page.waitForResponse((response) => {
      const url = new URL(response.url());
      return (
        response.request().method() === "GET" &&
        url.pathname === "/api/proxy/manifest" &&
        url.searchParams.get("mode") === "original" &&
        response.ok()
      );
    });
    await setAudition(page, "raw");
    await originalManifest;

    await page.getByRole("button", { name: "Video", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await expect(dialog).toBeVisible();

    const monitor = dialog.getByRole("region", { name: "Video monitor" });
    const layoutGroup = monitor.getByRole("group", { name: "Monitor layout" });
    const stage = monitor.locator(".video-monitor-stage");

    await layoutGroup
      .getByRole("button", { name: "9-up", exact: true })
      .click();
    await expect(stage).toHaveAttribute("data-layout", "grid_9up");
    await expectGridGeometry(stage, CAMERA_COUNT, [3, 3, 3]);
    const reqOffsetAtNineUp = stub.assetRequests.length;

    // Wait for all 9 paused slots to decode 0000.mp4 with zero 0001.mp4 prefetch.
    await expect
      .poll(
        async () => {
          const snapshots = await readSlotVideos(stage);
          return (
            snapshots.length === CAMERA_COUNT &&
            snapshots.every(
              (s) =>
                s.activeSrc?.includes("/360p/0000.mp4") === true &&
                !s.hasError &&
                s.readyState >= 2 &&
                s.videoWidth > 0 &&
                s.upcomingAutoSrc === null,
            )
          );
        },
        { timeout: 15_000 },
      )
      .toBe(true);
    expect(
      stub.assetRequests
        .slice(reqOffsetAtNineUp)
        .filter((p) => p.includes("/360p/0001.mp4")),
    ).toEqual([]);

    await installPrefetchObserver(stage);
    const reqOffsetBeforePlay = stub.assetRequests.length;

    // Start real playback inside Video studio and watch piece 0 -> piece 1 transition.
    const playButton = dialog.getByRole("button", {
      name: "Play",
      exact: true,
    });
    await playButton.click();
    await expect(
      dialog.getByRole("button", { name: "Pause", exact: true }),
    ).toBeVisible();

    const playStartedMs = Date.now();
    await expect
      .poll(async () => (await readPrefetchedUrls(page)).length, {
        timeout: 10_000,
      })
      .toBe(CAMERA_COUNT);
    await expect
      .poll(
        () =>
          new Set(
            stub.assetRequests
              .slice(reqOffsetBeforePlay)
              .filter((p) => p.includes("/360p/0001.mp4")),
          ).size,
        { timeout: 10_000 },
      )
      .toBe(CAMERA_COUNT);
    const prefetchMs = Date.now() - playStartedMs;
    const prefetchedUrls = await readPrefetchedUrls(page, true);
    expect(prefetchedUrls).toHaveLength(CAMERA_COUNT);

    let handoffDoneMs = 0;
    await expect
      .poll(
        async () => {
          const snapshots = await readSlotVideos(stage);
          const ready =
            snapshots.length === CAMERA_COUNT &&
            snapshots.every(
              (s) =>
                s.activeSrc?.includes("/360p/0001.mp4") === true &&
                !s.hasError &&
                s.readyState >= 2 &&
                s.videoWidth > 0,
            );
          if (ready && handoffDoneMs === 0) {
            handoffDoneMs = Date.now();
          }
          return ready;
        },
        { timeout: 15_000 },
      )
      .toBe(true);

    const elapsedMs = handoffDoneMs - playStartedMs;
    testInfo.annotations.push({
      type: "piece-boundary-timing",
      description: `9-up prefetch=${prefetchMs}ms handoff=${elapsedMs}ms`,
    });

    await expect(
      stage.locator('.video-monitor-slot[data-slot-kind="slate"]'),
    ).toHaveCount(0);
    expect(
      stub.assetRequests
        .slice(reqOffsetAtNineUp)
        .filter((p) => p.includes("/540p/")),
    ).toEqual([]);
    expect(badResponses).toEqual([]);

    await dialog.getByRole("button", { name: "Pause", exact: true }).click();
    await expect(playButton).toBeVisible();
    await expectNoHorizontalOverflow(page);
    expect(pageErrors).toEqual([]);
  });

  test.describe("phone", () => {
    test.use(phone);

    test("wraps 6-up and 9-up grids and toolbar controls cleanly on a 390x844 phone viewport with zero overflow and axe clean on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      const pageErrors: Error[] = [];
      page.on("pageerror", (error) => pageErrors.push(error));

      await stubNineCameraVideoStudio(page, buildGridProgram(CAMERA_COUNT));
      await openHostProject(page);

      await page.getByRole("button", { name: "Video", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Video studio" });
      await expect(dialog).toBeVisible();

      const phonePanel = dialog.getByRole("region", {
        name: "Phone video controls",
      });
      await expect(phonePanel).toBeVisible();

      // Angle tiles wrap across multiple rows cleanly inside 390px.
      const angleButtons = phonePanel.locator(
        ".phone-video-angles-grid > button",
      );
      expect(await angleButtons.count()).toBeGreaterThanOrEqual(CAMERA_COUNT);
      const angleBoxes = await collectBoxes(angleButtons);
      for (const box of angleBoxes) {
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(390 + SUBPIXEL_TOLERANCE);
        expect(box.height).toBeGreaterThanOrEqual(43.5);
      }
      expect(groupRows(angleBoxes).length).toBeGreaterThanOrEqual(2);

      // Mini preview in Controls renders the 9-up Program frame cleanly in 3x3 rows.
      await dialog.getByRole("radio", { name: "Mini", exact: true }).click();
      const phoneStage = phonePanel.locator(".phone-video-preview-stage");
      await expect(phoneStage).toBeVisible();
      await expectGridGeometry(phoneStage, CAMERA_COUNT, [3, 3, 3]);
      await expectNoHorizontalOverflow(page);

      // Switch to Workspace -> Monitor and verify toolbar wrapping + 6-up / 9-up grid geometry.
      await dialog
        .getByRole("radio", { name: "Workspace", exact: true })
        .click();
      const monitor = dialog.getByRole("region", { name: "Video monitor" });
      await expect(monitor).toBeVisible();

      const layoutGroup = monitor.getByRole("group", {
        name: "Monitor layout",
      });
      await expect(layoutGroup).toBeVisible();
      const layoutButtons = layoutGroup.getByRole("button");
      expect(await layoutButtons.count()).toBeGreaterThanOrEqual(10);
      expect(
        groupRows(await collectBoxes(layoutButtons)).length,
      ).toBeGreaterThanOrEqual(2);

      const stage = monitor.locator(".video-monitor-stage");
      await layoutGroup
        .getByRole("button", { name: "6-up", exact: true })
        .click();
      await expect(stage).toHaveAttribute("data-layout", "grid_6up");
      await expectGridGeometry(stage, 6, [3, 3]);
      await expectNoHorizontalOverflow(page);

      await layoutGroup
        .getByRole("button", { name: "9-up", exact: true })
        .click();
      await expect(stage).toHaveAttribute("data-layout", "grid_9up");
      await expectGridGeometry(stage, 9, [3, 3, 3]);
      await expectNoHorizontalOverflow(page);

      // Portrait 9:16 wraps 9-up to 2-across rows (2, 2, 2, 2, 1) cleanly on phone.
      await monitor
        .getByRole("group", { name: "Monitor aspect ratio" })
        .getByRole("button", { name: "9:16", exact: true })
        .click();
      await expectGridGeometry(stage, 9, [2, 2, 2, 2, 1]);
      await expectNoHorizontalOverflow(page);

      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }
      expect(pageErrors).toEqual([]);
    });
  });
});
