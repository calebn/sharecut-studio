import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { goToStage, openProject, saveStatus } from "./stageNav";

const failedSaveInit = () => {
  indexedDB.open = () => {
    throw new Error("queue unreadable");
  };
};

const saveLight = (page: Page) =>
  page.locator(".sys-app-header-host .sys-save-btn").first();

async function openPopover(page: Page) {
  await saveLight(page).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  return dialog;
}

async function expectTouchSized(button: Locator) {
  await expect(button).toBeVisible();
  const box = (await button.boundingBox())!;
  expect(box.width).toBeGreaterThanOrEqual(44);
  expect(box.height).toBeGreaterThanOrEqual(43.5); // layout floats report 44 px as 43.99998
}

async function openPhone(
  page: Page,
  {
    failed,
    rootPx,
    stage,
  }: { failed: boolean; rootPx?: number; stage?: "edit" | "review" },
) {
  if (failed) await page.addInitScript(failedSaveInit);
  if (rootPx) {
    await page.addInitScript((size) => {
      document.addEventListener("DOMContentLoaded", () => {
        document.documentElement.style.fontSize = `${size}px`;
      });
    }, rootPx);
  }
  await openProject(page, e2eProjectPath, { stage });
  await expect(saveStatus(page)).toBeVisible();
}

test.describe("phone save attention", () => {
  test.use({
    viewport: { width: 375, height: 667 },
    isMobile: true,
    hasTouch: true,
  });

  test("a Failed save is a 44 px button whose popover offers Retry, and the stage is reachable", async ({
    page,
  }) => {
    await openPhone(page, { failed: true });
    const light = saveLight(page);
    await expect(light).toBeVisible();
    await expect(light).toHaveAccessibleName("Save failed");
    const lightBox = (await light.boundingBox())!;
    expect(lightBox.width).toBeGreaterThanOrEqual(44);
    expect(lightBox.height).toBeGreaterThanOrEqual(44);
    await expect(
      page.locator(".sys-app-header-host").getByRole("button", {
        name: /^Retry/,
      }),
    ).toHaveCount(0);
    const dialog = await openPopover(page);
    await expect(light).toHaveAttribute("aria-expanded", "true");
    const retry = dialog.getByRole("button", { name: "Retry", exact: true });
    await expect(retry).toBeVisible();
    const box = (await retry.boundingBox())!;
    expect(box.y + box.height).toBeLessThanOrEqual(667);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(light).toBeFocused();
    await goToStage(page, "review");
    await expect(page.getByRole("main", { name: "Review" })).toBeVisible();
  });

  test("Commands and shortcuts stays tappable from the Project menu while Saved", async ({
    page,
  }) => {
    await openPhone(page, { failed: false });
    await page.locator(".sys-header-project").tap();
    await page.getByRole("menuitem", { name: "Commands and shortcuts" }).tap();
    await expect(
      page.getByRole("dialog", { name: "Commands and shortcuts" }),
    ).toBeVisible();
    const search = page.getByRole("combobox", { name: "Search commands" });
    await expect(search).not.toBeFocused();
    const active = await page.evaluate(() => ({
      tag: document.activeElement?.tagName,
      label: document.activeElement?.getAttribute("aria-label"),
    }));
    expect(active).toEqual({ tag: "BUTTON", label: "Close" });
    await search.tap();
    await expect(search).toBeFocused();
    await page.keyboard.type("split");
    await expect(
      page.getByRole("option", { name: /split/i }).first(),
    ).toBeVisible();
  });

  test("Review takes a tap just below the Saved light", async ({ page }) => {
    await openPhone(page, { failed: false });
    await goToStage(page, "review");
    const box = (await saveStatus(page).boundingBox())!;
    const reaches = await page.evaluate(
      ({ x, y }) =>
        document.elementFromPoint(x, y)?.closest(".sys-save") === null,
      { x: box.x + box.width / 2, y: box.y + box.height + 12 },
    );
    expect(reaches).toBe(true);
  });
});

