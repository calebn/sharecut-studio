import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { assertDisposableE2eProject, e2eProjectPath } from "./env";
import { createEpisodeFromHome, openHome } from "./home";
import { switchE2eProject } from "./shareableProject";
import { goToStage, openProject } from "./stageNav";

const START_KEYS = ".sys-start > .sys-keys";

async function anyHoverNone(page: Page): Promise<boolean> {
  return page.evaluate(() => window.matchMedia("(any-hover: none)").matches);
}

async function withEmptyPrepare(
  page: Page,
  body: () => Promise<void>,
): Promise<void> {
  assertDisposableE2eProject(e2eProjectPath);
  const workspaceDir = fs.mkdtempSync(
    path.join(os.tmpdir(), "sharecut-e2e-start-keys-"),
  );
  let registered = false;
  try {
    registered = registerE2eCleanupWorkspace(workspaceDir);
    if (!registered) {
      throw new Error("E2E workspace cleanup registration unavailable");
    }
    await openHome(page);
    await createEpisodeFromHome(page, { name: "Start Keys", workspaceDir });
    const invite = page.getByRole("dialog", { name: "Invite" });
    await expect(invite).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(invite).toHaveCount(0);
    await goToStage(page, "prepare");
    await body();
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
}

async function expectChipsHidden(page: Page, scope: string): Promise<void> {
  const chips = page.locator(`${scope} ${START_KEYS}`);
  await expect(chips).toHaveCount(2);
  for (const chip of await chips.all()) await expect(chip).toBeHidden();
}

const TOUCH = [
  { name: "phone", width: 390, height: 844, home: false },
  { name: "iPad", width: 820, height: 1180, home: true },
];

for (const device of TOUCH) {
  test.describe(`Start tile key chips on touch ${device.name}`, () => {
    test.use({
      viewport: { width: device.width, height: device.height },
      hasTouch: true,
      isMobile: true,
    });

    test("are hidden on the empty Prepare stage", async ({ page }) => {
      await withEmptyPrepare(page, async () => {
        const main = page.getByRole("main", { name: "Prepare" });
        await expect(main.locator(".sys-start--import")).toBeVisible();
        await expect(main.locator(".sys-start--record")).toBeVisible();
        expect(await anyHoverNone(page)).toBe(true);
        await expectChipsHidden(page, ".sys-prepare");
      });
    });

    if (device.home) {
      test("are hidden on Home", async ({ page }) => {
        await openHome(page);
        expect(await anyHoverNone(page)).toBe(true);
        await expectChipsHidden(page, ".sys-home");
      });
    }
  });
}

test.describe("Start tile key chips on a laptop with a mouse", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("show Ctrl I and R on Home", async ({ page }) => {
    await openHome(page);
    expect(await anyHoverNone(page)).toBe(false);
    const home = page.locator(".sys-home");
    await expect(home.locator(`.sys-start--import > .sys-keys`)).toHaveText(
      /^Ctrl\s?I$/,
    );
    await expect(home.locator(`.sys-start--record > .sys-keys`)).toHaveText(
      "R",
    );
    await expect(home.locator(START_KEYS)).toHaveCount(2);
    for (const chip of await home.locator(START_KEYS).all()) {
      await expect(chip).toBeVisible();
    }
  });

  test("show Ctrl I and R on the empty Prepare stage", async ({ page }) => {
    await withEmptyPrepare(page, async () => {
      expect(await anyHoverNone(page)).toBe(false);
      const main = page.getByRole("main", { name: "Prepare" });
      await expect(
        main.locator(".sys-start--import > .sys-keys"),
      ).toBeVisible();
      await expect(main.locator(".sys-start--import > .sys-keys")).toHaveText(
        /^Ctrl\s?I$/,
      );
      await expect(
        main.locator(".sys-start--record > .sys-keys"),
      ).toBeVisible();
      await expect(main.locator(".sys-start--record > .sys-keys")).toHaveText(
        "R",
      );
    });
  });

  test("keep the hand-off chip on a loaded Prepare stage", async ({ page }) => {
    await openProject(page, e2eProjectPath, { stage: "prepare" });
    expect(await anyHoverNone(page)).toBe(false);
    await expect(page.locator(".sys-handoff .sys-keys")).toBeVisible();
  });
});
