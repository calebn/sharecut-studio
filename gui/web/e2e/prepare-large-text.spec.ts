import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { assertDisposableE2eProject, e2eProjectPath } from "./env";
import { createEpisodeFromHome, openHome } from "./home";
import { expectNoHorizontalScroll, mockBootstrap, ROWS } from "./modelsMock";
import { setRootFontSize } from "./rootFontSize";
import { switchE2eProject } from "./shareableProject";
import { goToStage, openPanel, openProject } from "./stageNav";

test.use({
  viewport: { width: 390, height: 844 },
  hasTouch: true,
  isMobile: true,
});

const HALF_OF_SCREEN = 422;
const LABEL_GAP = 8;

interface Chrome {
  folded: boolean;
  header: number;
  tabs: number;
  player: number;
  body: number;
  handoff: number;
  list: number;
}

async function chrome(page: Page): Promise<Chrome> {
  return page.evaluate(() => {
    const height = (selector: string) =>
      document.querySelector(selector)?.getBoundingClientRect().height ?? 0;
    const body = height(".stage-frame-body");
    const handoff = height(".sys-prepare-handoff");
    return {
      folded: "frameShort" in document.documentElement.dataset,
      header: height(".stage-frame-header"),
      tabs: height(".stage-frame-tabs"),
      player: height(".stage-frame-player"),
      body,
      handoff,
      list: body - handoff,
    };
  });
}

async function settle(page: Page): Promise<void> {
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        let frames = 0;
        const tick = () => {
          frames += 1;
          if (frames >= 4) resolve();
          else requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
      }),
  );
}

async function expectUnfolded(page: Page): Promise<void> {
  await settle(page);
  await expect.poll(async () => (await chrome(page)).folded).toBe(false);
  await settle(page);
  expect((await chrome(page)).folded).toBe(false);
}

async function labelGaps(page: Page): Promise<number[]> {
  return page.evaluate(() => {
    const spans = [
      ...document.querySelectorAll(".stage-frame-tabs .sys-stage-label"),
    ].map((label) => {
      const range = document.createRange();
      range.selectNodeContents(label);
      return range.getBoundingClientRect();
    });
    return spans.slice(1).map((box, index) => box.left - spans[index]!.right);
  });
}

async function isCovered(page: Page, name: string): Promise<boolean> {
  const control = page.getByRole("button", { name, exact: true });
  await expect(control).toBeVisible();
  return control.evaluate((element) => {
    const box = element.getBoundingClientRect();
    const frame = document
      .querySelector(".stage-frame-body")!
      .getBoundingClientRect();
    const handoff = document
      .querySelector(".sys-prepare-handoff")
      ?.getBoundingClientRect();
    const floor = Math.min(frame.bottom, handoff?.top ?? frame.bottom);
    if (box.top < frame.top - 0.5 || box.bottom > floor + 0.5) return true;
    const hit = document.elementFromPoint(
      box.left + box.width / 2,
      box.top + box.height / 2,
    );
    return !(hit && element.contains(hit));
  });
}

async function scrollNearest(page: Page, control: Locator): Promise<void> {
  await page.locator(".stage-host").evaluate((host) => {
    host.scrollTop = 0;
  });
  await control.evaluate((element) => {
    element.scrollIntoView({ block: "nearest" });
  });
}

async function askForTheMissingModel(page: Page): Promise<void> {
  await mockBootstrap(page, { rows: ROWS.map((row) => ({ ...row })) });
  const whisper = ROWS.find((row) => row.id === "whisper")!;
  await page.route("**/api/pipeline/run", async (route) => {
    if (route.request().method() !== "POST") {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 409,
      headers: { "X-Sharecut-Error-Code": "model_needed" },
      json: {
        detail: {
          detail: `Needs ${whisper.label}; ask to download it.`,
          model: {
            id: whisper.id,
            model: whisper.model,
            label: whisper.label,
            purpose: whisper.purpose,
            size: whisper.size,
            size_bytes: whisper.size_bytes,
            command: "podcast bootstrap",
            state: "missing",
          },
        },
      },
    });
  });
}

test("at 200% text a loaded Prepare keeps at least half the phone screen for its list", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath, { stage: "prepare" });
  await setRootFontSize(page, 32);
  const handoff = page.locator(".sys-prepare-handoff");
  await expect(handoff).toBeVisible();
  await expect
    .poll(async () => (await chrome(page)).list)
    .toBeGreaterThanOrEqual(HALF_OF_SCREEN);
  await expect(handoff).toHaveCSS("position", "sticky");
  await expect(handoff).toBeInViewport({ ratio: 1 });
  await expectNoHorizontalScroll(page);
});

test("at 200% text the stage tabs that stay do not touch", async ({ page }) => {
  await openProject(page, e2eProjectPath, { stage: "prepare" });
  await setRootFontSize(page, 32);
  await goToStage(page, "deliver");
  await expect(page.locator(".stage-frame-tabs")).toBeVisible();
  const gaps = await labelGaps(page);
  expect(gaps).toHaveLength(4);
  for (const gap of gaps) {
    expect(gap).toBeGreaterThanOrEqual(LABEL_GAP);
  }
  await expectNoHorizontalScroll(page);
});