test.describe("phone save attention in a short window at twice the text size", () => {
  test.use({
    viewport: { width: 667, height: 360 },
    isMobile: true,
    hasTouch: true,
  });

  test("Review keeps a stage body and the Stage menu on screen", async ({
    page,
  }) => {
    // At twice the text size this window folds the tab bar into the header's
    // Stage menu, so the header and mini Player leave the stage a body.
    await openPhone(page, { failed: true, rootPx: 32, stage: "review" });
    const geometry = await page.evaluate(() => {
      const rect = (selector: string) => {
        const box = document.querySelector(selector)?.getBoundingClientRect();
        return box && { top: box.top, bottom: box.bottom, height: box.height };
      };
      return {
        body: rect(".stage-frame-body"),
        banner: rect(".stage-frame-banners"),
        stageMenu: rect(".sys-header-stage-button"),
        frameScroll: document.querySelector(".stage-frame")?.scrollTop,
        height: window.innerHeight,
      };
    });
    expect(geometry.body?.height ?? 0).toBeGreaterThan(0);
    expect(geometry.banner?.top ?? -1).toBeGreaterThanOrEqual(0);
    expect(
      geometry.stageMenu?.height ?? 0,
      "the Stage menu shows",
    ).toBeGreaterThan(0);
    expect(geometry.stageMenu?.bottom ?? Infinity).toBeLessThanOrEqual(
      geometry.height,
    );
    expect(geometry.frameScroll, "the frame does not scroll").toBe(0);
  });

  test("the Review queue's Needs attention group keeps Retry reachable", async ({
    page,
  }) => {
    await openPhone(page, { failed: true, rootPx: 32, stage: "review" });
    await page.getByRole("button", { name: /Needs attention$/ }).click();
    const attention = page.getByRole("group", {
      name: /Saved edits could not be read/,
    });
    await expect(attention).toBeVisible();
    const retry = attention.getByRole("button", { name: "Retry", exact: true });
    await expect(retry).toBeAttached();
    // The queue sheet scrolls, so at twice the text size Retry may sit below the fold.
    await retry.scrollIntoViewIfNeeded();
    await expect(retry).toBeInViewport();
    const box = (await retry.boundingBox())!;
    expect(box.y + box.height).toBeLessThanOrEqual(360);
    const reaches = await retry.evaluate((element) => {
      const box = element.getBoundingClientRect();
      const hit = document.elementFromPoint(
        box.x + box.width / 2,
        box.y + box.height / 2,
      );
      return hit === element || (hit !== null && element.contains(hit));
    });
    expect(reaches).toBe(true);
  });
});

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
  const original = (await page.locator(".sys-header-project").innerText())
    .trim()
    .split("\n")[0];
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
  if (page.viewportSize()!.width < 420) {
    const failedFit = await page.evaluate(() => ({
      words: document.querySelector(".sys-save-text")!.getBoundingClientRect()
        .width,
      title: document
        .querySelector(".sys-header-title")!
        .getBoundingClientRect().width,
      undo:
        document
          .querySelector(".sys-header-history > :first-child")
          ?.getBoundingClientRect().width ?? 0,
      redo:
        document
          .querySelector(".sys-header-history > :last-child")
          ?.getBoundingClientRect().width ?? 0,
    }));
    expect(failedFit.words).toBeGreaterThan(20);
    expect(failedFit.undo, "Undo stays at 390 px").toBeGreaterThan(0);
    expect(failedFit.redo, "Redo steps aside").toBe(0);
    expect(
      failedFit.title,
      "the Project name keeps 120 px",
    ).toBeGreaterThanOrEqual(120);
  }
  await expect(activeStage(page)).toContainText("Edit");
  const before = sent;
  failing = false;
  const resent = page.waitForRequest(COMMAND, { timeout: 10000 });
  const dialog = await openPopover(page);
  await dialog.getByRole("button", { name: "Retry", exact: true }).click();
  await resent;
  await expect(dialog).toBeHidden();
  await expect(activeStage(page)).toContainText("Edit");
  expect(sent, "Retry sends the kept change again").toBeGreaterThan(before);
  await expect(status).toContainText("Saved", { timeout: 15000 });
  await expect(saveLight(page)).toBeFocused();
  if (page.viewportSize()!.width < 420) {
    await expect(
      page.locator(".sys-header-history > :last-child"),
      "Redo is back after Saved",
    ).toBeVisible();
  }
  await expect(activeStage(page)).toContainText("Edit");
  await expect(page.getByRole("main", { name: "Edit" })).toBeVisible();
  const restored = page.waitForResponse(COMMAND, { timeout: 15000 });
  await rename(page, original);
  expect((await restored).ok(), "the title goes back to the episode name").toBe(
    true,
  );
  await expect(status).toContainText("Saved", { timeout: 15000 });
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
    await retryKeepsTheStage(
      page,
      "light",
      "Retry phone light · the long way round, part two",
    );
  });

  test("sends the kept change again and stays on Edit, dark", async ({
    page,
  }) => {
    await retryKeepsTheStage(
      page,
      "dark",
      "Retry phone dark · the long way round, part two",
    );
  });
});

