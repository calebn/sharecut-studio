import { readFileSync, writeFileSync } from "node:fs";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "../e2e/env";
import { newFinger } from "../e2e/finger";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "../e2e/liveProject";
import { switchE2eProject } from "../e2e/shareableProject";
import { openProject } from "../e2e/stageNav";

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-compat-tooltip-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  const project = JSON.parse(readFileSync(projectPath, "utf8")) as {
    editorial: { chapters: { time: number; title: string }[] };
  };
  project.editorial.chapters = [
    { time: 2, title: "Opening" },
    { time: 14, title: "Interview" },
  ];
  writeFileSync(projectPath, `${JSON.stringify(project, null, 2)}\n`);
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

const tooltip = (page: Page) => page.locator(".ui-tip");
const marker = (page: Page, title: string) =>
  page.getByRole("button", { name: new RegExp(`^Chapter ${title},`) });

async function centre(locator: Locator) {
  const box = await locator.boundingBox();
  if (!box) throw new Error("no box");
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}

/** A spot with no tipped control under it, well away from the marker lane. */
const AWAY = { x: 640, y: 700 };

async function hover(page: Page, target: Locator) {
  const at = await centre(target);
  await page.mouse.move(at.x, at.y);
}

async function open(page: Page) {
  await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
  await openProject(page, projectPath);
  await expect(marker(page, "Opening")).toBeVisible();
  await page.clock.pauseAt(new Date("2026-01-01T00:01:00Z"));
}

const drawn = (page: Page) =>
  tooltip(page).evaluate((el) => ({
    className: el.className,
    html: el.innerHTML,
  }));

const described = (target: Locator) =>
  target.evaluate((el) => [
    el.getAttribute("aria-describedby"),
    el.getAttribute("aria-description"),
    el.getAttribute("title"),
  ]);

async function hoverMatchesFocus(
  page: Page,
  scheme: "light" | "dark",
  screenshot: string,
) {
  await page.emulateMedia({ colorScheme: scheme });
  await open(page);
  const opening = marker(page, "Opening");

  await opening.focus();
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Tab");
  await expect(opening).toBeFocused();
  await expect(tooltip(page)).toHaveCount(1);
  const byFocus = await drawn(page);
  await page.keyboard.press("Escape");
  await expect(tooltip(page)).toHaveCount(0);
  await opening.blur();

  await hover(page, opening);
  await page.clock.runFor(499);
  await expect(tooltip(page)).toHaveCount(0);
  await page.clock.runFor(1);
  await expect(tooltip(page)).toHaveCount(1);
  expect(await drawn(page)).toEqual(byFocus);
  await expect(tooltip(page)).toContainText("Opening");
  await expect(tooltip(page)).toHaveAttribute("aria-hidden", "true");
  expect(await described(opening)).toEqual([null, null, null]);
  await page.clock.resume();
  await page.screenshot({
    path: screenshot,
    animations: "disabled",
  });
}

test.describe("desktop 1280x800", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("hover at 500 ms draws the bubble keyboard focus draws, in light", async ({
    page,
  }, info) => {
    await hoverMatchesFocus(page, "light", info.outputPath("tooltip.png"));
  });

  test("hover at 500 ms draws the bubble keyboard focus draws, in dark", async ({
    page,
  }, info) => {
    await hoverMatchesFocus(page, "dark", info.outputPath("tooltip.png"));
  });

  test("a neighbour opens at once, the bubble can be reached and takes no click", async ({
    page,
  }) => {
    await open(page);
    await hover(page, marker(page, "Opening"));
    await page.clock.runFor(500);
    await expect(tooltip(page)).toContainText("Opening");

    await hover(page, marker(page, "Interview"));
    await expect(tooltip(page)).toContainText("Interview");
    await expect(tooltip(page)).toHaveCount(1);

    const at = await centre(tooltip(page));
    await page.mouse.move(at.x, at.y, { steps: 6 });
    await page.clock.runFor(1000);
    await expect(tooltip(page)).toContainText("Interview");
    expect(
      await page.evaluate(
        ([x, y]) =>
          document
            .elementFromPoint(x as number, y as number)
            ?.closest(".ui-tip") != null,
        [at.x, at.y],
      ),
    ).toBe(false);
    await page.mouse.down();
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.up();
  });

  test("content moving under a still pointer opens nothing and takes an open tip with it", async ({
    page,
  }) => {
    await open(page);
    const opening = marker(page, "Opening");
    const at = await centre(opening);
    const shift = (px: number) =>
      opening.evaluate((el, by) => {
        (el.parentElement as HTMLElement).style.translate = `${by}px 0`;
      }, px);

    await shift(300);
    await page.mouse.move(at.x, at.y);
    await shift(0);
    await page.clock.runFor(1000);
    await expect(tooltip(page)).toHaveCount(0);

    await page.mouse.move(at.x + 1, at.y);
    await page.clock.runFor(500);
    await expect(tooltip(page)).toHaveCount(1);
    await shift(300);
    await page.clock.runFor(100);
    await expect(tooltip(page)).toHaveCount(0);
  });

  test("a drag across a marker opens nothing", async ({ page }) => {
    await open(page);
    const at = await centre(marker(page, "Opening"));
    await page.mouse.move(AWAY.x, AWAY.y);
    await page.mouse.down();
    await page.mouse.move(at.x, at.y, { steps: 6 });
    await page.clock.runFor(1000);
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.up();
  });

  test("one Escape closes the focus tip and still reaches the dialog", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await expect(marker(page, "Opening")).toBeVisible();
    await page.keyboard.press("?");
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    const close = dialog.getByRole("button", { name: "Close", exact: true });
    await close.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await expect(close).toBeFocused();
    await expect(tooltip(page)).toContainText("Close (Esc)");
    await page.keyboard.press("Escape");
    await expect(tooltip(page)).toHaveCount(0);
    await expect(dialog).toBeHidden();
  });
});

test.describe("touch", () => {
  test.use({ viewport: { width: 1280, height: 800 }, hasTouch: true });

  test("a tap and a 600 ms hold open nothing", async ({
    page,
    context,
    browserName,
  }) => {
    await open(page);
    const opening = marker(page, "Opening");
    const finger = await newFinger(context, page, browserName);
    const at = await centre(opening);
    await finger.down(at);
    await page.clock.runFor(600);
    await expect(tooltip(page)).toHaveCount(0);
    await finger.up();
    await finger.tap(await centre(marker(page, "Interview")));
    await page.clock.runFor(600);
    await expect(tooltip(page)).toHaveCount(0);
  });
});
