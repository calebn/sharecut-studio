import { expect, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { openProject, saveStatus } from "./stageNav";

const COMMAND = "**/api/document/command*";

async function rename(page: Page, name: string) {
  await page.locator(".sys-header-project").click();
  await page.getByRole("menuitem", { name: "Rename project" }).click();
  await page.keyboard.press("Control+A");
  await page.keyboard.type(name);
  await page.keyboard.press("Enter");
}

const activeStage = (page: Page) =>
  page.locator("[role=tab][aria-selected=true]").first();

async function retryKeepsTheStage(
  page: Page,
  scheme: "light" | "dark",
  name: string,
) {
  await page.emulateMedia({ colorScheme: scheme });
  await openProject(page, e2eProjectPath, { stage: "edit" });
  let failing = true;
  let sent = 0;
  await page.route(COMMAND, (route) => {
    sent += 1;
    if (!failing) return route.continue();
    return route.fulfill({
      status: 500,
      contentType: "application/json",
      body: JSON.stringify({ detail: "disk full" }),
    });
  });
  await rename(page, name);
  const status = saveStatus(page);
  await expect(status).toContainText("Save failed", { timeout: 10000 });
  await expect(activeStage(page)).toContainText("Edit");
  const before = sent;
  failing = false;
  const resent = page.waitForRequest(COMMAND, { timeout: 10000 });
  await status.getByRole("button", { name: /^Retry/ }).click();
  await resent;
  await expect(activeStage(page)).toContainText("Edit");
  expect(sent, "Retry sends the kept change again").toBeGreaterThan(before);
  await expect(status).toContainText("Saved", { timeout: 15000 });
  await expect(activeStage(page)).toContainText("Edit");
  await expect(page.getByRole("main", { name: "Edit" })).toBeVisible();
}

test.describe("Retry on a failed save, laptop", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("sends the kept change again and stays on Edit, light", async ({
    page,
  }) => {
    await retryKeepsTheStage(page, "light", "Retry laptop light");
  });

  test("sends the kept change again and stays on Edit, dark", async ({
    page,
  }) => {
    await retryKeepsTheStage(page, "dark", "Retry laptop dark");
  });
});

test.describe("Retry on a failed save, phone", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });

  test("sends the kept change again and stays on Edit, light", async ({
    page,
  }) => {
    await retryKeepsTheStage(page, "light", "Retry phone light");
  });

  test("sends the kept change again and stays on Edit, dark", async ({
    page,
  }) => {
    await retryKeepsTheStage(page, "dark", "Retry phone dark");
  });
});

const SWEEP = [
  { width: 320, root: 16 },
  { width: 360, root: 16 },
  { width: 390, root: 16 },
  { width: 700, root: 16 },
  { width: 820, root: 16 },
  { width: 1280, root: 16 },
  { width: 320, root: 32 },
  { width: 390, root: 32 },
  { width: 700, root: 32 },
  { width: 820, root: 32 },
  { width: 1280, root: 32 },
];

test.describe("A failed save never overflows the header", () => {
  for (const { width, root } of SWEEP) {
    test(`${width}px wide at ${root}px text`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await page.addInitScript((size) => {
        document.addEventListener("DOMContentLoaded", () => {
          document.documentElement.style.fontSize = `${size}px`;
        });
      }, root);
      await openProject(page, e2eProjectPath, { stage: "edit" });
      await page.route(COMMAND, (route) =>
        route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "disk full" }),
        }),
      );
      await rename(page, `Sweep ${width} ${root}`);
      const status = saveStatus(page);
      await expect(status).toContainText("Save failed", { timeout: 10000 });
      const fit = await page.evaluate(() => {
        const header = document.querySelector(".sys-app-header-host")!;
        const words = document
          .querySelector(".sys-save-text")!
          .getBoundingClientRect();
        const right = [
          ...header.querySelectorAll<HTMLElement>("button, [role=button]"),
        ]
          .filter((el) => el.getBoundingClientRect().width > 0)
          .map((el) => el.getBoundingClientRect().right);
        return {
          scrolls: header.scrollWidth > header.clientWidth,
          pageScrolls:
            document.documentElement.scrollWidth >
            document.documentElement.clientWidth,
          farthest: Math.max(...right),
          wordsWidth: words.width,
          viewport: document.documentElement.clientWidth,
        };
      });
      expect(fit.scrolls).toBe(false);
      expect(fit.pageScrolls).toBe(false);
      expect(fit.farthest).toBeLessThanOrEqual(fit.viewport + 0.5);
      const roomy = width / root >= 24;
      if (roomy && width < 700) expect(fit.wordsWidth).toBeGreaterThan(20);
      if (width / root < 22) expect(fit.wordsWidth).toBeLessThan(5);
      await expect(
        status.getByRole("button", { name: /^Retry/ }),
      ).toBeVisible();
    });
  }
});