const SWEEP = [
  { width: 320, root: 16 },
  { width: 360, root: 16 },
  { width: 390, root: 16 },
  { width: 412, root: 16 },
  { width: 414, root: 16 },
  { width: 430, root: 16 },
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
      await rename(
        page,
        `Sweep ${width} ${root} · the long way round, part two`,
      );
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
          title: document
            .querySelector(".sys-header-title")!
            .getBoundingClientRect().width,
          history:
            document
              .querySelector(".sys-header-history")
              ?.getBoundingClientRect().width ?? 0,
          redo:
            document
              .querySelector(".sys-header-history > :last-child")
              ?.getBoundingClientRect().width ?? 0,
          short: document.querySelector(".sys-header-short") !== null,
          viewport: document.documentElement.clientWidth,
        };
      });
      expect(fit.scrolls).toBe(false);
      expect(fit.pageScrolls).toBe(false);
      expect(fit.farthest).toBeLessThanOrEqual(fit.viewport + 0.5);
      const rem = width / root;
      const phone = width <= 767;
      const words = phone ? rem > 20 && (!fit.short || rem >= 26) : rem >= 26;
      if (words && phone) expect(fit.wordsWidth).toBeGreaterThan(20);
      if (words && phone && !fit.short && rem <= 36) {
        expect(
          fit.title,
          "the Project name keeps 120 px",
        ).toBeGreaterThanOrEqual(120);
      }
      if (!words) expect(fit.wordsWidth).toBeLessThan(5);
      if (phone && fit.short && rem > 20) {
        expect(fit.history, "a short frame keeps the history").toBeGreaterThan(
          0,
        );
      } else if (phone && rem > 20 && rem < 26) {
        expect(fit.redo, "Redo steps aside").toBe(0);
        if (rem < 22.25) expect(fit.history, "Undo steps aside").toBe(0);
        else expect(fit.history, "Undo stays").toBeGreaterThan(0);
      } else if (phone && rem >= 26) {
        expect(fit.history).toBeGreaterThan(0);
        expect(fit.redo).toBeGreaterThan(0);
      }
      await expect(saveLight(page)).toBeVisible();
      const dialog = await openPopover(page);
      const retry = dialog.getByRole("button", { name: "Retry", exact: true });
      await expect(retry).toBeInViewport();
    });
  }
});

const TOUCH_SIZES = [
  { width: 390, height: 844, root: 16 },
  { width: 390, height: 844, root: 32 },
  { width: 320, height: 568, root: 32 },
];

test.describe("The save light is a 44 px button on a phone", () => {
  test.use({ isMobile: true, hasTouch: true });

  for (const { width, height, root } of TOUCH_SIZES) {
    test(`${width}x${height} at ${root}px text, failed`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await openPhone(page, { failed: true, rootPx: root });
      const light = saveLight(page);
      await expect(light).toHaveAccessibleName("Save failed");
      const box = (await light.boundingBox())!;
      expect(box.width).toBeGreaterThanOrEqual(44);
      expect(box.height).toBeGreaterThanOrEqual(44);
      const dialog = await openPopover(page);
      await expectTouchSized(
        dialog.getByRole("button", { name: "Retry", exact: true }),
      );
      await expectTouchSized(
        dialog.getByRole("button", { name: "Download a copy" }),
      );
      const overflow = await page.evaluate(() => ({
        header:
          document.querySelector(".sys-app-header-host")!.scrollWidth >
          document.querySelector(".sys-app-header-host")!.clientWidth,
        page:
          document.documentElement.scrollWidth >
          document.documentElement.clientWidth,
      }));
      expect(overflow).toEqual({ header: false, page: false });
      const panel = (await dialog.boundingBox())!;
      expect(panel.x).toBeGreaterThanOrEqual(0);
      expect(panel.x + panel.width).toBeLessThanOrEqual(width + 0.5);
      await page.keyboard.press("Escape");
      await expect(saveLight(page)).toBeFocused();
    });

    test(`${width}x${height} at ${root}px text, saved`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await openPhone(page, { failed: false, rootPx: root });
      const light = saveLight(page);
      await expect(light).toHaveAccessibleName("Saved");
      const box = (await light.boundingBox())!;
      expect(box.width).toBeGreaterThanOrEqual(44);
      expect(box.height).toBeGreaterThanOrEqual(44);
      const pageScrolls = await page.evaluate(
        () =>
          document.documentElement.scrollWidth >
          document.documentElement.clientWidth,
      );
      expect(pageScrolls).toBe(false);
      const dialog = await openPopover(page);
      await expectTouchSized(
        dialog.getByRole("button", { name: "Download a copy" }),
      );
    });
  }
});