test("at 200% text the model-need card shows Manage and Get with nothing over them", async ({
  page,
}) => {
  await askForTheMissingModel(page);
  await openProject(page, e2eProjectPath, { stage: "prepare" });
  await setRootFontSize(page, 32);
  await openPanel(page, "pipeline");
  await page.getByRole("button", { name: /^Advanced/ }).click();
  await page
    .getByRole("button", { name: "More for Transcribe each track" })
    .click();
  await page.getByRole("menuitem", { name: "Run again from here" }).click();
  const get = page.getByRole("button", { name: "Get the transcription model" });
  const manage = page.getByRole("button", {
    name: "Manage models",
    exact: true,
  });
  await expect(get).toBeVisible();
  await expect
    .poll(async () => {
      await scrollNearest(page, get);
      return (
        (await isCovered(page, "Get the transcription model")) ||
        (await isCovered(page, "Manage models"))
      );
    })
    .toBe(false);
  expect(await isCovered(page, "Get the transcription model")).toBe(false);
  expect(await isCovered(page, "Manage models")).toBe(false);
  await expect
    .poll(async () => {
      await scrollNearest(page, manage);
      return isCovered(page, "Manage models");
    })
    .toBe(false);
  expect(await isCovered(page, "Manage models")).toBe(false);
  await expectNoHorizontalScroll(page);
});

test("at 200% text an empty Prepare reaches the Import tile choices", async ({
  page,
}) => {
  assertDisposableE2eProject(e2eProjectPath);
  const workspaceDir = fs.mkdtempSync(
    path.join(os.tmpdir(), "sharecut-e2e-large-text-"),
  );
  let registered = false;
  try {
    registered = registerE2eCleanupWorkspace(workspaceDir);
    if (!registered) {
      throw new Error("E2E workspace cleanup registration unavailable");
    }
    await openHome(page);
    await createEpisodeFromHome(page, { name: "Large text QA", workspaceDir });
    await page.keyboard.press("Escape");
    await goToStage(page, "prepare");
    await setRootFontSize(page, 32);
    const tile = page.getByRole("button", { name: /^Import audio/ }).first();
    await expect(page.locator("html")).toHaveAttribute("data-frame-short", "");
    await expect.poll(async () => (await chrome(page)).tabs).toBe(0);
    await expect
      .poll(async () => (await chrome(page)).body)
      .toBeGreaterThanOrEqual(HALF_OF_SCREEN + 100);
    await tile.scrollIntoViewIfNeeded();
    await expect(tile).toBeInViewport({ ratio: 1 });
    await expectNoHorizontalScroll(page);
  } finally {
    try {
      await page.close();
    } finally {
      try {
        await switchE2eProject(e2eProjectPath);
      } finally {
        if (!registered) {
          fs.rmSync(workspaceDir, { recursive: true, force: true });
        }
      }
    }
  }
});

test("at 16 px text nothing about the Prepare frame moved", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath, { stage: "prepare" });
  await setRootFontSize(page, 16);
  await expect(page.locator(".sys-prepare-handoff")).toBeVisible();
  await expectUnfolded(page);
  const sizes = await chrome(page);
  expect(sizes.header).toBe(45);
  expect(sizes.tabs).toBe(56);
  expect(sizes.player).toBe(56);
  expect(Math.round(sizes.list)).toBe(614);
  for (const gap of await labelGaps(page)) {
    expect(gap).toBeGreaterThanOrEqual(40);
  }
  await expectNoHorizontalScroll(page);
});

test("at 200% text the folded Prepare header on a phone keeps two rows", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath, { stage: "prepare" });
  await setRootFontSize(page, 32);
  await expect(page.locator("html")).toHaveAttribute("data-frame-short", "");
  await expect
    .poll(async () => (await chrome(page)).header)
    .toBeLessThanOrEqual(190);
  await expectNoHorizontalScroll(page);
});

test("a landscape phone at 100% text does not fold Prepare for the list floor", async ({
  page,
}) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await openProject(page, e2eProjectPath, { stage: "prepare" });
  await setRootFontSize(page, 16);
  await expect(page.locator(".sys-prepare-handoff")).toBeVisible();
  await expectUnfolded(page);
  await expectNoHorizontalScroll(page);
});

test("a landscape phone at 200% text: what Prepare does is recorded, not asserted", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await openProject(page, e2eProjectPath, { stage: "prepare" });
  await setRootFontSize(page, 32);
  await expect(page.locator(".sys-prepare")).toBeVisible();
  await expect.poll(async () => (await chrome(page)).body).toBeGreaterThan(0);
  testInfo.annotations.push({
    type: "landscape-200",
    description: JSON.stringify(await chrome(page)),
  });
  await expectNoHorizontalScroll(page);
});