const titleWidth = (page: Page) =>
  page.locator(".sys-header-project .sys-header-title").evaluate((el) => {
    el.textContent = "A project name long enough to fill every pixel it gets";
    return el.clientWidth;
  });

const pageScrolls = (page: Page) =>
  page.evaluate(
    () =>
      document.documentElement.scrollWidth >
      document.documentElement.clientWidth,
  );

const menuWidth = (page: Page) =>
  page
    .locator(".sys-header-menu")
    .evaluate((el) => el.getBoundingClientRect().width);

for (const { width, height } of [
  { width: 360, height: 800 },
  { width: 390, height: 844 },
]) {
  test.describe(`A phone host header at ${width}x${height}`, () => {
    test.use({
      viewport: { width, height },
      isMobile: true,
      hasTouch: true,
    });

    test("keeps the project name 120 px wide, saved and failed", async ({
      page,
      context,
    }) => {
      await openPhone(page, { failed: false });
      const saved = await titleWidth(page);
      const other = await context.newPage();
      await openPhone(other, { failed: true });
      const failed = await titleWidth(other);
      expect(saved).toBeGreaterThanOrEqual(120);
      expect(
        failed,
        "a failed save never narrows the name",
      ).toBeGreaterThanOrEqual(saved);
      for (const view of [page, other]) {
        await expect(view.locator(".sys-header-right")).toHaveCount(0);
        expect(await pageScrolls(view)).toBe(false);
      }
    });
  });
}

test.describe("A phone host header at 320x568 and 32 px text", () => {
  test.use({
    viewport: { width: 320, height: 568 },
    isMobile: true,
    hasTouch: true,
  });

  test("does not scroll and keeps the 6rem layout, saved and failed", async ({
    page,
    context,
  }) => {
    await openPhone(page, { failed: false, rootPx: 32 });
    const saved = await titleWidth(page);
    const other = await context.newPage();
    await openPhone(other, { failed: true, rootPx: 32 });
    const failed = await titleWidth(other);
    expect(failed).toBe(saved);
    for (const view of [page, other]) {
      expect(await menuWidth(view)).toBeGreaterThanOrEqual(6 * 32);
      expect(await pageScrolls(view)).toBe(false);
      const header = await view
        .locator(".sys-app-header-host")
        .evaluate((el) => el.scrollWidth > el.clientWidth);
      expect(header).toBe(false);
    }
  });
});

test.describe("The popover's actions are 44 px with a fine pointer", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("Retry and Download a copy, failed", async ({ page }) => {
    await openPhone(page, { failed: true });
    const dialog = await openPopover(page);
    await expectTouchSized(
      dialog.getByRole("button", { name: "Retry", exact: true }),
    );
    await expectTouchSized(
      dialog.getByRole("button", { name: "Download a copy" }),
    );
  });

  test("Download a copy, saved", async ({ page }) => {
    await openPhone(page, { failed: false });
    const dialog = await openPopover(page);
    await expectTouchSized(
      dialog.getByRole("button", { name: "Download a copy" }),
    );
  });
});

test.describe("Download a copy of the project file", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("hands the host a zip of the saved project file", async ({ page }) => {
    await openProject(page, e2eProjectPath, { stage: "edit" });
    await expect(saveLight(page)).toHaveAccessibleName("Saved");
    const dialog = await openPopover(page);
    const downloading = page.waitForEvent("download");
    await dialog.getByRole("button", { name: "Download a copy" }).click();
    const download = await downloading;
    expect(download.suggestedFilename()).toMatch(
      /^[A-Za-z0-9._-]+-\d{4}-\d{2}-\d{2}-\d{4}\.zip$/,
    );
    const stream = await download.createReadStream();
    const chunks: Buffer[] = [];
    for await (const chunk of stream) chunks.push(chunk as Buffer);
    const zip = Buffer.concat(chunks);
    expect(zip.subarray(0, 2).toString("latin1")).toBe("PK");
    expect(zip.includes("episode.sharecut")).toBe(true);
  });
});
